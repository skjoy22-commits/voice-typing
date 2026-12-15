# -*- coding: utf-8 -*-
"""
ভয়েস টাইপিং — Voice Typing for Windows
=========================================
কথা বলুন, যেকোনো অ্যাপ / ব্রাউজারের লেখার জায়গায় লেখা হয়ে যাবে (বাংলা + ইংরেজি)।

  1. Click any text box (Gmail, Google Docs, Word, browser, any app)
  2. Press the hotkey (default Ctrl+Alt+Space) and speak
  3. Pause ~2s (auto-stop) or press the hotkey again -> text is typed there

Hotkeys (Settings window or config.json):
  Ctrl+Alt+Space  start / stop listening
  Ctrl+Alt+B      cycle language: Auto -> Bangla -> English
  Esc             cancel current recording
  F9              push-to-talk: HOLD to record, release to type

Extras:
  - system tray icon (left click = mic toggle, right click = menu)
  - Settings window (right click -> সেটিংস…) — no JSON editing needed
  - single instance, auto-stop on silence, Windows startup option

Speech engines: Sarvam AI (default) / Groq Whisper / OpenAI / Google free / local Whisper.
Output modes:   simulated typing (Unicode SendInput) or clipboard paste.

Run:  start_voice_typer.bat   (or .venv\\Scripts\\pythonw.exe voice_typer.py)
CLI:  voice_typer.py --check      diagnostics
      voice_typer.py --mic-test   4-second microphone level test
"""

import ctypes
import io
import json
import logging
import logging.handlers
import os
import queue
import shutil
import socket
import sys
import threading
import time
from ctypes import wintypes as wt

import numpy as np
import requests
import sounddevice as sd
import soundfile as sf
from pynput import keyboard as _pkey

try:                                   # the capsule is drawn by Pillow
    from ui_layer import LayeredSurface
    from ui_pill import (MENU_HIT as PILL_MENU_HIT, MIC_HIT as PILL_MIC_HIT,
                         PAD as PILL_PAD, WIN_H as PILL_H, WIN_W as PILL_W,
                         render as render_pill, state_color as pill_state_color)
    HAS_PILL = True
except Exception:                      # pragma: no cover - fallback path
    HAS_PILL = False

try:                                   # system tray icon (optional)
    import pystray
    from pystray import MenuItem as _TrayItem, Menu as _TrayMenu
    from PIL import Image as _PILImage
    HAS_TRAY = True
except Exception:                      # pragma: no cover - fallback path
    HAS_TRAY = False

APP_NAME = "Voice Typing"
APP_TITLE = "ভয়েস টাইপিং • Voice Typing"
APP_VERSION = "1.1.0"
# When frozen (PyInstaller), __file__ points inside _internal — the config,
# log and pid files must live next to the installed exe instead.
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
PID_PATH = os.path.join(APP_DIR, "app.pid")
LOG_PATH = os.path.join(APP_DIR, "voice_typer.log")
SINGLE_INSTANCE_PORT = 59777

SAMPLE_RATE = 16000
BLOCK_FRAMES = 800          # 50 ms per callback
CAL_FRAMES = 8              # 400 ms initial noise calibration

# Public Chromium key used by the free Google Web Speech endpoint
# (same one used by countless open-source speech tools; unofficial but works).
GOOGLE_FREE_KEY = "AIzaSyBOti4mM-6x9WDnZIjIeyEU21OpBXqWbgw"

DEFAULT_CONFIG = {
    "engine": "auto",                  # auto | sarvam | groq | openai | google_free | local
    "sarvam_api_key": "",
    "sarvam_model": "saarika:v2.5",
    "groq_api_key": "",
    "groq_model": "whisper-large-v3",
    "openai_api_key": "",
    "openai_model": "gpt-4o-mini-transcribe",
    "local_model": "small",            # faster-whisper model size
    "google_lang_bn": "bn-BD",
    "language_mode": "auto",           # auto | bn | en
    "hotkey_toggle": "<ctrl>+<alt>+<space>",
    "hotkey_language": "<ctrl>+<alt>+b",
    "hotkey_cancel": "<esc>",
    "hotkey_ptt": "<f9>",              # hold to talk; empty = off
    "output_mode": "paste",            # paste | type  (paste is the most reliable)
    "auto_stop": True,                 # stop automatically after silence
    "auto_stop_silence_ms": 2000,
    "max_record_seconds": 120,
    "input_device": None,              # null = system default mic (or name substring)
    "beep": True,
    "ui_language": "bn",               # bn | en
    "ui_font": "Nirmala UI",
    "window_pos": None,
}

TEXTS = {
    "bn": {
        "app": "ভয়েস টাইপিং",
        "ready": "প্রস্তুত — যেখানে লিখবেন সেখানে ক্লিক করে হটকি চাপুন",
        "listening": "শুনছি… বলুন",
        "converting": "লেখায় রূপান্তর হচ্ছে…",
        "typing": "লিখছি…",
        "cancelled": "বাতিল করা হলো",
        "no_speech": "কোনো কথা শোনা যায়নি",
        "not_understood": "পরিষ্কার বোঝা যায়নি — আবার বলুন",
        "net_error": "ইন্টারনেট সমস্যা — সংযোগ দেখে আবার চেষ্টা করুন",
        "key_error": "API key ঠিক নেই — config.json / README দেখুন",
        "sarvam_out": "Sarvam এখন কাজ করছে না — এখন Groq-এ চলছে (বাংলা একটু কম নির্ভুল হতে পারে)",
        "google_dead": "Google ফ্রি ইঞ্জিন বন্ধ — ফ্রি Groq key নিয়ে config.json এ groq_api_key এ বসান (README)",
        "no_keys": "কোনো API key নেই — ডান-ক্লিক → API key… থেকে বসান",
        "eng_auto": "অটো (সেরা)",
        "eng_google": "Google (free) — বন্ধ",
        "key_missing": "এই ইঞ্জিনের key নেই — ডান-ক্লিক → API key…",
        "engine_set": "ইঞ্জিন বদলানো হয়েছে",
        "menu_key": "API key…",
        "ask_key": "{k} API key পেস্ট করুন",
        "key_saved": "key সেভ হয়েছে",
        "key_bad": "key খালি রাখা হয়েছে",
        "engine_error": "স্পিচ ইঞ্জিনে সমস্যা — অন্য ইঞ্জিনে চেষ্টা করুন",
        "mic_error": "মাইক্রোফোন খোলা যায়নি — মাইক ও Windows অনুমতি দেখুন",
        "mic_silent": "মাইকে শব্দ আসছে না — মিউট/আনপ্লাগ দেখুন, অথবা ভিন্ন মাইক দিন (Settings → Sound)",
        "lang_auto": "ভাষা: অটো",
        "lang_bn": "ভাষা: বাংলা",
        "lang_en": "ভাষা: English",
        "menu_lang": "ভাষা",
        "menu_output": "আউটপুট",
        "out_type": "টাইপ করে",
        "out_paste": "ক্লিপবোর্ড পেস্ট",
        "menu_engine": "ইঞ্জিন",
        "exit": "বন্ধ করুন",
        "menu_settings": "সেটিংস…",
        "tray_mic": "মাইক চালু/বন্ধ",
        "s_title": "সেটিংস",
        "s_engine": "ইঞ্জিন",
        "s_lang": "ভাষা",
        "s_output": "আউটপুট",
        "s_mic": "মাইক্রোফোন",
        "s_mic_auto": "অটো (সেরা মাইক)",
        "s_autostop": "নিজে থেমে যাবে (নীরবতায়)",
        "s_silence": "নীরবতা (মি.সে.)",
        "s_beep": "শুরু/শেষে বিপ",
        "s_hotkeys": "হটকি",
        "hk_toggle": "চালু / বন্ধ",
        "hk_ptt": "পুশ-টু-টক (ধরে রাখুন)",
        "hk_lang": "ভাষা বদল",
        "hk_cancel": "রেকর্ডিং বাতিল",
        "hk_change": "বদলান…",
        "hk_clear": "মুছুন",
        "hk_empty": "বন্ধ",
        "hk_capture": "নতুন হটকি চাপুন…",
        "hk_hint": "Esc = বাতিল · শুধু মডিফায়ার নয়, একটা সাধারণ কি সহ চাপুন",
        "hk_bad": "এই হটকি বোঝা যায়নি — আবার চেষ্টা করুন",
        "s_startup": "Windows চালু হলে অটো-স্টার্ট",
        "s_save": "সেভ",
        "s_cancelbtn": "বাদ দিন",
        "s_saved": "সেটিংস সেভ হয়েছে",
        "s_hotkey_fail": "হটকি বসানো গেল না — voice_typer.log দেখুন",
        "already_running": "ভয়েস টাইপিং আগে থেকেই চালু আছে (নিচে ডান কোণের ছোট উইন্ডোটি দেখুন)।",
        "hotkey_error": "হটকি চালু করা যায়নি — voice_typer.log দেখুন",
    },
    "en": {
        "app": "Voice Typing",
        "ready": "READY — click where you want to type, then press the hotkey",
        "listening": "LISTENING… speak now",
        "converting": "Converting to text…",
        "typing": "TYPING…",
        "cancelled": "Cancelled",
        "no_speech": "No speech detected",
        "not_understood": "Could not understand — try again",
        "net_error": "Network problem — check your internet connection",
        "key_error": "API key invalid — see config.json / README",
        "sarvam_out": "Sarvam is not responding — now using Groq (Bengali may be less accurate)",
        "google_dead": "Google free engine is offline — get a free Groq key and put it in groq_api_key (see README)",
        "no_keys": "No API key set — right-click → API key… to add one",
        "eng_auto": "Auto (best)",
        "eng_google": "Google (free) — off",
        "key_missing": "No key for this engine — right-click → API key…",
        "engine_set": "Engine changed",
        "menu_key": "API key…",
        "ask_key": "Paste the {k} API key",
        "key_saved": "key saved",
        "key_bad": "key left empty",
        "engine_error": "Speech engine problem — try another engine",
        "mic_error": "Microphone could not be opened — check mic & Windows permission",
        "mic_silent": "No sound from the mic — check mute/unplug, or try another mic (Settings → Sound)",
        "lang_auto": "Language: Auto",
        "lang_bn": "Language: Bangla",
        "lang_en": "Language: English",
        "menu_lang": "Language",
        "menu_output": "Output",
        "out_type": "Simulated typing",
        "out_paste": "Clipboard paste",
        "menu_engine": "Engine",
        "exit": "Exit",
        "menu_settings": "Settings…",
        "tray_mic": "Microphone on/off",
        "s_title": "Settings",
        "s_engine": "Engine",
        "s_lang": "Language",
        "s_output": "Output",
        "s_mic": "Microphone",
        "s_mic_auto": "Auto (best mic)",
        "s_autostop": "Stop by itself on silence",
        "s_silence": "Silence (ms)",
        "s_beep": "Beep on start/finish",
        "s_hotkeys": "Hotkeys",
        "hk_toggle": "Start / stop",
        "hk_ptt": "Push-to-talk (hold)",
        "hk_lang": "Switch language",
        "hk_cancel": "Cancel recording",
        "hk_change": "Change…",
        "hk_clear": "Clear",
        "hk_empty": "Off",
        "hk_capture": "Press the new hotkey…",
        "hk_hint": "Esc = cancel · include one normal key, not just a modifier",
        "hk_bad": "Could not read that hotkey — try again",
        "s_startup": "Start automatically with Windows",
        "s_save": "Save",
        "s_cancelbtn": "Cancel",
        "s_saved": "Settings saved",
        "s_hotkey_fail": "Hotkey setup failed — see voice_typer.log",
        "already_running": "Voice Typing is already running (see the small window at the bottom-right).",
        "hotkey_error": "Hotkey setup failed — see voice_typer.log",
    },
}


