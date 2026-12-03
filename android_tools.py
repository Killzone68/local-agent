import json
import os
import re
import shutil
import subprocess
import time
import tempfile
import threading
from pathlib import Path


def find_command(name, fallback=None):
    found = shutil.which(name)
    if found:
        return found
    if fallback and Path(fallback).is_file():
        return fallback
    raise RuntimeError("Команда недоступна: " + name)


def run_command(command, timeout=15):
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout
    )
    output = (result.stdout + result.stderr).strip()

    if result.returncode != 0:
        raise RuntimeError(output or "Команда завершилась с ошибкой.")

    return output


def get_battery():
    command = find_command("termux-battery-status")
    output = run_command([command])
    data = json.loads(output)
    return json.dumps(data, ensure_ascii=False, indent=2)


def get_device_info():
    getprop = find_command("getprop", "/system/bin/getprop")

    properties = {
        "manufacturer": "ro.product.manufacturer",
        "model": "ro.product.model",
        "device": "ro.product.device",
        "android_version": "ro.build.version.release",
        "android_sdk": "ro.build.version.sdk",
        "one_ui": "ro.build.version.oneui",
        "build": "ro.build.display.id"
    }

    result = {}

    for key, prop in properties.items():
        try:
            result[key] = run_command([getprop, prop], 5)
        except Exception as e:
            result[key] = "Недоступно: " + str(e)

    return json.dumps(result, ensure_ascii=False, indent=2)


def get_memory():
    values = {}

    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2:
                values[parts[0].rstrip(":")] = int(parts[1]) * 1024

    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)

    result = {
        "total_bytes": total,
        "available_bytes": available,
        "used_bytes": max(0, total - available),
        "total_MB": round(total / 1048576),
        "available_MB": round(available / 1048576),
        "used_MB": round(max(0, total - available) / 1048576)
    }

    return json.dumps(result, ensure_ascii=False, indent=2)


def get_storage():
    usage = shutil.disk_usage(Path.home())

    result = {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "total_GB": round(usage.total / 1073741824, 2),
        "used_GB": round(usage.used / 1073741824, 2),
        "free_GB": round(usage.free / 1073741824, 2)
    }

    return json.dumps(result, ensure_ascii=False, indent=2)


