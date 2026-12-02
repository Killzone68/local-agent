#!/data/data/com.termux/files/usr/bin/python
import os, json, sqlite3, urllib.request, urllib.error
import subprocess, threading, time, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tools import handle_tool_command, tools_help
from android_tools import execute as android_execute
from android_tools import listen_voice, speak_text

ROOT = Path.home() / "DAN"
DB = ROOT / "data" / "dan.db"
LOG = ROOT / "logs" / "dan.log"
MODEL_URL = os.environ.get("DAN_MODEL_URL", "http://127.0.0.1:8080")
HOST = "127.0.0.1"
PORT = 8090
MODEL_NAME = "Qwen3-1.7B-Q4_K_M.gguf"

def log(message):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(message) + "\n")

def get_api_key():
    key = os.environ.get("DAN_LLAMA_API_KEY") or os.environ.get("LLAMA_API_KEY")
    if key:
        return key

    keyfile = Path.home() / "DAN" / ".key"
    if keyfile.is_file():
        saved = keyfile.read_text().strip()
        if saved:
            return saved

    # Пытаемся получить ключ из аргументов запущенного llama-server.
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc / "cmdline").read_bytes().decode(errors="ignore").split("\0")
            for i, arg in enumerate(args):
                if arg == "--api-key" and i + 1 < len(args):
                    return args[i + 1]
                if arg.startswith("--api-key="):
                    return arg.split("=", 1)[1]
        except (OSError, PermissionError):
            pass
    return None

def db():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")

def remember(text):
    with db() as c:
        c.execute("INSERT OR IGNORE INTO facts(content) VALUES(?)", (text,))
    log("FACT_SAVED")

def get_facts():
    with db() as c:
        return [r["content"] for r in c.execute("SELECT content FROM facts ORDER BY id DESC LIMIT 50")]

def save_message(role, content):
    with db() as c:
        c.execute("INSERT INTO messages(role,content) VALUES(?,?)", (role, content))
        c.execute("DELETE FROM messages WHERE id NOT IN (SELECT id FROM messages ORDER BY id DESC LIMIT 200)")

def get_history():
    with db() as c:
        rows = c.execute("SELECT role,content FROM messages ORDER BY id DESC LIMIT 4").fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def model_request(messages, tools=None):
    import time as _t; _t0 = _t.monotonic()
    url = MODEL_URL.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 256,
        "chat_template_kwargs": {"enable_thinking": False},
        "stream": False
    }

    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {"Content-Type": "application/json"}
    key = get_api_key()
    if key:
        headers["Authorization"] = "Bearer " + key

    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            data = json.loads(response.read().decode())
        result = data["choices"][0]["message"]
        log("MODEL_CALL time=" + str(round(_t.monotonic()-_t0, 2)) + "s calls=" + str(len(result.get("tool_calls") or [])))
        return result
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError(
                "llama-server вернул 401. Проверь API-ключ."
            )
        raise RuntimeError("Ошибка llama-server HTTP " + str(e.code))
    except Exception as e:
        raise RuntimeError("Не удалось подключиться к модели: " + str(e))
SYSTEM = """Ты DAN — единый локальный AI-агент.
Ты работаешь через локальный llama.cpp сервер.
Твоя модель: Qwen3-1.7B-Q4_K_M.
Ты работаешь на устройстве пользователя Samsung Galaxy S25 FE.
Не утверждай, что используешь облачную модель или удалённый AI-сервис.
Не выдумывай выполненные действия, доступные инструменты или результаты проверок.
Если инструмент ещё не подключён, прямо сообщай об этом.
Отвечай на русском языке, если пользователь не просит другой язык.
Давай точные, практические и технически обоснованные ответы.
Учитывай историю диалога и переданные долговременные факты."""

