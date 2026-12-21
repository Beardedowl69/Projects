# -*- coding: utf-8 -*-
"""
Работа с базами данных: подключение (SQLite / PostgreSQL / MySQL),
интроспекция схемы и безопасное выполнение SELECT-запросов.

Безопасность:
- жёсткий гард на уровне кода: разрешены только SELECT/WITH, одна команда;
- SQLite открывается в режиме mode=ro (только чтение на уровне драйвера);
- PostgreSQL: сессия открывается с default_transaction_read_only=on;
- MySQL: выполняется SET SESSION TRANSACTION READ ONLY.
"""
import datetime
import json
import os
import re
import sqlite3
from decimal import Decimal
from urllib.request import pathname2url

MAX_TABLES = 60
MAX_SAMPLES = 3
MAX_ROWS = 200

_FORBIDDEN_RE = re.compile(
    r"(?is)\b(insert|update|delete|drop|alter|create|replace|truncate|grant|revoke|merge|"
    r"attach|detach|vacuum|pragma|copy|call|do|lock|set|use|reindex|analyze)\b")


class QueryGuardError(Exception):
    """Запрос нарушает режим «только чтение»."""


def validate_readonly(sql):
    """Возвращает None, если запрос безопасен, иначе текст причины отказа."""
    if not sql or not sql.strip():
        return "Пустой запрос."
    s = re.sub(r"--[^\n]*", " ", sql)          # строчные комментарии
    s = re.sub(r"/\*[\s\S]*?\*/", " ", s)      # блочные комментарии
    s = s.strip().rstrip(";").strip()
    if not s:
        return "Пустой запрос."
    if not re.match(r"(?is)^\s*(select|with)\b", s):
        return "Разрешены только запросы на чтение (SELECT / WITH). Изменение данных запрещено."
    if _FORBIDDEN_RE.search(s):
        return "Запрос содержит запрещённое выражение. Приложение работает только в режиме чтения."
    if ";" in s:
        return "Несколько выражений в одном запросе запрещены."
    if len(s) > 20000:
        return "Запрос слишком длинный."
    return None


def _conv(v):
    """Приведение значения к JSON-совместимому виду."""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    return v


def quote_ident(name, kind):
    if kind == "postgres":
        return '"' + str(name).replace('"', '""') + '"'
    return "`" + str(name).replace("`", "``") + "`"


