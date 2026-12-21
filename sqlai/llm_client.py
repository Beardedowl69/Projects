# -*- coding: utf-8 -*-
"""
Клиент Ollama и разбор структурированного ответа модели.

Особенности Qwen 3:
- режим размышления: новые версии Ollama отдают его отдельным полем
  message.thinking; старые — тегом в начале содержимого, поэтому
  ответ очищается от тегов thinking перед разбором;
- модель просят отвечать строго одним JSON-объектом; парсер устойчив:
  понимает JSON в кодовых блоках, ищет первый корректный объект,
  а при полном отказе от формата распознаёт sql-блок или обычный текст.
"""
import json
import re

import requests


class OllamaError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, base_url):
        self.base_url = (base_url or "").rstrip("/")

    def list_models(self):
        r = requests.get(self.base_url + "/api/tags", timeout=5)
        r.raise_for_status()
        return [m.get("name") for m in r.json().get("models", []) if m.get("name")]

    def chat_stream(self, messages, model, options=None, think=None):
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": options or {},
        }
        if think is not None:
            payload["think"] = bool(think)
        try:
            resp = requests.post(self.base_url + "/api/chat", json=payload,
                                 stream=True, timeout=(5, 600))
        except requests.RequestException as e:
            raise OllamaError("Не удалось подключиться к Ollama (%s). "
                              "Проверьте, что Ollama запущена. Детали: %s" % (self.base_url, e))
        if resp.status_code == 404:
            raise OllamaError("Модель '%s' не найдена. Загрузите её командой: ollama pull %s"
                              % (model, model))
        try:
            resp.raise_for_status()
        except requests.HTTPError as e:
            raise OllamaError("Ollama вернула ошибку: %s" % e)
        try:
            for line in resp.iter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line.decode("utf-8", "replace"))
                except (json.JSONDecodeError, AttributeError):
                    continue
                if chunk.get("error"):
                    raise OllamaError("Ollama: " + str(chunk["error"]))
                msg = chunk.get("message") or {}
                th = msg.get("thinking")
                if th:
                    yield {"think": th}
                content = msg.get("content") or ""
                if content:
                    yield {"content": content}
                if chunk.get("done"):
                    usage = {k: chunk.get(k) for k in
                             ("eval_count", "eval_duration", "prompt_eval_count")}
                    if any(usage.values()):
                        yield {"usage": usage}
                    break
        finally:
            resp.close()


def chat_full(client, messages, model, options=None, think=None):
    """Нестриминговый вызов: возвращает (content, thinking)."""
    content, think_parts = [], []
    for part in client.chat_stream(messages, model, options=options, think=think):
        if "usage" in part:
            continue
        if "think" in part:
            think_parts.append(part["think"])
        else:
            content.append(part.get("content", ""))
    return "".join(content), "".join(think_parts)


# ---------------- очистка размышлений ----------------

def strip_think(text):
    if "</think" in text:
        text = re.sub(r"<think\b[\s\S]*?</think\s*>", "", text, flags=re.I)
    elif "<think" in text.lower():
        idx = text.lower().find("<think")
        text = text[:idx]
    return text.strip()


# ---------------- извлечение JSON ----------------

def extract_json(text):
    """Ищет первый синтаксически корректный JSON-объект в тексте."""
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except Exception:
                        break
        start = text.find("{", start + 1)
    return None


_CHART_TYPES = ("bar", "hbar", "line", "pie", "doughnut")


def _norm_chart(chart):
    if not isinstance(chart, dict):
        return None
    ctype = str(chart.get("type", "")).strip().lower()
    if ctype not in _CHART_TYPES:
        return None
    values = chart.get("values")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        values = []
    return {
        "type": ctype,
        "label": str(chart.get("label") or ""),
        "values": [str(v) for v in values[:3]],
        "title": str(chart.get("title") or "")[:120],
    }


def parse_model_answer(raw):
    """Разбирает ответ модели в нормализованный словарь.

    Возвращает один из вариантов:
      {"answer_kind": "sql",  "sql", "explanation", "table_note", "chart"}
      {"answer_kind": "text", "text"}
      {"answer_kind": "error","text"}
    """
    cleaned = strip_think(raw or "")
    fenced = re.sub(r"```(?:json)?", "", cleaned).strip()
    obj = extract_json(fenced) if fenced else None
    if isinstance(obj, dict) and obj.get("answer_kind"):
        kind = str(obj.get("answer_kind")).strip().lower()
        if kind == "sql":
            sql = str(obj.get("sql") or "").strip()
            if sql:
                s = re.sub(r"--[^\n]*", " ", sql)
                s2 = re.sub(r"/\*[\s\S]*?\*/", " ", s).strip().rstrip(";").strip()
                if not re.match(r"(?is)^\s*(select|with)\b", s2):
                    return {
                        "answer_kind": "text",
                        "text": ("Я формирую только SELECT-запросы для чтения данных. "
                                 "Запросы на изменение блокируются защитой приложения."),
                    }
                return {
                    "answer_kind": "sql",
                    "sql": sql[:4000],
                    "explanation": str(obj.get("explanation") or "")[:1500],
                    "table_note": str(obj.get("table_note") or "")[:1500],
                    "chart": _norm_chart(obj.get("chart")),
                }
            return {
                "answer_kind": "text",
                "text": str(obj.get("text") or
                            "Запрос сформирован, но получился пустым. Попробуйте переформулировать."),
            }
        if kind == "text":
            return {"answer_kind": "text", "text": str(obj.get("text") or "")[:3000]}
        return {"answer_kind": "text", "text": str(obj.get("text") or "")[:3000]}

    # Фолбэк: sql-блок в кодовых ограждениях
    m = re.search(r"```sql\s*([\s\S]*?)```", cleaned, re.I)
    if m:
        sql = m.group(1).strip()
        if sql:
            s = re.sub(r"--[^\n]*", " ", sql)
            s2 = re.sub(r"/\*[\s\S]*?\*/", " ", s).strip().rstrip(";").strip()
            if re.match(r"(?is)^\s*(select|with)\b", s2):
                expl = cleaned.replace(m.group(0), " ").strip()
                return {
                    "answer_kind": "sql",
                    "sql": sql[:4000],
                    "explanation": (expl[:1500] or "Запрос составлен по схеме базы."),
                    "table_note": "",
                    "chart": None,
                }
            return {
                "answer_kind": "text",
                "text": ("Я формирую только SELECT-запросы для чтения данных. "
                         "Запросы на изменение блокируются защитой приложения."),
            }

    if cleaned:
        return {"answer_kind": "text", "text": cleaned[:3000]}
    return {
        "answer_kind": "error",
        "text": ("Не удалось разобрать ответ модели. Проверьте настройки модели, "
                 "уменьшите температуру или попробуйте переформулировать запрос."),
    }
