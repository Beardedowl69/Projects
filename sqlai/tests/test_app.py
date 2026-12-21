# -*- coding: utf-8 -*-
"""Автотесты SQLAI: API, сессии чатов, экспорт CSV/XLSX, метрики ответа.

Mock Ollama поднимается как настоящий HTTP-сервер (порт 11435), поэтому
проверяется полный путь: чат -> SQL -> таблица -> сохранение сессии -> экспорт.
Запуск:  python -m pytest tests/test_app.py -q   или   python tests/test_app.py
"""
import io
import json
import os
import shutil
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

MOCK_PORT = 11435
MOCK_QUEUE = []   # список сценариев ответов mock-Ollama


def _quiet_logs():
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("mock_ollama").setLevel(logging.ERROR)


def _start_mock_ollama():
    _quiet_logs()
    from flask import Flask as MockFlask, Response as MockResponse, request as mock_request
    mock = MockFlask("mock_ollama")

    def tags():
        return {"models": [{"name": "qwen3:8b"}]}

    mock.route("/api/tags")(tags)

    @mock.route("/api/chat", methods=["POST"])
    def chat():
        spec = MOCK_QUEUE.pop(0) if MOCK_QUEUE else {"parts": []}
        if spec.get("kind") == "http_error":
            return MockResponse("boom", status=500)
        parts = spec.get("parts") or []

        def gen():
            for p in parts:
                yield json.dumps({"model": "qwen3:8b",
                                  "message": {"role": "assistant",
                                              "content": p.get("content", ""),
                                              "thinking": p.get("thinking", "")},
                                  "done": False}) + "\n"
            yield json.dumps({"model": "qwen3:8b", "done": True,
                              "eval_count": spec.get("eval_count", 250),
                              "eval_duration": spec.get("eval_duration", 2_000_000_000),
                              "prompt_eval_count": 100}) + "\n"
        return MockResponse(gen(), mimetype="application/x-ndjson")

    threading.Thread(target=lambda: mock.run(port=MOCK_PORT, threaded=True),
                     daemon=True).start()
    time.sleep(0.6)


def _sql_parts(sql, explanation="Группировка по бренду", note="n — число моделей"):
    body = json.dumps({"answer_kind": "sql", "sql": sql, "text": "",
                       "explanation": explanation, "table_note": note,
                       "chart": None}, ensure_ascii=False)
    return [{"thinking": "Размышление 1: " + note}, {"content": body[:40]},
            {"content": body[40:]}]


def _parse_sse(text):
    out = []
    for block in text.split("\n\n"):
        block = block.strip()
        if block.startswith("data:"):
            out.append(json.loads(block[5:]))
    return out


