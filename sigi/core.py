# -*- coding: utf-8 -*-
"""Shared basics: paths, log, settings and the encrypted Claude key. Imports nothing from other sigi modules."""

import base64
import json
import logging
import logging.handlers
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

APP_NAME = "Sigi"
APP_ID = "MrSigal.JARVIS"
UPDATE_REPO = "MrSigal/jarvis"
OS = platform.system()
# before Windows 10 2004 a window can't be left out of captures: the call "works" but paints it black in them
CAN_HIDE = not hasattr(sys, "getwindowsversion") or sys.getwindowsversion().build >= 19041
FROZEN = bool(getattr(sys, "frozen", False))
HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent.parent)
BACKGROUND_START = "--background" in sys.argv


def _data_dir():
    if os.environ.get("SIGI_DATA_DIR"):                 # tests and the self-test keep away from the real settings
        path = Path(os.environ["SIGI_DATA_DIR"])
    elif FROZEN:
        path = Path(os.environ.get("APPDATA") or Path.home()) / "JARVIS"
    else:
        path = HERE / "data"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = Path(tempfile.mkdtemp(prefix="sigi-"))
    return path


def _version():
    try:
        return (HERE / "version.txt").read_text(encoding="utf-8-sig").strip() or "11.0"
    except (OSError, UnicodeError):
        return "11.0"


VERSION = _version()
DATA_DIR = _data_dir()
CONFIG_FILE = DATA_DIR / "sigi.json"
LOG_FILE = DATA_DIR / "sigi.log"


# ---------------------------------------------------------------- log
_SECRETS = re.compile(r"sk-ant-[\w\-]+|dpapi:[A-Za-z0-9+/=]+")


class _SafeFormatter(logging.Formatter):
    """Removes keys from the finished line. A traceback keeps only its places and the kind of error: the message can hold
    what he said, an address or a file name."""

    def formatException(self, ei):
        e = ei[1]
        code = getattr(e, "winerror", None) or getattr(e, "errno", None) or ""
        return f"Traceback:\n{''.join(traceback.format_tb(ei[2]))}{type(e).__name__} {code}".rstrip()

    def format(self, record):
        line = _SECRETS.sub("[key]", super().format(record))
        key = CFG.get("anthropic_api_key")
        return line.replace(key, "[key]") if key and len(key) >= 8 else line


class _LogFile(logging.handlers.RotatingFileHandler):
    def rotate(self, source, dest):
        try:
            super().rotate(source, dest)
        except OSError:                                 # Windows: a second Sigi has it open; keep appending
            pass