def get_network():
    def read_json_command(name):
        try:
            command = find_command(name)
            output = run_command([command])
            return json.loads(output)
        except Exception as e:
            return {"error": str(e)}

    wifi_raw = read_json_command("termux-wifi-connectioninfo")
    mobile_raw = read_json_command("termux-telephony-deviceinfo")

    wifi_fields = (
        "ssid", "ip", "frequency_mhz", "link_speed_mbps",
        "rssi", "supplicant_state"
    )
    mobile_fields = (
        "data_enabled", "data_activity", "data_state",
        "phone_count", "phone_type", "network_operator_name",
        "network_country_iso", "network_type", "network_roaming",
        "sim_country_iso", "sim_operator_name", "sim_state"
    )

    wifi = (
        {k: wifi_raw[k] for k in wifi_fields if k in wifi_raw}
        if isinstance(wifi_raw, dict) else {"error": str(wifi_raw)}
    )
    mobile = (
        {k: mobile_raw[k] for k in mobile_fields if k in mobile_raw}
        if isinstance(mobile_raw, dict) else {"error": str(mobile_raw)}
    )

    result = {
        "mobile_network": mobile,
        "wifi": wifi
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def get_app_list():
    pm = "/system/bin/pm"

    if not Path(pm).is_file():
        pm = find_command("pm")

    output = run_command(
        [pm, "list", "packages", "--user", "0", "-3"],
        30
    )

    return [
        {"packageName": line.split(":", 1)[1].strip()}
        for line in output.splitlines()
        if line.startswith("package:")
    ]


APP_LABELS = {
    "ru.yandex.metro": "Яндекс Метро",
    "com.sec.android.app.sbrowser": "Samsung Internet",
    "ru.ozon.app.android": "Ozon",
    "ru.yandex.translate": "Яндекс Переводчик",
    "com.samsung.android.calendar": "Samsung Calendar",
    "com.samsung.android.app.reminder": "Samsung Reminder",
    "ai.perplexity.app.android": "Perplexity",
    "com.tongyi.intl": "Qwen",
    "com.jeyluta.timestampcamerafree": "Timestamp Camera",
    "ru.ozon.fintech.finance": "Ozon Банк",
    "com.adobe.reader": "Adobe Acrobat Reader",
    "ru.sberbankmobile": "СберБанк Онлайн",
    "com.github.android": "GitHub",
    "com.samsung.android.app.tips": "Советы Samsung",
    "com.samsung.android.email.provider": "Samsung Email",
    "com.realme.link": "realme Link",
    "com.adguard.android.contentblocker": "AdGuard",
    "com.harman.ble.jbllink": "JBL Headphones",
    "com.sec.android.app.music": "Samsung Music",
    "com.openai.chatgpt": "ChatGPT",
    "com.sec.android.app.voicenote": "Диктофон Samsung",
    "com.vk.vkvideo": "VK Видео",
    "com.termux": "Termux",
    "com.avito.android": "Авито",
    "com.arny.aipromptmaster": "AI Prompt Master",
    "com.rockstar.gta3": "GTA III",
    "com.supercell.clashofclans": "Clash of Clans",
    "com.samsung.android.keyscafe": "Keys Cafe",
    "com.example.lordfilm": "Lordfilm",
    "ru.zdevs.zarchiver": "ZArchiver",
    "com.vkontakte.android": "ВКонтакте",
    "com.whatsapp": "WhatsApp",
    "com.sec.android.app.popupcalculator": "Калькулятор Samsung",
    "com.google.android.apps.docs": "Google Диск",
    "com.anthropic.claude": "Claude",
    "com.sony.songpal": "Sony Sound Connect",
    "com.samsung.android.memoryguardian": "Memory Guardian",
    "com.draco.ladb": "LADB",
    "ru.yandex.yandexmaps": "Яндекс Карты",
    "bin.mt.plus": "MT Manager",
    "ru.beeline.services": "Мой Билайн",
    "com.google.android.apps.authenticator2": "Google Authenticator",
    "com.instagram.android": "Instagram",
    "com.samsung.android.gallery.assistant.app": "Galaxy Enhance-X",
    "com.BatteryPlusforGalaxy": "Battery Plus for Galaxy",
    "com.tencent.ig": "PUBG Mobile",
    "com.termux.boot": "Termux:Boot",
    "com.samsung.android.app.memory": "Samsung Device Care",
    "com.samsung.android.app.routineplus": "Modes and Routines",
    "ai.qwenlm.chat.android": "Qwen",
    "com.samsung.android.voc": "Samsung Members",
    "com.sec.android.app.clockpackage": "Часы Samsung",
    "com.termux.api": "Termux:API",
    "com.samsung.android.app.cameraassistant": "Camera Assistant",
    "com.samsung.android.app.notes": "Samsung Notes",
    "com.vk.mail": "VK Почта",
    "com.samsung.android.messaging": "Сообщения Samsung",
    "com.wildberries.ru": "Wildberries",
    "com.exteragram.messenger": "Exteragram",
    "ua.itaysonlab.vkx": "VK X",
    "com.samsung.android.soundassistant": "Sound Assistant",
    "ru.yandex.taxi": "Яндекс Go",
    "ru.fourpda.client": "4PDA",
    "ru.fns.lkfl": "Налогоплательщик",
    "com.samsung.systemui.lockstar": "LockStar",
    "com.supercell.hayday": "Hay Day",
    "com.samsung.android.game.gamehome": "Game Launcher",
    "ru.dns.shop.android": "DNS",
    "moe.shizuku.privileged.api": "Shizuku",
    "ru.vk.store": "RuStore",
    "com.samsung.android.goodlock": "Good Lock",
}

def list_apps():
    apps = get_app_list()
    result = []

    for app in apps[:150]:
        if isinstance(app, dict):
            package = app.get("packageName") or app.get("package") or ""
            original_name = app.get("appName") or app.get("label") or ""
        elif isinstance(app, str):
            package = app
            original_name = ""
        else:
            continue

        if not package:
            continue

        name = APP_LABELS.get(package) or original_name
        result.append({
            "name": name,
            "package": package,
        })

    return json.dumps({
        "count": len(apps),
        "shown": len(result),
        "apps": result
    }, ensure_ascii=False, indent=2)


def launch_app(package):
    if not isinstance(package, str):
        raise ValueError("Пакет должен быть строкой.")

    package = package.strip()

    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", package):
        raise ValueError("Некорректное имя пакета.")

    apps = get_app_list()
    installed = False

    for app in apps:
        if isinstance(app, dict):
            candidate = app.get("packageName") or app.get("package")
        else:
            candidate = app

        if candidate == package:
            installed = True
            break

    if not installed:
        raise ValueError(
            "Приложение не найдено в доступном списке установленных приложений."
        )

    monkey = find_command("monkey", "/system/bin/monkey")
    output = run_command(
        [monkey, "-p", package, "1"],
        timeout=15
    )

    return "Команда запуска отправлена для " + package + "\n" + output


SETTINGS = {
    "general": "android.settings.SETTINGS",
    "wifi": "android.settings.WIFI_SETTINGS",
    "bluetooth": "android.settings.BLUETOOTH_SETTINGS",
    "display": "android.settings.DISPLAY_SETTINGS",
    "battery": "android.settings.BATTERY_SAVER_SETTINGS",
    "apps": "android.settings.APPLICATION_SETTINGS",
    "sound": "android.settings.SOUND_SETTINGS",
    "location": "android.settings.LOCATION_SOURCE_SETTINGS",
    "security": "android.settings.SECURITY_SETTINGS",
    "about": "android.settings.DEVICE_INFO_SETTINGS"
}


def open_settings(section):
    if not isinstance(section, str):
        raise ValueError("Раздел настроек должен быть строкой.")

    action = SETTINGS.get(section.lower())

    if not action:
        raise ValueError(
            "Неизвестный раздел. Доступно: " +
            ", ".join(SETTINGS.keys())
        )

    am = find_command("am", "/system/bin/am")

    output = run_command(
        [am, "start", "-a", action],
        timeout=15
    )

    return "Запрос открытия настроек отправлен: " + section + "\n" + output


def set_brightness(level):
    """Устанавливает яркость экрана через Termux:API."""
    if level != "auto":
        if not isinstance(level, int) or isinstance(level, bool):
            raise ValueError("Яркость: целое число 0-255 или 'auto'.")
        if not 0 <= level <= 255:
            raise ValueError("Яркость: целое число 0-255 или 'auto'.")
    api = find_command("termux-brightness")
    run_command([api, str(level)], timeout=5)
    return "Яркость установлена: " + str(level)

def toggle_wifi(state):
    """Включает или выключает Wi-Fi только при строгом bool-аргументе."""
    if not isinstance(state, bool):
        raise ValueError("state должен быть true или false.")
    api = find_command("termux-wifi-enable")
    run_command([api, "true" if state else "false"], timeout=5)
    return "Wi-Fi " + ("включен" if state else "выключен") + "."


def set_volume(stream, level):
    """Громкость потока через Termux:API (0-15)."""
    allowed = ("music", "ring", "alarm", "system", "notification")
    if stream not in allowed:
        raise ValueError("Поток: " + ", ".join(allowed))
    if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 15:
        raise ValueError("Громкость: целое число 0-15.")
    api = find_command("termux-volume")
    run_command([api, stream, str(level)], timeout=5)
    return "Громкость " + stream + " = " + str(level)

def speak_text(text):
    """Озвучивает текст системным TTS (не блокируя агента)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Текст: непустая строка.")
    api = find_command("termux-tts-speak")
    subprocess.Popen([api, text.strip()])
    return "Текст передан в TTS."

def notify_user(text):
    """Показывает всплывающее уведомление Toast."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Текст: непустая строка.")
    api = find_command("termux-toast")
    run_command([api, text.strip()], timeout=5)
    return "Уведомление показано."

