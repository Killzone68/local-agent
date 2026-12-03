#!/data/data/com.termux/files/usr/bin/python
import os, json, sqlite3, urllib.request, urllib.error
import subprocess, threading, time, re, signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tools import handle_tool_command, tools_help
from project_state import get_model_name, get_project_context, state_report
from android_tools import execute as android_execute
from android_tools import listen_voice, speak_text, start_voice_recording, stop_voice_recording

ROOT = Path.home() / "DAN"
DB = ROOT / "data" / "dan.db"
LOG = ROOT / "logs" / "dan.log"
MODEL_URL = os.environ.get("DAN_MODEL_URL", "http://127.0.0.1:8080")
HOST = "127.0.0.1"
PORT = 8090
MODEL_NAME = get_model_name()


# Управление локальной моделью по требованию.
MODEL_SERVER_BIN = Path.home() / "llama.cpp" / "build" / "bin" / "llama-server"
MODEL_FILE = Path.home() / "models" / "Qwen3-1.7B-Q4_K_M.gguf"
MODEL_PID_FILE = ROOT / "data" / "llama-server.pid"
MODEL_IDLE_SECONDS = 300
MODEL_START_TIMEOUT = 60

server_process = None
owned_model_pid = None
last_model_use = 0.0


def _model_api_ready():
    try:
        req = urllib.request.Request(
            MODEL_URL.rstrip("/") + "/v1/models"
        )
        key = get_api_key()
        if key:
            req.add_header("Authorization", "Bearer " + key)
        with urllib.request.urlopen(req, timeout=2):
            return True
    except Exception:
        return False


def _pid_matches_model(pid):
    try:
        args = (
            Path("/proc") / str(pid) / "cmdline"
        ).read_bytes().decode(errors="ignore")
        return (
            str(MODEL_SERVER_BIN) in args
            and str(MODEL_FILE) in args
        )
    except (OSError, PermissionError):
        return False