# ----------------------------------------------------------------------------
# Logging + config
# ----------------------------------------------------------------------------

def setup_logging():
    try:
        h = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=200_000, backupCount=1, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[h],
                            format="%(asctime)s %(levelname)s %(message)s")
    except Exception:
        pass


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            cfg.update(user)
    except FileNotFoundError:
        save_config(cfg)
    except Exception as e:
        logging.warning("config load failed: %s", e)
    return cfg


def save_config(cfg: dict):
    """Write config.json atomically and keep the previous copy as .bak.

    A half-written config used to be able to wipe API keys; now the old file
    is copied to config.json.bak before it is replaced.
    """
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        if os.path.exists(CONFIG_PATH):
            try:
                shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
            except Exception:
                pass
        os.replace(tmp, CONFIG_PATH)
    except Exception as e:
        logging.warning("config save failed: %s", e)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def T_(cfg) -> dict:
    return TEXTS.get(cfg.get("ui_language"), TEXTS["bn"])


def _resource_path(name: str) -> str:
    """Path of a bundled file (icon etc.) — works frozen and from source."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return os.path.join(APP_DIR, name)


# -- Windows "start with Windows" (HKCU, no admin needed) ---------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "VoiceTyper"


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.join(APP_DIR, "voice_typer.exe")}"'
    pyw = os.path.join(APP_DIR, ".venv", "Scripts", "pythonw.exe")
    script = os.path.join(APP_DIR, "voice_typer.py")
    if os.path.isfile(pyw):
        return f'"{pyw}" "{script}"'
    return f'"{sys.executable}" "{script}"'


def _startup_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
        return True
    except Exception:
        return False


def _set_startup(on: bool):
    import winreg
    try:
        if on:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, _startup_command())
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_NAME)
        return True
    except FileNotFoundError:
        return not on
    except Exception:
        logging.exception("startup registry failed")
        return False


# ----------------------------------------------------------------------------
# Windows input layer — typing + clipboard (ctypes, no extra deps)
# ----------------------------------------------------------------------------

ULONG_PTR = ctypes.c_size_t
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_RETURN = 0x0D
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG),
                ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


# Private DLL handles: setting argtypes on the shared ctypes.windll instance
# would break other libraries (pynput uses SendInput too), so use fresh copies.
_user32 = ctypes.WinDLL("user32")
_kernel32 = ctypes.WinDLL("kernel32")

_user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_user32.SendInput.restype = wt.UINT
_user32.OpenClipboard.argtypes = (wt.HWND,)
_user32.OpenClipboard.restype = wt.BOOL
_user32.CloseClipboard.restype = wt.BOOL
_user32.EmptyClipboard.restype = wt.BOOL
_user32.IsClipboardFormatAvailable.argtypes = (wt.UINT,)
_user32.IsClipboardFormatAvailable.restype = wt.BOOL
_user32.GetClipboardData.argtypes = (wt.UINT,)
_user32.GetClipboardData.restype = ctypes.c_void_p
_user32.SetClipboardData.argtypes = (wt.UINT, ctypes.c_void_p)
_user32.SetClipboardData.restype = ctypes.c_void_p
_kernel32.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
_kernel32.GlobalAlloc.restype = ctypes.c_void_p
_kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
_kernel32.GlobalUnlock.restype = wt.BOOL
_kernel32.GlobalSize.argtypes = (ctypes.c_void_p,)
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalFree.argtypes = (ctypes.c_void_p,)
_kernel32.GlobalFree.restype = ctypes.c_void_p


def _kbd_input(scan: int, flags: int, vk: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0)
    return inp


_kb = _pkey.Controller()


def type_unicode(text: str, char_delay: float = 0.0015) -> None:
    """Type text into the currently focused window via Unicode SendInput events.

    Sends ONE character (down+up) per SendInput call with a tiny gap —
    batched unicode events get mangled by some editors (e.g. Win11 Notepad).
    """
    for ch in text:
        if ch == "\r":
            continue
        events = []
        if ch == "\n":
            events.append(_kbd_input(VK_RETURN, 0, vk=VK_RETURN))
            events.append(_kbd_input(VK_RETURN, KEYEVENTF_KEYUP, vk=VK_RETURN))
        else:
            cp = ord(ch)
            if cp > 0xFFFF:  # surrogate pair (emoji etc.)
                cp -= 0x10000
                for s, up in ((0xD800 + (cp >> 10), False),
                              (0xD800 + (cp >> 10), True),
                              (0xDC00 + (cp & 0x3FF), False),
                              (0xDC00 + (cp & 0x3FF), True)):
                    events.append(_kbd_input(
                        s, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)))
            else:
                events.append(_kbd_input(cp, KEYEVENTF_UNICODE))
                events.append(_kbd_input(cp, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        if not events:
            continue
        arr = (INPUT * len(events))(*events)
        sent = _user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
        if sent != len(events):
            logging.warning("SendInput delivered %s/%s events", sent, len(events))
        if char_delay > 0:
            time.sleep(char_delay)


def clipboard_get_text():
    """Return the current clipboard text, or None if unavailable."""
    if not _user32.OpenClipboard(None):
        return None
    try:
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        ptr = _kernel32.GlobalLock(h)
        if not ptr:
            return None
        try:
            raw = ctypes.string_at(ptr, _kernel32.GlobalSize(h))
            return raw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def clipboard_set_text(text: str) -> bool:
    if not _user32.OpenClipboard(None):
        return False
    try:
        _user32.EmptyClipboard()
        buf = ctypes.create_unicode_buffer(text)
        nbytes = ctypes.sizeof(buf)
        h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, nbytes)
        if not h:
            return False
        ptr = _kernel32.GlobalLock(h)
        if not ptr:
            return False
        ctypes.memmove(ptr, buf, nbytes)
        _kernel32.GlobalUnlock(h)
        if not _user32.SetClipboardData(CF_UNICODETEXT, h):
            _kernel32.GlobalFree(h)
            return False
        return True
    finally:
        _user32.CloseClipboard()


def _press_ctrl_v():
    with _kb.pressed(_pkey.Key.ctrl):
        _kb.tap("v")


def output_text(text: str, mode: str = "type") -> None:
    """Write `text` wherever the user's cursor currently is."""
    if mode == "paste":
        old = clipboard_get_text()
        clipboard_set_text(text)
        time.sleep(0.06)
        _press_ctrl_v()
        time.sleep(0.40)
        if old is not None:           # restore previous clipboard content
            clipboard_set_text(old)
    else:
        type_unicode(text)


# ----------------------------------------------------------------------------
# Audio helpers
# ----------------------------------------------------------------------------

def _resample(x: np.ndarray, sr_from: int, sr_to: int) -> np.ndarray:
    if sr_from == sr_to or len(x) == 0:
        return x.astype(np.float32)
    n = max(1, int(round(len(x) * sr_to / sr_from)))
    idx = np.arange(n, dtype=np.float64) * (sr_from / sr_to)
    return np.interp(idx, np.arange(len(x), dtype=np.float64),
                     x.astype(np.float64)).astype(np.float32)


def to_flac(pcm: np.ndarray, sr: int):
    if sr != SAMPLE_RATE:
        pcm, sr = _resample(pcm, sr, SAMPLE_RATE), SAMPLE_RATE
    buf = io.BytesIO()
    sf.write(buf, pcm.astype(np.float32), sr, format="FLAC", subtype="PCM_16")
    return buf.getvalue(), sr