MODEL_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "Показать файлы и папки внутри DAN workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Относительная папка, по умолчанию ."}
                },
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Прочитать текстовый файл внутри DAN workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Относительный путь к файлу"}
                },
                "required": ["path"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "system_info",
            "description": "Получить системную информацию через одну из разрешённых команд.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": ["pwd", "date", "whoami", "uname", "python-version", "git-version"]
                    }
                },
                "required": ["command"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "git_info",
            "description": "Получить информацию из существующего Git-репозитория workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["status", "log", "diff", "branch"]
                    }
                },
                "required": ["operation"],
                "additionalProperties": False
            }
        }
    }
    ,
    {
        "type": "function",
        "function": {
            "name": "create_file",
            "description": "Создать новый файл в DAN workspace. Существующий файл не перезаписывается.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Относительный путь к новому файлу"},
                    "content": {"type": "string", "description": "Полное содержимое файла"}
                },
                "required": ["path", "content"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Записать или полностью перезаписать файл в DAN workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Относительный путь к файлу"},
                    "content": {"type": "string", "description": "Полное новое содержимое файла"}
                },
                "required": ["path", "content"],
                "additionalProperties": False
            }
        }
    }
]


ANDROID_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "set_brightness",
            "description": "Установить яркость экрана устройства. level: целое число 0-255.",
            "parameters": {
                "type": "object",
                "properties": {"level": {"type": "integer", "description": "Яркость от 0 до 255"}},
                "required": ["level"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_wifi",
            "description": "Включить или выключить Wi-Fi на устройстве пользователя.",
            "parameters": {
                "type": "object",
                "properties": {"state": {"type": "boolean", "description": "true - включить, false - выключить"}},
                "required": ["state"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Установить громкость потока: music, ring, alarm, system, notification. level: 0-15.",
            "parameters": {
                "type": "object",
                "properties": {
                    "stream": {"type": "string", "enum": ["music", "ring", "alarm", "system", "notification"]},
                    "level": {"type": "integer", "description": "Громкость от 0 до 15"}
                },
                "required": ["stream", "level"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "speak_text",
            "description": "Произнести указанный текст вслух через динамик устройства.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Текст для озвучивания"}},
                "required": ["text"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "notify_user",
            "description": "Показать короткое всплывающее уведомление (Toast) поверх экрана.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Текст уведомления"}},
                "required": ["text"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "listen_voice",
            "description": "Голосовой ввод: открывает окно диктовки и возвращает распознанный текст пользователя. Вызывай, когда пользователь просит послушать его или продиктовать.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False}
        }
    }
]

ANDROID_TOOLS.extend([{'type': 'function',
  'function': {'name': 'get_battery',
               'description': 'Получить состояние батареи и зарядки.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'get_device_info',
               'description': 'Получить сведения об устройстве Android.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'get_memory',
               'description': 'Получить информацию об оперативной памяти.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'get_storage',
               'description': 'Получить информацию о свободном месте.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'get_network',
               'description': 'Получить сведения о сетевом подключении.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'list_apps',
               'description': 'Получить список установленных пользовательских '
                              'приложений.',
               'parameters': {'type': 'object',
                              'properties': {},
                              'required': [],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'launch_app',
               'description': 'Запустить приложение по имени пакета.',
               'parameters': {'type': 'object',
                              'properties': {'package': {'type': 'string'}},
                              'required': ['package'],
                              'additionalProperties': False}}},
 {'type': 'function',
  'function': {'name': 'open_settings',
               'description': 'Открыть раздел системных настроек Android.',
               'parameters': {'type': 'object',
                              'properties': {'section': {'type': 'string'}},
                              'required': ['section'],
                              'additionalProperties': False}}}])
MODEL_TOOLS.extend(ANDROID_TOOLS)

def select_model_tools(user_text):
    text = user_text.lower()
    wanted = set()

    file_terms = (
        "файл", "папк", "workspace", "директор", "создай",
        "создать", "запиши", "записать", "прочитай",
        "прочитать", "репозитор", "коммит", "ветк",
        "git status", "git log", "git diff"
    )
    if any(x in text for x in file_terms):
        wanted.update({
            "list_files", "read_file", "create_file",
            "git_info"
        })

    system_terms = (
        "uname", "версия python", "версия git",
        "текущая дата", "который час", "системная информация"
    )
    if any(x in text for x in system_terms):
        wanted.add("system_info")

    if any(x in text for x in ("батаре", "заряд аккумулятора", "уровень заряда")):
        wanted.add("get_battery")

    if any(x in text for x in (
        "модель телефона", "информация об устройстве",
        "сведения об устройстве", "характеристики телефона",
        "версия android", "версия андроид"
    )):
        wanted.add("get_device_info")

    if any(x in text for x in (
        "оперативн", "использование ram",
        "сколько ram", "загрузка памяти"
    )):
        wanted.add("get_memory")

    if any(x in text for x in (
        "свободн", "внутренн память",
        "место в хранилище", "сколько мест",
        "состояние хранилища"
    )):
        wanted.add("get_storage")

    if any(x in text for x in (
        "состояние сети", "состояние интернета",
        "сетевое подключение", "информация о сети",
        "мой ip", "ip адрес", "подключение к интернету"
    )):
        wanted.add("get_network")

    if any(x in text for x in (
        "список приложений", "установленные приложения",
        "какие приложения установлены", "покажи приложения"
    )):
        wanted.add("list_apps")

    if any(x in text for x in (
        "запусти приложение", "запустить приложение",
        "открой приложение", "открыть приложение"
    )):
        wanted.add("launch_app")

    if any(x in text for x in (
        "открой настройки", "открыть настройки",
        "настройки wi-fi", "настройки wifi",
        "настройки экрана", "настройки батареи",
        "настройки bluetooth", "настройки звука",
        "настройки приложений"
    )):
        wanted.add("open_settings")

    if any(x in text for x in ("яркост", "подсветк")):
        wanted.add("set_brightness")

    wifi_commands = (
        "включи wi-fi", "включи wifi", "включи вайфай",
        "включи вай-фай", "выключи wi-fi", "выключи wifi",
        "выключи вайфай", "выключи вай-фай",
        "отключи wi-fi", "отключи wifi",
        "отключи вайфай", "отключи вай-фай"
    )
    if any(x in text for x in wifi_commands):
        wanted.add("toggle_wifi")

    if any(x in text for x in ("громкост", "звук телефона", "уровень звука")):
        wanted.add("set_volume")

    if any(x in text for x in ("произнеси", "озвучь", "скажи вслух")):
        wanted.add("speak_text")

    if any(x in text for x in ("уведомление", "покажи уведомление")):
        wanted.add("notify_user")

    if any(x in text for x in ("послушай меня", "распознай речь", "диктовка")):
        wanted.add("listen_voice")

    if any(x in text for x in ("используй все инструменты", "все инструменты")):
        return MODEL_TOOLS

    if not wanted:
        return None

    return [
        item for item in MODEL_TOOLS
        if item.get("function", {}).get("name") in wanted
    ]



def execute_model_tool(call, user_text=None):
    try:
        if not isinstance(call, dict):
            return "Ошибка: некорректный вызов инструмента."

        fn = call.get("function") or {}
        name = fn.get("name")
        raw = fn.get("arguments", "{}")

        args = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(args, dict):
            return "Ошибка: аргументы должны быть JSON-объектом."

        # Проверяем, что изменяющее действие прямо запрошено пользователем.
        action_rules = {
            "launch_app": r"(?:запусти|запустить|открой|открыть).{0,25}(?:приложение|app)",
            "open_settings": r"(?:открой|открыть|перейди|перейти).{0,25}настройк",
            "set_brightness": r"(?:установи|установить|поставь|поставить|сделай|уменьши|увеличь|снизь).{0,35}(?:яркост|подсветк)",
            "toggle_wifi": r"(?:включи|включить|выключи|выключить|отключи|отключить).{0,25}(?:wi-?fi|вайф|вай-фай)",
            "set_volume": r"(?:установи|установить|поставь|поставить|сделай|уменьши|увеличь|снизь).{0,35}(?:громкост|уровень звука)",
            "speak_text": r"(?:произнеси|озвучь|скажи вслух)",
            "notify_user": r"(?:покажи|выведи|создай).{0,20}уведомлен",
            "listen_voice": r"(?:послушай меня|распознай речь|диктовка)",
            "create_file": r"(?:создай|создать|создайте).{0,30}(?:файл|документ)"
        }

        if name == "write_file":
            log("ACTION_BLOCKED name=write_file reason=confirmation_required")
            return "Перезапись файлов моделью запрещена. Используй ручную команду после проверки содержимого."

        rule = action_rules.get(name)
        text = " ".join((user_text or "").lower().strip().split())
        question_starts = (
            "как ", "почему ", "зачем ", "что ", "какая ",
            "какой ", "сколько ", "можно ли ", "нужно ли ",
            "стоит ли "
        )
        is_question = text.endswith("?") or text.startswith(question_starts)
        is_negated = bool(re.search(r"\bне\b", text))

        if rule and (
            is_question
            or is_negated
            or not re.search(rule, text)
        ):
            log("ACTION_BLOCKED name=" + str(name))
            return "Действие заблокировано: вопрос, отрицание или отсутствие явной команды."

        if name == "list_files":
            path = args.get("path", ".")
            if not isinstance(path, str) or len(path) > 240:
                return "Ошибка: некорректный путь."
            command = "/file list " + path

        elif name == "read_file":
            path = args.get("path")
            if not isinstance(path, str) or not path or len(path) > 240:
                return "Ошибка: некорректный путь."
            command = "/file read " + path

        elif name == "system_info":
            allowed = {
                "pwd", "date", "whoami", "uname",
                "python-version", "git-version"
            }
            value = args.get("command")
            if value not in allowed:
                return "Ошибка: команда запрещена."
            command = "/shell " + value

        elif name == "git_info":
            allowed = {"status", "log", "diff", "branch"}
            value = args.get("operation")
            if value not in allowed:
                return "Ошибка: операция Git запрещена."
            command = "/git " + value

        elif name in ("create_file", "write_file"):
            path = args.get("path")
            content = args.get("content")

            if not isinstance(path, str) or not path.strip():
                return "Ошибка: укажи корректный путь."

            if len(path) > 240 or any(c in path for c in ("\\n", "\\r", " :: ")):
                return "Ошибка: недопустимый формат пути."

            if not isinstance(content, str):
                return "Ошибка: содержимое должно быть строкой."

            if len(content.encode("utf-8")) > 100000:
                return "Ошибка: максимальный размер записи — 100 КБ."

            operation = "create" if name == "create_file" else "write"
            command = "/file " + operation + " " + path.strip() + " :: " + content

        else:
            return android_execute(name, args)

        result = handle_tool_command(command)
        return str(result) if result is not None else "Инструмент не вернул результат."

    except Exception as e:
        log("TOOL_CALL_ERROR " + repr(e))
        return "Ошибка выполнения инструмента: " + str(e)



def fast_android_command(user_text):
    """Быстрое выполнение однозначных Android-команд без LLM."""
    text = " ".join(user_text.lower().strip().split())

    # Вопросы и отрицания не должны превращаться в действия
    question_starts = (
        "как ", "почему ", "зачем ", "что ", "какая ",
        "какой ", "сколько ", "можно ли ", "не "
    )
    if text.startswith(question_starts):
        return None

    try:
        # Wi-Fi: только явное включение или выключение
        has_wifi = any(x in text for x in (
            "wi-fi", "wifi", "вайф", "вай-фай"
        ))

        if has_wifi:
            if re.search(r"\b(?:включи|включить|активируй|активировать)\b", text):
                return android_execute("toggle_wifi", {"state": True})

            if re.search(r"\b(?:выключи|выключить|отключи|отключить)\b", text):
                return android_execute("toggle_wifi", {"state": False})

        # Яркость экрана: проценты 0-100
        if any(x in text for x in ("яркост", "подсветк")):
            match = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
            if match:
                percent = int(match.group(1))
                if not 0 <= percent <= 100:
                    return "Яркость должна быть от 0 до 100%."

                level = round(percent * 255 / 100)
                return android_execute(
                    "set_brightness", {"level": level}
                )

        # Громкость: проценты 0-100
        if any(x in text for x in ("громкост", "уровень звука", "звук телефона")):
            match = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
            if match:
                percent = int(match.group(1))
                if not 0 <= percent <= 100:
                    return "Громкость должна быть от 0 до 100%."

                stream = "music"
                if "звон" in text or "вызов" in text:
                    stream = "ring"
                elif "будильник" in text:
                    stream = "alarm"
                elif "уведомлен" in text:
                    stream = "notification"
                elif "системн" in text:
                    stream = "system"

                level = round(percent * 15 / 100)
                return android_execute(
                    "set_volume",
                    {"stream": stream, "level": level}
                )

    except Exception as e:
        log("FAST_COMMAND_ERROR " + repr(e))
        return "Ошибка быстрого выполнения: " + str(e)

    return None


def chat(user_text):
    if user_text.strip() == "/tools":
        return tools_help()

    tool_result = handle_tool_command(user_text)
    if tool_result is not None:
        return tool_result
    fast_result = fast_android_command(user_text)
    if fast_result is not None:
        save_message("user", user_text)
        save_message("assistant", str(fast_result))
        log("FAST_COMMAND")
        return str(fast_result)

    if user_text.startswith("/remember "):
        fact = user_text[len("/remember "):].strip()
        if not fact:
            return "Укажи текст после команды /remember."
        remember(fact)
        return "Факт сохранён в долговременную память DAN."

    if user_text.strip() == "/facts":
        facts = get_facts()
        return "\n".join("- " + x for x in facts) if facts else "Память фактов пока пуста."

    facts = get_facts()
    system = SYSTEM + """

Используй переданные функции-инструменты, когда задача требует действий.
Работай с файлами только внутри workspace.
Не удаляй файлы и не выполняй произвольные системные команды.
Не выдумывай результаты выполнения инструментов.
"""

    if facts:
        system += "\n\nПамять пользователя:\n" + "\n".join(
            "- " + x[:180] for x in facts[:8]
        )

    history = get_history()
    messages = [{"role": "system", "content": system}] + history
    messages.append({"role": "user", "content": user_text})

    answer = None
    total_calls = 0

    for round_index in range(4):
        response = model_request(messages, tools=select_model_tools(user_text))
        calls = response.get("tool_calls") or []

        if not calls:
            answer = response.get("content") or "Модель вернула пустой ответ."
            break

        messages.append({
            "role": "assistant",
            "content": response.get("content"),
            "tool_calls": calls
        })

        for index, call in enumerate(calls):
            call_id = call.get("id") or (
                "dan_call_" + str(round_index) + "_" + str(index)
            )

            if total_calls >= 6:
                result = "Остановлено: достигнут лимит вызовов инструментов."
            else:
                result = execute_model_tool(call, user_text)

            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": str(result)
            })
            total_calls += 1

    if answer is None:
        answer = "Достигнут лимит циклов инструментов. Уточни задачу."

    save_message("user", user_text)
    save_message("assistant", answer)
    log("CHAT_OK tools=" + str(total_calls))
    return answer
HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DAN — Local Agent</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101318;color:#e8eaf0;font:16px system-ui}
main{max-width:850px;margin:auto;padding:18px}h2{margin:5px 0 15px}
#status{color:#9ba6b8;font-size:13px;margin-bottom:12px}
#chat{height:68vh;overflow:auto;background:#191e26;border:1px solid #303846;border-radius:12px;padding:14px}
.msg{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;margin:8px 0;border-radius:10px;line-height:1.45}
.user{background:#26364b}.dan{background:#222a34}
form{display:flex;gap:8px;margin-top:12px}
textarea{flex:1;resize:vertical;min-height:55px;max-height:150px;background:#1b222c;color:white;border:1px solid #394657;border-radius:10px;padding:12px;font:inherit}
button{background:#3979d6;color:white;border:0;border-radius:10px;padding:0 20px;font-weight:600;min-height:48px}#mic{background:#52647c}button:disabled{opacity:.55}
small{color:#8e9bad}
</style></head><body><main>
<h2>DAN <small>LOCAL AI</small></h2>
<div id="status">Проверка соединения...</div>
<div id="chat"></div>
<form id="form"><textarea id="input" placeholder="Напиши сообщение DAN..." required></textarea><button type="submit">Отправить</button><button type="button" id="mic">Микрофон</button></form>
</main><script>
const chat=document.querySelector('#chat'), input=document.querySelector('#input');
function add(role,text){let d=document.createElement('div');d.className='msg '+role;d.textContent=text;chat.appendChild(d);chat.scrollTop=chat.scrollHeight}
async function health(){try{let r=await fetch('/health');let j=await r.json();document.querySelector('#status').textContent=j.model?'DAN запущен · модель доступна':'DAN запущен · модель недоступна'}catch(e){document.querySelector('#status').textContent='Нет связи'}}
health();
document.querySelector('#form').addEventListener('submit',async e=>{
e.preventDefault();let text=input.value.trim();if(!text)return;
add('user',text);input.value='';input.disabled=true;
try{let r=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text})});
let j=await r.json();add('dan',j.reply||j.error||'Пустой ответ')}
catch(e){add('dan','Ошибка соединения с DAN: '+e)}
finally{input.disabled=false;input.focus()}
});


