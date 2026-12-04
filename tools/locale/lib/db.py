"""数据库访问层。

- 从 env 文件读取连接信息（不 source、不导出密码）
- 读操作走 PyMySQL（DictCursor）
- 执行 SQL 脚本支持 PyMySQL 和 mysql 客户端两种模式
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

DEFAULT_READ_ENV = "~/.config/wotlk/locale_db.env"
DEFAULT_WRITE_ENV = "~/.config/wotlk/locale_db_rw.env"

# 配置文件键 -> 环境变量名
ENV_KEYS = {
    "host": "LOCALE_DB_HOST",
    "port": "LOCALE_DB_PORT",
    "user": "LOCALE_DB_USER",
    "password": "LOCALE_DB_PASSWORD",
    "database": "LOCALE_DB_NAME",
    "connect_timeout": "LOCALE_DB_CONNECT_TIMEOUT",
    "proxy": "LOCALE_DB_PROXY",
}

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "",
    "database": "acore_world",
    "connect_timeout": 10,
    # 可选 HTTP CONNECT 代理（如 127.0.0.1:7897）。macOS 网络扩展可能按进程
    # 拦截直连（python 直连报 EHOSTUNREACH 而 nc 正常）；配了代理就走 CONNECT。
    "proxy": "",
}


def _read_env_file(path):
    data = {}
    p = Path(path).expanduser()
    if not p.exists():
        return data
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        data[key] = value
    return data


def load_db_config(args, for_write=False):
    """优先级：命令行 > 环境变量 > env 文件 > 默认值。"""
    env_file = getattr(args, "env_file", None)
    if not env_file:
        env_file = DEFAULT_WRITE_ENV if for_write else DEFAULT_READ_ENV

    cfg = dict(DEFAULTS)
    cfg["env_file"] = str(Path(env_file).expanduser())

    file_vals = _read_env_file(env_file)

    # 写模式找不到 rw 文件时，退回只读文件（apply 会额外做账号校验）
    if for_write and not file_vals:
        fallback = Path(DEFAULT_READ_ENV).expanduser()
        if fallback.exists():
            file_vals = _read_env_file(fallback)
            cfg["env_file"] = str(fallback)

    for key, env_name in ENV_KEYS.items():
        if env_name in file_vals:
            cfg[key] = file_vals[env_name]

    pw_file = file_vals.get("LOCALE_DB_PASSWORD_FILE")
    if pw_file and "LOCALE_DB_PASSWORD" not in file_vals:
        p = Path(pw_file).expanduser()
        if p.exists():
            cfg["password"] = p.read_text(encoding="utf-8").strip()

    for key, env_name in ENV_KEYS.items():
        if env_name in os.environ:
            cfg[key] = os.environ[env_name]

    for key in ENV_KEYS:
        value = getattr(args, key, None)
        if value is not None and value != "":
            cfg[key] = value

    cfg["port"] = int(cfg["port"])
    cfg["connect_timeout"] = int(cfg["connect_timeout"])
    cfg["force_cli"] = bool(getattr(args, "mysql_cli", False))
    return cfg


def describe(cfg):
    text = "%s@%s:%s/%s" % (cfg["user"], cfg["host"], cfg["port"], cfg["database"])
    if cfg.get("proxy"):
        text += " (via proxy %s)" % cfg["proxy"]
    return text


class _ProxySocket:
    """把直连 socket 换成经 HTTP CONNECT 代理的隧道 socket。

    只实现 pymysql 连接对象用到的方法。代理返回 200 后，后续读写即直达目标。
    """

    def __init__(self, proxy_host, proxy_port, target_host, target_port, timeout):
        import socket

        self._sock = socket.create_connection((proxy_host, proxy_port), timeout)
        request = (
            "CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n"
            % (target_host, target_port, target_host, target_port)
        )
        self._sock.sendall(request.encode("ascii"))
        # 读响应头，直到 \r\n\r\n
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(1)
            if not chunk:
                raise ConnectionError("代理在返回 CONNECT 响应前断开")
            buf += chunk
        status_line = buf.split(b"\r\n", 1)[0].decode("ascii", "replace")
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or parts[1] != "200":
            self._sock.close()
            raise ConnectionError("代理 CONNECT 失败: %s" % status_line)
        self._buf = buf.split(b"\r\n\r\n", 1)[1]  # 隧道里已到达的数据

    def send(self, data, flags=0):
        return self._sock.send(data)

    def recv(self, bufsize):
        if self._buf:
            data, self._buf = self._buf[:bufsize], self._buf[bufsize:]
            return data
        return self._sock.recv(bufsize)

    def sendall(self, data):
        self._sock.sendall(data)

    def settimeout(self, t):
        self._sock.settimeout(t)

    def gettimeout(self):
        return self._sock.gettimeout()

    def getpeername(self):
        return self._sock.getpeername()

    def getsockname(self):
        return self._sock.getsockname()

    def close(self):
        try:
            self._sock.close()
        except OSError:
            pass

    def fileno(self):
        return self._sock.fileno()

    def __getattr__(self, name):
        return getattr(self._sock, name)


def split_statements(sql_text):
    """按分号切分 SQL，正确处理字符串、反引号和注释。"""
    statements = []
    cur = []
    i = 0
    n = len(sql_text)
    in_single = False
    in_double = False
    in_backtick = False
    while i < n:
        c = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""
        if in_single:
            cur.append(c)
            if c == "\\" and nxt:
                cur.append(nxt)
                i += 2
                continue
            if c == "'":
                if nxt == "'":
                    cur.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            cur.append(c)
            if c == "\\" and nxt:
                cur.append(nxt)
                i += 2
                continue
            if c == '"':
                if nxt == '"':
                    cur.append(nxt)
                    i += 2
                    continue
                in_double = False
            i += 1
            continue
        if in_backtick:
            cur.append(c)
            if c == "`":
                in_backtick = False
            i += 1
            continue
        if c == "'":
            in_single = True
            cur.append(c)
            i += 1
            continue
        if c == '"':
            in_double = True
            cur.append(c)
            i += 1
            continue
        if c == "`":
            in_backtick = True
            cur.append(c)
            i += 1
            continue
        if c == "-" and nxt == "-":
            j = sql_text.find("\n", i)
            i = n if j == -1 else j + 1
            continue
        if c == "#":
            j = sql_text.find("\n", i)
            i = n if j == -1 else j + 1
            continue
        if c == "/" and nxt == "*":
            j = sql_text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == ";":
            stmt = "".join(cur).strip()
            if stmt:
                statements.append(stmt)
            cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        statements.append(tail)
    return statements


class Database:
    def __init__(self, cfg, readonly=True, verbose=False):
        self.cfg = cfg
        self.readonly = readonly
        self.verbose = verbose
        self._conn = None
        self._mode = None

    # -- connection -----------------------------------------------------
    def connect(self):
        if self._mode is not None:
            return self
        pymysql = None
        if not self.cfg.get("force_cli"):
            try:
                import pymysql  # noqa: F401
            except ImportError:
                pymysql = None

        if pymysql is not None:
            kwargs = dict(
                host=self.cfg["host"],
                port=self.cfg["port"],
                user=self.cfg["user"],
                password=self.cfg["password"],
                database=self.cfg["database"],
                charset="utf8mb4",
                connect_timeout=self.cfg["connect_timeout"],
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=False,
            )
            proxy = (self.cfg.get("proxy") or "").strip()
            if proxy:
                proxy_host, _, proxy_port = proxy.rpartition(":")
                if not proxy_host:
                    raise RuntimeError("LOCALE_DB_PROXY 格式应为 host:port，当前: %r" % proxy)
                kwargs["defer_connect"] = True
                self._conn = pymysql.connect(**kwargs)
                tunnel = _ProxySocket(
                    proxy_host,
                    int(proxy_port),
                    self.cfg["host"],
                    self.cfg["port"],
                    self.cfg["connect_timeout"],
                )
                self._conn.connect(tunnel)
            else:
                self._conn = pymysql.connect(**kwargs)
            self._mode = "pymysql"
        else:
            if not shutil.which("mysql"):
                raise RuntimeError(
                    "未找到 PyMySQL，也没有 mysql 客户端。\n"
                    "请先执行：python3 -m pip install --user PyMySQL"
                )
            self._mode = "cli"
        return self

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # -- reads ----------------------------------------------------------
    def query(self, sql, params=None):
        if self._mode is None:
            self.connect()
        if self._mode != "pymysql":
            raise RuntimeError(
                "当前是 mysql 客户端模式，不能执行需要结果集的查询。\n"
                "请安装 PyMySQL：python3 -m pip install --user PyMySQL"
            )
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    def query_one(self, sql, params=None):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql, params=None):
        row = self.query_one(sql, params)
        if not row:
            return None
        return next(iter(row.values()))

    def table_exists(self, table):
        return bool(
            self.scalar(
                "SELECT 1 AS ok FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = %s",
                (self.cfg["database"], table),
            )
        )

    def table_columns(self, table):
        rows = self.query(
            "SELECT COLUMN_NAME AS name, DATA_TYPE AS data_type, "
            "CHARACTER_MAXIMUM_LENGTH AS max_len, IS_NULLABLE AS nullable, "
            "COLUMN_TYPE AS column_type "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ORDINAL_POSITION",
            (self.cfg["database"], table),
        )
        return {r["name"]: r for r in rows}

    def list_locale_tables(self):
        rows = self.query(
            "SELECT table_name AS name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name LIKE %s ORDER BY table_name",
            (self.cfg["database"], "%\\_locale"),
        )
        return [r["name"] for r in rows]

    # -- writes ---------------------------------------------------------
    def execute_script(self, sql):
        if self._mode is None:
            self.connect()
        if self._mode == "pymysql":
            statements = split_statements(sql)
            with self._conn.cursor() as cur:
                for stmt in statements:
                    cur.execute(stmt)
            self._conn.commit()
            return len(statements)
        return self._execute_cli(sql)

    def _execute_cli(self, sql):
        fd, path = tempfile.mkstemp(prefix="locale-mysql-", suffix=".cnf")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("[client]\n")
                fh.write("host=%s\n" % self.cfg["host"])
                fh.write("port=%s\n" % self.cfg["port"])
                fh.write("user=%s\n" % self.cfg["user"])
                fh.write("password=%s\n" % self.cfg["password"])
                fh.write("default-character-set=utf8mb4\n")
            os.chmod(path, 0o600)
            cmd = [
                "mysql",
                "--defaults-extra-file=%s" % path,
                "--default-character-set=utf8mb4",
                self.cfg["database"],
            ]
            proc = subprocess.run(
                cmd, input=sql.encode("utf-8"), capture_output=True
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    "mysql 客户端执行失败：\n"
                    + proc.stderr.decode("utf-8", "replace")[:2000]
                )
            return len(split_statements(sql))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


DESTRUCTIVE = ("DROP ", "TRUNCATE ", "ALTER ", "DELETE FROM", "RENAME ")


def find_destructive(sql_text):
    # 只检查语句开头的关键字：译文内容里出现 "QDROP"、"delete from" 等字样
    # （包在字符串字面量里）不算破坏性语句
    import re

    found = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        upper = stripped.upper()
        for word in DESTRUCTIVE:
            if upper.startswith(word):
                found.append(word.strip())
                break
    return found
