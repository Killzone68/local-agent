import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "project_state.json"


def load_state():
    with STATE_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def get_model_name():
    return load_state()["model"]["selected"]


def get_running_model():
    """Определяет модель по аргументам работающего llama-server."""
    proc_root = Path("/proc")

    try:
        for proc in proc_root.iterdir():
            if not proc.name.isdigit():
                continue

            try:
                args = (proc / "cmdline").read_bytes().decode(
                    errors="ignore"
                ).split("\0")

                if not args or "llama-server" not in args[0]:
                    continue

                for index, arg in enumerate(args):
                    if arg == "-m" and index + 1 < len(args):
                        return Path(args[index + 1]).name

                    if arg.startswith("--model="):
                        return Path(arg.split("=", 1)[1]).name

            except (OSError, PermissionError):
                continue

    except OSError:
        pass

    return None


def get_project_context():
    state = load_state()
    model = state["model"]
    server = state["llama_server"]

    selected = model["selected"]
    active = get_running_model()

    if active is None:
        active_text = "НЕ ПОДТВЕРЖДЕНА: процесс llama-server не найден"
    elif active == selected:
        active_text = active + " — совпадает с выбранной моделью"
    else:
        active_text = active + " — ВНИМАНИЕ: не совпадает с выбранной моделью"

    return (
        "\n\n=== ПОДТВЕРЖДЁННОЕ СОСТОЯНИЕ ПРОЕКТА DAN ===\n"
        "Источник конфигурации: project_state.json\n"
        f"Выбранная модель: {selected}\n"
        f"Файл модели: {model['path']}\n"
        f"Фактически запущенная модель: {active_text}\n"
        f"llama-server: {server['host']}:{server['port']}\n"
        f"Контекст: {server['context']}\n"
        f"Параллельные слоты: {server['parallel']}\n"
        f"Потоки: {server['threads']}\n"
        f"GPU layers: {server['gpu_layers']}\n"
        "ВАЖНО: наличие другой модели на диске не означает её использование.\n"
        "Не называй другую модель активной без проверки процесса.\n"
        "Не меняй модель или конфигурацию без разрешения пользователя.\n"
        "Если проверка процесса недоступна, честно сообщи об этом.\n"
        "=== КОНЕЦ СОСТОЯНИЯ ПРОЕКТА ==="
    )


def state_report():
    return get_project_context().strip()
