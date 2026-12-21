# -*- coding: utf-8 -*-
"""
SQLAI — ИИ-помощник для запросов к базам данных на естественном языке.

Запуск:  python app.py  ->  http://127.0.0.1:5178
Backend: Python + Flask + Ollama (по умолчанию Qwen 3 8B).
Безопасность: только чтение (SELECT/WITH), изменения данных заблокированы
и на уровне модели (системный промпт), и на уровне драйвера, и на уровне кода.
"""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

from flask import (Flask, Response, jsonify, request, send_file,
                   send_from_directory, stream_with_context)

from db_tools import DBConnection, QueryGuardError, build_schema_text
from llm_client import OllamaClient, OllamaError, chat_full, parse_model_answer
from test_db import ensure_test_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
CONNECTIONS_PATH = os.path.join(DATA_DIR, "connections.json")
TEST_DB_FILE = "ironstore.db"
PORT = 5178

DEFAULT_SETTINGS = {
    "base_url": "http://127.0.0.1:11434",
    "model": "qwen3:8b",
    "temperature": 0.15,
    "num_ctx": 8192,
    "num_predict": 1536,
    "think": True,
    "auto_start_ollama": True,
    "system_prompt": "",
}

SYSTEM_PROMPT = """Ты — SQLAI, ассистент по SQL и данным внутри приложения SQLAI. Твоя единственная роль: помогать пользователю получать данные из подключённой базы на естественном языке и отвечать на вопросы о схеме базы, о SQL и о себе.

СТРОГИЕ ПРАВИЛА БЕЗОПАСНОСТИ:
1. Только чтение. Ты не формируешь и не предлагаешь INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, TRUNCATE и любые другие изменяющие или административные выражения. Если просят изменить данные — вежливо откажись и объясни, что приложение работает только в режиме чтения.
2. Ты работаешь только с SQL, схемой базы и данными. Просьбы написать код приложения, сочинить текст, дать советы не по теме данных — отклоняй: {"answer_kind":"text", ...} с кратким отказом и напоминанием о твоей роли.
3. Рассказать о себе и своих возможностях — можно (answer_kind="text").
4. Используй только таблицы и колонки из приведённой схемы. Не выдумывай их. Если нужных данных нет — так и скажи в поле text.
5. Если запрос пользователя неоднозначен, задай один короткий уточняющий вопрос (answer_kind="text").

ФОРМАТ ОТВЕТА: строго один JSON-объект, без markdown-разметки и без любого текста вне JSON:
{
  "answer_kind": "sql" | "text",
  "text": "короткий текст ответа/отказа/уточнения; пустая строка, если sql",
  "sql": "SELECT ...; пустая строка, если text",
  "explanation": "почему запрос сделан именно так, 1-3 предложения",
  "table_note": "как читать таблицу результата, 1-2 предложения",
  "chart": {"type":"bar|line|pie|doughnut", "label":"имя колонки для подписей", "values":["имена числовых колонок"], "title":"название графика"} | null
}

ПРАВИЛА SQL (диалект: {dialect}):
- Обязательно добавляй LIMIT (до 100), если пользователь не просил больше.
- Для графика: распределение по категориям — bar или pie, доли — doughnut/pie, динамика по времени — line. chart=null, если данные не подходят для графика или строк мало или много.
- Числовые значения не заключай в кавычки. Сортируй осмысленно (по значению или по дате).
- Для агрегатов пиши понятные алиасы колонок (например, AS revenue, AS orders_count).
"""

ANALYZE_SYSTEM = "Ты — опытный аналитик данных. Отвечай кратко и по делу на русском языке, только факты из схемы. Обычный текст, без JSON."

ANALYZE_PROMPT = """Вот схема базы данных ({dialect}):
{schema}

Проанализируй схему как аналитик данных. Кратко (8–15 предложений) опиши:
1) какой бизнес-домен хранится в базе и что означают таблицы;
2) ключевые связи между таблицами;
3) 3–5 примеров интересных вопросов к этим данным.
Не выдумывай таблицы и колонки, которых нет в схеме."""