def listen_voice():
    """Записывает русскую речь и распознаёт её локально через whisper.cpp."""
    duration = 6

    mic = find_command("termux-microphone-record")
    ffmpeg = find_command("ffmpeg")
    whisper = find_command(
        "whisper-cli",
        str(Path.home() / "whisper.cpp/build/bin/whisper-cli")
    )
    model = Path.home() / "whisper.cpp/models/ggml-base.bin"

    if not model.is_file():
        raise RuntimeError("Не найдена модель Whisper: " + str(model))

    with tempfile.TemporaryDirectory(prefix="dan-voice-") as temp:
        audio = Path(temp) / "recording.m4a"
        wav = Path(temp) / "recording.wav"
        output_prefix = Path(temp) / "transcription"

        result = subprocess.run(
            [mic, "-f", str(audio), "-l", str(duration)],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            raise RuntimeError(
                "Не удалось включить микрофон: " +
                (result.stderr or result.stdout).strip()
            )

        time.sleep(duration + 1)

        if not audio.is_file() or audio.stat().st_size < 1000:
            raise RuntimeError("Микрофон не создал аудиозапись.")

        result = subprocess.run(
            [
                ffmpeg, "-y", "-i", str(audio),
                "-ar", "16000", "-ac", "1",
                "-c:a", "pcm_s16le", str(wav)
            ],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0 or not wav.is_file():
            raise RuntimeError("Не удалось преобразовать аудиозапись.")

        result = subprocess.run(
            [
                whisper, "-m", str(model), "-f", str(wav),
                "-l", "ru", "--prompt", "ДАН, привет. ДАН. Android, Termux, llama.cpp, Qwen.", "-t", "2", "-nt",
                "-otxt", "-of", str(output_prefix)
            ],
            capture_output=True, text=True, timeout=90
        )
        if result.returncode != 0:
            raise RuntimeError(
                "Ошибка Whisper: " + (result.stderr or result.stdout).strip()[-1000:]
            )

        text_file = Path(str(output_prefix) + ".txt")
        if not text_file.is_file():
            raise RuntimeError("Whisper не создал файл с распознанным текстом.")

        recognized = text_file.read_text(encoding="utf-8").strip()
        if not recognized:
            return "(Ничего не распознано)"

        return recognized


# Состояние ручной голосовой записи DAN.
_VOICE_SESSION_LOCK = threading.Lock()
_VOICE_SESSION = None


def start_voice_recording():
    """Начинает запись без ограничения времени."""
    global _VOICE_SESSION

    with _VOICE_SESSION_LOCK:
        if _VOICE_SESSION is not None:
            raise RuntimeError("Запись уже идёт.")

        mic = find_command("termux-microphone-record")
        temp = tempfile.TemporaryDirectory(prefix="dan-push-")
        audio = Path(temp.name) / "recording.m4a"

        try:
            result = subprocess.run(
                [mic, "-f", str(audio), "-l", "0"],
                capture_output=True, text=True, timeout=15
            )
            if result.returncode != 0:
                raise RuntimeError(
                    "Не удалось начать запись: " +
                    (result.stderr or result.stdout).strip()
                )

            _VOICE_SESSION = {
                "temp": temp,
                "audio": audio,
                "mic": mic
            }
            return "Запись началась."
        except Exception:
            temp.cleanup()
            raise


def stop_voice_recording():
    """Останавливает запись и распознаёт всю записанную речь."""
    global _VOICE_SESSION
    voice_t0 = time.perf_counter()
    voice_stop_done = None
    voice_ffmpeg_done = None
    voice_whisper_done = None

    with _VOICE_SESSION_LOCK:
        session = _VOICE_SESSION
        if session is None:
            raise RuntimeError("Сейчас запись не выполняется.")

        try:
            mic = session["mic"]
            audio = session["audio"]

            result = subprocess.run(
                [mic, "-q"],
                capture_output=True, text=True, timeout=15
            )
            if result.returncode != 0:
                raise RuntimeError(
                    "Не удалось остановить запись: " +
                    (result.stderr or result.stdout).strip()
                )

            voice_stop_done = time.perf_counter()

            # Даём Termux:API завершить запись и закрыть аудиофайл.
            time.sleep(0.5)

            if not audio.is_file() or audio.stat().st_size < 1000:
                raise RuntimeError("Запись слишком короткая или пустая.")

            ffmpeg = find_command("ffmpeg")
            whisper = find_command(
                "whisper-cli",
                str(Path.home() / "whisper.cpp/build/bin/whisper-cli")
            )
            model = Path.home() / "whisper.cpp/models/ggml-base.bin"

            if not model.is_file():
                raise RuntimeError("Не найдена модель Whisper: " + str(model))

            wav = audio.with_suffix(".wav")
            output_prefix = audio.parent / "transcription"

            result = subprocess.run(
                [
                    ffmpeg, "-y", "-i", str(audio),
                    "-ar", "16000", "-ac", "1",
                    "-c:a", "pcm_s16le", str(wav)
                ],
                capture_output=True, text=True, timeout=60
            )
            if result.returncode != 0 or not wav.is_file():
                raise RuntimeError("Не удалось преобразовать аудиозапись.")

            voice_ffmpeg_done = time.perf_counter()

            result = subprocess.run(
                [
                    whisper, "-m", str(model), "-f", str(wav),
                    "-l", "ru", "-t", "4", "-nt",
                    "-otxt", "-of", str(output_prefix)
                ],
                capture_output=True, text=True, timeout=180
            )
            if result.returncode != 0:
                raise RuntimeError(
                    "Ошибка Whisper: " +
                    (result.stderr or result.stdout).strip()[-1000:]
                )

            voice_whisper_done = time.perf_counter()

            text_file = Path(str(output_prefix) + ".txt")
            if not text_file.is_file():
                raise RuntimeError("Whisper не создал текстовый файл.")

            recognized = text_file.read_text(encoding="utf-8").strip()
            if not recognized:
                raise RuntimeError("Речь не распознана.")

            return recognized

        finally:
            try:
                now = time.perf_counter()

                def elapsed(value):
                    return (
                        f"{value - voice_t0:.2f}s"
                        if value is not None else "failed"
                    )

                report = (
                    time.strftime("%Y-%m-%d %H:%M:%S")
                    + " stop=" + elapsed(voice_stop_done)
                    + " ffmpeg=" + elapsed(voice_ffmpeg_done)
                    + " whisper=" + elapsed(voice_whisper_done)
                    + f" total={now - voice_t0:.2f}s"
                )

                with open(
                    Path.home() / "DAN/logs/voice-performance.log",
                    "a",
                    encoding="utf-8"
                ) as f:
                    f.write(report + "\n")
            except Exception:
                pass

            session["temp"].cleanup()
            _VOICE_SESSION = None


def execute(name, args):
    if not isinstance(args, dict):
        return "Ошибка: аргументы должны быть объектом."

    try:
        if name == "get_battery":
            return get_battery()

        if name == "get_device_info":
            return get_device_info()

        if name == "get_memory":
            return get_memory()

        if name == "get_storage":
            return get_storage()

        if name == "get_network":
            return get_network()

        if name == "list_apps":
            return list_apps()

        if name == "launch_app":
            return launch_app(args.get("package"))

        if name == "open_settings":
            return open_settings(args.get("section"))

        if name == "set_brightness":
            return set_brightness(args.get("level"))

        if name == "toggle_wifi":
            return toggle_wifi(args.get("state"))

        if name == "set_volume":
            return set_volume(args.get("stream"), args.get("level"))

        if name == "speak_text":
            return speak_text(args.get("text"))

        if name == "notify_user":
            return notify_user(args.get("text"))

        if name == "listen_voice":
            return listen_voice()

        return "Ошибка: неизвестный Android-инструмент."

    except Exception as e:
        return "Ошибка Android-инструмента: " + str(e)