def to_wav(pcm: np.ndarray, sr: int):
    buf = io.BytesIO()
    sf.write(buf, pcm.astype(np.float32), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue(), sr


def _normalize(x: np.ndarray, target: float = 0.25) -> np.ndarray:
    """Peak-normalize quiet mic audio so the ASR engine gets a healthy level."""
    if len(x) == 0:
        return x
    peak = float(np.max(np.abs(x)))
    if 0.001 < peak < target:
        return x * (target / peak)
    if peak > 0.98:
        return x * (0.95 / peak)
    return x


# Sarvam's realtime speech-to-text endpoint rejects audio longer than 30 s;
# keep a safety margin when splitting recordings.
SARVAM_MAX_SEC = 28.0


def _split_audio(pcm: np.ndarray, sr: int, max_sec: float):
    """Split pcm into chunks of at most max_sec seconds, cutting at quiet
    (silence-like) points so words are not chopped mid-syllable."""
    n_max = int(max_sec * sr)
    if len(pcm) <= n_max:
        return [pcm]
    chunks = []
    pos = 0
    frame = int(0.15 * sr)                     # 150 ms energy frames
    while pos < len(pcm):
        end = min(pos + n_max, len(pcm))
        if end < len(pcm):                     # not the last chunk -> find a quiet cut
            lo = max(pos + int(2.0 * sr), end - int(6.0 * sr))
            best_i, best_rms = lo, None
            for i in range(lo, end - frame, frame):
                r = float(np.sqrt(np.mean(pcm[i:i + frame] ** 2)))
                if best_rms is None or r < best_rms:
                    best_rms, best_i = r, i
            if best_rms is not None and best_rms < 0.015:
                end = best_i + frame
        if end <= pos:                         # safety: never stall
            end = min(pos + n_max, len(pcm))
        if end - pos > frame:
            chunks.append(pcm[pos:end])
        pos = end
    return [c for c in chunks if len(c) >= int(0.3 * sr)]


def _has_bengali(s: str) -> bool:
    return any("\u0980" <= c <= "\u09FF" for c in s)


# ----------------------------------------------------------------------------
# Speech-to-text engines
# ----------------------------------------------------------------------------

class STTError(Exception):
    pass


class STTNetworkError(STTError):
    pass


class STTKeyError(STTError):
    pass


class STTServerError(STTError):
    pass


class STTQuotaError(STTError):
    pass


class STT:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.http = requests.Session()
        self.engine = (cfg.get("engine") or "auto").strip().lower()
        if self.engine == "auto":
            if (cfg.get("sarvam_api_key") or "").strip():
                self.engine = "sarvam"
            elif (cfg.get("groq_api_key") or "").strip():
                self.engine = "groq"
            elif (cfg.get("openai_api_key") or "").strip():
                self.engine = "openai"
            else:
                self.engine = "google_free"
                self.no_keys = True
        if self.engine == "local" and not self._fw_available():
            pass  # keep the choice; _local() raises a clear install hint
        self._fw_model = None
        self.used_fallback = False   # set True when sarvam→groq fallback fires
        if not hasattr(self, "no_keys"):
            self.no_keys = False

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def _fw_available() -> bool:
        import importlib.util
        return importlib.util.find_spec("faster_whisper") is not None

    @property
    def label(self) -> str:
        return {
            "sarvam": "Sarvam AI",
            "google_free": "Google (free)",
            "groq": "Groq Whisper",
            "openai": "OpenAI",
            "local": "Whisper (offline)",
        }.get(self.engine, self.engine)

    # -- main entry -----------------------------------------------------------
    def transcribe(self, pcm: np.ndarray, sr: int, lang_mode: str) -> str:
        pcm = np.asarray(pcm, dtype=np.float32).ravel()
        if pcm.size == 0:
            return ""
        if self.engine == "google_free":
            return self._with_retry(self._google, pcm, sr, lang_mode)
        if self.engine == "sarvam":
            try:
                return self._with_retry(self._sarvam, pcm, sr, lang_mode)
            except (STTQuotaError, STTKeyError) as e:
                # free credits out or key issue — Groq free tier is a near-unlimited backup
                if (self.cfg.get("groq_api_key") or "").strip():
                    logging.warning("sarvam unusable (%s) — falling back to groq", e)
                    self.engine = "groq"
                    self.used_fallback = True
                    return self._openai_compat(pcm, sr, lang_mode)
                raise
            except (STTNetworkError, STTServerError) as e:
                # retries exhausted — give the backup engine one chance
                if (self.cfg.get("groq_api_key") or "").strip():
                    logging.warning("sarvam failed (%s) — falling back to groq", e)
                    self.engine = "groq"
                    self.used_fallback = True
                    return self._with_retry(self._openai_compat, pcm, sr, lang_mode)
                raise
        if self.engine in ("groq", "openai"):
            return self._with_retry(self._openai_compat, pcm, sr, lang_mode)
        if self.engine == "local":
            return self._local(pcm, sr, lang_mode)
        raise STTError("unknown engine: " + self.engine)

    def _with_retry(self, fn, pcm, sr, lang_mode):
        """Run an engine call, retrying transient network failures.

        A dropped connection or a slow upload usually heals in a moment, so
        one failed request no longer throws the user's spoken text away.
        """
        delays = (0.0, 1.0, 2.5)               # first attempt + 2 retries
        last = None
        for i, d in enumerate(delays):
            if d:
                time.sleep(d)
            try:
                return fn(pcm, sr, lang_mode)
            except STTNetworkError as e:
                last = e
                logging.warning("stt network attempt %s/%s failed: %s",
                                i + 1, len(delays), e)
        raise last

    # -- Google free web-speech endpoint --------------------------------------
    def _google_once(self, flac: bytes, rate: int, lang: str):
        url = ("https://www.google.com/speech-api/v2/recognize?client=chromium"
               f"&lang={lang}&key={GOOGLE_FREE_KEY}")
        try:
            r = self.http.post(url, data=flac,
                               headers={"Content-Type": f"audio/x-flac; rate={rate}"},
                               timeout=(10, 30))
        except requests.RequestException as e:
            raise STTNetworkError(str(e)) from e
        if r.status_code in (403, 429):
            raise STTServerError("GOOGLE_DEAD")
        if r.status_code != 200:
            raise STTServerError(f"Google free API HTTP {r.status_code}")
        best, conf = "", 0.0
        for line in r.text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            for res in obj.get("result") or []:
                for alt in res.get("alternative") or []:
                    t = (alt.get("transcript") or "").strip()
                    if not t:
                        continue
                    try:
                        c = float(alt.get("confidence") or 0)
                    except (TypeError, ValueError):
                        c = 0.0
                    if t and (c > conf or not best):
                        best, conf = t, c
        return best, conf

    def _google(self, pcm, sr, lang_mode):
        flac, rate = to_flac(pcm, sr)
        bn_lang = self.cfg.get("google_lang_bn", "bn-BD")
        if lang_mode == "bn":
            return self._google_once(flac, rate, bn_lang)[0]
        if lang_mode == "en":
            return self._google_once(flac, rate, "en-US")[0]
        # auto: two passes, then pick by script + confidence
        bn = en = ""
        bnc = enc = 0.0
        first_err = None
        try:
            bn, bnc = self._google_once(flac, rate, bn_lang)
        except STTError as e:
            logging.warning("google bn pass failed: %s", e)
            first_err = e
        try:
            en, enc = self._google_once(flac, rate, "en-US")
        except STTError as e:
            logging.warning("google en pass failed: %s", e)
            if first_err is None:
                first_err = e
        if first_err is not None and not bn and not en:
            raise first_err          # surface GOOGLE_DEAD etc. to the UI
        if bn and _has_bengali(bn) and (bnc >= enc - 0.15 or not en):
            return bn
        if en:
            return en
        return bn

    # -- Groq / OpenAI (OpenAI-compatible audio transcriptions) ----------------
    def _openai_compat(self, pcm, sr, lang_mode):
        cfg = self.cfg
        if self.engine == "groq":
            url = "https://api.groq.com/openai/v1/audio/transcriptions"
            key = (cfg.get("groq_api_key") or "").strip()
            model = cfg.get("groq_model", "whisper-large-v3-turbo")
        else:
            url = "https://api.openai.com/v1/audio/transcriptions"
            key = (cfg.get("openai_api_key") or "").strip()
            model = cfg.get("openai_model", "gpt-4o-mini-transcribe")
        if not key:
            raise STTKeyError(f"{self.engine} API key missing in config.json")
        wav, _ = to_wav(pcm, sr)
        data = {"model": model, "response_format": "json", "temperature": "0"}
        if lang_mode == "bn":
            data["language"] = "bn"
            data["prompt"] = "বাংলা ভাষার কথা।"
        elif lang_mode == "en":
            data["language"] = "en"
        try:
            r = self.http.post(url, headers={"Authorization": f"Bearer {key}"},
                               files={"file": ("audio.wav", wav, "audio/wav")},
                               data=data, timeout=(10, 60))
        except requests.RequestException as e:
            raise STTNetworkError(str(e)) from e
        if r.status_code in (401, 403):
            raise STTKeyError(f"{self.engine} rejected the API key")
        if r.status_code != 200:
            raise STTServerError(f"{self.engine} HTTP {r.status_code}: {r.text[:200]}")
        return (r.json().get("text") or "").strip()

    # -- Sarvam AI (best Bengali / Indic accuracy) -----------------------------
    def _sarvam(self, pcm, sr, lang_mode):
        key = (self.cfg.get("sarvam_api_key") or "").strip()
        if not key:
            raise STTKeyError("sarvam API key missing in config.json")
        # The realtime endpoint accepts <= 30 s audio; longer recordings are
        # split at quiet points and the piece transcripts are stitched.
        if len(pcm) <= int(SARVAM_MAX_SEC * sr):
            return self._sarvam_post(pcm, sr, key, lang_mode)
        pieces = _split_audio(pcm, sr, SARVAM_MAX_SEC)
        logging.info("sarvam long audio (%.1fs) -> %d chunks",
                     len(pcm) / float(sr), len(pieces))
        texts = []
        for i, chunk in enumerate(pieces):
            texts.append(self._sarvam_post(chunk, sr, key, lang_mode))
            logging.info("sarvam chunk %s/%s done (%.1fs)",
                         i + 1, len(pieces), len(chunk) / float(sr))
        return " ".join(t for t in texts if t).strip()

    def _sarvam_post(self, pcm, sr, key, lang_mode):
        wav, _ = to_wav(pcm, sr)
        data = {"model": self.cfg.get("sarvam_model", "saarika:v2.5")}
        if lang_mode == "bn":
            data["language_code"] = "bn-IN"
        elif lang_mode == "en":
            data["language_code"] = "en-IN"
        try:
            r = self.http.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": key},
                files={"file": ("audio.wav", wav, "audio/wav")},
                data=data, timeout=(10, 60))
        except requests.RequestException as e:
            raise STTNetworkError(str(e)) from e
        if r.status_code in (401, 403):
            raise STTKeyError("sarvam rejected the API key")
        if r.status_code == 402:
            raise STTQuotaError("sarvam credits exhausted")
        if r.status_code != 200:
            raise STTServerError(f"sarvam HTTP {r.status_code}: {r.text[:200]}")
        return (r.json().get("transcript") or "").strip()

    # -- local faster-whisper (offline) ---------------------------------------
    def _local(self, pcm, sr, lang_mode):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise STTError("faster-whisper not installed (pip install faster-whisper)") from e
        if self._fw_model is None:
            size = self.cfg.get("local_model", "small")
            logging.info("loading local whisper model: %s", size)
            self._fw_model = WhisperModel(size, device="auto", compute_type="auto")
        lang = {"bn": "bn", "en": "en"}.get(lang_mode)
        segments, _info = self._fw_model.transcribe(pcm, language=lang)
        return " ".join(s.text.strip() for s in segments).strip()


# ----------------------------------------------------------------------------
# Worker thread: record (with silence auto-stop) -> transcribe -> type
# ----------------------------------------------------------------------------

def _beep(cfg, freq, ms):
    if not cfg.get("beep", True):
        return

    def _f():
        try:
            import winsound
            winsound.Beep(freq, ms)
        except Exception:
            pass
    threading.Thread(target=_f, daemon=True).start()