def _read_owned_model_pid():
    try:
        pid = int(MODEL_PID_FILE.read_text().strip())
        if pid > 1 and _pid_matches_model(pid):
            return pid
    except (OSError, ValueError):
        pass

    try:
        MODEL_PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def stop_owned_model():
    """Останавливает только экземпляр модели, запущенный самим DAN."""
    global server_process, owned_model_pid

    pid = _read_owned_model_pid()
    if pid is None:
        owned_model_pid = None
        server_process = None
        return False

    log("MODEL_IDLE_STOP pid=" + str(pid))

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError as e:
        log("MODEL_STOP_ERROR " + repr(e))

    for _ in range(40):
        if not _pid_matches_model(pid):
            break
        time.sleep(0.25)

    if _pid_matches_model(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    if server_process is not None:
        try:
            server_process.wait(timeout=2)
        except Exception:
            pass

    try:
        MODEL_PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass

    owned_model_pid = None
    server_process = None
    return True


def ensure_model_running():
    """Запускает модель при первом запросе и ждёт готовности API."""
    global server_process, owned_model_pid, last_model_use

    pid = _read_owned_model_pid()
    if pid is not None:
        owned_model_pid = pid

    if _model_api_ready():
        last_model_use = time.monotonic()
        return

    if pid is not None:
        log("MODEL_WAIT_EXISTING_OWNED pid=" + str(pid))
    else:
        if not MODEL_SERVER_BIN.is_file():
            raise RuntimeError("Не найден llama-server: " + str(MODEL_SERVER_BIN))
        if not MODEL_FILE.is_file():
            raise RuntimeError("Не найдена модель: " + str(MODEL_FILE))

        log("MODEL_ON_DEMAND_START")
        output_path = ROOT / "logs" / "llama-server.log"

        try:
            with open(output_path, "ab") as output:
                server_process = subprocess.Popen(
                    [
                        str(MODEL_SERVER_BIN),
                        "-m", str(MODEL_FILE),
                        "-c", "2048",
                        "-np", "1",
                        "-t", "4",
                        "-tb", "4",
                        "-ngl", "0",
                        "--host", "127.0.0.1",
                        "--port", "8080",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True
                )
        except Exception as e:
            raise RuntimeError("Не удалось запустить llama-server: " + str(e))

        owned_model_pid = server_process.pid
        MODEL_PID_FILE.write_text(str(owned_model_pid))

    for _ in range(MODEL_START_TIMEOUT):
        if _model_api_ready():
            last_model_use = time.monotonic()
            log("MODEL_READY pid=" + str(owned_model_pid or "external"))
            return

        if owned_model_pid and not _pid_matches_model(owned_model_pid):
            try:
                MODEL_PID_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            owned_model_pid = None
            server_process = None
            raise RuntimeError(
                "llama-server завершился во время запуска. "
                "Проверь logs/llama-server.log."
            )

        time.sleep(1)

    if owned_model_pid is not None:
        stop_owned_model()

    raise RuntimeError(
        "Модель не запустилась за 60 секунд. "
        "Проверь logs/llama-server.log."
    )


def model_idle_watcher():
    """Останавливает собственную модель после пяти минут бездействия."""
    global last_model_use

    while True:
        time.sleep(15)

        # Не останавливаем модель во время обработки чата.
        if not CHAT_LOCK.acquire(blocking=False):
            continue

        try:
            if (
                last_model_use
                and time.monotonic() - last_model_use >= MODEL_IDLE_SECONDS
            ):
                if stop_owned_model():
                    log("MODEL_IDLE_STOP_COMPLETE")
                last_model_use = 0.0
        except Exception as e:
            log("MODEL_IDLE_WATCHER_ERROR " + repr(e))
        finally:
            CHAT_LOCK.release()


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
        c.execute("""CREATE TABLE IF NOT EXISTS pending_memory (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            content TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")

def _memory_tokens(value):
    words = re.findall(r"[a-zа-яё0-9]+", value.lower())
    suffixes = (
        "иями", "ями", "ами", "ого", "ему", "ыми", "ими",
        "ать", "ять", "ить", "ешь", "ете", "ют", "ут",
        "ишь", "ите", "ет", "ит", "ов", "ев", "ей",
        "ам", "ям", "ах", "ях", "ом", "ем", "ой", "ий",
        "ая", "яя", "ое", "ее", "ый", "ой", "ые", "ие",
        "а", "я", "ы", "и", "у", "ю", "е", "о"
    )
    result = set()
    for word in words:
        if len(word) < 3:
            continue
        for suffix in suffixes:
            if word.endswith(suffix) and len(word) - len(suffix) >= 3:
                word = word[:-len(suffix)]
                break
        result.add(word)
    return result


def remember(text):
    text = text.strip()
    if not text:
        return

    new_tokens = _memory_tokens(text)
    with db() as c:
        rows = c.execute("SELECT id, content FROM facts").fetchall()
        best_id = None
        best_score = 0.0

        for row in rows:
            old_tokens = _memory_tokens(row["content"])
            common = len(new_tokens & old_tokens)
            if common < 2:
                continue
            score = common / max(1, len(new_tokens | old_tokens))
            if score > best_score:
                best_score = score
                best_id = row["id"]

        if best_id is not None and best_score >= 0.72:
            c.execute(
                "UPDATE facts SET content=?, created_at=CURRENT_TIMESTAMP WHERE id=?",
                (text, best_id)
            )
            log("FACT_UPDATED score=" + str(round(best_score, 2)))
        else:
            c.execute("INSERT OR IGNORE INTO facts(content) VALUES(?)", (text,))
            log("FACT_SAVED")


def get_facts():
    with db() as c:
        return [
            r["content"]
            for r in c.execute(
                "SELECT content FROM facts ORDER BY id DESC LIMIT 50"
            )
        ]


def get_relevant_facts(query, limit=12):
    query_tokens = _memory_tokens(query)
    if not query_tokens:
        return []

    groups = (
        ({"заним", "работ", "дел", "професс", "кто", "учеб"},
         {"студент", "программист", "работ", "изуч", "проект", "деятельн"}),
        ({"изуч", "уч", "интерес", "навык"},
         {"программ", "android", "windows", "пентест", "оптимиза"}),
        ({"проект", "разработ", "созда", "делаю"},
         {"dan", "агент", "программ", "модель", "android"}),
        ({"предпочита", "нрав", "люб", "удоб"},
         {"предпочтен", "кратк", "инструкц", "ответ"}),
        ({"телефон", "устройств", "мобильн"},
         {"samsung", "galaxy", "s25", "android"}),
    )

    expanded = set(query_tokens)
    for triggers, additions in groups:
        if any(any(token.startswith(t) for t in triggers) for token in query_tokens):
            expanded.update(additions)

    with db() as c:
        rows = c.execute(
            "SELECT content FROM facts ORDER BY id DESC LIMIT 200"
        ).fetchall()

    scored = []
    for row in rows:
        content = row["content"]
        tokens = _memory_tokens(content)
        common = expanded & tokens
        if not common:
            continue
        score = len(common) / max(1, len(expanded))
        score += min(len(common), 5) * 0.025
        scored.append((score, content))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [content for score, content in scored[:limit] if score > 0]


def set_pending_memory(content):
    with db() as c:
        c.execute(
            """INSERT INTO pending_memory(id, content)
               VALUES(1, ?)
               ON CONFLICT(id) DO UPDATE SET
               content=excluded.content,
               created_at=CURRENT_TIMESTAMP""",
            (content,)
        )


def get_pending_memory():
    with db() as c:
        row = c.execute(
            "SELECT content FROM pending_memory WHERE id=1"
        ).fetchone()
    return row["content"] if row else None


def clear_pending_memory():
    with db() as c:
        c.execute("DELETE FROM pending_memory WHERE id=1")

def save_message(role, content):
    with db() as c:
        c.execute("INSERT INTO messages(role,content) VALUES(?,?)", (role, content))
        c.execute("DELETE FROM messages WHERE id NOT IN (SELECT id FROM messages ORDER BY id DESC LIMIT 200)")

def get_history():
    """Возвращает ограниченную по объёму историю диалога."""
    with db() as c:
        rows = c.execute(
            "SELECT role,content FROM messages ORDER BY id DESC LIMIT 20"
        ).fetchall()

    selected = []
    total_chars = 0
    max_messages = 8
    max_total_chars = 1400
    max_message_chars = 700

    for r in rows:
        if len(selected) >= max_messages:
            break

        content = str(r["content"] or "")

        if len(content) > max_message_chars:
            content = content[:max_message_chars] + "\\n[сообщение сокращено]"

        remaining = max_total_chars - total_chars
        if remaining <= 0:
            break

        if len(content) > remaining:
            if remaining < 100:
                break
            content = content[:remaining - 25] + "\\n[сообщение сокращено]"

        selected.append({
            "role": r["role"],
            "content": content
        })
        total_chars += len(content)

    return list(reversed(selected))

def model_request(messages, tools=None):
    ensure_model_running()
    import time as _t; _t0 = _t.monotonic()
    url = MODEL_URL.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 900,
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
        choice = data["choices"][0]
        result = choice["message"]
        result["_dan_finish_reason"] = choice.get("finish_reason")
        usage = data.get("usage") or {}
        log(
            "MODEL_META max_tokens=" + str(payload.get("max_tokens"))
            + " finish_reason=" + str(choice.get("finish_reason"))
            + " completion_tokens=" + str(usage.get("completion_tokens"))
        )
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
Модель определяется по project_state.json и проверяется по процессу llama-server.
Ты работаешь на устройстве пользователя Samsung Galaxy S25 FE.
Не утверждай, что используешь облачную модель или удалённый AI-сервис.
Не выдумывай выполненные действия, доступные инструменты или результаты проверок.
Если инструмент ещё не подключён, прямо сообщай об этом.
Отвечай на русском языке, если пользователь не просит другой язык.
Давай точные, практические и технически обоснованные ответы.
Учитывай историю диалога и переданные долговременные факты.
Используй сохранённые факты, когда они относятся к вопросу.
Не путай постоянные сведения о пользователе с его текущими действиями.
Не выдумывай текущую деятельность пользователя.
Если пользователь сообщает устойчивый факт, предпочтение или цель, предложи сохранить это и дождись явного согласия.
Не утверждай, что факт сохранён, пока сохранение не выполнено.
Если пользователь сообщает устойчивый факт, предпочтение или цель,
предложи сохранить это и дождись явного согласия.
Не выводи служебные маркеры памяти. Предложение о сохранении формирует код DAN; сохраняй факт только после явного согласия пользователя.
Не сохраняй сведения без явного согласия пользователя.
Не записывай пароли, ключи, токены и другие секреты в память.
"""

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

def _is_conceptual_question(text):
    text = " ".join(text.lower().split())
    conceptual = (
        "что такое", "объясни", "расскажи",
        "как работает", "простыми словами",
        "для чего", "зачем нужна", "что означает",
        "дай определение", "объяснить"
    )
    return any(x in text for x in conceptual)


def _asks_current_ram_status(user_text):
    text = " ".join(user_text.lower().split())

    if _is_conceptual_question(text):
        return False

    has_ram = bool(re.search(
        r"оперативн|озу|(?<![a-z])ram(?![a-z])",
        text
    ))
    if not has_ram:
        return False

    status_words = (
        "сколько", "свободн", "доступн", "занят",
        "использован", "загрузк", "состояни",
        "показател", "статистик", "проверь",
        "покажи", "получи"
    )
    return any(x in text for x in status_words)


def select_direct_readonly_tool(user_text):
    """Точный маршрут для двух безопасных запросов без участия модели."""
    text = " ".join((user_text or "").lower().split())

    action = re.match(
        r"^(?:покажи|показать|покажите|узнай|узнать|проверь|"
        r"проверить|сообщи|выведи|отобрази)\b",
        text
    )
    storage_question = any(phrase in text for phrase in (
        "свободного места",
        "свободное место",
        "места на телефоне",
        "место на телефоне",
        "сколько места",
        "сколько памяти осталось",
        "сколько свободно на телефоне",
    ))

    ram_request = _asks_current_ram_status(text)

    if not action and not storage_question and not ram_request:
        return None

    battery_request = (
        re.search(
            r"(?:состояни|заряд|уровень|процент|сколько|температур)"
            r".{0,45}(?:аккумулятор|батаре)",
            text
        )
        or re.search(
            r"(?:аккумулятор|батаре)"
            r".{0,45}(?:состояни|заряд|уровень|процент|температур)",
            text
        )
    )
    if battery_request:
        return {
            "function": {
                "name": "get_battery",
                "arguments": "{}"
            }
        }

    network_request = any(phrase in text for phrase in (
        "информация о сети", "информацию о сети",
        "состояние сети", "состояние интернета",
        "состояние мобильной сети", "мобильная сеть",
        "мобильный интернет", "тип сети", "оператор связи",
        "подключение к интернету", "параметры сети",
        "состояние wi-fi", "состояние wifi",
        "параметры wi-fi", "параметры wifi", "мой ip", "ip адрес"
    ))
    if network_request:
        return {
            "function": {
                "name": "get_network",
                "arguments": "{}"
            }
        }

    list_request = any(phrase in text for phrase in (
        "список файлов",
        "список папок",
        "покажи файлы",
        "перечисли файлы",
        "содержимое папки",
        "файлы рабочего пространства",
        "файлы в workspace",
        "содержимое workspace"
    ))
    if list_request:
        return {
            "function": {
                "name": "list_files",
                "arguments": '{"path":"."}'
            }
        }


    readonly_routes = (
        ("get_device_info", (
            "информация об устройстве", "информацию об устройстве",
            "сведения об устройстве", "характеристики телефона",
            "характеристики устройства", "модель телефона",
            "версия android", "версия андроид",
            "версию android", "версию андроид"
        )),
        ("get_storage", (
            "внутренняя память", "память телефона",
            "хранилище", "свободное место",
            "свободного места", "место на телефоне",
            "места на телефоне", "сколько места",
            "сколько свободно на телефоне",
            "сколько места осталось",
            "накопитель"
        )),
        ("list_apps", (
            "список приложений", "установленные приложения",
            "какие приложения установлены", "покажи приложения"
        )),
    )

    for tool_name, phrases in readonly_routes:
        if any(phrase in text for phrase in phrases):
            return {
                "function": {
                    "name": tool_name,
                    "arguments": "{}"
                }
            }

    if _asks_current_ram_status(text):
        return {
            "function": {
                "name": "get_memory",
                "arguments": "{}"
            }
        }

    return None


def select_model_tools(user_text):
    text = user_text.lower()
    wanted = set()

    # Файловые инструменты подключаются по назначению.
    list_requests = (
        "список файлов", "покажи файлы", "показать файлы",
        "перечисли файлы", "какие файлы", "содержимое папки",
        "что находится в папке", "файлы в workspace",
        "список папок", "покажи содержимое workspace"
    )
    if any(x in text for x in list_requests):
        wanted.add("list_files")

    read_requests = (
        "прочитай файл", "прочитать файл", "прочти файл",
        "содержимое файла", "текст файла", "открой файл",
        "покажи содержимое файла", "прочитай содержимое"
    )
    if any(x in text for x in read_requests):
        wanted.add("read_file")

    create_verbs = ("создай", "создать", "создайте")
    file_nouns = ("файл", "документ")
    if (
        any(x in text for x in create_verbs)
        and any(x in text for x in file_nouns)
        and __import__("re").search(
            r"(?:создай|создать|создайте).{0,40}(?:файл|документ)",
            text
        )
    ):
        wanted.add("create_file")

    git_requests = (
        "git status", "git log", "git diff", "git branch",
        "статус репозитория", "история коммитов",
        "список коммитов", "ветки репозитория",
        "информация о git"
    )
    if any(x in text for x in git_requests):
        wanted.add("git_info")

    system_terms = (
        "uname", "версия python", "версия git",
        "текущая дата", "который час", "системная информация"
    )
    if (
        any(x in text for x in system_terms)
        or ("информац" in text and "систем" in text)
    ):
        wanted.add("system_info")

    if any(x in text for x in ("батаре", "аккумулятор", "заряд аккумулятора", "уровень заряда")):
        wanted.add("get_battery")

    if any(x in text for x in (
        "модель телефона", "информация об устройстве",
        "сведения об устройстве", "характеристики телефона",
        "версия android", "версия андроид"
    )):
        wanted.add("get_device_info")

    if _asks_current_ram_status(text):
        wanted.add("get_memory")

    storage_requests = (
        "внутренн память", "память телефона",
        "накопител", "хранилищ",
        "свободное место", "свободного места",
        "сколько мест", "места на телефоне",
        "место на телефоне", "памяти осталось",
        "сколько памяти", "сколько занято",
        "занято памяти", "свободно памяти",
        "объём памяти", "объем памяти",
        "объём накопителя", "объем накопителя",
        "память устройства", "память смартфона"
    )
    if any(x in text for x in storage_requests):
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
        if not isinstance(name, str) or not name:
            return "Ошибка: не указано имя инструмента."

        allowed_names = {
            item.get("function", {}).get("name")
            for item in MODEL_TOOLS
            if isinstance(item, dict)
            and isinstance(item.get("function"), dict)
        }
        if name not in allowed_names:
            log("TOOL_BLOCKED unknown_name=" + str(name))
            return "Ошибка: инструмент не разрешён."

        raw = fn.get("arguments", "{}")

        args = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(args, dict):
            return "Ошибка: аргументы должны быть JSON-объектом."

        # Проверяем, что изменяющее действие прямо запрошено пользователем.
        action_rules = {
            "launch_app": r"(?:запусти|запустить|открой|открыть).{0,40}",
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

        strict_action_rules = {
            "launch_app": r"\b(?:запусти|открой)\b",
            "open_settings": r"\b(?:открой|перейди)\b.{0,30}\bнастройк",
            "set_brightness": r"\b(?:установи|поставь|сделай|уменьши|увеличь|снизь|выставь)\b.{0,35}(?:яркост|подсветк)",
            "toggle_wifi": r"\b(?:включи|выключи|отключи|активируй)\b.{0,25}(?:wi-?fi|вайф|вай-фай)",
            "set_volume": r"\b(?:установи|поставь|сделай|уменьши|увеличь|снизь|выставь|подними|убавь)\b.{0,35}(?:громкост|уровень звука)",
            "speak_text": r"\b(?:произнеси|озвучь|скажи вслух)\b",
            "notify_user": r"\b(?:покажи|выведи|создай)\b.{0,20}уведомлен",
            "listen_voice": r"\b(?:послушай меня|распознай речь|начни диктовку|включи диктовку)\b",
            "create_file": r"\bсоздай\b.{0,30}\b(?:файл|документ)\b",
        }

        strict_rule = strict_action_rules.get(name)
        if strict_rule:
            explanatory = bool(re.search(
                r"\b(?:объясни|объяснить|расскажи|рассказать|подскажи|подсказать)\b",
                text
            ))
            indirect = bool(re.search(r"\bли\b", text))
            negated = bool(re.search(r"\b(?:не|ни)\b", text))
            question = (
                text.endswith("?")
                or text.startswith((
                    "как ", "почему ", "зачем ", "что ", "какая ",
                    "какой ", "сколько ", "можно ли ", "нужно ли ",
                    "стоит ли "
                ))
            )

            if (
                not text or explanatory or indirect or negated
                or question or not re.search(strict_rule, text)
            ):
                log("ACTION_BLOCKED name=" + name + " reason=strict_guard")
                return "Действие заблокировано: требуется прямая команда пользователя."

        # Дополнительная проверка: аргументы должны соответствовать команде.
        if name == "toggle_wifi":
            state = args.get("state")
            if type(state) is not bool:
                return "Ошибка: состояние Wi-Fi должно быть true или false."

            enable = bool(re.search(
                r"\b(?:включи|включить|активируй|активировать)\b", text
            ))
            disable = bool(re.search(
                r"\b(?:выключи|выключить|отключи|отключить)\b", text
            ))

            if (state and disable) or (not state and enable) or not (enable or disable):
                log("ACTION_BLOCKED name=toggle_wifi reason=argument_mismatch")
                return "Действие заблокировано: команда не соответствует состоянию Wi-Fi."

        if name == "set_brightness":
            level = args.get("level")
            match = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
            if not match:
                return "Действие заблокировано: укажи яркость в процентах."
            percent = int(match.group(1))
            if type(level) is not int:
                return "Ошибка: уровень яркости должен быть целым числом."
            expected = round(percent * 255 / 100)
            if not 0 <= percent <= 100 or level != expected:
                log("ACTION_BLOCKED name=set_brightness reason=argument_mismatch")
                return "Действие заблокировано: значение яркости не совпадает с запросом."

        if name == "set_volume":
            level = args.get("level")
            match = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
            if not match:
                return "Действие заблокировано: укажи громкость в процентах."
            percent = int(match.group(1))
            if type(level) is not int:
                return "Ошибка: уровень громкости должен быть целым числом."
            if not 0 <= percent <= 100:
                return "Ошибка: громкость должна быть от 0 до 100%."

            requested_streams = []
            if "звон" in text or "вызов" in text:
                requested_streams.append("ring")
            if "будильник" in text:
                requested_streams.append("alarm")
            if "уведомлен" in text:
                requested_streams.append("notification")
            if "системн" in text:
                requested_streams.append("system")

            if len(requested_streams) > 1:
                return "Действие заблокировано: указано несколько типов громкости."

            expected_stream = requested_streams[0] if requested_streams else "music"
            if args.get("stream") != expected_stream:
                log("ACTION_BLOCKED name=set_volume reason=stream_mismatch")
                return "Действие заблокировано: тип громкости не совпадает с запросом."

            expected = round(percent * 15 / 100)
            if level != expected:
                log("ACTION_BLOCKED name=set_volume reason=argument_mismatch")
                return "Действие заблокировано: значение громкости не совпадает с запросом."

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

            if len(path) > 240 or any(c in path for c in ("\n", "\r", " :: ")):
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
    """Быстрое выполнение только однозначных команд пользователя."""
    if not isinstance(user_text, str):
        return None

    text = " ".join(user_text.lower().strip().split())
    if not text:
        return None

    # Вопросы, отрицания и сомнительные формулировки не исполняем.
    question_starts = (
        "как ", "почему ", "зачем ", "что ", "какая ",
        "какой ", "сколько ", "можно ли ", "нужно ли ",
        "стоит ли ", "подскажи, как ", "объясни, как "
    )

    if (
        text.endswith("?")
        or text.startswith(question_starts)
        or re.search(r"(?<!\w)не(?!\w)", text)
        or re.search(r"(?<!\w)ли(?!\w)", text)
    ):
        return None

    try:
        # Wi-Fi: только прямые повелительные команды.
        has_wifi = any(x in text for x in (
            "wi-fi", "wifi", "вайф", "вай-фай"
        ))

        if has_wifi:
            if re.search(r"\b(?:включи|активируй)\b", text):
                return android_execute("toggle_wifi", {"state": True})

            if re.search(r"\b(?:выключи|отключи)\b", text):
                return android_execute("toggle_wifi", {"state": False})

        # Для изменения параметров обязательно нужен явный глагол.
        action_verb = (
            r"\b(?:установи|поставь|сделай|измени|выставь|"
            r"увеличь|уменьши|снизь|подними|убавь|настрой)\b"
        )
        explicit_action = bool(re.search(action_verb, text))

        # Яркость: только явная команда и процент от 0 до 100.
        if explicit_action and any(x in text for x in ("яркост", "подсветк")):
            match = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
            if match:
                percent = int(match.group(1))
                if not 0 <= percent <= 100:
                    return "Яркость должна быть от 0 до 100%."

                level = round(percent * 255 / 100)
                return android_execute(
                    "set_brightness", {"level": level}
                )

        # Громкость: только явная команда и процент от 0 до 100.
        if explicit_action and any(x in text for x in (
            "громкост", "уровень звука", "звук телефона"
        )):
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

def detect_memory_candidate(user_text):
    """Распознаёт устойчивые сведения без участия языковой модели."""
    text = user_text.strip()
    patterns = (
        r"^(?:я\s+)?(?:начал[а]?\s+(?:изучать|осваивать|разрабатывать)|"
        r"начинаю\s+(?:изучать|осваивать)|изучаю|осваиваю|"
        r"предпочитаю|работаю|занимаюсь|разрабатываю|создаю|"
        r"использую|мой\s+проект\b|моя\s+цель\b|мне\s+нравится)\b",
    )
    if any(re.search(p, text, re.IGNORECASE) for p in patterns):
        return text
    return None


def _chat_unlocked(user_text):
    text = user_text.strip()
    lowered = text.lower()

    pending = get_pending_memory()
    yes_words = {
        "да", "да сохрани", "сохраняй", "согласен", "согласна",
        "подтверждаю", "записывай", "сохрани"
    }
    no_words = {
        "нет", "не сохраняй", "не надо", "отмена",
        "не запоминай", "отказываюсь"
    }

    if pending and lowered.strip(" .,!?:;") in yes_words:
        forbidden = (
            "пароль", "password", "токен", "token",
            "api_key", "api key", "secret key", "секретный ключ"
        )
        clear_pending_memory()
        if any(word in pending.lower() for word in forbidden):
            answer = "Не сохраняю пароли, токены и секретные ключи."
        else:
            remember(pending)
            answer = "Факт сохранён в долговременную память DAN."
        save_message("user", user_text)
        save_message("assistant", answer)
        return answer

    if pending and lowered.strip(" .,!?:;") in no_words:
        clear_pending_memory()
        answer = "Не сохраняю. Предложение отменено."
        save_message("user", user_text)
        save_message("assistant", answer)
        return answer

    prefixes = (
        "запомни, что ",
        "запомни что ",
        "запомни ",
        "сохрани в память: ",
        "сохрани в память ",
    )

    fact = None
    for prefix in prefixes:
        if lowered.startswith(prefix):
            fact = text[len(prefix):].strip()
            break

    if fact is not None:
        if not fact:
            return "Укажи текст факта для сохранения."

        forbidden = (
            "пароль", "password", "токен", "token",
            "api_key", "api key", "secret key", "секретный ключ"
        )
        if any(word in fact.lower() for word in forbidden):
            return "Не сохраняю пароли, токены и секретные ключи."

        remember(fact)
        answer = "Факт сохранён в долговременную память DAN."
        save_message("user", user_text)
        save_message("assistant", answer)
        return answer

    # Устойчивые факты обрабатываем до обращения к языковой модели.
    candidate = detect_memory_candidate(user_text)
    if candidate:
        forbidden = (
            "пароль", "password", "токен", "token",
            "api_key", "api key", "secret key", "секретный ключ"
        )
        if any(word in candidate.lower() for word in forbidden):
            answer = "Не сохраняю пароли, токены и секретные ключи."
        else:
            set_pending_memory(candidate)
            answer = (
                "Я пока не сохранял это в память.\n"
                "Сохранить это в долговременную память DAN?"
            )

        save_message("user", user_text)
        save_message("assistant", answer)
        log("MEMORY_PROPOSAL_DIRECT")
        return answer

    if user_text.strip() == "/tools":
        return tools_help()

    if user_text.strip() == "/state":
        return state_report()

    tool_result = handle_tool_command(user_text)
    if tool_result is not None:
        return tool_result
    fast_result = fast_android_command(user_text)
    if fast_result is not None:
        save_message("user", user_text)
        save_message("assistant", str(fast_result))
        log("FAST_COMMAND")
        return str(fast_result)

    metric_text = " ".join(user_text.lower().split())
    asks_ram = _asks_current_ram_status(metric_text)
    asks_storage = any(x in metric_text for x in (
        "внутренн", "накопител", "хранилищ",
        "память телефона", "свободное место",
        "свободного места", "места на телефоне",
        "место на телефоне", "сколько места",
        "свободно на телефоне"
    ))
    generic_memory = (
        "свободн" in metric_text
        and "памят" in metric_text
        and not asks_ram
        and not asks_storage
        and not _is_conceptual_question(metric_text)
    )
    generic_storage = (
        "свободное место" in metric_text
        and not asks_ram
        and "памят" not in metric_text
    )

    if asks_ram or asks_storage or generic_memory or generic_storage:
        try:
            lines = []

            if asks_ram or generic_memory:
                raw = android_execute("get_memory", {})
                data = json.loads(raw) if isinstance(raw, str) else raw
                lines.append(
                    "Оперативная память (RAM):\n"
                    f"- Всего: {data['total_MB']} МБ\n"
                    f"- Занято: {data['used_MB']} МБ\n"
                    f"- Доступно: {data['available_MB']} МБ"
                )

            if asks_storage or generic_memory or generic_storage:
                raw = android_execute("get_storage", {})
                data = json.loads(raw) if isinstance(raw, str) else raw
                lines.append(
                    "Внутренний накопитель:\n"
                    f"- Всего: {data['total_GB']:.2f} ГБ\n"
                    f"- Занято: {data['used_GB']:.2f} ГБ\n"
                    f"- Свободно: {data['free_GB']:.2f} ГБ"
                )

            response = "\n\n".join(lines)
        except Exception as e:
            log("DIRECT_METRICS_ERROR " + repr(e))
            response = "Не удалось получить актуальные системные показатели: " + str(e)

        save_message("user", user_text)
        save_message("assistant", response)
        log("DIRECT_METRICS ram=" + str(asks_ram or generic_memory)
            + " storage=" + str(asks_storage or generic_memory or generic_storage))
        return response

    normalized = " ".join(user_text.lower().split())
    app_list_request = bool(re.search(
        r"(?:список|перечень|покажи|выведи).{0,80}приложен"
        r"|приложен.{0,80}(?:установ|список)",
        normalized
    ))

    if app_list_request:
        try:
            raw = android_execute("list_apps", {})
            data = json.loads(raw)
            apps = data.get("apps", [])

            lines = [
                f"{i}. {item.get('name') or item.get('package')}"
                for i, item in enumerate(apps, 1)
                if item.get("name") or item.get("package")
            ]

            response = (
                f"Установленных пользовательских приложений: "
                f"{data.get('count', len(apps))}\n\n"
                + ("\n".join(lines) if lines else "Список пуст.")
            )
        except Exception as e:
            log("APP_LIST_ERROR " + repr(e))
            response = "Не удалось получить список приложений: " + str(e)

        save_message("user", user_text)
        save_message("assistant", response)
        log("APP_LIST_DIRECT")
        return response

    if user_text.startswith("/remember "):
        fact = user_text[len("/remember "):].strip()
        if not fact:
            return "Укажи текст после команды /remember."
        remember(fact)
        return "Факт сохранён в долговременную память DAN."

    if user_text.strip() == "/facts":
        facts = get_facts()
        return "\n".join("- " + x for x in facts) if facts else "Память фактов пока пуста."

    facts = get_relevant_facts(user_text)
    system = SYSTEM + """

Используй переданные функции-инструменты, когда задача требует действий.
Работай с файлами только внутри workspace.
Не удаляй файлы и не выполняй произвольные системные команды.
Не выдумывай результаты выполнения инструментов.
"""
    system += get_project_context()

    if facts:
        system += "\n\nРелевантные факты из памяти пользователя:\n" + "\n".join(
            "- " + x[:220] for x in facts
        )

    history = get_history()
    messages = [{"role": "system", "content": system}] + history
    messages.append({"role": "user", "content": user_text})

    answer = None
    total_calls = 0

    direct_call = select_direct_readonly_tool(user_text)
    if direct_call:
        direct_name = direct_call["function"]["name"]
        direct_result = execute_model_tool(direct_call, user_text)
        total_calls = 1
        log("DIRECT_TOOL name=" + direct_name)

        if direct_name == "get_battery":
            try:
                battery = json.loads(str(direct_result))
                if isinstance(battery, dict) and "percentage" in battery:
                    answer = (
                        "Состояние аккумулятора:\n"
                        + "Заряд: " + str(battery.get("percentage")) + "%\n"
                        + "Статус: " + str(battery.get("status", "неизвестно")) + "\n"
                        + "Здоровье: " + str(battery.get("health", "неизвестно")) + "\n"
                        + "Температура: " + str(battery.get("temperature", "неизвестно")) + " °C\n"
                        + "Напряжение: "
                        + (
                            f"{float(battery['voltage']) / 1000:.3f} В"
                            if battery.get("voltage") is not None
                            else "неизвестно"
                        )
                    )
                else:
                    answer = str(direct_result)
            except Exception:
                answer = str(direct_result)
        elif direct_name == "list_files":
            answer = "Файлы рабочего пространства DAN:\n" + str(direct_result)
        else:
            titles = {
                "get_device_info": "Сведения об устройстве",
                "get_memory": "Использование оперативной памяти",
                "get_storage": "Хранилище, доступное Termux",
                "list_apps": "Установленные пользовательские приложения"
            }
            answer = titles.get(direct_name, "Результат Android-инструмента")
            answer += ":\n" + str(direct_result)

    for round_index in range(0 if direct_call else 4):
        response = model_request(messages, tools=select_model_tools(user_text))
        calls = response.get("tool_calls") or []

        if not calls:
            answer = response.get("content") or "Модель вернула пустой ответ."
            finish_reason = response.get("_dan_finish_reason")

            if finish_reason == "length" and answer:
                log("AUTO_CONTINUE_START")

                target_match = re.search(
                    r"\b(\d{1,2})\s*(?:дн(?:ей|я|и)|день)\b",
                    user_text.lower()
                )
                target_days = int(target_match.group(1)) if target_match else None

                for continuation_index in range(1, 3):
                    found_days = [
                        int(x) for x in re.findall(
                            r"(?i)\bдень\s+(\d{1,2})\b", answer
                        )
                    ]
                    last_day = max(found_days, default=0)

                    if target_days and last_day >= target_days:
                        log("AUTO_CONTINUE_COMPLETE days=" + str(last_day))
                        break

                    if target_days:
                        next_day = last_day + 1
                        end_day = min(last_day + 5, target_days)
                        continuation_instruction = (
                            f"Продолжи план строго с Дня {next_day} "
                            f"по День {end_day} включительно. "
                            f"Напиши каждый день отдельно: тема, практика "
                            f"и результат. Не повторяй предыдущие дни. "
                            f"Не заканчивай план раньше Дня {target_days}."
                        )
                    else:
                        continuation_instruction = (
                            "Продолжи предыдущий ответ непосредственно "
                            "с места остановки. Не повторяй написанное. "
                            "Если задача ещё не выполнена полностью, "
                            "продолжай содержательную часть, а не пиши "
                            "заключение."
                        )

                    continuation_messages = [
                        {
                            "role": "system",
                            "content": (
                                "Ты DAN. Предыдущий ответ был принудительно "
                                "оборван ограничением генерации. Твоя задача — "
                                "продолжить его, а не оценивать его полноту. "
                                "Сохраняй структуру и формат."
                            )
                        },
                        {
                            "role": "user",
                            "content": user_text[:1600]
                        },
                        {
                            "role": "assistant",
                            "content": answer[-2800:]
                        },
                        {
                            "role": "user",
                            "content": continuation_instruction
                        }
                    ]

                    try:
                        time.sleep(3)
                        continuation = model_request(continuation_messages)
                    except Exception as e:
                        log(
                            "AUTO_CONTINUE_ERROR part="
                            + str(continuation_index) + " " + repr(e)
                        )
                        break

                    if continuation.get("tool_calls"):
                        log("AUTO_CONTINUE_STOP unexpected_tool_call")
                        break

                    fragment = (continuation.get("content") or "").strip()
                    finish_reason = continuation.get("_dan_finish_reason")

                    if not fragment:
                        log("AUTO_CONTINUE_STOP empty_fragment")
                        break

                    answer += (
                        ("\n" if not answer.endswith("\n") else "") + fragment
                    )

                    log(
                        "AUTO_CONTINUE part=" + str(continuation_index)
                        + " finish_reason=" + str(finish_reason)
                        + " chars=" + str(len(fragment))
                    )

                    if target_days:
                        found_days = [
                            int(x) for x in re.findall(
                                r"(?i)\bдень\s+(\d{1,2})\b", answer
                            )
                        ]
                        if max(found_days, default=0) >= target_days:
                            log("AUTO_CONTINUE_COMPLETE days=" + str(max(found_days)))
                            break
                    elif finish_reason != "length":
                        break

                if target_days:
                    found_days = [
                        int(x) for x in re.findall(
                            r"(?i)\bдень\s+(\d{1,2})\b", answer
                        )
                    ]
                    last_day = max(found_days, default=0)
                    if last_day < target_days:
                        answer += (
                            "\n\n[План может быть неполным: DAN сформировал "
                            f"дни до {last_day} из {target_days}.]"
                        )
                        log(
                            "AUTO_CONTINUE_INCOMPLETE days="
                            + str(last_day) + "/" + str(target_days)
                        )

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

    # Удаляем внутренний маркер модели: он не является доказательством
    # того, что пользователь действительно сообщил устойчивый факт.
    answer = re.sub(
        r"\s*\[\[DAN_MEMORY_PROPOSAL:.*$",
        "",
        answer,
        flags=re.IGNORECASE | re.DOTALL
    ).strip()

    forbidden = (
        "пароль", "password", "токен", "token",
        "api_key", "api key", "secret key", "секретный ключ"
    )

    # Проверяем утверждения модели о сохранении. В этом участке
    # сохранение ещё не выполнялось, поэтому такие заявления ложные.
    false_save_patterns = (
        r"(?:факт|информация|это)\s+(?:успешно\s+)?"
        r"(?:сохран[её]н[аоы]?|записан[аоы]?)\s+"
        r"(?:в\s+)?(?:долговременн\w*\s+)?памят[ьи](?:\s+dan)?",
        r"(?:я\s+)?(?:сохранил|записал)\s+"
        r"(?:это|факт|информацию)?\s*в\s+памят[ьи](?:\s+dan)?",
    )
    if any(re.search(p, answer, re.IGNORECASE) for p in false_save_patterns):
        answer = re.sub(
            r"(?:факт|информация|это)\s+(?:успешно\s+)?"
            r"(?:сохран[её]н[аоы]?|записан[аоы]?)\s+"
            r"(?:в\s+)?(?:долговременн\w*\s+)?памят[ьи](?:\s+dan)?",
            "Я пока не сохранял это в память",
            answer,
            flags=re.IGNORECASE
        )
        answer = re.sub(
            r"(?:я\s+)?(?:сохранил|записал)\s+"
            r"(?:это|факт|информацию)?\s*в\s+памят[ьи](?:\s+dan)?",
            "Я пока не сохранял это в память",
            answer,
            flags=re.IGNORECASE
        )

    candidate = detect_memory_candidate(user_text)
    if candidate and not any(word in candidate.lower() for word in forbidden):
        set_pending_memory(candidate)
        if not re.search(r"сохранить|запомнить|сохранять", answer, re.I):
            answer += "\n\nСохранить это в долговременную память DAN?"
    elif candidate:
        clear_pending_memory()

    save_message("user", user_text)
    save_message("assistant", answer)
    log("CHAT_OK tools=" + str(total_calls))
    return answer
CHAT_LOCK = threading.Lock()

def chat(user_text):
    """Выполняет один полный диалог за раз."""
    with CHAT_LOCK:
        return _chat_unlocked(user_text)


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
button{background:#3979d6;color:white;border:0;border-radius:10px;padding:0 20px;font-weight:600;min-height:48px}#mic{background:#52647c;touch-action:none;user-select:none;-webkit-user-select:none}#voice-options{margin-top:9px;color:#b8c2d1;font-size:14px}#voice-options input{accent-color:#3979d6}button:disabled{opacity:.55}
small{color:#8e9bad}
#chat{scroll-behavior:smooth}
textarea:focus{outline:2px solid #3979d6;outline-offset:1px}
button{cursor:pointer}
button:focus-visible{outline:2px solid #e8eaf0;outline-offset:2px}
@media(max-width:600px){
 main{padding:10px}
 h2{margin-bottom:10px}
 #chat{height:calc(100dvh - 235px);min-height:260px;padding:10px}
 .msg{padding:10px;margin:7px 0}
 form{display:grid;grid-template-columns:1fr 1fr;gap:7px}
 textarea{grid-column:1/-1;width:100%;min-height:76px}
 form button{min-width:0;padding:0 8px;font-size:13px}
 #voice-options{padding-bottom:env(safe-area-inset-bottom)}
}
</style></head><body><main>
<h2>DAN <small>LOCAL AI</small></h2>
<div id="status">Проверка соединения...</div>
<div id="chat"></div>
<form id="form"><textarea id="input" placeholder="Напиши сообщение DAN..." required></textarea><button type="submit">Отправить</button><button type="button" id="mic">Удерживай для записи</button></form>
<div id="voice-options"><label><input id="voice-speak" type="checkbox" checked> Озвучивать ответ</label></div>
</main><script>
const chat=document.querySelector('#chat'), input=document.querySelector('#input');
function add(role,text){let d=document.createElement('div');d.className='msg '+role;d.textContent=text;chat.appendChild(d);chat.scrollTop=chat.scrollHeight}
async function health(){try{let r=await fetch('/health');let j=await r.json();document.querySelector('#status').textContent=j.model?'DAN запущен · модель доступна':'DAN запущен · модель недоступна'}catch(e){document.querySelector('#status').textContent='Нет связи'}}
health();
document.querySelector('#form').addEventListener('submit',async e=>{
e.preventDefault();let text=input.value.trim();if(!text)return;
add('user',text);input.value='';input.disabled=true;send.disabled=true;
status.textContent='DAN формирует ответ...';
try{
let r=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text})});
let j=await r.json();
add('dan',j.reply||j.error||'Пустой ответ');
if(!r.ok)status.textContent='Запрос завершился с ошибкой';
else status.textContent='Ответ получен';
}
catch(e){add('dan','Ошибка соединения с DAN: '+e);status.textContent='Ошибка соединения'}
finally{input.disabled=false;send.disabled=false;input.focus();health()}
});


const mic=document.querySelector('#mic');
const send=document.querySelector('#form button[type="submit"]');
const status=document.querySelector('#status');

let voicePressed=false;
let voiceStarting=false;
let voiceRecording=false;
let voiceFinishing=false;

async function finishVoice(){
  if(!voiceRecording || voiceFinishing)return;

  voiceFinishing=true;
  voiceRecording=false;
  status.textContent='Остановка записи и распознавание речи...';
  mic.textContent='Обработка записи...';

  try{
    const r=await fetch('/voice/stop',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        speak:document.querySelector('#voice-speak').checked
      })
    });
    const j=await r.json();

    if(j.recognized)add('user','🎙 '+j.recognized);
    if(j.reply)add('dan',j.reply);
    if(j.error)add('dan','Ошибка: '+j.error);

    if(!r.ok)status.textContent='Голосовой запрос не выполнен';
    else status.textContent='Голосовой запрос обработан';
  }catch(e){
    add('dan','Ошибка голосового режима: '+e);
    status.textContent='Ошибка голосового режима';
  }finally{
    voiceFinishing=false;
    voicePressed=false;
    voiceStarting=false;
    send.disabled=false;
    input.disabled=false;
    mic.textContent='Удерживай для записи';
    health();
  }
}

async function releaseVoice(){
  voicePressed=false;
  if(voiceRecording)await finishVoice();
}

mic.addEventListener('pointerdown',async e=>{
  e.preventDefault();

  if(voicePressed || voiceStarting || voiceRecording || voiceFinishing)return;

  voicePressed=true;
  voiceStarting=true;
  try{mic.setPointerCapture(e.pointerId)}catch(_){}

  send.disabled=true;
  input.disabled=true;
  mic.textContent='Запуск микрофона...';
  status.textContent='Подключение микрофона...';

  try{
    const r=await fetch('/voice/start',{method:'POST'});
    const j=await r.json();

    if(!r.ok)throw new Error(j.error||'Не удалось начать запись');

    voiceStarting=false;
    voiceRecording=true;
    mic.textContent='Отпусти для отправки';
    status.textContent='Идёт запись — удерживай кнопку';

    // Если кнопку отпустили до ответа сервера, сразу останавливаем запись.
    if(!voicePressed)await finishVoice();
  }catch(e){
    voiceStarting=false;
    voicePressed=false;
    send.disabled=false;
    input.disabled=false;
    mic.textContent='Удерживай для записи';
    status.textContent='Не удалось начать запись';
    add('dan','Ошибка микрофона: '+e);
    health();
  }
});

mic.addEventListener('pointerup',releaseVoice);
mic.addEventListener('pointercancel',releaseVoice);
mic.addEventListener('lostpointercapture',releaseVoice);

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
            if self.path == "/voice/start":
                start_voice_recording()
                return self.send_json({"recording": True})

            if self.path == "/voice/stop":
                size = int(self.headers.get("Content-Length", "0"))
                if size > 1000:
                    return self.send_json(
                        {"error": "Слишком большой запрос."}, 413
                    )

                payload = json.loads(self.rfile.read(size)) if size else {}
                if not isinstance(payload, dict):
                    return self.send_json({"error": "Ожидается JSON-объект."}, 400)
                speak = payload.get("speak", True)
                if type(speak) is not bool:
                    return self.send_json(
                        {"error": "Некорректная настройка озвучивания."}, 400
                    )

                recognized = stop_voice_recording().strip()
                if not recognized:
                    return self.send_json(
                        {"error": "Речь не распознана."}, 400
                    )

                answer = chat(recognized)
                if speak:
                    speak_text(answer)

                return self.send_json({
                    "recognized": recognized,
                    "reply": answer
                })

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
            if not isinstance(data, dict):
                return self.send_json({"error": "Ожидается JSON-объект."}, 400)
            message = data.get("message", "")
            if not isinstance(message, str):
                return self.send_json({"error": "Сообщение должно быть строкой."}, 400)
            message = message.strip()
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
    threading.Thread(
        target=model_idle_watcher,
        name="DAN-model-idle",
        daemon=True
    ).start()
    server.serve_forever()
