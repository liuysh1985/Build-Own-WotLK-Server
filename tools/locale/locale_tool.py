#!/usr/bin/env python3
"""AzerothCore zhCN / zhTW locale 补全工具。

子命令：
  scan    只读体检：缺口、可达性、伪翻译、schema 差异
  build   生成译文（zhCN -> OpenCC -> LLM），写入 out/build.sqlite
  emit    输出可审阅的 SQL 文件
  apply   导入 SQL（默认 dry-run）
  report  查看 staging 结果与抽样
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lib import db as dbmod  # noqa: E402
from lib import guard  # noqa: E402
from lib.cache import Cache, Staging, sha256  # noqa: E402
from lib.llm import Translator, cached_translate  # noqa: E402
from lib.opencc import OpenCC  # noqa: E402

DEFAULT_CONFIG = HERE / "config" / "tables.json"
DEFAULT_OUT = HERE / "out"
PSEP = "\x1f"
LOCALES = ("zhCN", "zhTW")

PROVENANCE_DDL = """
CREATE TABLE IF NOT EXISTS `zz_locale_provenance` (
  `table_name` varchar(64) NOT NULL,
  `pk`         varchar(255) NOT NULL,
  `locale`     varchar(4) NOT NULL,
  `source`     enum('official','community','opencc','mt') NOT NULL,
  `src_hash`   char(64) NOT NULL,
  `model`      varchar(64) DEFAULT NULL,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`table_name`,`pk`,`locale`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


# ---------------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------------
def load_tables(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data["tables"]


def select_tables(tables, names):
    if not names:
        return [t for t in tables if t.get("enabled", True)]
    wanted = {n.strip() for n in names.split(",") if n.strip()}
    return [t for t in tables if t["name"] in wanted]


def join_condition(t, alias="l"):
    return " AND ".join(
        "`{a}`.`{lp}` = b.`{bp}`".format(a=alias, lp=lp, bp=bp)
        for bp, lp in zip(t["base_pk"], t["locale_pk"])
    )


def join_between(t, left_alias, right_alias):
    return " AND ".join(
        "`{a}`.`{pk}` = `{b}`.`{pk}`".format(a=left_alias, b=right_alias, pk=pk)
        for pk in t["locale_pk"]
    )


def nonempty_source(t, alias="b"):
    conds = [
        "({a}.`{c}` IS NOT NULL AND {a}.`{c}` <> '')".format(a=alias, c=src)
        for src in t["columns"].values()
    ]
    return "(" + " OR ".join(conds) + ")"


def empty_target(t, l_alias="l", b_alias="b"):
    conds = [
        "(({l}.`{tgt}` IS NULL OR {l}.`{tgt}` = '') AND {b}.`{src}` IS NOT NULL AND {b}.`{src}` <> '')".format(
            l=l_alias, b=b_alias, tgt=tgt, src=src
        )
        for tgt, src in t["columns"].items()
    ]
    return "(" + " OR ".join(conds) + ")"


def reachable_clause(t):
    if t.get("reachable"):
        return "AND (%s)" % t["reachable"]
    return ""


def column_kind(t, column):
    return (t.get("column_kinds") or {}).get(column, t.get("kind", "short"))


def sql_quote(value):
    if value is None:
        return "NULL"
    s = str(value)
    s = s.replace("\\", "\\\\").replace("'", "''")
    s = s.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    s = s.replace("\x00", "")
    return "'" + s + "'"


def pk_str(values):
    return PSEP.join("" if v is None else str(v) for v in values)


def sql_pk_value(value):
    """数字主键不加引号，其余按字符串转义。"""
    text = "" if value is None else str(value)
    if text.lstrip("-").isdigit():
        return text
    return sql_quote(text)


def ensure_provenance(db):
    db.execute_script(PROVENANCE_DDL)
    if db._mode == "pymysql":
        db._conn.commit()


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------
def schema_check(db, t):
    problems = []
    base_cols = db.table_columns(t["base"])
    loc_cols = db.table_columns(t["name"])
    if not base_cols:
        problems.append("缺表 %s" % t["base"])
    if not loc_cols:
        problems.append("缺表 %s" % t["name"])
    for src in t["columns"].values():
        if base_cols and src not in base_cols:
            problems.append("%s 缺列 %s" % (t["base"], src))
    for tgt in t["columns"]:
        if loc_cols and tgt not in loc_cols:
            problems.append("%s 缺列 %s" % (t["name"], tgt))
    if loc_cols and t["locale_column"] not in loc_cols:
        problems.append("%s 缺列 %s" % (t["name"], t["locale_column"]))
    for pk in t["locale_pk"]:
        if loc_cols and pk not in loc_cols:
            problems.append("%s 缺列 %s" % (t["name"], pk))

    if t.get("max_len") and loc_cols:
        for tgt in t["columns"]:
            info = loc_cols.get(tgt)
            if info and info.get("max_len") and int(info["max_len"]) != int(t["max_len"]):
                problems.append(
                    "%s.%s 长度 %s != 配置 %s"
                    % (t["name"], tgt, info["max_len"], t["max_len"])
                )
    return problems


def scan_table(db, t, locale):
    pk0 = t["locale_pk"][0]
    sql = """
SELECT
  COUNT(*) AS total,
  COALESCE(SUM(CASE WHEN l.`{pk0}` IS NULL THEN 1 ELSE 0 END), 0) AS missing,
  COALESCE(SUM(CASE WHEN l.`{pk0}` IS NOT NULL THEN 1 ELSE 0 END), 0) AS present,
  COALESCE(SUM(CASE WHEN l.`{pk0}` IS NOT NULL AND {empty} THEN 1 ELSE 0 END), 0) AS partial
FROM `{base}` b
LEFT JOIN `{loc}` l
  ON {join} AND l.`{lc}` = %s
WHERE {nonempty} {reach}
""".format(
        pk0=pk0,
        empty=empty_target(t),
        base=t["base"],
        loc=t["name"],
        join=join_condition(t),
        lc=t["locale_column"],
        nonempty=nonempty_source(t),
        reach=reachable_clause(t),
    )
    row = db.query_one(sql, (locale,)) or {}
    return {
        "table": t["name"],
        "total": int(row.get("total") or 0),
        "present": int(row.get("present") or 0),
        "missing": int(row.get("missing") or 0),
        "partial": int(row.get("partial") or 0),
    }


def count_pseudo_en(db, t):
    total = 0
    for tgt, src in t["columns"].items():
        sql = """
SELECT COUNT(*) AS n
FROM `{base}` b
JOIN `{loc}` l ON {join} AND l.`{lc}` = 'zhCN'
WHERE b.`{src}` IS NOT NULL AND b.`{src}` <> '' AND l.`{tgt}` = b.`{src}`
""".format(
            base=t["base"],
            loc=t["name"],
            join=join_condition(t),
            lc=t["locale_column"],
            src=src,
            tgt=tgt,
        )
        total += int(db.scalar(sql) or 0)
    return total


def count_same_locale(db, t, locale, ref_locale):
    total = 0
    for tgt in t["columns"]:
        sql = """
SELECT COUNT(*) AS n
FROM `{loc}` l
JOIN `{loc}` r ON {join_r} AND r.`{lc}` = %s
WHERE l.`{lc}` = %s AND r.`{tgt}` IS NOT NULL AND r.`{tgt}` <> '' AND l.`{tgt}` = r.`{tgt}`
""".format(
            loc=t["name"],
            join_r=join_between(t, "l", "r"),
            lc=t["locale_column"],
            tgt=tgt,
        )
        total += int(db.scalar(sql, (ref_locale, locale)) or 0)
    return total


def sample_pseudo_en(db, t, limit=5):
    out = []
    for tgt, src in t["columns"].items():
        sql = """
SELECT b.`{bpk}` AS pk, b.`{src}` AS txt
FROM `{base}` b
JOIN `{loc}` l ON {join} AND l.`{lc}` = 'zhCN'
WHERE b.`{src}` IS NOT NULL AND b.`{src}` <> '' AND l.`{tgt}` = b.`{src}`
LIMIT %s
""".format(
            bpk=t["base_pk"][0],
            src=src,
            base=t["base"],
            loc=t["name"],
            join=join_condition(t),
            lc=t["locale_column"],
            tgt=tgt,
        )
        for row in db.query(sql, (limit,)):
            out.append((t["name"], row["pk"], tgt, row["txt"]))
    return out


def env_probe(db):
    info = {}
    info["locale_tables"] = db.list_locale_tables()
    info["has_acore_string_locale"] = db.table_exists("acore_string_locale")
    info["has_acore_string_old_columns"] = (
        "locale_zhCN" in db.table_columns("acore_string")
        if db.table_exists("acore_string")
        else False
    )
    info["has_ac_db_chinese_log"] = db.table_exists("ac_db_chinese_log")
    info["has_provenance"] = db.table_exists("zz_locale_provenance")
    info["has_quest_offer_reward"] = db.table_exists("quest_offer_reward")
    info["has_quest_request_items"] = db.table_exists("quest_request_items")
    return info


def cmd_scan(args):
    cfg = dbmod.load_db_config(args)
    db = dbmod.Database(cfg, readonly=True, verbose=args.verbose).connect()
    tables = select_tables(load_tables(args.config), args.tables)
    locales = [x.strip() for x in args.locale.split(",") if x.strip()]
    for loc in locales:
        if loc not in LOCALES:
            sys.exit("非法 locale：%s（只支持 zhCN / zhTW）" % loc)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    print("连接：%s" % dbmod.describe(cfg))
    print("环境探测：")
    probe = env_probe(db)
    print("  locale 表数量：%d" % len(probe["locale_tables"]))
    print("  acore_string_locale：%s" % ("有" if probe["has_acore_string_locale"] else "无"))
    print(
        "  acore_string.locale_zhCN（旧列）：%s"
        % ("有" if probe["has_acore_string_old_columns"] else "无")
    )
    print("  ac_db_chinese_log：%s" % ("有" if probe["has_ac_db_chinese_log"] else "无"))

    lines = [
        "# 活库扫描报告",
        "",
        "- 时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "- 连接：%s" % dbmod.describe(cfg),
        "- 数据库：%s" % cfg["database"],
        "",
        "## 环境探测",
        "",
        "| 项 | 结果 |",
        "|---|---|",
        "| `*_locale` 表数量 | %d |" % len(probe["locale_tables"]),
        "| `acore_string_locale` | %s |" % ("有" if probe["has_acore_string_locale"] else "无"),
        "| `acore_string.locale_zhCN`（旧列） | %s |"
        % ("有" if probe["has_acore_string_old_columns"] else "无"),
        "| `ac_db_chinese_log` | %s |" % ("有" if probe["has_ac_db_chinese_log"] else "无"),
        "| `zz_locale_provenance` | %s |" % ("有" if probe["has_provenance"] else "无"),
        "",
    ]
    write_text(
        out_dir / "env_probe.md",
        "\n".join(lines)
        + "\n\nlocale 表：\n\n"
        + "\n".join("- `%s`" % name for name in probe["locale_tables"])
        + "\n",
    )

    schema_problems = []
    for t in tables:
        for problem in schema_check(db, t):
            schema_problems.append("[%s] %s" % (t["name"], problem))
    write_text(
        out_dir / "schema_check.md",
        "# schema 自校验\n\n"
        + (
            "\n".join("- " + p for p in schema_problems)
            if schema_problems
            else "全部通过。"
        )
        + "\n",
    )
    if schema_problems:
        print("\nschema 问题：")
        for p in schema_problems:
            print("  - " + p)

    csv_lines = ["table,pk,column,english"]
    for loc in locales:
        results = []
        for t in tables:
            if any(p.startswith("[%s]" % t["name"]) and "缺表" in p for p in schema_problems):
                continue
            stats = scan_table(db, t, loc)
            if loc == "zhCN":
                stats["pseudo"] = count_pseudo_en(db, t)
            else:
                stats["pseudo"] = count_same_locale(db, t, loc, "zhCN")
            results.append(stats)

        if loc == "zhCN":
            samples = []
            for t in tables:
                samples.extend(sample_pseudo_en(db, t, limit=3))
            for row in samples:
                csv_lines.append(
                    ",".join('"%s"' % str(x).replace('"', '""') for x in row)
                )

        total = sum(r["total"] for r in results)
        missing = sum(r["missing"] for r in results)
        partial = sum(r["partial"] for r in results)
        pseudo = sum(r["pseudo"] for r in results)

        print("\n=== %s ===" % loc)
        print(
            "%-32s %8s %8s %8s %8s %8s"
            % ("table", "total", "present", "missing", "partial", "pseudo")
        )
        for r in results:
            print(
                "%-32s %8d %8d %8d %8d %8d"
                % (r["table"], r["total"], r["present"], r["missing"], r["partial"], r["pseudo"])
            )
        print(
            "%-32s %8d %8s %8d %8d %8d"
            % ("合计", total, "", missing, partial, pseudo)
        )

        lines += [
            "## %s" % loc,
            "",
            "| 表 | total | present | missing | partial | %s |"
            % ("伪翻译(EN)" if loc == "zhCN" else "与 zhCN 相同"),
            "|---|---:|---:|---:|---:|---:|",
        ]
        for r in results:
            lines.append(
                "| `%s` | %d | %d | %d | %d | %d |"
                % (r["table"], r["total"], r["present"], r["missing"], r["partial"], r["pseudo"])
            )
        lines.append(
            "| **合计** | **%d** | | **%d** | **%d** | **%d** |"
            % (total, missing, partial, pseudo)
        )
        lines.append("")

    write_text(out_dir / "report_live.md", "\n".join(lines) + "\n")
    write_text(out_dir / "pseudo_zhCN.csv", "\n".join(csv_lines) + "\n")
    print("\n已写入：%s" % (out_dir / "report_live.md"))
    db.close()


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def fetch_candidates(db, t, locale, other_locale, limit):
    select = []
    for i, bp in enumerate(t["base_pk"]):
        select.append("b.`%s` AS `pk_%d`" % (bp, i))
    for tgt, src in t["columns"].items():
        select.append("b.`%s` AS `b__%s`" % (src, tgt))
        select.append("l.`%s` AS `l__%s`" % (tgt, tgt))
        if other_locale:
            select.append("o.`%s` AS `o__%s`" % (tgt, tgt))
        else:
            select.append("NULL AS `o__%s`" % tgt)

    params = [locale]
    other_join = ""
    if other_locale:
        other_join = "LEFT JOIN `%s` o ON %s AND o.`%s` = %%s" % (
            t["name"],
            join_condition(t, alias="o"),
            t["locale_column"],
        )
        params.append(other_locale)

    order = ", ".join("b.`%s`" % bp for bp in t["base_pk"])
    where = "%s AND (l.`%s` IS NULL OR %s)" % (
        nonempty_source(t),
        t["locale_pk"][0],
        empty_target(t),
    )
    reach = reachable_clause(t)
    sql = """
SELECT {select}
FROM `{base}` b
LEFT JOIN `{loc}` l ON {join} AND l.`{lc}` = %s
{other_join}
WHERE {where} {reach}
ORDER BY {order}
LIMIT %s
""".format(
        select=", ".join(select),
        base=t["base"],
        loc=t["name"],
        join=join_condition(t),
        lc=t["locale_column"],
        other_join=other_join,
        where=where,
        reach=reach,
        order=order,
    )
    params.append(int(limit))
    return db.query(sql, tuple(params))


def process_table(db, t, locale, other_locale, limit, oc, translator, cache,
                  staging, no_llm, out_dir, verbose):
    rows = fetch_candidates(db, t, locale, other_locale, limit)
    if not rows:
        return {"table": t["name"], "rows": 0, "opencc": 0, "mt": 0, "failed": 0, "pending": 0}

    opencc_items = []
    llm_items = []
    for row in rows:
        pk_values = [row.get("pk_%d" % i) for i in range(len(t["base_pk"]))]
        row_key = pk_str(pk_values)
        for tgt, src in t["columns"].items():
            existing = row.get("l__%s" % tgt)
            if existing not in (None, ""):
                continue
            base_val = row.get("b__%s" % tgt)
            if base_val in (None, ""):
                continue
            if guard.is_junk(base_val, kind=column_kind(t, tgt)):
                # 开发/测试遗留（test 物品、NPC Equip 占位、Doodad_ 内部名）：跳过；
                # prose 列只认显式标记，避免误杀正文里出现 "test" 的正常任务
                continue
            other_val = row.get("o__%s" % tgt)
            # 旧汉化包里有“中文列 = 英文原文”的伪翻译；这种不能拿去 OpenCC
            if other_val not in (None, "") and guard.CJK_RE.search(other_val):
                opencc_items.append(((row_key, tgt), base_val, other_val))
            else:
                llm_items.append(((row_key, tgt), base_val))

    opencc_count = 0
    if opencc_items:
        if not oc.available():
            print("  [warn] 未找到 opencc，%d 条只能走 LLM" % len(opencc_items))
            llm_items.extend([(k, src) for k, src, _ in opencc_items])
            opencc_items = []
        else:
            direction = "s2tw" if locale == "zhTW" else "t2s"
            converted = oc.convert([other for _, _, other in opencc_items], direction)
            for (key, _base_val, other_val), text in zip(opencc_items, converted):
                ok, reasons = guard.validate(other_val, text, max_len=t.get("max_len"))
                if not ok:
                    if verbose:
                        print("    [opencc] 校验失败 %s：%s" % (key, reasons))
                    llm_items.append((key, other_val))
                    continue
                row_key, col = key
                staging.put(
                    t["name"], locale, row_key, col, text, other_val,
                    "opencc", None, sha256(other_val),
                )
                opencc_count += 1

    mt_count = 0
    failed = []
    pending = []
    if llm_items:
        if no_llm or translator is None:
            pending.extend(llm_items)
        else:
            by_kind = {}
            for key, text in llm_items:
                by_kind.setdefault(column_kind(t, key[1]), []).append((key, text))
            for kind, items in by_kind.items():
                if verbose:
                    print("    [llm] %s：%d 条（%s，批大小 %s）" % (t["name"], len(items), kind, kind))
                results, failures = cached_translate(
                    translator, cache, items, locale, kind,
                    validate_len=t.get("max_len"),
                )
                for key, text in results.items():
                    row_key, col = key
                    src = dict(items).get(key, "")
                    staging.put(
                        t["name"], locale, row_key, col, text, src,
                        "mt", translator.model, sha256(src),
                    )
                    mt_count += 1
                for key, reason in failures:
                    failed.append((t["name"], key[0], key[1], reason))

    staging.commit()
    staging.mark(t["name"], locale, len(rows))

    if failed or (Path(out_dir) / "failed.csv").exists():
        # 追加而非覆盖，并剔除本次已成功入 staging 的旧条目（重跑后不再报）
        failed_path = Path(out_dir) / "failed.csv"
        import csv as _csv

        old_rows = []
        if failed_path.exists():
            with failed_path.open(encoding="utf-8") as fh:
                old_rows = [dict(r) for r in _csv.DictReader(fh)]
        staged_keys = set(staging.iter_keys(t["name"], locale))
        seen = {(r["table"], r["pk"], r["column"]) for r in old_rows}
        new_rows = [
            {"table": r[0], "pk": r[1], "column": r[2], "reason": r[3]}
            for r in failed
            if (r[0], r[1], r[2]) not in seen
        ]
        kept = [
            r for r in old_rows
            if (r["table"], r["pk"], r["column"]) not in staged_keys
        ] + new_rows
        with failed_path.open("w", newline="", encoding="utf-8") as fh:
            w = _csv.DictWriter(fh, fieldnames=["table", "pk", "column", "reason"])
            w.writeheader()
            w.writerows(kept)
    if pending:
        path = Path(out_dir) / "pending.csv"
        existing = path.read_text(encoding="utf-8") if path.exists() else "table,pk,column,source\n"
        if not existing.endswith("\n"):
            existing += "\n"
        existing += "\n".join(
            ",".join('"%s"' % str(x).replace('"', '""') for x in (t["name"], k[0], k[1], text))
            for k, text in pending
        ) + "\n"
        write_text(path, existing)

    return {
        "table": t["name"],
        "rows": len(rows),
        "opencc": opencc_count,
        "mt": mt_count,
        "failed": len(failed),
        "pending": len(pending),
    }


LLM_ENV_KEYS = ("LOCALE_LLM_URL", "LOCALE_LLM_MODEL", "LOCALE_LLM_API_KEY")


def resolve_llm_settings(args):
    """机翻端点只从外部配置读取，绝不默认指向本机的 playerbot 模型。"""
    file_vals = dbmod._read_env_file(
        getattr(args, "env_file", None) or dbmod.DEFAULT_READ_ENV
    )
    merged = {}
    for key in LLM_ENV_KEYS:
        if key in file_vals:
            merged[key] = file_vals[key]
    for key in LLM_ENV_KEYS:
        if key in os.environ:
            merged[key] = os.environ[key]
    url = args.llm_url or merged.get("LOCALE_LLM_URL") or None
    model = args.llm_model or merged.get("LOCALE_LLM_MODEL") or None
    api_key = args.llm_api_key or merged.get("LOCALE_LLM_API_KEY") or None
    if url and not model:
        sys.exit(
            "已配置 LOCALE_LLM_URL 但缺少模型名。请设置 LOCALE_LLM_MODEL 或 --llm-model。"
        )
    # 端点与 DB 在同一台机器时，python 直连可能被本机网络过滤拦截；
    # 允许 LOCALE_LLM_PROXY=host:port 走 HTTP CONNECT 隧道（未配置则直连）
    proxy = os.environ.get("LOCALE_LLM_PROXY") or file_vals.get("LOCALE_LLM_PROXY", "")
    return url, model, api_key, proxy


def assert_llm_endpoint_allowed(url):
    """本机的 8090 / ac-llm 是 playerbot 的 LLM，禁止被机翻占用。"""
    lowered = (url or "").lower()
    blocked = ("ac-llm", "localhost:8090", "127.0.0.1:8090", "[::1]:8090")
    for marker in blocked:
        if marker in lowered:
            sys.exit(
                "拒绝使用 %s：该端点是 playerbot 专用模型。\n"
                "机翻请配置外部 OpenAI 兼容端点（LOCALE_LLM_URL），不要占用本地 LLM。"
                % url
            )


def cmd_build(args):
    cfg = dbmod.load_db_config(args)
    db = dbmod.Database(cfg, readonly=True, verbose=args.verbose).connect()
    tables = select_tables(load_tables(args.config), args.tables)
    locale = args.locale
    if locale not in LOCALES:
        sys.exit("非法 locale：%s" % locale)

    other = None
    if args.other_locale == "auto":
        other = "zhCN" if locale == "zhTW" else "zhTW"
    elif args.other_locale != "none":
        other = args.other_locale

    oc = OpenCC(HERE / "config")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = Cache(out_dir / "cache.sqlite")
    staging = Staging(out_dir / "build.sqlite")

    llm_url, llm_model, llm_key, llm_proxy = resolve_llm_settings(args)
    no_llm = args.no_llm
    if no_llm:
        print("机翻：已禁用（--no-llm）")
    elif not llm_url:
        no_llm = True
        print(
            "机翻：未配置外部端点，本次只做 OpenCC；剩余条目写入 pending.csv。\n"
            "      需要机翻时设置 LOCALE_LLM_URL / LOCALE_LLM_MODEL（见 config/llm.env.example）。"
        )
    else:
        assert_llm_endpoint_allowed(llm_url)
        print("机翻：%s（model=%s%s）" % (
            llm_url, llm_model,
            "，proxy=" + llm_proxy if llm_proxy else "",
        ))

    # 机翻提示词按目标语言选术语表：zhTW 用台湾译名，避免简体术语泄漏
    glossary_path = HERE / "config" / ("glossary.en-%s.tsv" % locale)
    if not glossary_path.exists():
        glossary_path = HERE / "config" / "glossary.en-zhCN.tsv"

    translator = None
    if not no_llm:
        if args.verbose:
            print("术语表：%s" % glossary_path)
        translator = Translator(
            url=llm_url,
            model=llm_model,
            api_key=llm_key,
            cache=cache,
            glossary_path=str(glossary_path),
            timeout=args.llm_timeout,
            temperature=args.llm_temperature,
            workers=args.llm_workers,
            max_tokens=args.llm_max_tokens,
            verbose=args.verbose,
            proxy=llm_proxy,
        )

    limit = args.limit if args.limit and args.limit > 0 else 10 ** 9
    print("连接：%s" % dbmod.describe(cfg))
    print("目标：%s  另一语种：%s  表数：%d" % (locale, other or "无", len(tables)))
    if args.dry_run:
        print("（dry-run：只统计，不调用翻译、不写 staging）")

    totals = {"rows": 0, "opencc": 0, "mt": 0, "failed": 0, "pending": 0}
    print(
        "\n%-32s %8s %8s %6s %8s %8s"
        % ("table", "rows", "opencc", "mt", "failed", "pending")
    )
    for t in tables:
        if args.dry_run:
            rows = fetch_candidates(db, t, locale, other, limit)
            print("%-32s %8d" % (t["name"], len(rows)))
            totals["rows"] += len(rows)
            continue
        stats = process_table(
            db, t, locale, other, limit, oc, translator, cache,
            staging, no_llm, out_dir, args.verbose,
        )
        print(
            "%-32s %8d %8d %6d %8d %8d"
            % (stats["table"], stats["rows"], stats["opencc"], stats["mt"],
               stats["failed"], stats["pending"])
        )
        for key in totals:
            totals[key] += stats[key]

    if not args.dry_run:
        print("\n合计：rows=%d opencc=%d mt=%d failed=%d pending=%d"
              % (totals["rows"], totals["opencc"], totals["mt"],
                 totals["failed"], totals["pending"]))
        print("staging：%s" % (out_dir / "build.sqlite"))

    staging.close()
    cache.close()
    db.close()


# ---------------------------------------------------------------------------
# emit
# ---------------------------------------------------------------------------
def combined_hash(rows):
    parts = sorted("%s=%s" % (r["column_name"], r["src_hash"]) for r in rows)
    return sha256("|".join(parts))


def emit_table(staging, t, locale, batch_size, out_dir, index):
    table_rows = staging.rows(locale, t["name"])
    if not table_rows:
        return None

    grouped = {}
    for r in table_rows:
        grouped.setdefault(r["pk"], []).append(r)

    pks = sorted(grouped)
    chunks = [pks[i : i + batch_size] for i in range(0, len(pks), batch_size)]
    columns = list(t["locale_pk"]) + [t["locale_column"]] + list(t["columns"].keys())

    lines = [
        "-- generated by tools/locale",
        "-- table: %s" % t["name"],
        "-- locale: %s" % locale,
        "-- rows: %d" % len(pks),
        "-- chunks: %d" % len(chunks),
        "",
        "SET NAMES utf8mb4;",
        "",
        "-- 只补空：已有非空译文的行不会被覆盖",
        PROVENANCE_DDL + ";",
    ]

    for chunk in chunks:
        values = []
        prov_values = []
        for pk in chunk:
            rows = grouped[pk]
            pk_values = pk.split(PSEP)
            by_col = {r["column_name"]: r for r in rows}
            vals = [sql_pk_value(v) for v in pk_values]
            vals.append(sql_quote(locale))
            translated = 0
            for col in t["columns"]:
                row = by_col.get(col)
                if row and (row["text"] or "").strip():
                    vals.append(sql_quote(row["text"]))
                    translated += 1
                else:
                    # 目标列可能是 NOT NULL（module_string / acore_string_locale），
                    # 用空串占位；upsert 的守卫会把它当作“空”继续接受后续补充
                    vals.append("''")
            if translated == 0:
                continue
            values.append("(" + ",".join(vals) + ")")

            origins = {r["origin"] for r in rows}
            source = "mt" if "mt" in origins else "opencc"
            model = next((r["model"] for r in rows if r["model"]), None)
            prov_values.append(
                "(%s,%s,%s,%s,%s,%s)"
                % (
                    sql_quote(t["name"]),
                    sql_quote(pk.replace(PSEP, "|")),
                    sql_quote(locale),
                    sql_quote(source),
                    sql_quote(combined_hash(rows)),
                    sql_quote(model),
                )
            )

        if not values:
            continue

        update = ",\n  ".join(
            "`%s` = IF(`%s` IS NULL OR `%s` = '', VALUES(`%s`), `%s`)"
            % (col, col, col, col, col)
            for col in t["columns"]
        )
        lines.append("")
        lines.append("START TRANSACTION;")
        lines.append(
            "INSERT INTO `%s` (%s) VALUES\n  %s\nON DUPLICATE KEY UPDATE\n  %s;"
            % (
                t["name"],
                ",".join("`%s`" % c for c in columns),
                ",\n  ".join(values),
                update,
            )
        )
        lines.append(
            "INSERT INTO `zz_locale_provenance` "
            "(`table_name`,`pk`,`locale`,`source`,`src_hash`,`model`) VALUES\n  %s\n"
            "ON DUPLICATE KEY UPDATE "
            "`source`=VALUES(`source`), `src_hash`=VALUES(`src_hash`), `model`=VALUES(`model`);"
            % ",\n  ".join(prov_values)
        )
        lines.append("COMMIT;")

    path = Path(out_dir) / ("%02d_%s.sql" % (index, t["name"]))
    write_text(path, "\n".join(lines) + "\n")
    return path, len(pks)


def cmd_emit(args):
    locale = args.locale
    if locale not in LOCALES:
        sys.exit("非法 locale：%s" % locale)
    tables = select_tables(load_tables(args.config), args.tables)
    out_dir = Path(args.out) / locale
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = Staging(Path(args.out) / "build.sqlite")

    total = 0
    for index, t in enumerate(load_tables(args.config), start=1):
        if t["name"] not in {x["name"] for x in tables}:
            continue
        result = emit_table(staging, t, locale, args.batch_size, out_dir, index)
        if result:
            path, count = result
            total += count
            print("%-32s %6d 行 -> %s" % (t["name"], count, path))
    print("\n合计：%d 行" % total)
    staging.close()


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------
def count_insert_rows(sql_text):
    rows = 0
    for line in sql_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("(") and stripped.endswith(("),", ")")):
            rows += 1
    return rows


def cmd_apply(args):
    read_cfg = dbmod.load_db_config(args, for_write=False)
    cfg = dbmod.load_db_config(args, for_write=True)

    if not args.allow_write and cfg["user"] == read_cfg["user"]:
        sys.exit(
            "当前写账号与只读账号相同（%s），拒绝写入。\n"
            "请配置 ~/.config/wotlk/locale_db_rw.env，或显式加 --allow-write。"
            % cfg["user"]
        )

    db = dbmod.Database(cfg, readonly=False, verbose=args.verbose)

    for file_name in args.file:
        path = Path(file_name)
        if not path.exists():
            sys.exit("文件不存在：%s" % path)
        text = path.read_text(encoding="utf-8")
        destructive = dbmod.find_destructive(text)
        if destructive and not args.allow_destructive:
            sys.exit("文件包含破坏性语句 %s，拒绝执行（如确认请加 --allow-destructive）" % destructive)

        rows = count_insert_rows(text)
        print("文件：%s" % path)
        print("  INSERT 行数（估计）：%d" % rows)
        print("  目标账号：%s" % dbmod.describe(cfg))

        if args.dry_run:
            print("  dry-run：未执行")
            continue

        db.connect()
        ensure_provenance(db)
        statements = db.execute_script(text)
        print("  已执行 %d 条语句" % statements)

        if args.verify:
            for line in text.splitlines():
                if line.startswith("-- table:"):
                    table = line.split(":", 1)[1].strip()
                    t = next((x for x in load_tables(args.config) if x["name"] == table), None)
                    if t and db._mode == "pymysql":
                        stats = scan_table(db, t, args.locale)
                        print(
                            "  验证 %-32s total=%d present=%d missing=%d partial=%d"
                            % (table, stats["total"], stats["present"],
                               stats["missing"], stats["partial"])
                        )
                    elif not t:
                        print("  跳过验证：配置里找不到 %s" % table)
                    else:
                        print("  跳过验证：需要 PyMySQL")
                    break

    db.close()


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def cmd_report(args):
    locale = args.locale
    staging = Staging(Path(args.out) / "build.sqlite")
    counts = staging.counts(locale)
    if not counts:
        print("staging 里没有 %s 的译文（先运行 build）" % locale)
        return
    print("%-32s %10s %10s" % ("table", "origin", "count"))
    for table, origin, count in counts:
        print("%-32s %10s %10d" % (table, origin, count))

    print("\n抽样（%d 条/表）：" % args.samples)
    current = None
    shown = 0
    for row in staging.rows(locale):
        if row["table_name"] != current:
            current = row["table_name"]
            shown = 0
            print("\n## %s" % current)
        if shown >= args.samples:
            continue
        source = (row["source"] or "").replace("\n", " ")[:80]
        text = (row["text"] or "").replace("\n", " ")[:80]
        print("  [%s] %s  %s -> %s" % (row["origin"], row["pk"], source, text))
        shown += 1
    staging.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env-file", default=None)
    common.add_argument("--host", default=None)
    common.add_argument("--port", type=int, default=None)
    common.add_argument("--user", default=None)
    common.add_argument("--password", default=None)
    common.add_argument("--database", default=None)
    common.add_argument("--connect-timeout", type=int, default=None)
    common.add_argument(
        "--mysql-cli",
        action="store_true",
        help="导入时强制走 mysql 客户端（读操作仍需要 PyMySQL）",
    )
    common.add_argument("--config", default=str(DEFAULT_CONFIG))
    common.add_argument("--out", default=str(DEFAULT_OUT))
    common.add_argument("--tables", default=None, help="逗号分隔的表名")
    common.add_argument("--verbose", action="store_true")

    parser = argparse.ArgumentParser(description="AzerothCore locale 补全工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("scan", parents=[common], help="只读体检")
    p.add_argument("--locale", default="zhTW")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("build", parents=[common], help="生成译文")
    p.add_argument("--locale", default="zhTW")
    p.add_argument("--other-locale", default="auto", choices=["auto", "none", "zhCN", "zhTW"])
    p.add_argument("--limit", type=int, default=0, help="每张表最多处理多少行（0=不限）")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    # 机翻只允许用外部 OpenAI 兼容端点；本机 8090 / ac-llm 是 playerbot 专用，不要占用
    p.add_argument(
        "--llm-url",
        default=None,
        help="外部翻译端点（OpenAI 兼容）。不配置则只跑 OpenCC，剩余写入 pending.csv",
    )
    p.add_argument("--llm-model", default=None)
    p.add_argument("--llm-api-key", default=None)
    p.add_argument("--llm-timeout", type=int, default=180)
    p.add_argument("--llm-temperature", type=float, default=0.2)
    p.add_argument("--llm-workers", type=int, default=1)
    p.add_argument("--llm-max-tokens", type=int, default=4096)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("emit", parents=[common], help="输出 SQL")
    p.add_argument("--locale", default="zhTW")
    p.add_argument("--batch-size", type=int, default=1000)
    p.set_defaults(func=cmd_emit)

    p = sub.add_parser("apply", parents=[common], help="导入 SQL")
    p.add_argument("--file", action="append", required=True)
    p.add_argument("--locale", default="zhTW")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--allow-write", action="store_true")
    p.add_argument("--allow-destructive", action="store_true")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("report", parents=[common], help="查看 staging")
    p.add_argument("--locale", default="zhTW")
    p.add_argument("--samples", type=int, default=5)
    p.set_defaults(func=cmd_report)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001
        if getattr(args, "verbose", False):
            raise
        sys.exit("错误：%s" % exc)


if __name__ == "__main__":
    main()