class DBConnection:
    KINDS = ("sqlite", "postgres", "mysql")
    DIALECTS = {"sqlite": "SQLite", "postgres": "PostgreSQL", "mysql": "MySQL"}

    def __init__(self, kind, params):
        if kind not in self.KINDS:
            raise ValueError("Неизвестный тип базы: %s" % kind)
        self.kind = kind
        self.params = dict(params or {})
        self.dialect = self.DIALECTS[kind]

    # ---------------- подключение ----------------

    def _open(self):
        p = self.params
        if self.kind == "sqlite":
            path = str(p.get("path") or "")
            if not path:
                raise RuntimeError("Не указан путь к файлу базы SQLite.")
            if not os.path.isabs(path):
                path = os.path.join(DATA_DIR_FALLBACK(), path)
            if not os.path.exists(path):
                raise RuntimeError("Файл базы не найден: %s" % path)
            uri = "file:" + pathname2url(os.path.abspath(path)) + "?mode=ro"
            try:
                conn = sqlite3.connect(uri, uri=True, timeout=5)
            except sqlite3.Error:
                # старые версии Python без URI: гард на уровне SQL всё равно работает
                conn = sqlite3.connect(path, timeout=5)
            return conn
        if self.kind == "postgres":
            import psycopg2
            conn = psycopg2.connect(
                host=p.get("host", "127.0.0.1"),
                port=int(p.get("port") or 5432),
                dbname=p.get("database", "postgres"),
                user=p.get("user", "postgres"),
                password=p.get("password", ""),
                connect_timeout=8,
                options="-c default_transaction_read_only=on",
            )
            try:
                conn.set_session(readonly=True, autocommit=True)
            except Exception:
                pass
            return conn
        if self.kind == "mysql":
            import pymysql
            conn = pymysql.connect(
                host=p.get("host", "127.0.0.1"),
                port=int(p.get("port") or 3306),
                database=p.get("database"),
                user=p.get("user", "root"),
                password=p.get("password", ""),
                charset="utf8mb4",
                connect_timeout=8,
            )
            try:
                with conn.cursor() as cur:
                    cur.execute("SET SESSION TRANSACTION READ ONLY")
            except Exception:
                pass
            return conn
        raise RuntimeError("Неизвестный тип базы.")

    def ping(self):
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
        finally:
            conn.close()

    # ---------------- выполнение запроса ----------------

    def run_query(self, sql, max_rows=MAX_ROWS):
        err = validate_readonly(sql)
        if err:
            raise QueryGuardError(err)
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute(sql)
            if not cur.description:
                raise QueryGuardError("Запрос не возвращает данных. Используйте SELECT.")
            columns = [c[0] for c in cur.description]
            rows = cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            rows = [[_conv(v) for v in r] for r in rows[:max_rows]]
            return {"columns": columns, "rows": rows, "truncated": truncated,
                    "shown": len(rows), "max_rows": max_rows}
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---------------- интроспекция схемы ----------------

    def introspect(self):
        conn = self._open()
        try:
            if self.kind == "sqlite":
                return self._schema_sqlite(conn)
            return self._schema_information_schema(conn)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _schema_sqlite(self, conn):
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = [r[0] for r in cur.fetchall()][:MAX_TABLES]
        tables = []
        for name in names:
            q = name.replace('"', '""')
            t = {"name": name}
            cur.execute('PRAGMA table_info("%s")' % q)
            t["columns"] = [{"name": c[1], "type": c[2] or "?", "pk": bool(c[5])}
                            for c in cur.fetchall()]
            cur.execute('PRAGMA foreign_key_list("%s")' % q)
            t["fks"] = [{"col": r[3], "ref_table": r[2], "ref_col": r[4]}
                        for r in cur.fetchall()]
            cur.execute('SELECT COUNT(*) FROM "%s"' % q)
            t["row_count"] = int(cur.fetchone()[0])
            cur.execute('SELECT * FROM "%s" LIMIT %d' % (q, MAX_SAMPLES))
            t["samples"] = [[_conv(v) for v in row] for row in cur.fetchall()]
            tables.append(t)
        return tables

    def _schema_information_schema(self, conn):
        cur = conn.cursor()
        schema = self.params.get("schema") or ("public" if self.kind == "postgres"
                                               else self.params.get("database"))
        cur.execute("SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema=%s AND table_type='BASE TABLE' "
                    "ORDER BY table_name", (schema,))
        names = [r[0] for r in cur.fetchall()][:MAX_TABLES]
        if self.kind == "postgres":
            fk_sql = ("SELECT tc.table_name, kcu.column_name, "
                      "ccu.table_name, ccu.column_name "
                      "FROM information_schema.table_constraints tc "
                      "JOIN information_schema.key_column_usage kcu "
                      "  ON tc.constraint_name = kcu.constraint_name "
                      " AND tc.table_schema = kcu.table_schema "
                      "JOIN information_schema.constraint_column_usage ccu "
                      "  ON tc.constraint_name = ccu.constraint_name "
                      " AND tc.table_schema = ccu.table_schema "
                      "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s")
        else:
            fk_sql = ("SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
                      "FROM information_schema.KEY_COLUMN_USAGE "
                      "WHERE REFERENCED_TABLE_NAME IS NOT NULL AND TABLE_SCHEMA = %s")
        cur.execute(fk_sql, (schema,))
        fk_map = {}
        for tn, cn, ft, fc in cur.fetchall():
            fk_map.setdefault(tn, []).append({"col": cn, "ref_table": ft, "ref_col": fc})
        tables = []
        for name in names:
            q = quote_ident(name, self.kind)
            t = {"name": name}
            cur.execute("SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                        (schema, name))
            cols = cur.fetchall()
            pk_cols = set()
            try:
                if self.kind == "postgres":
                    cur.execute(
                        "SELECT kcu.column_name FROM information_schema.table_constraints tc "
                        "JOIN information_schema.key_column_usage kcu "
                        "  ON tc.constraint_name = kcu.constraint_name "
                        " AND tc.table_schema = kcu.table_schema "
                        "WHERE tc.constraint_type = 'PRIMARY KEY' "
                        "  AND tc.table_schema = %s AND tc.table_name = %s", (schema, name))
                    pk_cols = {r[0] for r in cur.fetchall()}
            except Exception:
                pass
            t["columns"] = [{"name": cn, "type": dt or "?", "pk": cn in pk_cols}
                            for cn, dt in cols]
            t["fks"] = fk_map.get(name, [])
            cur.execute("SELECT COUNT(*) FROM %s" % q)
            t["row_count"] = int(cur.fetchone()[0])
            cur.execute("SELECT * FROM %s LIMIT %d" % (q, MAX_SAMPLES))
            t["samples"] = [[_conv(v) for v in row] for row in cur.fetchall()]
            tables.append(t)
        return tables


def DATA_DIR_FALLBACK():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def build_schema_text(tables, dialect, max_chars=14000):
    """Компактное текстовое описание схемы для LLM."""
    lines = ["Диалект SQL: %s" % dialect]
    for t in tables:
        cols = []
        for c in t["columns"]:
            s = "%s %s" % (c["name"], c["type"])
            if c.get("pk"):
                s += " PK"
            cols.append(s)
        fks = "; ".join("%s -> %s.%s" % (f["col"], f["ref_table"], f["ref_col"])
                        for f in t.get("fks", []))
        line = "Таблица %s (%s строк): %s" % (t["name"], t["row_count"], ", ".join(cols))
        if fks:
            line += " | Связи: " + fks
        lines.append(line)
        if t.get("samples"):
            try:
                lines.append("   примеры: " + json.dumps(t["samples"], ensure_ascii=False,
                                                         default=str)[:600])
            except Exception:
                pass
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... (схема сокращена из-за размера)"
    return text