def _run_all(app):
    c = app.app.test_client()
    checks = []

    def ck(name, cond, extra=""):
        checks.append((name, cond, extra))

    # --- статус и настройки ---
    r = c.get("/api/status").get_json()
    ck("status ok", r["ollama_ok"] is True, r.get("ollama_error", ""))
    ck("status default conn", bool(r["connections"]) and r["active"] is not None)
    r = c.post("/api/settings", json={"base_url": "http://127.0.0.1:%d" % MOCK_PORT}).get_json()
    ck("settings saved", r["settings"]["base_url"].endswith(str(MOCK_PORT)))

    # --- подключение sqlite ---
    r = c.post("/api/connections", json={"kind": "sqlite", "name": "Тест-база",
                                         "params": {"path": "ironstore.db"}})
    d = r.get_json()
    ck("conn create", r.status_code == 200 and "connection" in d, json.dumps(d, ensure_ascii=False)[:120])
    r = c.get("/api/connections/%s/schema" % d["connection"]["id"]).get_json()
    names = {t["name"] for t in r["tables"]}
    ck("schema tables", {"products", "orders", "categories"} <= names, str(names)[:120])

    # --- анализ ---
    MOCK_QUEUE.append({"parts": [{"content": "Домен: магазин утюгов. Таблицы связаны."}]})
    r = c.post("/api/connections/%s/analyze" % d["connection"]["id"]).get_json()
    ck("analyze", "утюг" in r.get("analysis", ""), r.get("error", ""))

    # --- предпросмотр таблицы ---
    r = c.get("/api/connections/%s/table/products?limit=5" % d["connection"]["id"])
    tbl = r.get_json()
    ck("table preview", r.status_code == 200 and len(tbl["table"]["rows"]) == 5, str(r.get_json())[:100])

    # --- чат: SQL-ответ, метрики, создание сессии ---
    sql = "SELECT brand, COUNT(*) AS n FROM products GROUP BY brand ORDER BY n DESC LIMIT 5"
    MOCK_QUEUE.append({"parts": _sql_parts(sql), "eval_count": 250, "eval_duration": 2_000_000_000})
    ev = _parse_sse(c.post("/api/chat", json={
        "message": "Сколько моделей у каждого бренда?",
        "history": [], "req_id": "req1"}).text)
    kinds = [e["t"] for e in ev]
    ck("sse chat event", "chat" in kinds, str(kinds))
    final = next(e for e in ev if e["t"] == "final")["v"]
    ck("chat final sql", final["kind"] == "sql", final.get("kind"))
    ck("chat final meta", final["meta"]["tokens"] == 250 and final["meta"]["tps"] == 125.0,
       json.dumps(final.get("meta", {})))
    ck("chat elapsed", isinstance(final["meta"]["elapsed_s"], (int, float)) and
       final["meta"]["elapsed_s"] >= 0, str(final["meta"]["elapsed_s"]))
    ck("chat table", len(final["table"]["rows"]) == 5)
    chat_id = next(e for e in ev if e["t"] == "chat")["v"]["chat_id"]
    ck("chat id returned", bool(chat_id))

    # --- сессии: список и загрузка ---
    r = c.get("/api/chats").get_json()
    ck("chats list 1", len(r["chats"]) == 1 and r["chats"][0]["id"] == chat_id,
       json.dumps(r, ensure_ascii=False)[:150])
    chat = c.get("/api/chats/" + chat_id).get_json()
    ck("chat messages 2", len(chat["messages"]) == 2, str(len(chat["messages"])))
    ck("chat msg user", chat["messages"][0]["role"] == "user" and
       chat["messages"][0]["text"] == "Сколько моделей у каждого бренда?")
    ck("chat msg assistant", chat["messages"][1]["role"] == "assistant" and
       chat["messages"][1]["final"]["kind"] == "sql")
    ck("chat title", chat["title"].startswith("Сколько моделей"), chat.get("title", ""))

    # --- продолжение той же сессии ---
    sql2 = "SELECT COUNT(*) AS cnt FROM orders"
    MOCK_QUEUE.append({"parts": _sql_parts(sql2, "Считаем заказы", "cnt — заказы")})
    ev = _parse_sse(c.post("/api/chat", json={
        "message": "А сколько всего заказов?", "history": [], "req_id": "req2",
        "chat_id": chat_id}).text)
    f2 = next(e for e in ev if e["t"] == "final")["v"]
    ck("second msg same chat", f2["kind"] == "sql" and f2["sql"] == sql2)
    chat = c.get("/api/chats/" + chat_id).get_json()
    ck("chat messages 4", len(chat["messages"]) == 4, str(len(chat["messages"])))

    # --- новый чат при отсутствии chat_id ---
    MOCK_QUEUE.append({"parts": _sql_parts(sql)})
    _parse_sse(c.post("/api/chat", json={"message": "Ещё один вопрос", "history": []}).text)
    r = c.get("/api/chats").get_json()
    ck("chats list 2", len(r["chats"]) == 2, str(len(r["chats"])))

    # --- несуществующая сессия ---
    r = c.post("/api/chat", json={"message": "x", "chat_id": "nosuchid123"})
    ck("chat unknown session 404", r.status_code == 404)

    # --- guard: запрос на изменение ---
    MOCK_QUEUE.append({"parts": _sql_parts("SELECT * FROM products; DROP TABLE orders")})
    ev = _parse_sse(c.post("/api/chat", json={"message": "удали товар 1", "history": []}).text)
    f = next(e for e in ev if e["t"] == "final")["v"]
    ck("guard final", f["kind"] == "guard", f.get("kind"))

    # --- text-ответ ---
    MOCK_QUEUE.append({"parts": [{"content": '{"answer_kind":"text","text":"Я только про SQL."}'}]})
    ev = _parse_sse(c.post("/api/chat", json={"message": "Расскажи о себе", "history": []}).text)
    f = next(e for e in ev if e["t"] == "final")["v"]
    ck("text final", f["kind"] == "text" and "SQL" in f["text"])

    # --- sql_error ---
    MOCK_QUEUE.append({"parts": _sql_parts("SELECT * FROM nonexistent_table")})
    ev = _parse_sse(c.post("/api/chat", json={"message": "что там", "history": []}).text)
    f = next(e for e in ev if e["t"] == "final")["v"]
    ck("sql_error final", f["kind"] == "sql_error", f.get("kind"))

    # --- ошибка Ollama ---
    MOCK_QUEUE.append({"kind": "http_error"})
    ev = _parse_sse(c.post("/api/chat", json={"message": "тест ошибки", "history": []}).text)
    ck("error event", any(e["t"] == "error" for e in ev), str([e["t"] for e in ev]))

    # --- все ответы попали в сессию ---
    chats = c.get("/api/chats").get_json()["chats"]
    ck("sessions persisted", len(chats) == 6, str(len(chats)))
    total_msgs = 0
    for ch in chats:
        total_msgs += c.get("/api/chats/" + ch["id"]).get_json() and \
            len(c.get("/api/chats/" + ch["id"]).get_json()["messages"])
    ck("all messages saved", total_msgs == 14, str(total_msgs))

    # --- «перезапуск»: load_connections заново, сессии на месте ---
    app.load_connections()
    r = c.get("/api/chats").get_json()
    ck("sessions survive reload", len(r["chats"]) == 6, str(len(r["chats"])))

    # --- экспорт CSV ---
    table = {"columns": ["Бренд", "Кол-во"], "rows": [["Braun", 5], ["Philips", 4], [None, 0]]}
    r = c.post("/api/export", json={"format": "csv", "columns": table["columns"],
                                    "rows": table["rows"], "name": "тест экспорт"})
    ck("csv ok", r.status_code == 200, r.status_code)
    raw = r.data
    ck("csv bom", raw.startswith(b"\xef\xbb\xbf"))
    text = raw.decode("utf-8-sig")
    ck("csv sep", "Бренд;Кол-во" in text and "Braun;5" in text, text[:80])
    cd = r.headers.get("Content-Disposition", "")
    ck("csv filename", ".csv" in cd, cd)

    # --- экспорт XLSX ---
    r = c.post("/api/export", json={"format": "xlsx", "columns": table["columns"],
                                    "rows": table["rows"], "name": "тест экспорт"})
    ck("xlsx ok", r.status_code == 200, r.status_code)
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.data))
    ws = wb.active
    ck("xlsx content", [c.value for c in ws[1]] == ["Бренд", "Кол-во"] and
       ws.cell(2, 1).value == "Braun",
       str([c.value for c in ws[1]]) + " / " + str([c.value for c in ws[2]]))

    # --- ошибки экспорта ---
    r = c.post("/api/export", json={"format": "csv", "columns": [], "rows": []})
    ck("export empty 400", r.status_code == 400)
    r = c.post("/api/export", json={"format": "pdf", "columns": ["a"], "rows": [[1]]})
    ck("export bad fmt 400", r.status_code == 400)

    # --- удаление сессии ---
    r = c.delete("/api/chats/" + chat_id).get_json()
    ck("chat delete", r.get("ok") is True)
    chats = c.get("/api/chats").get_json()["chats"]
    ck("chats after delete", len(chats) == 5 and chat_id not in [x["id"] for x in chats])

    # --- сессии при отсутствии активного подключения ---
    old_active = app.ACTIVE_ID
    app.ACTIVE_ID = None
    r = c.get("/api/chats").get_json()
    ck("chats no conn", r == {"chats": []})
    app.ACTIVE_ID = old_active

    return checks