class VoiceWorker(threading.Thread):
    def __init__(self, cfg: dict):
        super().__init__(name="voice-worker", daemon=True)
        self.cfg = cfg
        self.stt = STT(cfg)
        self.lang_mode = cfg.get("language_mode", "auto")
        self.state = "idle"          # idle | recording | processing | typing
        self.message = None          # transient UI message (already translated)
        self.message_ts = 0.0
        self.message_ttl = 4.0
        self.level = 0.0
        self.last_text = ""
        self.used_fallback = False
        self._q = queue.Queue()
        self._stop_evt = threading.Event()
        self._cancel_evt = threading.Event()
        self._dev = None              # (index, samplerate) of the live mic
        self.mic_name = ""
        self.has_input_device = self._check_input()

    # -- called from other threads --------------------------------------------
    def command(self, cmd: str):
        if cmd == "toggle":
            if self.state == "recording":
                self._stop_evt.set()
            elif self.state == "idle":
                self._q.put("toggle")
        elif cmd == "start":               # push-to-talk press
            if self.state == "idle":
                self._q.put("start")
        elif cmd == "stop":                # push-to-talk release
            if self.state == "recording":
                self._stop_evt.set()
        elif cmd == "cancel":
            if self.state == "recording":
                self._cancel_evt.set()
        elif cmd == "lang":
            order = ["auto", "bn", "en"]
            self.lang_mode = order[(order.index(self.lang_mode) + 1) % 3]
            self.cfg["language_mode"] = self.lang_mode
            save_config(self.cfg)
        elif cmd == "quit":
            self._q.put("quit")

    def set_message(self, text, ttl=4.0):
        self.message = text
        self.message_ts = time.time()
        self.message_ttl = ttl

    def set_engine(self, engine: str):
        self.cfg["engine"] = engine
        save_config(self.cfg)
        self.stt = STT(self.cfg)

    # -- device helpers --------------------------------------------------------
    def _mic_candidates(self, want: str):
        out = []
        try:
            devs = sd.query_devices()
        except Exception:
            return out
        want_l = want.lower()
        for i, d in enumerate(devs):
            if d.get("max_input_channels", 0) <= 0:
                continue
            name = d.get("name") or ""
            nl = name.lower()
            # loopback / mapper / noisy line-in / flaky realtek jack — skip
            if any(k in nl for k in ("stereo mix", "line in", "sound mapper",
                                     "primary sound", "realtek")):
                continue
            if want:
                if want_l in nl:
                    out.append((i, name, int(d["default_samplerate"]) or 48000))
            elif "microphone" in nl:
                out.append((i, name, int(d["default_samplerate"]) or 48000))
        return out

    def _ensure_device(self):
        """Pick a live microphone (probe a short burst from each candidate).
        Caches by name in config.json. Returns (index, samplerate) or None."""
        if self._dev is not None:
            return self._dev
        want = (self.cfg.get("input_device") or "").strip()
        cands = self._mic_candidates(want)
        if not cands and want:
            cands = self._mic_candidates("")
        if not cands:
            logging.warning("no microphone candidates found")
            return None
        best = None
        for i, name, sr in cands[:8]:
            nl = name.lower()
            webcam = any(k in nl for k in ("c270", "logi", "webcam", "usb"))
            tries = 4 if webcam else 2
            for _t in range(tries):
                try:
                    rec = sd.rec(int(0.8 * sr), samplerate=sr, channels=1,
                                 dtype="int16", device=i)
                    sd.wait()
                    x = rec[:, 0].astype(np.float32) / 32768.0
                    rms = float(np.sqrt(np.mean(x * x)))
                    logging.info("mic probe [%s] try%s rms=%.4f", name[:48], _t + 1, rms)
                    if 0.0012 < rms < 0.22:      # healthy level (not silence, not clipping)
                        if best is None or rms > best[0]:
                            best = (rms, i, name, sr)
                        break
                except Exception as e:
                    logging.warning("mic probe fail [%s]: %s", name[:40], e)
                    break
                time.sleep(0.2)   # give a sleeping USB mic a moment to wake
        if best is None:
            logging.warning("no LIVE mic among candidates")
            return None
        rms, i, name, sr = best
        self._dev = (i, sr)
        self.mic_name = name
        if (self.cfg.get("input_device") or "") != name:
            self.cfg["input_device"] = name
            save_config(self.cfg)
        logging.info("mic selected: %s (rms %.4f, sr %s)", name, rms, sr)
        return self._dev

    def _check_input(self) -> bool:
        try:
            return any(d.get("max_input_channels", 0) > 0 for d in sd.query_devices())
        except Exception:
            return False

    # -- main loop -------------------------------------------------------------
    def run(self):
        try:
            self._ensure_device()          # pick live mic once at startup
        except Exception:
            logging.exception("mic probe failed")
        if getattr(self.stt, "no_keys", False):
            self.set_message(T_(self.cfg)["no_keys"], 12.0)
        while True:
            cmd = self._q.get()
            if cmd == "quit":
                break
            if cmd in ("toggle", "start") and self.state == "idle":
                try:
                    self._session()
                except Exception:
                    logging.exception("session failed")
                    self.state = "idle"

    # -- one dictation session ---------------------------------------------------
    def _session(self):
        T = T_(self.cfg)
        self.state = "recording"
        self.message = None
        self.level = 0.0
        self._stop_evt.clear()
        self._cancel_evt.clear()
        _beep(self.cfg, 950, 80)

        audio = sr = st = None
        for rec_try in range(2):          # 2nd try re-probes (USB mic often needs a wake-up)
            dev = self._ensure_device()
            if dev is not None:
                dev_idx, sr = dev
            else:
                dev_idx, sr = None, SAMPLE_RATE
            self._sr = sr
            frames = []
            st = {"noise": 0.0035, "cal_left": CAL_FRAMES, "speech": False,
                  "speech_ms": 0.0, "silence_ms": 0.0, "total_ms": 0.0}
            auto_evt = threading.Event()
            sil_ms = float(self.cfg.get("auto_stop_silence_ms", 2000))
            max_ms = float(self.cfg.get("max_record_seconds", 120)) * 1000.0
            auto_on = bool(self.cfg.get("auto_stop", True))

            def cb(indata, n, time_info, status, sr=sr, frames=frames, st=st):
                try:
                    x = indata[:, 0].astype(np.float32) / 32768.0
                    rms = float(np.sqrt(np.mean(x * x)))
                    self.level = rms
                    frames.append(x.copy())
                    ms = (n / sr) * 1000.0
                    st["total_ms"] += ms
                    if st["cal_left"] > 0:                     # initial noise floor
                        st["cal_left"] -= 1
                        st["noise"] = st["noise"] * 0.6 + rms * 0.4
                    thr = min(max(st["noise"] * 3.5, 0.0035), 0.02)
                    if not st["speech"]:
                        if rms > thr * 1.15:
                            st["speech"] = True
                            st["speech_ms"] = ms
                            st["silence_ms"] = 0.0
                        else:
                            st["noise"] = st["noise"] * 0.995 + rms * 0.005
                    else:
                        if rms > thr * 0.75:
                            st["speech_ms"] += ms
                            st["silence_ms"] = 0.0
                        else:
                            st["silence_ms"] += ms
                            if rms < thr:
                                st["noise"] = st["noise"] * 0.995 + rms * 0.005
                    if auto_on and ((st["speech"] and st["speech_ms"] > 400
                                     and st["silence_ms"] >= sil_ms)
                                    or (not st["speech"] and st["total_ms"] > 8000)):
                        auto_evt.set()
                    if st["total_ms"] >= max_ms:
                        auto_evt.set()
                except Exception:
                    logging.exception("audio callback error")

            try:
                stream = sd.InputStream(samplerate=sr, channels=1,
                                        dtype="int16", blocksize=max(160, int(sr * 0.05)),
                                        callback=cb, device=dev_idx)
                with stream:
                    while not (self._stop_evt.is_set() or auto_evt.is_set()
                               or self._cancel_evt.is_set()):
                        time.sleep(0.04)
            except Exception as e:
                logging.exception("microphone open failed")
                self._dev = None                   # re-probe next time
                if rec_try == 0:
                    continue
                self.state = "idle"
                _beep(self.cfg, 220, 250)
                self.set_message(T["mic_error"] + " (" + str(e)[:80] + ")", 6.0)
                return

            _beep(self.cfg, 600, 90)
            self.level = 0.0

            if self._cancel_evt.is_set():
                self.state = "idle"
                self.set_message(T["cancelled"], 3.0)
                return
            audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
            dur_ms = len(audio) / sr * 1000.0
            if dur_ms < 400:
                self.state = "idle"
                self.set_message(T["no_speech"], 3.0)
                return

            # silence guard: never feed near-silence to the ASR engine
            # (whisper then hallucinates random words — the "এলোমেলো লেখা" bug)
            rms_all = float(np.sqrt(np.mean(audio * audio))) if len(audio) else 0.0
            peak_all = float(np.max(np.abs(audio))) if len(audio) else 0.0
            logging.info("recording done: rms=%.4f peak=%.4f dur=%.1fs dev=%s sr=%s",
                         rms_all, peak_all, dur_ms / 1000.0, self.mic_name or dev_idx, sr)
            if rms_all < 0.0022 or peak_all < 0.008:
                self._dev = None                   # force re-probe
                if rec_try == 0:
                    self.set_message(T["mic_silent"], 2.0)
                    continue                        # wake-up retry
                self.state = "idle"
                _beep(self.cfg, 220, 250)
                self.set_message(T["mic_silent"], 8.0)
                return
            if not st["speech"] and dur_ms < 1500:
                self.state = "idle"
                self.set_message(T["no_speech"], 3.0)
                return
            audio = _normalize(audio)
            break

        # ---- transcribe ----
        self.state = "processing"
        try:
            text = self.stt.transcribe(audio, sr, self.lang_mode).strip()
            logging.info("stt ok: lang=%s text=%r", self.lang_mode, text[:120])
            if getattr(self.stt, "used_fallback", False):
                self.set_message(T_(self.cfg)["sarvam_out"], 8.0)
                self.stt.used_fallback = False
        except STTNetworkError as e:
            logging.warning("stt network error: %s", e)
            self.state = "idle"; _beep(self.cfg, 220, 250)
            self.set_message(T_(self.cfg)["net_error"], 5.0)
            return
        except STTKeyError as e:
            logging.warning("stt key error: %s", e)
            self.state = "idle"; _beep(self.cfg, 220, 250)
            self.set_message(T_(self.cfg)["key_error"], 5.0)
            return
        except STTServerError as e:
            logging.warning("stt server error: %s", e)
            self.state = "idle"; _beep(self.cfg, 220, 250)
            if str(e) == "GOOGLE_DEAD":
                self.set_message(T_(self.cfg)["google_dead"], 10.0)
            else:
                self.set_message(T_(self.cfg)["engine_error"] + " (" + str(e)[:80] + ")", 6.0)
            return
        except STTQuotaError as e:
            logging.warning("stt quota error: %s", e)
            self.state = "idle"; _beep(self.cfg, 220, 250)
            self.set_message(T_(self.cfg)["key_error"], 6.0)
            return
        except Exception as e:
            logging.exception("stt failed")
            self.state = "idle"; _beep(self.cfg, 220, 250)
            self.set_message(T_(self.cfg)["engine_error"] + " (" + str(e)[:80] + ")", 6.0)
            return

        if not text:
            self.state = "idle"
            self.set_message(T_(self.cfg)["not_understood"], 3.0)
            return

        # ---- type into the focused window ----
        self.state = "typing"
        try:
            output_text(text, self.cfg.get("output_mode", "type"))
        except Exception:
            logging.exception("typing output failed")
        self.last_text = text
        self.state = "idle"
        if getattr(self.stt, "used_fallback", False):
            self.set_message(T_(self.cfg)["sarvam_out"], 8.0)
            self.stt.used_fallback = False
        else:
            self.message = None


# ----------------------------------------------------------------------------
# Status window (tkinter, always-on-top, draggable)
# ----------------------------------------------------------------------------

def _rgb_hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(rgb[:3])


def pretty_hotkey(s: str) -> str:
    try:
        return "+".join(t.strip().strip("<>").capitalize() for t in s.split("+"))
    except Exception:
        return s


class _KeyDialog:
    """Small modal that asks for one API key (masked, centred, always on top)."""

    def __init__(self, parent, title, prompt):
        from tkinter import simpledialog, Label, Entry

        class _Dlg(simpledialog.Dialog):
            def body(self, master):
                Label(master, text=prompt).pack(anchor="w", pady=(0, 6))
                self.e = Entry(master, width=46, show="\u2022")
                self.e.pack()
                self.e.focus_set()
                self.after(10, self._center)
                return self.e

            def _center(self):
                try:
                    self.update_idletasks()
                    w, h = self.winfo_width(), self.winfo_height()
                    x = (self.winfo_screenwidth() - w) // 2
                    y = (self.winfo_screenheight() - h) // 3
                    self.geometry(f"+{max(0, x)}+{max(0, y)}")
                    self.attributes("-topmost", True)
                    self.lift()
                    self.e.focus_set()
                except Exception:
                    pass

            def apply(self):
                self.result = self.e.get().strip()

        dlg = _Dlg(parent, title=title)
        self.result = getattr(dlg, "result", None)