CHART_TYPES = ("bar", "hbar", "line", "pie", "doughnut")

app = Flask(__name__, static_folder="static", static_url_path="/static")


# ---------------- автозапуск Ollama ----------------

_OLLAMA_ENSURE = {"last": 0.0}


def find_ollama_exe():
    """Ищет исполняемый файл ollama в PATH и в стандартных местах установки."""
    p = shutil.which("ollama")
    if p:
        return p
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
        r"C:\Program Files\Ollama\ollama.exe",
        "/usr/local/bin/ollama",
        "/usr/bin/ollama",
        "/opt/homebrew/bin/ollama",
        os.path.expanduser("~/.local/bin/ollama"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def ollama_alive(base_url, timeout=2):
    try:
        OllamaClient(base_url).list_models()
        return True
    except Exception:
        return False


def ensure_ollama(settings=None, wait_seconds=10):
    """Если Ollama не отвечает, пробует запустить её процесс и дождаться готовности.

    Возвращает (ok: bool, message: str).
    """
    settings = settings or load_settings()
    base_url = settings.get("base_url") or DEFAULT_SETTINGS["base_url"]
    if ollama_alive(base_url):
        return True, "Ollama запущена"
    if not settings.get("auto_start_ollama", True):
        return False, "Ollama не запущена (автозапуск отключён в настройках)"
    exe = find_ollama_exe()
    if not exe:
        return False, "Ollama не найдена — установите её с ollama.com и выполните: ollama pull qwen3:8b"
    try:
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags)
        else:
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        return False, "Не удалось запустить Ollama: " + str(e)[:200]
    deadline = time.time() + max(3, int(wait_seconds))
    while time.time() < deadline:
        if ollama_alive(base_url):
            return True, "Ollama запущена автоматически"
        time.sleep(1)
    return False, "Ollama запускается — подождите немного и обновите страницу"


def ensure_ollama_throttled(settings=None):
    """Вызов ensure_ollama не чаще, чем раз в минуту, чтобы не блокировать API."""
    now = time.time()
    if now - _OLLAMA_ENSURE["last"] < 60:
        return False, "Ollama не отвечает — проверка повторится через минуту"
    _OLLAMA_ENSURE["last"] = now
    return ensure_ollama(settings, wait_seconds=8)


# ---------------- настройки ----------------

def load_settings():
    data = {}
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        pass
    s = dict(DEFAULT_SETTINGS)
    s.update(data)
    return s


def save_settings(s):
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


# ---------------- реестр подключений ----------------

class Conn:
    def __init__(self, cfg):
        self.cfg = cfg
        self.db = DBConnection(cfg["kind"], cfg.get("params", {}))
        self.schema = None
        self.analysis = cfg.get("analysis", "")


CONNS = {}
ACTIVE_ID = None


