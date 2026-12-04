"""译文缓存（SQLite），支持断点续跑与去重。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path


def sha256(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                meta TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self.conn.commit()

    @staticmethod
    def make_key(model, prompt_version, target_locale, source_text):
        raw = "|".join(
            [model or "", prompt_version or "", target_locale or "", source_text or ""]
        )
        return sha256(raw)

    def get(self, key):
        row = self.conn.execute(
            "SELECT value FROM cache WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None

    def put(self, key, value, meta=None):
        self.conn.execute(
            "INSERT OR REPLACE INTO cache (key, value, meta) VALUES (?, ?, ?)",
            (key, value, json.dumps(meta or {}, ensure_ascii=False)),
        )
        self.conn.commit()

    def get_many(self, keys):
        if not keys:
            return {}
        found = {}
        chunk = 500
        for i in range(0, len(keys), chunk):
            part = keys[i : i + chunk]
            marks = ",".join("?" for _ in part)
            rows = self.conn.execute(
                "SELECT key, value FROM cache WHERE key IN (%s)" % marks, part
            ).fetchall()
            found.update({k: v for k, v in rows})
        return found

    def close(self):
        self.conn.close()


class Staging:
    """build 阶段的产物，emit 从这里出 SQL。"""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS translations (
                table_name TEXT NOT NULL,
                locale TEXT NOT NULL,
                pk TEXT NOT NULL,
                column_name TEXT NOT NULL,
                text TEXT NOT NULL,
                source TEXT,
                origin TEXT NOT NULL,
                model TEXT,
                src_hash TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (table_name, locale, pk, column_name)
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS progress (
                table_name TEXT NOT NULL,
                locale TEXT NOT NULL,
                rows INTEGER NOT NULL,
                done_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (table_name, locale)
            )
            """
        )
        self.conn.commit()

    def put(self, table_name, locale, pk, column_name, text, source, origin, model, src_hash):
        self.conn.execute(
            """
            INSERT OR REPLACE INTO translations
                (table_name, locale, pk, column_name, text, source, origin, model, src_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (table_name, locale, pk, column_name, text, source, origin, model, src_hash),
        )

    def commit(self):
        self.conn.commit()

    def rows(self, locale, table_name=None):
        sql = "SELECT * FROM translations WHERE locale = ?"
        params = [locale]
        if table_name:
            sql += " AND table_name = ?"
            params.append(table_name)
        sql += " ORDER BY table_name, pk, column_name"
        return self.conn.execute(sql, params).fetchall()

    def iter_keys(self, table_name, locale):
        """(pk, column_name) 迭代器：用于剔除 failed.csv 里已解决的旧条目。"""
        cur = self.conn.execute(
            "SELECT pk, column_name FROM translations WHERE table_name = ? AND locale = ?",
            (table_name, locale),
        )
        for r in cur:
            yield (table_name, r["pk"], r["column_name"])

    def counts(self, locale):
        rows = self.conn.execute(
            "SELECT table_name, origin, COUNT(*) FROM translations "
            "WHERE locale = ? GROUP BY table_name, origin ORDER BY table_name",
            (locale,),
        ).fetchall()
        return rows

    def mark(self, table_name, locale, rows):
        self.conn.execute(
            "INSERT OR REPLACE INTO progress (table_name, locale, rows) VALUES (?, ?, ?)",
            (table_name, locale, rows),
        )
        self.conn.commit()

    def close(self):
        self.conn.close()