class StatusUI:
    """Floating dictation capsule — grip | mic | menu.

    The capsule is an anti-aliased Pillow image painted with per-pixel alpha
    (UpdateLayeredWindow).  If Pillow is unavailable the old flat Tk canvas
    drawing is used, so the app still works on a bare Python install.
    """

    W, H = (PILL_W, PILL_H) if HAS_PILL else (152, 44)
    TRANS = "#010204"

    # fallback (Tk canvas) palette
    C_PILL = "#FFFFFF"
    C_BORDER = "#DADCE0"
    C_BORDER_REC = "#DC2626"
    C_ICON = "#3C4043"
    C_ICON_REC = "#DC2626"
    C_ICON_BUSY = "#1A73E8"
    C_AMBER = "#E8912B"
    C_HANDLE = "#98A0AC"

    # tooltip
    C_TIP_BG = "#FFFFFF"
    C_TIP_BORDER = "#E4E8EE"
    C_TIP_FG = "#3C4351"

    PILL_TOP = (PILL_PAD - 1.5) if HAS_PILL else 0

    def __init__(self, cfg, worker, on_exit):
        import tkinter as tk
        from tkinter import font as tkfont
        self.cfg, self.worker, self.on_exit_cb = cfg, worker, on_exit
        self.tk = tk
        self.T = T_(cfg)
        self._drag = False
        self._moved = False
        self._down_x = 0
        self._down_y = 0
        self._prev_hwnd = None
        self._phase = 0.0
        self._hover = None
        self._x = 0
        self._y = 0
        self._tick_n = 0
        self._tip_key = None
        self._last_sig = None
        self.tray = None                # TrayIcon, wired up by main()
        self.on_hotkeys_changed = None  # callback from main()
        self._settings = None           # open SettingsUI window
        self._uiq = queue.Queue()       # thread-safe calls into the tk thread

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        if not HAS_PILL:
            try:
                self.root.attributes("-transparentcolor", self.TRANS)
            except Exception:
                pass
        self.root.configure(bg=self.TRANS)

        fam = cfg.get("ui_font", "Segoe UI")
        self.f_tip = tkfont.Font(family=fam, size=9)

        pos = cfg.get("window_pos")
        if pos and len(pos) == 2:
            self._x, self._y = int(pos[0]), int(pos[1])
        else:
            self._x, self._y = self._default_pos()
        self._clamp_to_screen()
        self.root.geometry(f"{self.W}x{self.H}+{self._x}+{self._y}")

        self.cv = tk.Canvas(self.root, width=self.W, height=self.H,
                            bg=self.TRANS, highlightthickness=0, bd=0, cursor="hand2")
        self.cv.pack(fill="both", expand=True)

        self.cv.bind("<Enter>", self._on_enter)
        self.cv.bind("<Leave>", self._on_leave)
        self.cv.bind("<Motion>", self._on_hover)
        self.cv.bind("<Button-1>", self._on_press)
        self.cv.bind("<B1-Motion>", self._on_motion)
        self.cv.bind("<ButtonRelease-1>", self._on_release)
        self.cv.bind("<Button-3>", self._on_menu)
        self.root.bind("<Button-3>", self._on_menu)

        self._build_menu()
        self._u32 = ctypes.windll.user32
        self._u32.GetForegroundWindow.restype = wt.HWND
        self._u32.SetForegroundWindow.argtypes = (wt.HWND,)
        self._u32.GetAncestor.argtypes = (wt.HWND, wt.UINT)
        self._u32.GetAncestor.restype = wt.HWND

        self.surface = None
        if HAS_PILL:
            try:
                self.surface = LayeredSurface(self.root)
            except Exception:
                logging.exception("layered window unavailable, falling back")
                self.surface = None
                try:
                    self.root.attributes("-transparentcolor", self.TRANS)
                except Exception:
                    pass

        # tooltip (status / hints) — sits above the capsule
        self.tip = tk.Toplevel(self.root)
        self.tip.overrideredirect(True)
        self.tip.attributes("-topmost", True)
        try:
            self.tip.attributes("-transparentcolor", self.TRANS)
        except Exception:
            pass
        self.tip.configure(bg=self.TRANS)
        self.tip_cv = tk.Canvas(self.tip, width=240, height=28, bg=self.TRANS,
                                highlightthickness=0, bd=0)
        self.tip_cv.pack()
        self.tip.withdraw()

        self.root.after(30, self._frame)

    # -- placement -----------------------------------------------------------
    def _default_pos(self):
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        return [sw - self.W - 20, sh - self.H - 68]

    def _clamp_to_screen(self):
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self._x = max(-8, min(self._x, sw - self.W + 8))
        self._y = max(0, min(self._y, sh - self.H + 8))

    def _root_hwnd(self):
        try:
            return self._u32.GetAncestor(self.root.winfo_id(), 2)
        except Exception:
            return self.root.winfo_id()

    def _apply_geo(self):
        self.root.geometry(f"{self.W}x{self.H}+{self._x}+{self._y}")

    # -- mouse ---------------------------------------------------------------
    def _on_enter(self, e):
        self._on_hover(e)
        fg = self._u32.GetForegroundWindow()
        me = self._root_hwnd()
        if fg and fg != me:
            self._prev_hwnd = fg

    def _on_leave(self, e):
        self._hover = None

    def _zone(self, lx):
        """0 grip / drag, 1 mic, 2 menu."""
        if HAS_PILL:
            if lx >= PILL_PAD + PILL_MENU_HIT[0]:
                return 2
            if PILL_PAD + PILL_MIC_HIT[0] <= lx <= PILL_PAD + PILL_MIC_HIT[1]:
                return 1
            return 0
        if lx >= self.W * 0.66:
            return 2
        if lx >= self.W * 0.30:
            return 1
        return 0

    def _on_hover(self, e):
        z = self._zone(e.x)
        self._hover = {0: "grip", 1: "mic", 2: "menu"}.get(z)

    def _on_press(self, e):
        self._down_x, self._down_y = e.x_root, e.y_root
        self._moved = False
        self._drag = True
        fg = self._u32.GetForegroundWindow()
        me = self._root_hwnd()
        if fg and fg != me:
            self._prev_hwnd = fg

    def _on_motion(self, e):
        if not self._drag:
            return
        dx, dy = e.x_root - self._down_x, e.y_root - self._down_y
        if abs(dx) + abs(dy) > 5:
            self._moved = True
            self._x += dx
            self._y += dy
            self._down_x, self._down_y = e.x_root, e.y_root
            self._apply_geo()

    def _on_release(self, e):
        if not self._drag:
            return
        self._drag = False
        if self._moved:
            self._clamp_to_screen()
            self._apply_geo()
            self.cfg["window_pos"] = [self._x, self._y]
            save_config(self.cfg)
            return
        zone = self._zone(e.x)
        if zone == 1:
            self.worker.command("toggle")
            self._restore_focus()
        elif zone == 2:
            self._on_menu(e)

    def _on_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def _restore_focus(self):
        hwnd = self._prev_hwnd
        if hwnd:
            try:
                self._u32.SetForegroundWindow(hwnd)
            except Exception:
                pass

    # -- menu ----------------------------------------------------------------
    def _build_menu(self):
        tk, T = self.tk, self.T
        m = tk.Menu(self.root, tearoff=0)
        lang = tk.Menu(m, tearoff=0)
        self._lang_var = tk.StringVar(value=self.worker.lang_mode)
        for val, lab in (("auto", T["lang_auto"]), ("bn", T["lang_bn"]), ("en", T["lang_en"])):
            lang.add_radiobutton(label=lab, variable=self._lang_var, value=val,
                                 command=lambda v=val: self._set_lang(v))
        m.add_cascade(label=T["menu_lang"], menu=lang)
        out = tk.Menu(m, tearoff=0)
        self._out_var = tk.StringVar(value=self.cfg.get("output_mode", "paste"))
        out.add_radiobutton(label=T["out_type"], variable=self._out_var, value="type",
                            command=lambda: self._set_out("type"))
        out.add_radiobutton(label=T["out_paste"], variable=self._out_var, value="paste",
                            command=lambda: self._set_out("paste"))
        m.add_cascade(label=T["menu_output"], menu=out)
        eng = tk.Menu(m, tearoff=0)
        # the radiobutton follows the *saved* choice, not the resolved engine,
        # so "auto" stays visible as auto instead of looking like a fixed engine
        self._eng_var = tk.StringVar(value=(self.cfg.get("engine") or "auto"))
        for val, lab in (("auto", T["eng_auto"]), ("sarvam", "Sarvam AI"),
                         ("groq", "Groq Whisper"),
                         ("google_free", T["eng_google"]), ("openai", "OpenAI"),
                         ("local", "Whisper offline")):
            eng.add_radiobutton(label=lab, variable=self._eng_var, value=val,
                                command=lambda v=val: self._set_engine(v))
        m.add_cascade(label=T["menu_engine"], menu=eng)

        keys = tk.Menu(m, tearoff=0)
        for val, lab in (("sarvam", "Sarvam AI"), ("groq", "Groq"),
                         ("openai", "OpenAI")):
            keys.add_command(label=lab, command=lambda v=val: self._ask_key(v))
        m.add_cascade(label=T["menu_key"], menu=keys)

        m.add_separator()
        m.add_command(label=T["menu_settings"], command=self.open_settings)
        m.add_separator()
        m.add_command(label=T["exit"], command=self.exit)
        self.menu = m

    def _set_lang(self, v):
        self.worker.lang_mode = v
        self.cfg["language_mode"] = v
        save_config(self.cfg)

    def _set_out(self, v):
        self.cfg["output_mode"] = v
        save_config(self.cfg)

    def _set_engine(self, v):
        T = self.T
        key = {"groq": "groq_api_key", "openai": "openai_api_key",
               "sarvam": "sarvam_api_key"}.get(v)
        if key and not (self.cfg.get(key) or "").strip():
            # put the tick back where it really is, and say exactly what is missing
            self._eng_var.set(self.cfg.get("engine") or "auto")
            self.worker.set_message(T["key_missing"].format(k=key), 8.0)
            return
        self.worker.set_engine(v)
        self.cfg["engine"] = v            # keep the file in step with the worker
        self._eng_var.set(v)
        self.worker.set_message(f'{T["engine_set"]} · {self.worker.stt.label}', 3.0)

    def _ask_key(self, engine):
        """Paste a key straight into the app — no JSON editing needed."""
        T, field = self.T, {"sarvam": "sarvam_api_key", "groq": "groq_api_key",
                            "openai": "openai_api_key"}[engine]
        name = {"sarvam": "Sarvam AI", "groq": "Groq", "openai": "OpenAI"}[engine]
        try:
            self._restore_focus()
            val = _KeyDialog(self.root, APP_TITLE, T["ask_key"].format(k=name)).result
        except Exception:
            logging.exception("key dialog failed")
            return
        if val is None:
            return
        self.cfg[field] = val
        save_config(self.cfg)
        if val:
            self.worker.set_engine(engine)
            self._eng_var.set(engine)
            self.worker.set_message(f'{T["key_saved"]} · {self.worker.stt.label}', 3.0)
        else:
            self.worker.set_message(T["key_bad"], 4.0)

    def exit(self):
        try:
            self.cfg["window_pos"] = [self._x, self._y]
            save_config(self.cfg)
        except Exception:
            pass
        self.on_exit_cb()

    # -- cross-thread + settings ---------------------------------------------
    def post(self, fn):
        """Run fn on the tkinter thread (safe from tray/hotkey threads)."""
        self._uiq.put(fn)

    def open_settings(self):
        try:
            if self._settings is not None:
                try:
                    self._settings.win.deiconify()
                    self._settings.win.lift()
                    self._settings.win.focus_force()
                    return
                except Exception:
                    self._settings = None
            self._settings = SettingsUI(self)
        except Exception:
            logging.exception("settings window failed")

    # -- state ---------------------------------------------------------------
    def _message(self):
        w = self.worker
        msg = w.message
        if msg and (time.time() - w.message_ts) < getattr(w, "message_ttl", 4.0):
            return msg
        return None

    def _state_name(self):
        w = self.worker
        if not w.has_input_device:
            return "error"
        if w.state == "recording":
            return "recording"
        if w.state == "processing":
            return "processing"
        if w.state == "typing":
            return "typing"
        if self._message():
            return "notice"
        return "idle"

    def _status_text(self, state):
        T = self.T
        if state == "recording":
            return T["listening"]
        if state == "processing":
            return T["converting"]
        if state == "typing":
            return T["typing"]
        if state == "error":
            return T["mic_error"]
        msg = self._message()
        if msg:
            return msg
        if self._hover:
            lang = {"auto": T["lang_auto"], "bn": T["lang_bn"],
                    "en": T["lang_en"]}.get(self.worker.lang_mode, T["lang_auto"])
            hot = pretty_hotkey(self.cfg.get("hotkey_toggle", ""))
            return f"{hot}   ·   {lang}   ·   {self.worker.stt.label}"
        return None

    # -- drawing -------------------------------------------------------------
    def _frame(self):
        try:
            while True:                    # drain cross-thread tasks (tray menu)
                try:
                    fn = self._uiq.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception:
                    logging.exception("ui queue task failed")

            self._phase += 0.033
            self._tick_n += 1
            if self._tick_n % 90 == 0:
                self.root.attributes("-topmost", True)

            state = self._state_name()
            if self.tray is not None:
                self.tray.update_state(state)
            if self.surface is not None:
                level = 0.0
                if state == "recording":
                    level = min(1.0, (max(0.0, self.worker.level) / 0.04) ** 0.5)
                hover = self._hover if state in ("idle", "error") else None
                # redraw only when the picture actually changes (idle = no work)
                sig = (state, hover, round(level, 1) if state == "recording" else 0,
                       int(self._phase * 8) if state == "processing" else 0)
                if sig != self._last_sig:
                    self._last_sig = sig
                    self.surface.blit(render_pill(state, level=level, t=self._phase,
                                                  hover=hover))
            else:
                self._legacy_frame(state)

            text = self._status_text(state)
            if text:
                self._show_tip(text, _rgb_hex(pill_state_color(state)) if HAS_PILL else self.C_ICON)
            else:
                self._hide_tip()
        except Exception:
            logging.exception("ui frame error")
        self.root.after(30, self._frame)

    def _legacy_frame(self, state):
        """Plain Tk drawing, used when Pillow is not installed."""
        cv = self.cv
        cv.delete("all")
        icon, border = self.C_ICON, self.C_BORDER
        if state == "recording":
            icon, border = self.C_ICON_REC, self.C_BORDER_REC
        elif state in ("processing", "typing"):
            icon = self.C_ICON_BUSY
        elif state == "notice":
            icon = self.C_AMBER
        elif state == "error":
            icon, border = self.C_ICON_REC, self.C_BORDER_REC

        ins = 3
        x0, y0, x1, y1 = ins, ins, self.W - ins, self.H - ins
        rad = (y1 - y0) / 2.0
        cv.create_oval(x0, y0, x0 + 2 * rad, y1, fill=self.C_PILL, outline=border)
        cv.create_rectangle(x0 + rad, y0, x1 - rad, y1, fill=self.C_PILL, outline=border)
        cv.create_oval(x1 - 2 * rad, y0, x1, y1, fill=self.C_PILL, outline=border)

        cy = self.H / 2.0
        cv.create_rectangle(18, cy - 6, 21, cy + 6, fill=self.C_HANDLE, outline="")
        cx = self.W * 0.5
        self._legacy_mic(cx, cy, icon)
        for i in range(3):
            cv.create_oval(self.W - 34 + i * 6, cy - 1.6, self.W - 31 + i * 6, cy + 1.6,
                           fill=self.C_HANDLE, outline="")

    def _legacy_mic(self, cx, cy, color):
        cv = self.cv
        bw = 5.2
        top = cy - 10.5
        bot = cy + 0.5
        cv.create_oval(cx - bw, top, cx + bw, top + 2 * bw, outline=color, width=2)
        cv.create_line(cx - bw, top + bw, cx - bw, bot, fill=color, width=2)
        cv.create_line(cx + bw, top + bw, cx + bw, bot, fill=color, width=2)
        cv.create_arc(cx - bw, bot - bw, cx + bw, bot + bw, start=180, extent=180,
                      style="arc", outline=color, width=2)
        hr = 10.0
        cv.create_arc(cx - hr, cy - 3.5, cx + hr, cy + hr, start=180, extent=180,
                      style="arc", outline=color, width=2)
        cv.create_line(cx, cy + hr, cx, cy + hr + 2.5, fill=color, width=2)
        cv.create_line(cx - 4, cy + hr + 2.5, cx + 4, cy + hr + 2.5, fill=color, width=2)

    # -- tooltip -------------------------------------------------------------
    def _capsule(self, cv, x0, y0, x1, y1, fill=None, outline=None, width=1):
        r = (y1 - y0) / 2.0
        if fill:
            cv.create_oval(x0, y0, x0 + 2 * r, y1, fill=fill, outline="")
            cv.create_rectangle(x0 + r, y0, x1 - r, y1, fill=fill, outline="")
            cv.create_oval(x1 - 2 * r, y0, x1, y1, fill=fill, outline="")
        if outline:
            cv.create_line(x0 + r, y0, x1 - r, y0, fill=outline, width=width)
            cv.create_line(x0 + r, y1, x1 - r, y1, fill=outline, width=width)
            cv.create_arc(x0, y0, x0 + 2 * r, y1, start=90, extent=180,
                          style="arc", outline=outline, width=width)
            cv.create_arc(x1 - 2 * r, y0, x1, y1, start=270, extent=180,
                          style="arc", outline=outline, width=width)

    def _show_tip(self, text, color):
        text = (text or "").strip()
        if not text:
            self._hide_tip()
            return
        f = self.f_tip
        max_w = 380
        tw = f.measure(text)
        if tw + 40 > max_w:
            while text and f.measure(text + "…") + 40 > max_w:
                text = text[:-1]
            text = text + "…"
            tw = f.measure(text)
        w = max(74, tw + 40)
        h = 28
        if (text, color) == self._tip_key:
            self._place_tip(w, h)          # stay glued to the capsule while dragging
            return
        self._tip_key = (text, color)

        cv = self.tip_cv
        cv.configure(width=w, height=h)
        cv.delete("all")
        self._capsule(cv, 0, 0, w - 1, h - 1, fill=self.C_TIP_BG,
                      outline=self.C_TIP_BORDER, width=1)
        cv.create_oval(12, h / 2 - 3, 18, h / 2 + 3, fill=color, outline="")
        cv.create_text(24, h / 2, text=text, anchor="w", fill=self.C_TIP_FG, font=f)
        self._place_tip(w, h)

    def _place_tip(self, w, h):
        x = int(self._x + self.W // 2 - w // 2)
        sw = self.root.winfo_screenwidth()
        x = max(4, min(x, sw - w - 4))
        y = int(self._y + self.PILL_TOP - h - 8)
        if y < 2:
            y = self._y + self.H + 8
        self.tip.geometry(f"{w}x{h}+{x}+{y}")
        self.tip.deiconify()

    def _hide_tip(self):
        if self._tip_key is not None:
            self._tip_key = None
            self.tip.withdraw()

    def run(self):
        self.root.mainloop()


# ----------------------------------------------------------------------------
# System tray icon (pystray) — always visible, left click toggles the mic
# ----------------------------------------------------------------------------

class TrayIcon:
    """Tray icon: left click = mic toggle, right click = full menu."""

    def __init__(self, cfg, worker, ui):
        self.cfg, self.worker, self.ui = cfg, worker, ui
        self.T = T_(cfg)
        self._icon = None
        self._img_idle = None
        self._img_rec = None
        self._last_state = None
        self._build_images()
        self._build()

    def _build_images(self):
        size = 32
        base = None
        try:
            p = _resource_path("icon.ico")
            if os.path.isfile(p):
                base = _PILImage.open(p)
                base.load()
                base = base.convert("RGBA").resize((size, size))
        except Exception:
            base = None
        if base is None:
            base = self._draw_fallback(size)
        self._img_idle = base
        self._img_rec = self._overlay_rec(base, size)

    @staticmethod
    def _draw_fallback(size):
        from PIL import ImageDraw
        img = _PILImage.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, size - 2, size - 2), radius=size // 3,
                            fill=(255, 255, 255, 255), outline=(200, 204, 210, 255))
        d.ellipse((size // 2 - 7, 5, size // 2 + 7, 19), fill=(60, 64, 67, 255))
        d.rounded_rectangle((size // 2 - 3, 19, size // 2 + 3, 23), 2,
                            fill=(60, 64, 67, 255))
        d.arc((size // 2 - 8, 13, size // 2 + 8, 28), 15, 165,
              fill=(60, 64, 67, 255), width=2)
        return img

    @staticmethod
    def _overlay_rec(base, size):
        from PIL import ImageDraw
        img = base.copy()
        d = ImageDraw.Draw(img)
        r = max(6, size // 4)
        cx, cy = size - r - 1, size - r - 1
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(220, 38, 38, 255),
                  outline=(255, 255, 255, 255), width=1)
        return img

    def _build(self):
        T, worker, ui = self.T, self.worker, self.ui

        def action(fn):
            """pystray actions take exactly (icon, item) — close over fn."""
            def _a(icon, item):
                fn()
            return _a

        lang_items = []
        for val, lab in (("auto", T["lang_auto"]), ("bn", T["lang_bn"]),
                         ("en", T["lang_en"])):
            lang_items.append(_TrayItem(
                lab, action(lambda v=val: ui.post(lambda: ui._set_lang(v))),
                radio=True,
                checked=lambda item, v=val: worker.lang_mode == v))
        lang_menu = _TrayMenu(*lang_items)

        engines = [("auto", T["eng_auto"]), ("sarvam", "Sarvam AI"),
                   ("groq", "Groq Whisper"), ("openai", "OpenAI"),
                   ("google_free", T["eng_google"])]
        if STT._fw_available():
            engines.append(("local", "Whisper offline"))
        eng_items = []
        for val, lab in engines:
            eng_items.append(_TrayItem(
                lab, action(lambda v=val: ui.post(lambda: ui._set_engine(v))),
                radio=True,
                checked=lambda item, v=val: (self.cfg.get("engine") or "auto") == v))
        eng_menu = _TrayMenu(*eng_items)

        menu = pystray.Menu(
            _TrayItem(T["tray_mic"], lambda icon, item: worker.command("toggle"),
                      default=True),
            pystray.Menu.SEPARATOR,
            _TrayItem(T["menu_lang"], lang_menu),
            _TrayItem(T["menu_engine"], eng_menu),
            _TrayItem(T["menu_settings"], lambda icon, item: ui.post(ui.open_settings)),
            pystray.Menu.SEPARATOR,
            _TrayItem(T["exit"], lambda icon, item: ui.post(ui.exit)),
        )
        self._icon = pystray.Icon("VoiceTyper", self._img_idle,
                                  f"{APP_TITLE} {APP_VERSION}", menu)

    def start(self):
        try:
            self._icon.run_detached()
        except Exception:
            logging.exception("tray detached run failed — using a thread")
            threading.Thread(target=self._icon.run, daemon=True,
                             name="tray-icon").start()

    def stop(self):
        try:
            if self._icon:
                self._icon.stop()
        except Exception:
            pass

    def update_state(self, state):
        """Mirror the recording state onto the tray icon (red dot)."""
        if not self._icon:
            return
        if state == self._last_state:
            return
        self._last_state = state
        try:
            self._icon.icon = self._img_rec if state == "recording" else self._img_idle
        except Exception:
            pass


# ----------------------------------------------------------------------------
# Global hotkeys
# ----------------------------------------------------------------------------

# ----------------------------------------------------------------------------
# Settings window + hotkey capture (modern apps configure without JSON edits)
# ----------------------------------------------------------------------------

class _HotkeyDialog:
    """Modal that captures a key combination as a pynput hotkey string."""

    _MOD_SYM = {"Control_L": "<ctrl>", "Control_R": "<ctrl>",
                "Alt_L": "<alt>", "Alt_R": "<alt>",
                "Shift_L": "<shift>", "Shift_R": "<shift>",
                "Super_L": "<cmd>", "Super_R": "<cmd>",
                "Meta_L": "<cmd>", "Meta_R": "<cmd>"}
    _SPECIAL = {"space": "<space>", "Tab": "<tab>", "Return": "<enter>",
                "Enter": "<enter>", "KP_Enter": "<enter>", "Prior": "<page_up>",
                "Next": "<page_down>", "Home": "<home>", "End": "<end>",
                "Insert": "<insert>", "Delete": "<delete>",
                "Caps_Lock": "<caps_lock>", "Scroll_Lock": "<scroll_lock>",
                "Print": "<print_screen>", "Pause": "<pause>", "Up": "<up>",
                "Down": "<down>", "Left": "<left>", "Right": "<right>",
                "BackSpace": "<backspace>", "Menu": "<menu>"}

    def __init__(self, parent, T):
        import tkinter as tk
        self.result = None
        top = tk.Toplevel(parent)
        self._top = top
        top.title(T["hk_capture"])
        top.resizable(False, False)
        top.attributes("-topmost", True)
        top.configure(bg="#FFFFFF")
        frm = tk.Frame(top, bg="#FFFFFF", padx=22, pady=16)
        frm.pack()
        tk.Label(frm, text=T["hk_capture"], bg="#FFFFFF", fg="#202124",
                 font=("Nirmala UI", 12, "bold")).pack(anchor="w")
        tk.Label(frm, text=T["hk_hint"], bg="#FFFFFF", fg="#5F6368",
                 font=("Nirmala UI", 9)).pack(anchor="w", pady=(4, 12))
        self._lbl = tk.Label(frm, text="· · ·", bg="#F1F3F4", fg="#1A73E8",
                             font=("Nirmala UI", 14, "bold"), width=30, pady=10)
        self._lbl.pack()
        btns = tk.Frame(frm, bg="#FFFFFF")
        btns.pack(pady=(14, 0))
        tk.Button(btns, text=T["hk_clear"], command=lambda: self._close(""),
                  bg="#FFFFFF", relief="groove").pack(side="left", padx=6)
        tk.Button(btns, text=T["s_cancelbtn"], command=lambda: self._close(None),
                  bg="#FFFFFF", relief="groove").pack(side="left", padx=6)
        top.bind("<Key>", self._on_key)
        top.protocol("WM_DELETE_WINDOW", lambda: self._close(None))
        self._center()
        top.grab_set()
        top.focus_set()
        parent.wait_window(top)

    def _center(self):
        try:
            t = self._top
            t.update_idletasks()
            w, h = t.winfo_width(), t.winfo_height()
            x = (t.winfo_screenwidth() - w) // 2
            y = (t.winfo_screenheight() - h) // 3
            t.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

    def _close(self, val):
        self.result = val
        try:
            self._top.grab_release()
            self._top.destroy()
        except Exception:
            pass

    def _on_key(self, e):
        ks = e.keysym
        if ks == "Escape":
            self._close(None)
            return
        mods = []
        st = int(e.state)
        if st & 0x0004:
            mods.append("<ctrl>")
        if (st & 0x0008) or (st & 0x08000):
            mods.append("<alt>")
        if st & 0x0001:
            mods.append("<shift>")
        if st & 0x0080:
            mods.append("<cmd>")
        if ks in self._MOD_SYM:            # waiting for the final normal key
            self._show("+".join(mods + [self._MOD_SYM[ks]]))
            return
        if len(ks) == 1:
            part = ks.upper() if "<shift>" in mods else ks.lower()
        elif ks.startswith("F") and ks[1:].isdigit():
            part = f"<{ks.lower()}>"
        elif ks in self._SPECIAL:
            part = self._SPECIAL[ks]
        else:
            part = f"<{ks.lower()}>"
        combo = "+".join(dict.fromkeys(mods + [part]))
        try:
            _pkey.HotKey.parse(combo)
        except Exception:
            self._show(combo, bad=True)
            return
        self._close(combo)

    def _show(self, text, bad=False):
        self._lbl.configure(text=text or "· · ·",
                            fg="#D93025" if bad else "#1A73E8")


class SettingsUI:
    """Settings window — every option lives in the UI, not in JSON."""

    BG = "#FFFFFF"
    FG = "#202124"
    MUTED = "#5F6368"
    ACCENT = "#1A73E8"

    def __init__(self, ui):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.ui = ui
        self.cfg = ui.cfg
        self.worker = ui.worker
        self.T = T_(self.cfg)
        T = self.T

        self.win = tk.Toplevel(ui.root)
        w = self.win
        w.title(f'{T["s_title"]} — {T["app"]}')
        w.configure(bg=self.BG)
        w.resizable(False, False)
        w.attributes("-topmost", True)
        self._vals = {
            "engine": self.cfg.get("engine") or "auto",
            "lang": self.worker.lang_mode,
            "out": self.cfg.get("output_mode", "paste"),
            "mic": self.cfg.get("input_device") or "",
            "autostop": bool(self.cfg.get("auto_stop", True)),
            "silence": int(self.cfg.get("auto_stop_silence_ms", 2000)),
            "beep": bool(self.cfg.get("beep", True)),
            "hk_toggle": (self.cfg.get("hotkey_toggle") or "").strip(),
            "hk_ptt": (self.cfg.get("hotkey_ptt") or "").strip(),
            "hk_lang": (self.cfg.get("hotkey_language") or "").strip(),
            "hk_cancel": (self.cfg.get("hotkey_cancel") or "").strip(),
            "startup": _startup_enabled(),
        }

        body = tk.Frame(w, bg=self.BG)
        body.pack(fill="both", expand=True)
        pad = {"padx": 18, "pady": (7, 0)}

        def head(parent, text):
            tk.Label(parent, text=text, bg=self.BG, fg=self.MUTED,
                     font=("Nirmala UI", 9, "bold")).pack(anchor="w",
                                                          padx=18, pady=(14, 2))

        # -- engine / language / output / mic ---------------------------------
        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        tk.Label(row, text=T["s_engine"], bg=self.BG, fg=self.FG,
                 font=("Nirmala UI", 10), width=13, anchor="w").pack(side="left")
        engs = ["auto", "sarvam", "groq", "openai", "google_free"]
        if STT._fw_available():
            engs.append("local")
        self._cb_engine = ttk.Combobox(row, values=engs, state="readonly", width=16)
        self._cb_engine.set(self._vals["engine"])
        self._cb_engine.pack(side="left")

        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        tk.Label(row, text=T["s_lang"], bg=self.BG, fg=self.FG,
                 font=("Nirmala UI", 10), width=13, anchor="w").pack(side="left")
        self._cb_lang = ttk.Combobox(row, values=["auto", "bn", "en"],
                                     state="readonly", width=16)
        self._cb_lang.set(self._vals["lang"])
        self._cb_lang.pack(side="left")

        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        tk.Label(row, text=T["s_output"], bg=self.BG, fg=self.FG,
                 font=("Nirmala UI", 10), width=13, anchor="w").pack(side="left")
        self._var_out = tk.StringVar(value=self._vals["out"])
        ttk.Radiobutton(row, text=T["out_paste"], value="paste",
                        variable=self._var_out).pack(side="left")
        ttk.Radiobutton(row, text=T["out_type"], value="type",
                        variable=self._var_out).pack(side="left", padx=(14, 0))

        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        tk.Label(row, text=T["s_mic"], bg=self.BG, fg=self.FG,
                 font=("Nirmala UI", 10), width=13, anchor="w").pack(side="left")
        mics = [T["s_mic_auto"]]
        try:
            for d in sd.query_devices():
                if d.get("max_input_channels", 0) > 0:
                    n = (d.get("name") or "").strip()
                    if n and n not in mics:
                        mics.append(n)
        except Exception:
            pass
        self._cb_mic = ttk.Combobox(row, values=mics, width=38)
        cur = self._vals["mic"]
        self._cb_mic.set(cur if cur and cur in mics else mics[0])
        self._cb_mic.pack(side="left")

        # -- behaviour ----------------------------------------------------------
        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        self._var_auto = tk.BooleanVar(value=self._vals["autostop"])
        ttk.Checkbutton(row, text=T["s_autostop"],
                        variable=self._var_auto).pack(side="left")
        tk.Label(row, text="   " + T["s_silence"], bg=self.BG, fg=self.MUTED,
                 font=("Nirmala UI", 9)).pack(side="left")
        self._sp_sil = tk.Spinbox(row, from_=300, to=10000, increment=100,
                                  width=7, justify="center")
        self._sp_sil.delete(0, "end")
        self._sp_sil.insert(0, str(self._vals["silence"]))
        self._sp_sil.pack(side="left", padx=(4, 0))

        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        self._var_beep = tk.BooleanVar(value=self._vals["beep"])
        ttk.Checkbutton(row, text=T["s_beep"], variable=self._var_beep).pack(side="left")

        # -- hotkeys ------------------------------------------------------------
        head(body, T["s_hotkeys"].upper())
        self._hk_labels = {}
        for key, label in (("hk_toggle", T["hk_toggle"]), ("hk_ptt", T["hk_ptt"]),
                           ("hk_lang", T["hk_lang"]), ("hk_cancel", T["hk_cancel"])):
            row = tk.Frame(body, bg=self.BG)
            row.pack(fill="x", **pad)
            tk.Label(row, text=label, bg=self.BG, fg=self.FG,
                     font=("Nirmala UI", 10), width=26, anchor="w").pack(side="left")
            val = self._vals[key]
            lab = tk.Label(row, text=pretty_hotkey(val) if val else T["hk_empty"],
                           bg="#F1F3F4", fg=self.ACCENT,
                           font=("Nirmala UI", 9, "bold"), padx=8, pady=2)
            lab.pack(side="left")
            self._hk_labels[key] = lab
            ttk.Button(row, text=T["hk_change"], width=9,
                       command=lambda k=key: self._capture(k)).pack(side="left", padx=(8, 0))

        # -- startup ------------------------------------------------------------
        row = tk.Frame(body, bg=self.BG)
        row.pack(fill="x", **pad)
        self._var_startup = tk.BooleanVar(value=self._vals["startup"])
        ttk.Checkbutton(row, text=T["s_startup"],
                        variable=self._var_startup).pack(side="left")

        # -- buttons ------------------------------------------------------------
        btns = tk.Frame(body, bg=self.BG)
        btns.pack(fill="x", pady=(18, 16))
        ttk.Button(btns, text=T["s_save"], command=self._save).pack(side="right",
                                                                    padx=18)
        ttk.Button(btns, text=T["s_cancelbtn"], command=self._close).pack(side="right")

        self._center(560)
        w.protocol("WM_DELETE_WINDOW", self._close)
        w.bind("<Escape>", lambda e: self._close())
        w.transient(ui.root)

    def _center(self, width):
        try:
            self.win.update_idletasks()
            h = self.win.winfo_reqheight()
            x = (self.win.winfo_screenwidth() - width) // 2
            y = (self.win.winfo_screenheight() - h) // 3
            self.win.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

    def _capture(self, key):
        try:
            res = _HotkeyDialog(self.win, self.T).result
        except Exception:
            logging.exception("hotkey dialog failed")
            return
        if res is None:
            return
        self._vals[key] = res
        self._hk_labels[key].configure(
            text=pretty_hotkey(res) if res else self.T["hk_empty"])

    def _save(self):
        T = self.T
        try:
            sil = int(float(self._sp_sil.get()))
        except Exception:
            sil = 2000
        sil = max(300, min(10000, sil))
        # engine (reuses the capsule logic — it checks missing keys too)
        eng = self._cb_engine.get()
        if eng != (self.cfg.get("engine") or "auto"):
            self.ui._set_engine(eng)
        # language / output / behaviour
        self.ui._set_lang(self._cb_lang.get())
        self.cfg["output_mode"] = self._var_out.get()
        self.cfg["auto_stop"] = bool(self._var_auto.get())
        self.cfg["auto_stop_silence_ms"] = sil
        self.cfg["beep"] = bool(self._var_beep.get())
        # microphone — reset the cached probe so the next session re-picks it
        mic = self._cb_mic.get().strip()
        if mic == self.T["s_mic_auto"]:
            mic = ""
        if mic != (self.cfg.get("input_device") or ""):
            self.cfg["input_device"] = mic
            self.worker._dev = None
        # hotkeys
        self.cfg["hotkey_toggle"] = self._vals["hk_toggle"]
        self.cfg["hotkey_ptt"] = self._vals["hk_ptt"]
        self.cfg["hotkey_language"] = self._vals["hk_lang"]
        self.cfg["hotkey_cancel"] = self._vals["hk_cancel"]
        # startup
        want_start = bool(self._var_startup.get())
        if want_start != _startup_enabled():
            if not _set_startup(want_start):
                self.worker.set_message(T["s_hotkey_fail"], 6.0)
        save_config(self.cfg)
        if getattr(self.ui, "on_hotkeys_changed", None):
            try:
                self.ui.on_hotkeys_changed()
            except Exception:
                logging.exception("hotkey restart failed")
                self.worker.set_message(T["s_hotkey_fail"], 8.0)
        self.worker.set_message(T["s_saved"], 3.0)
        self._close()

    def _close(self):
        try:
            self.win.grab_release()
            self.win.destroy()
        except Exception:
            pass


def start_hotkeys(cfg, worker):
    pairs = (("hotkey_toggle", "toggle"), ("hotkey_language", "lang"),
             ("hotkey_cancel", "cancel"))
    hotkeys = {}
    for key, cmd in pairs:
        v = (cfg.get(key) or "").strip()
        if not v:
            continue
        try:
            _pkey.HotKey.parse(v)          # validate before registering
        except Exception:
            logging.warning("invalid hotkey %s=%r skipped", key, v)
            continue
        hotkeys[v] = (lambda c=cmd: worker.command(c))
    if not hotkeys:
        hotkeys = {DEFAULT_CONFIG["hotkey_toggle"]: lambda: worker.command("toggle")}
    try:
        listener = _pkey.GlobalHotKeys(hotkeys)
        listener.start()
        return listener
    except Exception:
        logging.exception("hotkey setup failed")
        worker.set_message(T_(cfg)["hotkey_error"], 10.0)
        return None


class _PushToTalk(_pkey.Listener):
    """HOLD the hotkey to record, release to transcribe (modern push-to-talk).

    A very short tap (< 350 ms) cancels instead of transcribing, so an
    accidental press never types junk.
    """

    TAP_CANCEL_S = 0.35

    def __init__(self, combo, worker):
        self._keys = set(_pkey.HotKey.parse(combo))
        self._state = set()
        self._worker = worker
        self._armed = False
        self._t0 = 0.0
        super().__init__(on_press=self._on_press, on_release=self._on_release)

    def _on_press(self, key, injected):
        if injected:
            return
        key = self.canonical(key)
        if key in self._keys and key not in self._state:
            self._state.add(key)
            if self._state == self._keys and not self._armed \
                    and self._worker.state == "idle":
                self._armed = True
                self._t0 = time.time()
                self._worker.command("start")

    def _on_release(self, key, injected):
        if injected:
            return
        key = self.canonical(key)
        if key in self._state:
            self._state.discard(key)
        if self._armed and key in self._keys:
            self._armed = False
            if time.time() - self._t0 < self.TAP_CANCEL_S:
                self._worker.command("cancel")
            else:
                self._worker.command("stop")


def start_ptt(cfg, worker):
    combo = (cfg.get("hotkey_ptt") or "").strip()
    if not combo:
        return None
    try:
        _pkey.HotKey.parse(combo)
    except Exception:
        logging.warning("invalid ptt hotkey %r skipped", combo)
        return None
    try:
        ptt = _PushToTalk(combo, worker)
        ptt.start()
        return ptt
    except Exception:
        logging.exception("ptt setup failed")
        return None


# ----------------------------------------------------------------------------
# CLI helpers + main
# ----------------------------------------------------------------------------

def run_check():
    print(f"Voice Typing {APP_VERSION} — diagnostics")
    print("python :", sys.version.split()[0])
    try:
        devs = sd.query_devices()
        ins = [(i, d["name"]) for i, d in enumerate(devs)
               if d.get("max_input_channels", 0) > 0]
        print("mics   :", ins if ins else "NONE FOUND!")
    except Exception as e:
        print("mics   : query failed:", e)
    cfg = load_config()
    stt = STT(cfg)
    print("engine :", stt.engine, "|", stt.label)
    try:
        r = requests.get("https://www.google.com/generate_204", timeout=6)
        print("net    :", "OK" if r.status_code == 204 else f"HTTP {r.status_code}")
    except Exception as e:
        print("net    : FAIL", e)


def run_mic_test():
    print("মাইক টেস্ট: এখন ৪ সেকেন্ড কথা বলুন ...")
    levels = []

    def cb(indata, n, t, status):
        rms = float(np.sqrt(np.mean(indata * indata)))
        levels.append(rms)
        print(f"  level {rms:0.4f}  " + "#" * int(min(1.0, rms / 0.05) * 40))

    try:
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                            blocksize=1600, callback=cb):
            time.sleep(4.0)
    except Exception as e:
        print("মাইক খোলা যায়নি:", e)
        return
    peak = max(levels) if levels else 0.0
    print(f"peak: {peak:0.4f}")
    print("মাইক ঠিক আছে ✔" if peak > 0.01 else "শব্দ খুব কম — মাইক/ডিভাইস চেক করুন")


def main(argv):
    if "--check" in argv:
        run_check()
        return 0
    if "--mic-test" in argv:
        run_mic_test()
        return 0

    setup_logging()
    logging.info("=== Voice Typing %s starting (pid %s) ===", APP_VERSION, os.getpid())

    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
    except OSError:
        _user32.MessageBoxW(0, TEXTS["bn"]["already_running"], APP_TITLE, 0x40)
        return 1
    try:
        with open(PID_PATH, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass

    cfg = load_config()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    worker = VoiceWorker(cfg)
    worker.start()

    holder = {}                      # live listeners, restartable from Settings

    def on_exit():
        shutdown(ui, tray, holder, worker)

    ui = StatusUI(cfg, worker, on_exit)

    tray = None
    if HAS_TRAY:
        try:
            tray = TrayIcon(cfg, worker, ui)
            tray.start()
        except Exception:
            logging.exception("tray icon failed")
            tray = None
    ui.tray = tray

    def restart_hotkeys():
        for k in ("hk", "ptt"):
            old = holder.get(k)
            if old:
                try:
                    old.stop()
                except Exception:
                    pass
        holder["hk"] = start_hotkeys(cfg, worker)
        holder["ptt"] = start_ptt(cfg, worker)

    ui.on_hotkeys_changed = restart_hotkeys
    holder["hk"] = start_hotkeys(cfg, worker)
    holder["ptt"] = start_ptt(cfg, worker)

    ui.run()
    return 0


def shutdown(ui, tray, holder, worker):
    if tray:
        try:
            tray.stop()
        except Exception:
            pass
    for k in ("hk", "ptt"):
        lst = holder.get(k)
        if lst:
            try:
                lst.stop()
            except Exception:
                pass
    worker.command("quit")
    try:
        ui.root.destroy()
    except Exception:
        pass
    try:
        os.remove(PID_PATH)
    except Exception:
        pass
    logging.info("stopped")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:
        # pythonw swallows stderr — make sure fatal errors reach the log
        try:
            setup_logging()
            logging.exception("fatal error")
        except Exception:
            pass
        raise