document.querySelector('#mic').addEventListener('click',async()=>{
const mic=document.querySelector('#mic');
const send=document.querySelector('#form button[type="submit"]');
const status=document.querySelector('#status');
mic.disabled=true;send.disabled=true;input.disabled=true;
status.textContent='Ожидание голосового ввода...';
try{
const r=await fetch('/voice',{method:'POST'});
const j=await r.json();
if(j.recognized)add('user','🎙 '+j.recognized);
if(j.reply)add('dan',j.reply);
if(j.error)add('dan','Ошибка: '+j.error);
}catch(e){add('dan','Ошибка голосового режима: '+e)}
finally{
mic.disabled=false;send.disabled=false;input.disabled=false;input.focus();
health();
}
});

let lastOk = Date.now();
setInterval(async () => {
  try {
    const r = await fetch('/health');
    if (r.ok) lastOk = Date.now();
  } catch(e) {
    if (Date.now() - lastOk > 30000) location.reload();
  }
}, 5000);

input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();document.querySelector('button').click()}});
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            body = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/health":
            ok = False
            try:
                req = urllib.request.Request(MODEL_URL.rstrip("/") + "/v1/models")
                key = get_api_key()
                if key:
                    req.add_header("Authorization", "Bearer " + key)
                with urllib.request.urlopen(req, timeout=5):
                    ok = True
            except Exception:
                pass
            self.send_json({"dan": True, "model": ok})
        elif self.path == "/facts":
            self.send_json({"facts": get_facts()})
        else:
            self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        try:
            if self.path == "/voice":
                recognized = listen_voice().strip()
                if not recognized or recognized == "(Ничего не распознано)":
                    return self.send_json(
                        {"error": "Речь не распознана. Попробуй ещё раз."}, 400
                    )
                answer = chat(recognized)
                speak_text(answer)
                return self.send_json({
                    "recognized": recognized,
                    "reply": answer
                })

            if self.path != "/chat":
                return self.send_json({"error": "Not found"}, 404)

            size = int(self.headers.get("Content-Length", "0"))
            if size > 20000:
                return self.send_json({"error": "Сообщение слишком большое"}, 413)
            data = json.loads(self.rfile.read(size))
            message = str(data.get("message", "")).strip()
            if not message:
                return self.send_json({"error": "Пустое сообщение"}, 400)
            if len(message) > 12000:
                return self.send_json({"error": "Лимит сообщения — 12000 символов"}, 413)
            answer = chat(message)
            self.send_json({"reply": answer})
        except Exception as e:
            log("ERROR " + repr(e))
            self.send_json({"error": str(e)}, 500)

    def log_message(self, fmt, *args):
        log(fmt % args)

if __name__ == "__main__":
    init_db()
    log("DAN starting")
    print("DAN запущен: http://127.0.0.1:8090")
    print("База DAN:", DB)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
server.socket.setsockopt(__import__('socket').SOL_SOCKET, __import__('socket').SO_REUSEADDR, 1)
server.serve_forever()