def _run_upload_tests(app):
    """Открытие базы из проводника: /api/connections/upload."""
    c = app.app.test_client()
    checks = []

    def ck(name, cond, extra=""):
        checks.append((name, bool(cond), str(extra)[:120]))

    updir0 = os.path.join(BASE, "data", "uploads")
    if os.path.isdir(updir0):
        for f in os.listdir(updir0):
            os.remove(os.path.join(updir0, f))

    db_path = os.path.join(BASE, "data", "ironstore.db")
    ck("test db exists", os.path.exists(db_path), db_path)
    raw = open(db_path, "rb").read()

    r = c.post("/api/connections/upload", data={})
    ck("upload no file 400", r.status_code == 400)

    r = c.post("/api/connections/upload",
               data={"file": (io.BytesIO(b"junk"), "notes.txt")},
               content_type="multipart/form-data")
    ck("upload bad ext 400", r.status_code == 400)

    name = "моя база железа.db"
    r = c.post("/api/connections/upload",
               data={"file": (io.BytesIO(raw), name)},
               content_type="multipart/form-data")
    d = r.get_json()
    ck("upload ok", r.status_code == 200 and d["connection"]["kind"] == "sqlite",
       json.dumps(d, ensure_ascii=False)[:150])
    conn_id = d["connection"]["id"]
    ck("upload active", app.ACTIVE_ID == conn_id)

    r = c.get("/api/connections/%s/schema" % conn_id).get_json()
    names = {t["name"] for t in r["tables"]}
    ck("upload schema works", "products" in names, str(names)[:100])
    r = c.get("/api/connections/%s/table/products?limit=3" % conn_id)
    ck("upload table works", r.status_code == 200 and len(r.get_json()["table"]["rows"]) == 3)

    r = c.post("/api/connections/upload",
               data={"file": (io.BytesIO(b"not a sqlite file at all"), "broken.db")},
               content_type="multipart/form-data")
    ck("upload broken db 400", r.status_code == 400, r.status_code)
    updir = os.path.join(BASE, "data", "uploads")
    leftover = [f for f in os.listdir(updir) if "broken" in f] if os.path.isdir(updir) else []
    ck("broken file removed", not leftover, str(leftover))

    r = c.post("/api/connections/upload",
               data={"file": (io.BytesIO(raw), "ironstore.db")},
               content_type="multipart/form-data")
    d2 = r.get_json()
    ck("second upload", r.status_code == 200 and d2["connection"]["id"] != conn_id)

    upfiles = os.listdir(updir)
    ck("uploads dir populated", len(upfiles) >= 2, str(upfiles)[:120])

    return checks


def main():
    _start_mock_ollama()
    work = "/tmp/sqlai2"
    os.chdir(work)
    sys.path.insert(0, work)
    import app as appmod
    appmod.init_app()
    checks = _run_all(appmod) + _run_upload_tests(appmod)
    failed = [c for c in checks if not c[1]]
    for name, ok, extra in checks:
        print(("PASS " if ok else "FAIL ") + name +
              ((" — " + str(extra)[:120]) if extra != "" else ""))
    print("\n%d/%d" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