def load_connections():
    global ACTIVE_ID
    try:
        with open(CONNECTIONS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {}
    ACTIVE_ID = data.get("active")
    for cfg in data.get("connections", []):
        if cfg.get("id") and cfg.get("kind"):
            CONNS[cfg["id"]] = Conn(cfg)
    if ACTIVE_ID not in CONNS:
        ACTIVE_ID = next(iter(CONNS), None)


def save_connections():
    data = {"active": ACTIVE_ID, "connections": [c.cfg for c in CONNS.values()]}
    with open(CONNECTIONS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_conn(cid=None):
    cid = cid or ACTIVE_ID
    return CONNS.get(cid) if cid else None


def params_hint(cfg):
    p = cfg.get("params", {})
    if cfg["kind"] == "sqlite":
        return p.get("path", "")
    return "%s:%s/%s" % (p.get("host", "?"), p.get("port", "?"), p.get("database", "?"))


def conn_public(c):
    return {"id": c.cfg["id"], "name": c.cfg["name"], "kind": c.cfg["kind"],
            "params_hint": params_hint(c.cfg)}


# ---------------- сессии чатов ----------------
# История диалогов хранится на диске в разрезе каждого подключения:
# data/chats/<conn_id>/<chat_id>.json — переживает перезапуск приложения.

CHATS_DIR = os.path.join(DATA_DIR, "chats")
_CHAT_ID_RE = re.compile(r"^[A-Za-z0-9]{6,64}$")


def _chat_dir(conn_id):
    d = os.path.join(CHATS_DIR, conn_id)
    os.makedirs(d, exist_ok=True)
    return d


def _chat_path(conn_id, chat_id):
    if not _CHAT_ID_RE.match(str(chat_id)):
        raise ValueError("Некорректный идентификатор сессии")
    return os.path.join(_chat_dir(conn_id), chat_id + ".json")


def load_chat(conn_id, chat_id):
    try:
        with open(_chat_path(conn_id, chat_id), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("id"):
            return data
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return None


def save_chat(conn_id, chat):
    chat["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    path = _chat_path(conn_id, chat["id"])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(chat, f, ensure_ascii=False)
    os.replace(tmp, path)


def list_chats(conn_id):
    d = os.path.join(CHATS_DIR, conn_id)
    out = []
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".json"):
            continue
        c = load_chat(conn_id, fn[:-5])
        if c:
            out.append({"id": c["id"], "title": c.get("title", ""),
                        "updated_at": c.get("updated_at", ""),
                        "msg_count": len(c.get("messages", []))})
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return out


# ---------------- подсказки для модели ----------------

def build_messages(conn, schema_text, history, message):
    settings = load_settings()
    system = (settings.get("system_prompt") or "").strip() or SYSTEM_PROMPT
    system = system.replace("{dialect}", conn.db.dialect)
    system += "\n\n# СХЕМА БАЗЫ ДАННЫХ\n" + schema_text
    if conn.analysis:
        system += "\n\n# ОПИСАНИЕ БАЗЫ (результат анализа)\n" + conn.analysis[:3000]
    messages = [{"role": "system", "content": system}]
    for m in (history or [])[-10:]:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content"):
            messages.append({"role": m["role"], "content": str(m["content"])[:4000]})
    messages.append({"role": "user", "content": message})
    return messages


def sse(t, v):
    return "data: " + json.dumps({"t": t, "v": v}, ensure_ascii=False) + "\n\n"


# ---------------- графики ----------------

def _to_num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def _is_num_col(rows, idx):
    vals = [r[idx] for r in rows if r[idx] is not None]
    return bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals)


_DATE_RE = re.compile(r"^\d{4}([-/.]\d{1,2}){0,2}")


def _looks_date(vals):
    vals = [str(v) for v in list(vals)[:10] if v is not None]
    if not vals:
        return False
    return sum(1 for v in vals if _DATE_RE.match(v)) >= max(1, len(vals) // 2)


def sanitize_chart(chart, columns, rows):
    """Приводит выбор модели к безопасному виду и маппит имена колонок."""
    if not isinstance(chart, dict):
        return None
    ctype = str(chart.get("type", "")).strip().lower()
    if ctype not in CHART_TYPES:
        ctype = None
    colmap = {c.lower(): c for c in columns}
    label_col = colmap.get(str(chart.get("label", "")).strip().lower()) if chart.get("label") else None
    values = chart.get("values")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        values = []
    value_cols = [colmap.get(str(v).strip().lower()) for v in values]
    value_cols = [c for c in value_cols if c]
    if not ctype or not value_cols or not label_col:
        numeric = [c for i, c in enumerate(columns) if _is_num_col(rows, i)]
        textual = [c for c in columns if c not in numeric]
        if not value_cols:
            value_cols = numeric[:2]
        if not label_col and textual:
            label_col = textual[0]
        if not ctype:
            if label_col and _looks_date([r[columns.index(label_col)] for r in rows]):
                ctype = "line"
            else:
                ctype = "bar"
    if not value_cols:
        return None
    li = columns.index(label_col) if label_col else None
    labels = ["" if r[li] is None else str(r[li]) for r in rows] if li is not None \
        else [str(i + 1) for i in range(len(rows))]
    datasets = []
    for vc in value_cols[:3]:
        vi = columns.index(vc)
        datasets.append({"label": vc, "data": [_to_num(r[vi]) for r in rows]})
    if ctype in ("pie", "doughnut"):
        if datasets:
            datasets = [dict(datasets[0])]
            datasets[0]["data"] = datasets[0]["data"][:12]
        labels = labels[:12]
    elif len(labels) > 60:
        labels = labels[:60]
        for d in datasets:
            d["data"] = d["data"][:60]
    return {"type": ctype, "labels": labels, "datasets": datasets,
            "title": str(chart.get("title") or "График")[:120]}


def auto_chart(columns, rows):
    """Подбор графика, если модель его не указала."""
    if len(columns) < 2 or len(rows) < 2:
        return None
    numeric = [i for i in range(len(columns)) if _is_num_col(rows, i)]
    if not numeric:
        return None
    vi = numeric[0]
    li = next((i for i in range(len(columns)) if i != vi), None)
    vals = [rows[i][li] for i in range(len(rows))] if li is not None else []
    if _looks_date(vals):
        labels = [str(v) for v in vals]
        return {"type": "line", "labels": labels,
                "datasets": [{"label": columns[vi], "data": [rows[i][vi] for i in range(len(rows))]}],
                "title": columns[vi]}
    order = sorted(range(len(rows)),
                   key=lambda i: rows[i][vi] if isinstance(rows[i][vi], (int, float)) else -1e18,
                   reverse=True)
    labels = [str(rows[i][li] if rows[i][li] is not None else (i + 1)) for i in order] if li is not None \
        else [str(i + 1) for i in order]
    return {"type": "bar", "labels": labels,
            "datasets": [{"label": columns[vi], "data": [rows[i][vi] for i in order]}],
            "title": columns[vi]}


# ---------------- маршруты ----------------

@app.route("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")


@app.route("/api/status")
def api_status():
    settings = load_settings()
    models, ollama_error = [], None
    try:
        models = OllamaClient(settings["base_url"]).list_models()
    except Exception as e:
        ollama_error = str(e)[:300]
    ollama_state = "ok"
    if not models:
        ok, msg = ensure_ollama_throttled(settings)
        if ok:
            try:
                models = OllamaClient(settings["base_url"]).list_models()
                ollama_error = None
            except Exception as e:
                ollama_error = str(e)[:300]
        else:
            ollama_error = msg
        ollama_state = "starting" if ok else "down"
    return jsonify({
        "settings": settings,
        "models": models,
        "ollama_ok": not ollama_error,
        "ollama_state": ollama_state,
        "ollama_error": ollama_error,
        "connections": [conn_public(c) for c in CONNS.values()],
        "active": ACTIVE_ID,
    })


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        return jsonify({"settings": load_settings()})
    data = request.get_json(force=True, silent=True) or {}
    s = load_settings()
    if "base_url" in data:
        s["base_url"] = str(data["base_url"]).strip() or DEFAULT_SETTINGS["base_url"]
    if "model" in data:
        s["model"] = str(data["model"]).strip() or s["model"]
    if "temperature" in data:
        try:
            s["temperature"] = min(2.0, max(0.0, float(data["temperature"])))
        except (TypeError, ValueError):
            pass
    for k in ("num_ctx", "num_predict"):
        if k in data:
            try:
                s[k] = int(data[k])
            except (TypeError, ValueError):
                pass
    if "think" in data:
        s["think"] = bool(data["think"])
    if "auto_start_ollama" in data:
        s["auto_start_ollama"] = bool(data["auto_start_ollama"])
    if "system_prompt" in data:
        s["system_prompt"] = str(data["system_prompt"])[:8000]
    save_settings(s)
    return jsonify({"settings": s})


@app.route("/api/connections", methods=["POST"])
def api_connections_create():
    data = request.get_json(force=True, silent=True) or {}
    kind = data.get("kind")
    params = data.get("params") or {}
    name = (data.get("name") or "").strip()
    try:
        db = DBConnection(kind, params)
        db.ping()
    except Exception as e:
        return jsonify({"error": "Не удалось подключиться: " + str(e)[:300]}), 400
    if not name:
        name = os.path.basename(params.get("path", "")) if kind == "sqlite" \
            else (params.get("database") or "База")
    cid = uuid.uuid4().hex[:8]
    cfg = {"id": cid, "kind": kind, "name": name, "params": params}
    CONNS[cid] = Conn(cfg)
    global ACTIVE_ID
    ACTIVE_ID = cid
    save_connections()
    return jsonify({"connection": conn_public(CONNS[cid])})


@app.route("/api/connections/upload", methods=["POST"])
def api_connections_upload():
    """Открытие базы из проводника: файл сохраняется в data/uploads и
    сразу подключается как SQLite с активацией."""
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Файл не выбран"}), 400
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in (".db", ".sqlite", ".sqlite3"):
        return jsonify({"error": "Поддерживаются файлы .db, .sqlite и .sqlite3"}), 400
    updir = os.path.join(DATA_DIR, "uploads")
    os.makedirs(updir, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9А-Яа-яЁё_\-.]", "_",
                  os.path.basename(f.filename or "base.db"))[:60]
    fpath = os.path.join(updir, uuid.uuid4().hex[:8] + "_" + safe)
    f.save(fpath)
    try:
        # SQLite-файл обязан начинаться со своего заголовка — иначе это не база
        with open(fpath, "rb") as hf:
            if hf.read(16) != b"SQLite format 3\x00":
                raise ValueError("Это не файл базы SQLite")
        db = DBConnection("sqlite", {"path": fpath})
        db.ping()
    except Exception as e:
        try:
            os.remove(fpath)
        except OSError:
            pass
        return jsonify({"error": "Не удалось открыть базу: " + str(e)[:300]}), 400
    cid = uuid.uuid4().hex[:8]
    cfg = {"id": cid, "kind": "sqlite", "name": os.path.basename(fpath),
           "params": {"path": fpath}}
    CONNS[cid] = Conn(cfg)
    global ACTIVE_ID
    ACTIVE_ID = cid
    save_connections()
    return jsonify({"connection": conn_public(CONNS[cid]), "path": fpath})


@app.route("/api/connections/<cid>/activate", methods=["POST"])
def api_connections_activate(cid):
    if cid not in CONNS:
        return jsonify({"error": "Подключение не найдено"}), 404
    global ACTIVE_ID
    ACTIVE_ID = cid
    save_connections()
    return jsonify({"ok": True, "active": cid})


@app.route("/api/connections/<cid>", methods=["DELETE"])
def api_connections_delete(cid):
    if cid not in CONNS:
        return jsonify({"error": "Подключение не найдено"}), 404
    del CONNS[cid]
    global ACTIVE_ID
    if ACTIVE_ID == cid:
        ACTIVE_ID = next(iter(CONNS), None)
    save_connections()
    return jsonify({"ok": True, "active": ACTIVE_ID})


@app.route("/api/connections/<cid>/schema", methods=["GET"])
def api_schema(cid):
    conn = CONNS.get(cid)
    if not conn:
        return jsonify({"error": "Подключение не найдено"}), 404
    try:
        if conn.schema is None:
            conn.schema = conn.db.introspect()
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500
    return jsonify({"tables": [{"name": t["name"], "row_count": t["row_count"],
                                "columns": [c["name"] for c in t["columns"]]}
                               for t in conn.schema]})


@app.route("/api/connections/<cid>/analyze", methods=["POST"])
def api_analyze(cid):
    conn = CONNS.get(cid)
    if not conn:
        return jsonify({"error": "Подключение не найдено"}), 404
    try:
        if conn.schema is None:
            conn.schema = conn.db.introspect()
    except Exception as e:
        return jsonify({"error": "Не удалось прочитать схему: " + str(e)[:300]}), 500
    schema_text = build_schema_text(conn.schema, conn.db.dialect)
    settings = load_settings()
    client = OllamaClient(settings["base_url"])
    prompt = ANALYZE_PROMPT.format(dialect=conn.db.dialect, schema=schema_text)
    messages = [{"role": "system", "content": ANALYZE_SYSTEM},
                {"role": "user", "content": prompt}]
    options = {"temperature": 0.2, "num_ctx": int(settings.get("num_ctx", 8192)),
               "num_predict": 1024}
    try:
        content, _ = chat_full(client, messages, settings["model"], options=options,
                               think=settings.get("think", True))
    except OllamaError as e:
        return jsonify({"error": str(e)}), 502
    conn.analysis = content.strip()[:6000]
    conn.cfg["analysis"] = conn.analysis
    save_connections()
    return jsonify({"analysis": conn.analysis})


@app.route("/api/connections/<cid>/table/<name>")
def api_table_preview(cid, name):
    """Предпросмотр таблицы: первые N строк, только чтение."""
    conn = CONNS.get(cid)
    if not conn:
        return jsonify({"error": "Подключение не найдено"}), 404
    try:
        limit = min(200, max(1, int(request.args.get("limit", 50))))
    except (TypeError, ValueError):
        limit = 50
    if conn.schema is None:
        try:
            conn.schema = conn.db.introspect()
        except Exception as e:
            return jsonify({"error": "Не удалось прочитать схему: " + str(e)[:300]}), 500
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name) or \
            name not in {t["name"] for t in conn.schema}:
        return jsonify({"error": "Таблица не найдена"}), 404
    if conn.db.dialect == "MySQL":
        q = "`%s`" % name
    else:
        q = '"%s"' % name
    try:
        result = conn.db.run_query("SELECT * FROM %s LIMIT %d" % (q, limit))
    except Exception as e:
        return jsonify({"error": "Не удалось прочитать таблицу: " + str(e)[:300]}), 500
    row_count = next((t["row_count"] for t in conn.schema if t["name"] == name), None)
    return jsonify({"table": result, "row_count": row_count})


# ---------------- API сессий чатов ----------------

@app.route("/api/chats")
def api_chats_list():
    conn = get_conn(request.args.get("connection_id"))
    if conn is None:
        return jsonify({"chats": []})
    return jsonify({"chats": list_chats(conn.cfg["id"])})


@app.route("/api/chats/<chat_id>")
def api_chats_get(chat_id):
    conn = get_conn(request.args.get("connection_id"))
    if conn is None:
        return jsonify({"error": "Сначала подключите базу данных"}), 400
    try:
        chat = load_chat(conn.cfg["id"], chat_id)
    except ValueError:
        return jsonify({"error": "Некорректный идентификатор сессии"}), 400
    if chat is None:
        return jsonify({"error": "Сессия не найдена"}), 404
    return jsonify(chat)


@app.route("/api/chats/<chat_id>", methods=["DELETE"])
def api_chats_delete(chat_id):
    conn = get_conn(request.args.get("connection_id"))
    if conn is None:
        return jsonify({"error": "Сначала подключите базу данных"}), 400
    try:
        path = _chat_path(conn.cfg["id"], chat_id)
    except ValueError:
        return jsonify({"error": "Некорректный идентификатор сессии"}), 400
    try:
        os.remove(path)
    except OSError:
        pass
    return jsonify({"ok": True})


# ---------------- экспорт таблиц (CSV / XLSX) ----------------

@app.route("/api/export", methods=["POST"])
def api_export():
    """Скачивание таблицы результата запроса в CSV или XLSX.

    CSV отдаётся с разделителем ';' и BOM — Excel открывает его по двойному клику.
    """
    data = request.get_json(force=True, silent=True) or {}
    fmt = str(data.get("format") or "").lower()
    columns = [str(c)[:100] for c in (data.get("columns") or [])]
    rows = data.get("rows") or []
    if not columns or not isinstance(rows, list) or not rows:
        return jsonify({"error": "Нет данных для экспорта"}), 400
    if len(rows) > 10000:
        return jsonify({"error": "Слишком много строк для экспорта (лимит 10000)"}), 400
    name = re.sub(r"[^A-Za-z0-9А-Яа-я _\-.]", "_", str(data.get("name") or "sqlai_export"))[:60]
    name = name.strip("._") or "sqlai_export"
    if fmt == "xlsx":
        try:
            from openpyxl import Workbook
        except ImportError:
            return jsonify({"error": "Для экспорта XLSX установите пакет: pip install openpyxl"}), 400
        wb = Workbook()
        ws = wb.active
        ws.title = (name[:28] or "SQLAI")
        ws.append(columns)
        for r in rows:
            ws.append([r[i] if i < len(r) else None for i in range(len(columns))])
        bio = io.BytesIO()
        wb.save(bio)
        bio.seek(0)
        return send_file(bio, as_attachment=True, download_name=name + ".xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument."
                                  "spreadsheetml.sheet")
    if fmt == "csv":
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(columns)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])
        bio = io.BytesIO(out.getvalue().encode("utf-8-sig"))
        return send_file(bio, as_attachment=True, download_name=name + ".csv",
                         mimetype="text/csv; charset=utf-8")
    return jsonify({"error": "Неизвестный формат (csv или xlsx)"}), 400


