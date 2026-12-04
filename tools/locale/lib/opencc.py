"""OpenCC 简繁转换 + 两岸用词覆盖。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

SEP = "\x1e"  # 不会出现在游戏文本里的控制字符


def load_terms(config_dir):
    """读取 terms.zhCN-zhTW.tsv -> [(src, dst), ...]，按长度降序。"""
    path = Path(config_dir) / "terms.zhCN-zhTW.tsv"
    terms = []
    if not path.exists():
        return terms
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "\t" not in line:
            continue
        src, dst = line.split("\t", 1)
        src, dst = src.strip(), dst.strip()
        if src and dst and src != dst:
            terms.append((src, dst))
    terms.sort(key=lambda item: len(item[0]), reverse=True)
    return terms


class OpenCC:
    def __init__(self, config_dir):
        self.binary = shutil.which("opencc")
        self.config_dir = str(config_dir)
        self.terms = load_terms(config_dir)
        self._term_map = None

    def available(self):
        return self.binary is not None

    # -- 基础调用 -------------------------------------------------------
    def _run(self, config, text):
        if not self.binary:
            raise RuntimeError(
                "未找到 opencc。\n"
                "macOS: brew install opencc\n"
                "Debian/Ubuntu: sudo apt-get install -y opencc"
            )
        proc = subprocess.run(
            [self.binary, "-c", config],
            input=text.encode("utf-8"),
            capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                "opencc 执行失败：%s"
                % proc.stderr.decode("utf-8", "replace")[:500]
            )
        return proc.stdout.decode("utf-8")

    def convert_many(self, texts, direction="s2tw"):
        """批量转换，保持顺序；用控制字符分隔，避免逐条起进程。"""
        if not texts:
            return []
        config = "s2twp.json" if direction == "s2tw" else "t2s.json"
        for text in texts:
            if SEP in (text or ""):
                return [self._run(config, t) for t in texts]
        joined = SEP.join(t or "" for t in texts)
        out = self._run(config, joined)
        parts = out.split(SEP)
        if len(parts) != len(texts):
            # 保险：退回逐条
            return [self._run(config, t or "") for t in texts]
        if texts[-1] and not texts[-1].endswith("\n") and parts[-1].endswith("\n"):
            parts[-1] = parts[-1][:-1]
        return parts

    # -- 对外 -----------------------------------------------------------
    def _build_term_map(self):
        if self._term_map is not None:
            return self._term_map
        mapping = {}
        trad_keys = self.convert_many([s for s, _ in self.terms], "s2tw")
        for (src, dst), trad in zip(self.terms, trad_keys):
            mapping[src] = dst
            if trad:
                mapping[trad] = dst
        self._term_map = sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True)
        return self._term_map

    def _term_index(self):
        """按首字索引，供单趟最長匹配使用。"""
        if getattr(self, "_index", None) is not None:
            return self._index
        index = {}
        for src, dst in self._build_term_map():
            index.setdefault(src[0], []).append((src, dst))
        for entries in index.values():
            entries.sort(key=lambda kv: len(kv[0]), reverse=True)
        self._index = index
        return index

    def _apply_terms(self, text):
        """单趟、最长优先替换。

        不能用连续 str.replace：terms 里存在 A->B 且 B->C 的情况
        （侏儒->地精、地精->哥布林），连续替换会误转两层。
        """
        if not text:
            return text
        index = self._term_index()
        out = []
        i = 0
        n = len(text)
        while i < n:
            candidates = index.get(text[i])
            if candidates:
                for src, dst in candidates:
                    if text.startswith(src, i):
                        out.append(dst)
                        i += len(src)
                        break
                else:
                    out.append(text[i])
                    i += 1
            else:
                out.append(text[i])
                i += 1
        return "".join(out)

    def s2tw(self, text):
        return self._apply_terms(self._run("s2twp.json", text or ""))

    def t2s(self, text):
        return self._run("t2s.json", text or "")

    def convert(self, texts, direction="s2tw"):
        out = self.convert_many(texts, direction)
        if direction == "s2tw":
            out = [self._apply_terms(t) for t in out]
        return out
