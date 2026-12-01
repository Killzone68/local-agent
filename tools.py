import os
import sys
import shlex
import sqlite3
import subprocess
from pathlib import Path

ROOT = Path.home() / "DAN"
WORKSPACE = ROOT / "workspace"
DB = ROOT / "data" / "dan.db"
WORKSPACE.mkdir(parents=True, exist_ok=True)

def audit(command, status, detail=""):
    try:
        with sqlite3.connect(DB, timeout=10) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS tool_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                command TEXT,
                status TEXT,
                detail TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""")
            c.execute(
                "INSERT INTO tool_log(command,status,detail) VALUES(?,?,?)",
                (command[:300], status, detail[:1000])
            )
    except Exception:
        pass

def safe_path(value="."):
    p = Path(value)
    if p.is_absolute():
        raise ValueError("Разрешены только относительные пути.")
    target = (WORKSPACE / p).resolve()
    target.relative_to(WORKSPACE.resolve())
    return target

def tools_help():
    return """DAN TOOL ENGINE

Файлы:
  /file list [папка]
  /file read путь
  /file write путь :: текст

Shell:
  /shell pwd
  /shell date
  /shell whoami
  /shell uname
  /shell ls [путь]
  /shell python-version
  /shell git-version

Python:
  /python run файл.py

Git:
  /git status
  /git log
  /git diff
  /git branch

Рабочая папка: ~/DAN/workspace

Ограничения:
- Файловые операции разрешены только внутри workspace.
- Shell принимает только перечисленные команды.
- Python запускает явно указанный скрипт из workspace.
- Изменения Git и произвольные системные команды пока не разрешены."""

def handle_tool_command(text):
    text = text.strip()

    if text == "/tools":
        return tools_help()

    if text.startswith("/file "):
        try:
            args = text[6:].strip()

            if args.startswith("list"):
                value = args[4:].strip() or "."
                path = safe_path(value)
                if not path.is_dir():
                    raise ValueError("Это не папка.")
                items = sorted(path.iterdir(), key=lambda x: (not x.is_dir(), x.name))
                result = "\n".join(
                    ("[DIR] " if x.is_dir() else "[FILE] ") + x.name
                    for x in items[:100]
                ) or "Папка пуста."
                audit(text, "OK", "list")
                return result

            if args.startswith("read "):
                path = safe_path(args[5:].strip())
                if not path.is_file():
                    raise ValueError("Файл не найден.")
                if path.stat().st_size > 20000:
                    raise ValueError("Файл больше 20 КБ. Чтение ограничено.")
                result = path.read_text(encoding="utf-8")
                audit(text, "OK", "read " + str(path.relative_to(WORKSPACE)))
                return result or "(Файл пуст.)"

            if args.startswith("create "):
                spec = args[7:]
                filename, sep, content = spec.partition(" :: ")
                if not sep:
                    raise ValueError("Формат: /file create файл :: содержимое")
                path = safe_path(filename.strip())
                if len(content.encode("utf-8")) > 100000:
                    raise ValueError("Максимальный размер записи — 100 КБ.")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8") as f:
                    f.write(content)
                audit(text, "OK", "create " + str(path.relative_to(WORKSPACE)))
                return "Новый файл создан: " + str(path.relative_to(WORKSPACE))

            if args.startswith("write "):
                spec = args[6:]
                filename, sep, content = spec.partition(" :: ")
                if not sep:
                    raise ValueError("Формат: /file write файл :: содержимое")
                path = safe_path(filename.strip())
                if len(content.encode("utf-8")) > 100000:
                    raise ValueError("Максимальный размер записи — 100 КБ.")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                audit(text, "OK", "write " + str(path.relative_to(WORKSPACE)))
                return "Файл сохранён: " + str(path.relative_to(WORKSPACE))

            raise ValueError("Неизвестная операция. Команда /tools показывает справку.")
        except Exception as e:
            audit(text, "ERROR", str(e))
            return "Ошибка файлового инструмента: " + str(e)

    if text.startswith("/shell "):
        try:
            args = shlex.split(text[7:])
            if not args:
                raise ValueError("Укажи команду.")

            name = args[0]
            allowed = {
                "pwd": ["pwd"],
                "date": ["date"],
                "whoami": ["whoami"],
                "uname": ["uname", "-a"],
                "python-version": [sys.executable, "--version"],
                "git-version": ["git", "--version"]
            }

            if name == "ls":
                if len(args) > 2:
                    raise ValueError("Формат: /shell ls [папка]")
                path = safe_path(args[1] if len(args) == 2 else ".")
                cmd = ["ls", "-la", str(path)]
            elif name in allowed and len(args) == 1:
                cmd = allowed[name]
            else:
                raise ValueError("Команда не входит в разрешённый список.")

            result = subprocess.run(
                cmd, cwd=str(WORKSPACE),
                capture_output=True, text=True, timeout=10
            )
            output = (result.stdout + result.stderr).strip() or "(Нет вывода)"
            audit(text, "OK" if result.returncode == 0 else "ERROR", output[:1000])
            return output[:8000]
        except Exception as e:
            audit(text, "ERROR", str(e))
            return "Ошибка Shell: " + str(e)

    if text.startswith("/python run "):
        try:
            path = safe_path(text[len("/python run "):].strip())
            if path.suffix != ".py" or not path.is_file():
                raise ValueError("Укажи существующий .py файл в workspace.")

            result = subprocess.run(
                [sys.executable, str(path)],
                cwd=str(WORKSPACE),
                capture_output=True,
                text=True,
                timeout=20
            )
            output = (result.stdout + result.stderr).strip() or "(Нет вывода)"
            audit(text, "OK" if result.returncode == 0 else "ERROR", output[:1000])
            return "Код завершён, exit code: " + str(result.returncode) + "\n" + output[:8000]
        except subprocess.TimeoutExpired:
            audit(text, "TIMEOUT", "20 seconds")
            return "Выполнение остановлено: превышен лимит 20 секунд."
        except Exception as e:
            audit(text, "ERROR", str(e))
            return "Ошибка Python: " + str(e)

    if text.startswith("/git "):
        try:
            operation = text[5:].strip()
            commands = {
                "status": ["git", "status", "--short", "--branch"],
                "log": ["git", "log", "-5", "--oneline"],
                "diff": ["git", "diff", "--stat"],
                "branch": ["git", "branch", "--show-current"]
            }
            if operation not in commands:
                raise ValueError("Разрешены: status, log, diff, branch.")
            if not (WORKSPACE / ".git").exists():
                raise ValueError("В ~/DAN/workspace пока нет Git-репозитория.")
            result = subprocess.run(
                commands[operation], cwd=str(WORKSPACE),
                capture_output=True, text=True, timeout=10
            )
            output = (result.stdout + result.stderr).strip() or "(Нет вывода)"
            audit(text, "OK" if result.returncode == 0 else "ERROR", output[:1000])
            return output[:8000]
        except Exception as e:
            audit(text, "ERROR", str(e))
            return "Ошибка Git: " + str(e)

    return None