# ---------------- остановка генерации ----------------

CANCELLED = {}  # req_id -> время отметки; чистится автоматически


def _purge_cancelled():
    now = time.time()
    for k in [k for k, v in CANCELLED.items() if now - v > 600]:
        CANCELLED.pop(k, None)


@app.route("/api/chat/stop", methods=["POST"])
def api_chat_stop():
    data = request.get_json(force=True, silent=True) or {}
    rid = str(data.get("req_id") or "")
    if rid:
        _purge_cancelled()
        CANCELLED[rid] = time.time()
    return jsonify({"ok": True})


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(force=True, silent=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "Пустое сообщение"}), 400
    conn = get_conn(data.get("connection_id"))
    if conn is None:
        return jsonify({"error": "Сначала подключите базу данных"}), 400
    history = data.get("history") or []
    rid = str(data.get("req_id") or uuid.uuid4().hex)
    _purge_cancelled()
    CANCELLED.pop(rid, None)

    chat_id = str(data.get("chat_id") or "")
    chat = load_chat(conn.cfg["id"], chat_id) if chat_id else None
    if chat_id and chat is None:
        return jsonify({"error": "Сессия не найдена"}), 404
    if chat is None:
        chat = {"id": uuid.uuid4().hex[:16], "conn_id": conn.cfg["id"],
                "title": message[:48] + ("…" if len(message) > 48 else ""),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "messages": []}
    t_start = time.time()

    def generate():
        # пользовательское сообщение сразу попадает в сессию на диске
        chat["messages"].append({"role": "user", "text": message,
                                 "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
        save_chat(conn.cfg["id"], chat)
        yield sse("chat", {"chat_id": chat["id"], "title": chat["title"]})
        usage = {"eval_count": 0, "eval_duration": 0, "prompt_eval_count": 0}

        def meta_now():
            meta = {"elapsed_s": round(time.time() - t_start, 1)}
            tokens = usage.get("eval_count") or 0
            eval_s = (usage.get("eval_duration") or 0) / 1e9
            if tokens:
                meta["tokens"] = int(tokens)
                if eval_s > 0:
                    meta["tps"] = round(tokens / eval_s, 1)
            return meta

        def save_final(final):
            final["meta"] = meta_now()
            chat["messages"].append({"role": "assistant", "final": final})
            save_chat(conn.cfg["id"], chat)
            return final

        try:
            if conn.schema is None:
                yield sse("status", "Читаю схему базы данных...")
                conn.schema = conn.db.introspect()
            schema_text = build_schema_text(conn.schema, conn.db.dialect)
        except Exception as e:
            yield sse("error", "Не удалось прочитать схему базы: " + str(e)[:300])
            return
        settings = load_settings()
        client = OllamaClient(settings["base_url"])
        messages = build_messages(conn, schema_text, history, message)
        options = {
            "temperature": float(settings.get("temperature", 0.15)),
            "num_ctx": int(settings.get("num_ctx", 8192)),
            "num_predict": int(settings.get("num_predict", 1536)),
        }
        think = settings.get("think", True)
        content_parts, think_parts = [], []
        try:
            for part in client.chat_stream(messages, settings["model"],
                                           options=options, think=think):
                if rid in CANCELLED:
                    yield sse("final", save_final({"kind": "stopped",
                                                   "message": "Генерация остановлена по запросу пользователя."}))
                    return
                if "usage" in part:
                    usage.update(part["usage"])
                elif "think" in part:
                    think_parts.append(part["think"])
                    yield sse("think", part["think"])
                else:
                    content_parts.append(part["content"])
                    yield sse("token", part["content"])
        except OllamaError as e:
            save_final({"kind": "error", "message": str(e)})
            yield sse("error", str(e))
            return
        answer = parse_model_answer("".join(content_parts))
        reasoning = "".join(think_parts)[-4000:]
        if answer.get("answer_kind") != "sql" or not answer.get("sql"):
            yield sse("final", save_final({"kind": "text",
                                            "text": answer.get("text") or "Не удалось сформировать ответ.",
                                            "reasoning": reasoning}))
            return
        sql = answer["sql"]
        if rid in CANCELLED:
            yield sse("final", save_final({"kind": "stopped",
                                           "message": "Генерация остановлена по запросу пользователя."}))
            return
        yield sse("status", "Выполняю запрос...")
        try:
            result = conn.db.run_query(sql)
        except QueryGuardError as e:
            yield sse("final", save_final({"kind": "guard", "message": str(e),
                                           "sql": sql, "reasoning": reasoning}))
            return
        except Exception as e:
            yield sse("final", save_final({"kind": "sql_error",
                                           "message": ("Ошибка SQL: " + str(e))[:500],
                                           "sql": sql, "reasoning": reasoning}))
            return
        chart = sanitize_chart(answer.get("chart"), result["columns"], result["rows"])
        if chart is None:
            chart = auto_chart(result["columns"], result["rows"])
        yield sse("final", save_final({
            "kind": "sql",
            "sql": sql,
            "explanation": answer.get("explanation", ""),
            "table_note": answer.get("table_note", ""),
            "table": result,
            "chart": chart,
            "reasoning": reasoning,
        }))

    return Response(stream_with_context(generate()), mimetype="text/event-stream")


# ---------------- запуск ----------------

def init_app():
    ensure_test_db(DATA_DIR)
    load_connections()
    if not CONNS:
        cid = uuid.uuid4().hex[:8]
        cfg = {"id": cid, "kind": "sqlite", "name": "Магазин утюгов (тест)",
               "params": {"path": TEST_DB_FILE}}
        CONNS[cid] = Conn(cfg)
        global ACTIVE_ID
        ACTIVE_ID = cid
        save_connections()


if __name__ == "__main__":
    init_app()
    print(" * Проверяю Ollama...")
    ok, msg = ensure_ollama(wait_seconds=15)
    print(" * " + msg)
    print(" * SQLAI запущен: http://127.0.0.1:%d" % PORT)
    app.run(host="127.0.0.1", port=PORT, debug=False)