def _make_log():
    logger = logging.getLogger("sigi")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    handlers = []
    try:
        handlers.append(_LogFile(LOG_FILE, maxBytes=1_000_000, backupCount=1, encoding="utf-8", errors="replace"))
    except OSError:
        pass
    if sys.stdout and not FROZEN:
        handlers.append(logging.StreamHandler(sys.stdout))
    for h in handlers or [logging.NullHandler()]:
        h.setFormatter(_SafeFormatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(h)
    return logger


CFG = {}                                                # one shared dict, always changed in place
log = _make_log()


# ---------------------------------------------------------------- helpers
def no_window():
    """creationflags for subprocess: no console window flashes on Windows."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def hebrew_only(text):
    """The text if it is Hebrew (English names inside are fine), else None: other languages, noise."""
    text = (text or "").strip()
    hebrew = len(re.findall(r"[\u05d0-\u05ea]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if hebrew < 2 or hebrew * 4 < latin or re.search(r"[\u0400-\u04ff\u0600-\u06ff]", text):
        return None
    return text


# ---------------------------------------------------------------- key encryption
def _dpapi(data, protect):
    """Windows DPAPI: only the same Windows user on the same PC can decrypt."""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    ptr = ctypes.POINTER(BLOB)
    crypt32 = ctypes.WinDLL("crypt32")                  # private handles: argtypes don't leak to other modules
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ptr]
    fn.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(data, len(data))
    inp, out = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), BLOB()
    if not fn(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect_secret(value):
    """Encrypted form for the disk. "" when Windows can't encrypt: a plain key is never written there."""
    if OS != "Windows" or not value or value.startswith("dpapi:"):
        return value
    try:
        return "dpapi:" + base64.b64encode(_dpapi(value.encode("utf-8"), True)).decode("ascii")
    except Exception as e:
        log.error("could not encrypt the key, it is not saved: %s", type(e).__name__)
        return ""


def unprotect_secret(value):
    if not isinstance(value, str) or not value.startswith("dpapi:"):
        return value
    try:
        return _dpapi(base64.b64decode(value[6:]), False).decode("utf-8")
    except Exception as e:
        log.error("could not decrypt the saved key (different Windows user?): %s", type(e).__name__)
        return ""


# ---------------------------------------------------------------- settings
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6")
VOICES = ("he-IL-AvriNeural", "he-IL-HilaNeural")
DEFAULTS = {
    "anthropic_api_key": "",
    "model": MODELS[0],
    "daily_cap": 1.0,               # USD per day
    "voice": VOICES[0],
    "speak": True,
    "wake_threshold": 0.6,          # lower = wakes more easily
    "hotkey": "ctrl+alt+space",     # "" = off
    "only_my_voice": False,
    "start_with_windows": True,
    "pause_seconds": 0.9,           # silence that ends a sentence
    "follow_up_seconds": 8.0,       # keeps listening after an answer
}
_CHOICES = {"model": MODELS, "voice": VOICES}
_RANGES = {"daily_cap": (0.05, 100.0), "wake_threshold": (0.2, 0.95), "pause_seconds": (0.4, 3.5),
           "follow_up_seconds": (0.0, 30.0)}
_HOTKEY = re.compile(r"((ctrl|alt|shift|win)\+)+([a-z0-9]|f([1-9]|1[0-9]|2[0-4])|space)")
_lock = threading.RLock()
_blob = ("", "")                    # (plain key, its encrypted form on disk)


def clean_value(name, value):
    """The value in its right type and range, or None if it makes no sense for this setting."""
    default = DEFAULTS.get(name)
    if name in _CHOICES:
        return value if value in _CHOICES[name] else None
    if name in _RANGES:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        try:
            number = float(value)
        except (ValueError, OverflowError):
            return None
        low, high = _RANGES[name]
        return min(high, max(low, number)) if math.isfinite(number) else None
    if isinstance(default, bool):
        return bool(value) if isinstance(value, (bool, int)) and value in (0, 1) else None
    if not isinstance(value, str):
        return None
    if name == "hotkey":
        value = re.sub(r"\s+", "", value.lower())
        return value if not value or _HOTKEY.fullmatch(value) else None
    if name == "anthropic_api_key":
        value = re.sub(r"[\s\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", value)   # copy-paste leftovers
        return value if re.fullmatch(r"[!-~]{0,400}", value) else None
    return None


def clean_config(data):
    """Only the known settings of `data` that hold sensible values."""
    if not isinstance(data, dict):
        return {}
    pairs = ((k, clean_value(k, data[k])) for k in DEFAULTS if k in data)
    return {k: v for k, v in pairs if v is not None}


def _read_json(path):
    """dict; None if missing or damaged. OSError when the file is there but can't be read right now."""
    for attempt in range(4):
        try:
            data = json.loads(path.read_bytes().decode("utf-8-sig"))
            return data if isinstance(data, dict) else None
        except FileNotFoundError:
            return None
        except (ValueError, RecursionError):            # bad JSON or bad UTF-8
            log.error("%s is damaged", path.name)
            return None
        except OSError:                                 # antivirus / backup holds it for a moment
            if attempt == 3:
                raise
            time.sleep(0.1)


def _open_key(data):
    """Decrypt the key inside `data`; one that can't be decrypted now stays on disk as it is."""
    global _blob
    raw = data.get("anthropic_api_key")
    if isinstance(raw, str) and raw.startswith("dpapi:"):
        data["anthropic_api_key"] = unprotect_secret(raw)
        _blob = (data["anthropic_api_key"], raw)


def _import_old():
    """First run: take only these settings from the old program. Its files are never changed."""
    old = _read_json(DATA_DIR / "config.json")
    if old is None and not FROZEN and not os.environ.get("SIGI_DATA_DIR"):
        old = _read_json(HERE / "config.json")          # run from source, the old one kept it next to the code
    if not old:
        return {}
    new = {"anthropic_api_key": old.get("anthropic_api_key"),
           "daily_cap": old.get("daily_cap", old.get("daily_limit_usd")),
           "start_with_windows": old.get("start_with_windows")}
    if old.get("_sigi_v100"):                           # before v10: another wake model and an imposed voice
        new.update(voice=old.get("voice"), wake_threshold=old.get("wake_threshold"))
    log.info("settings imported from the old version")
    return new


def _fill(values):
    """Replace CFG's contents without a moment in which another thread misses a key."""
    CFG.update(values)
    for name in [k for k in CFG if k not in values]:
        CFG.pop(name, None)


def load_config():
    """Fill CFG from sigi.json (or once from the old config.json). Never raises."""
    global _blob
    with _lock:
        _blob = ("", "")
        data, keep_file = {}, False
        try:
            existed = CONFIG_FILE.exists()
            data = _read_json(CONFIG_FILE)
            if data is None:
                if existed:
                    os.replace(CONFIG_FILE, CONFIG_FILE.with_suffix(".bad"))
                data = _import_old()
        except OSError as e:
            log.error("settings can't be read now, using defaults: %s", type(e).__name__)
            data, keep_file = data or {}, True
        _open_key(data)
        _fill({**DEFAULTS, **clean_config(data)})
        if not keep_file:
            save_config()
        return CFG


def save_config():
    """Write CFG to sigi.json in one step (a crash leaves the previous file whole). True if saved."""
    global _blob
    with _lock:
        good = {**DEFAULTS, **clean_config(CFG)}
        _fill(good)
        key = good["anthropic_api_key"]
        if key != _blob[0]:
            _blob = (key, protect_secret(key))
        data = {**good, "anthropic_api_key": _blob[1]}
        if key and not _blob[1]:
            _blob = ("", "")                            # encryption failed: try again on the next save
        tmp = CONFIG_FILE.with_name(f"sigi.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp, CONFIG_FILE)
                    break
                except PermissionError:                 # Windows: someone is reading the file right now
                    if attempt == 4:
                        raise
                    time.sleep(0.05)
            return bool(data["anthropic_api_key"]) or not key
        except OSError as e:
            log.error("settings not saved: %s", type(e).__name__)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False


load_config()
