"""OpenAI 兼容接口的批量翻译。

端点必须由调用方显式提供（外部云 API / 网关 / 另一台机器）。
本机的 playerbot 模型（localhost:8090、ac-llm）由 locale_tool 拒绝使用。
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import guard

PROMPT_VERSION = "wotlk-locale-v1"

BATCH_SIZE = {
    "name": 30,
    "short": 10,
    "prose": 1,
}

SYSTEM_ZHCN = """你是《魔兽世界：巫妖王之怒》(3.3.5a) 的本地化译者，把英文翻译成简体中文。
规则：
1. 使用暴雪官方中文译名；人名、地名、阵营、职业优先采用术语表。
2. 原样保留所有占位符与格式标记，数量与位置都不能变：
   $N $C $R $B $Gmale:female;  %s %d %u %f  |cffRRGGBB |r  |H...|h  |T...|t  |n  {}
3. 不要翻译已经是中文的内容；不要输出解释、引号或 Markdown。
4. 只输出一个 JSON 对象，键与输入完全一致，值为译文。"""

SYSTEM_ZHTW = """你是《魔獸世界：巫妖王之怒》(3.3.5a) 的本地化譯者，把英文翻譯成繁體中文（台灣用語）。
規則：
1. 使用暴雪台灣譯名；人名、地名、陣營、職業優先採用術語表。
2. 原樣保留所有佔位符與格式標記，數量與位置都不能變：
   $N $C $R $B $Gmale:female;  %s %d %u %f  |cffRRGGBB |r  |H...|h  |T...|t  |n  {}
3. 不要翻譯已經是中文的內容；不要輸出解釋、引號或 Markdown。
4. 只輸出一個 JSON 物件，鍵與輸入完全一致，值為譯文。"""


def load_glossary(path, limit=200):
    """读取 glossary.en-zhCN.tsv，返回 [(en, zh), ...]。"""
    try:
        from pathlib import Path

        p = Path(path)
        if not p.exists():
            return []
        items = []
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "\t" not in line:
                continue
            en, zh = line.split("\t", 1)
            en, zh = en.strip(), zh.strip()
            if en and zh:
                items.append((en, zh))
        return items[:limit]
    except Exception:
        return []


def _extract_json(text):
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


class Translator:
    def __init__(
        self,
        url,
        model,
        api_key=None,
        cache=None,
        glossary_path=None,
        timeout=180,
        temperature=0.2,
        workers=1,
        max_tokens=4096,
        verbose=False,
        proxy="",
    ):
        self.url = url
        self.model = model
        self.api_key = api_key
        self.proxy = proxy
        self.cache = cache
        self.glossary = load_glossary(glossary_path) if glossary_path else []
        self.timeout = timeout
        self.temperature = temperature
        self.workers = max(1, int(workers))
        self.max_tokens = max_tokens
        self.verbose = verbose

    # -- HTTP -----------------------------------------------------------
    def _opener(self):
        """ urllib opener；配置了 proxy（host:port，HTTP CONNECT）时走代理。"""
        proxy = (self.proxy or "").strip()
        if not proxy:
            return urllib.request.build_opener()
        proxy_handler = urllib.request.ProxyHandler({"http": "http://" + proxy,
                                                     "https": "http://" + proxy})
        return urllib.request.build_opener(proxy_handler)

    def _post(self, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with self._opener().open(req, timeout=self.timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
        obj = json.loads(body)
        if "choices" in obj:
            return obj["choices"][0]["message"]["content"]
        if "content" in obj:
            return obj["content"]
        raise RuntimeError("无法解析模型返回：%s" % body[:500])

    def _system_prompt(self, target_locale):
        base = SYSTEM_ZHTW if target_locale == "zhTW" else SYSTEM_ZHCN
        if self.glossary:
            gl = "\n".join("%s=%s" % (en, zh) for en, zh in self.glossary)
            base += "\n\n术语表（英文=中文）：\n" + gl
        return base

    # -- 单批 -----------------------------------------------------------
    def _translate_batch(self, items, target_locale, kind):
        """items: [(key, text)] -> {key: translation}"""
        payload_map = {str(i + 1): text for i, (_, text) in enumerate(items)}
        user = (
            "把下面 JSON 里的每个值翻译成%s，返回键完全相同的 JSON 对象。\n"
            "只返回 JSON。\n%s"
            % (
                "繁体中文（台湾）" if target_locale == "zhTW" else "简体中文",
                json.dumps(payload_map, ensure_ascii=False, indent=2),
            )
        )
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self._system_prompt(target_locale)},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }

        last_error = None
        for attempt in range(3):
            try:
                content = self._post(body)
                parsed = _extract_json(content)
                if parsed:
                    result = {}
                    for i, (key, src) in enumerate(items):
                        value = parsed.get(str(i + 1))
                        if value is None:
                            value = parsed.get(i + 1)
                        if isinstance(value, str):
                            result[key] = value
                    if len(result) == len(items):
                        return result
                    last_error = "返回条数不匹配 %d/%d" % (len(result), len(items))
                elif len(items) == 1:
                    text = content.strip()
                    if text.startswith("```"):
                        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
                        text = re.sub(r"\s*```$", "", text).strip()
                    return {items[0][0]: text}
                else:
                    last_error = "无法解析 JSON"
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            if self.verbose:
                print("    [llm] 第 %d 次重试：%s" % (attempt + 1, last_error))
            time.sleep(1.5 * (attempt + 1))
        raise RuntimeError("翻译失败：%s" % last_error)

    # -- 对外 -----------------------------------------------------------
    def translate(self, items, target_locale, kind="name"):
        """items: [(key, text)]；返回 {key: translation}"""
        if not items:
            return {}
        size = BATCH_SIZE.get(kind, 10)
        batches = [items[i : i + size] for i in range(0, len(items), size)]
        results = {}

        def work(batch):
            return self._translate_batch(batch, target_locale, kind)

        if self.workers == 1:
            for batch in batches:
                results.update(work(batch))
        else:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for part in pool.map(work, batches):
                    results.update(part)
        return results


def cached_translate(translator, cache, items, target_locale, kind="name",
                     validate_len=None):
    """带缓存的翻译。

    items: [(key, source_text)]
    返回 (results, failures)，results 为 {key: text}。
    """
    if not items:
        return {}, []

    key_map = {}
    pending = []
    for key, text in items:
        ckey = cache.make_key(
            translator.model, PROMPT_VERSION, target_locale, text
        ) if cache else None
        key_map[key] = ckey
        pending.append((key, text, ckey))

    cached = cache.get_many([k for _, _, k in pending if k]) if cache else {}

    results = {}
    todo = []
    for key, text, ckey in pending:
        if ckey and ckey in cached:
            results[key] = cached[ckey]
        else:
            todo.append((key, text))

    failures = []
    if todo:
        try:
            fresh = translator.translate(todo, target_locale, kind)
        except Exception as exc:  # noqa: BLE001
            return results, [(k, str(exc)) for k, _ in todo]

        by_key = {k: v for k, v in todo}
        for key, text in fresh.items():
            ok, reasons = guard.validate(
                by_key.get(key, ""), text, max_len=validate_len,
                no_simplified=(target_locale == "zhTW"),
            )
            if not ok:
                failures.append((key, ";".join(reasons)))
                continue
            results[key] = text
            ckey = key_map.get(key)
            if cache and ckey:
                cache.put(ckey, text, {"model": translator.model})

    return results, failures
