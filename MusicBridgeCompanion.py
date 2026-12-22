import asyncio
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg
from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageOps
from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager
)
from winsdk.windows.storage.streams import DataReader

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# This app never sends keys or mouse input to WoW. It only
#   * reads one 2x2 pixel patch in the screen corner (what the addon draws there),
#   * writes slot_N.tga files into the addon folder, and
#   * controls Spotify through Windows' media-session API.
# The addon decides on its own when to load the next slot.

APP_VERSION = "1.4.0"  # keep in step with ADDON_VERSION in SpotifyBridge.lua

# Update check: asks GitHub once at start and then once a day whether a newer
# release exists. Nothing about the user or the game is sent. Turn it off from
# the tray menu ("Check for updates").
RELEASES_API_URL = "https://api.github.com/repos/docjones72/MusicBridge/releases/latest"
RELEASES_PAGE_URL = "https://github.com/docjones72/MusicBridge/releases/latest"
UPDATE_CHECK_INTERVAL = 24 * 60 * 60
UPDATE_AVAILABLE = None  # newer version string once found; also shown in game
# Testing only: set SPOTIFYBRIDGE_PRETEND_VERSION=0.9.0 to see the update notice.
UPDATE_COMPARE_VERSION = os.environ.get("SPOTIFYBRIDGE_PRETEND_VERSION") or APP_VERSION
MAX_SLOTS = 4000
TGA_W = 320
TGA_H = 74
SLOTS_SUBFOLDER = "Slots"
STATUS_FILE = "status.tga"
# Song text is drawn in white and coloured by the addon. This 4x2 marker tells
# the addon the companion draws white text (older companions drew green titles).
INK = (255, 255, 255, 255)
INK_FILE = "ink.tga"
# Tells the addon which companion version is installed, through the image's
# size (the addon can't read pixel colours): width = 100*major + minor,
# height = patch + 1. Example: 1.2.0 -> 102 x 1.
VERSION_FILE = "version.tga"


def version_image_size(version=None):
    parts = [int(p) for p in (version or APP_VERSION).split(".")[:3]]
    parts += [0] * (3 - len(parts))
    return 100 * parts[0] + parts[1], parts[2] + 1

# Compact view image (slot_<n>c.tga), read by the addon's small square view.
# Four 16 px rows: title fixed, title scrolling, artist fixed, artist scrolling.
# Text that fits goes in the fixed row; longer text goes in the scrolling row,
# repeated so the pattern loops seamlessly across the 1024 px width. The addon
# shows both rows of each pair, so it never needs to know which one is used.
COMPACT_W, COMPACT_ROW_H = 1024, 16
COMPACT_VIEW_PX = 150   # width the addon shows at once (1:1 in game)
COMPACT_GAP_PX = 40     # space between repeats of scrolling text

# Album art (slot_<n>a.tga): a small square cover, or a 1x1 blank without one.
ART_SIZE = 128
ART_CHECK_DELAYS = (0.0, 1.0, 3.0)  # the cover often arrives a moment after the title

# Song time, sent through image sizes like the version number. A number v is an
# image (v % 1024) + 1 wide and v // 1024 + 1 high.
#   slot_<n>d.tga: song length in seconds; 8 rows taller while playing.
#   slot_<n>p.tga: playing: the clock time the song started, modulo 8192.
#                  paused:  the position in seconds.
# With a start time the addon can count by itself, so the file stays right
# however long it waits to be loaded.
TIME_UNIT = 1024
TIME_LIMIT = 8192            # longer than this (2h16m): no song time
TIME_PLAYING_ROWS = 8
TIME_CHANGE_SECONDS = 1.5    # smaller differences are just rounding
STATUS_INTERVAL_SECONDS = 2.0
DEBOUNCE_SECONDS = 0.35
POLL_INTERVAL_SECONDS = 0.5
REFRESH_COOLDOWN_MS = 750
THEME_POLL_INTERVAL_MS = 2000
PROCESS_CACHE_SECONDS = 1.0

# The addon paints the signal pixel (slot, 255 - slot, 90) while idle, so we
# always know which slot it is showing. We keep the next few slots filled with
# the current song; the addon loads the next one when something triggers it
# (Prev/Play/Next, leaving combat, zoning).
SLOT_B_BASE = 80      # blue channel = 80 + 10 * (slot // 256)
SLOT_B_STEP = 10
STAGE_AHEAD = 3
KEEP_BEHIND = 3      # full-size slots kept behind the current one; older ones shrink to a blank
IDLE_READ_INTERVAL_SECONDS = 0.25   # slot read rate while WoW is open but not in front
# Each read makes Windows copy a frame from the game, so reading too often makes
# WoW stutter. 0.15s still catches every button flash (the addon shows them 0.25s).
FOCUSED_READ_INTERVAL_SECONDS = 0.15
NO_READBACK_WARN_SECONDS = 20.0

CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "SpotifyBridgeCompanion",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LOG_PATH = os.path.join(CONFIG_DIR, "companion.log")

DWMWA_CLOAKED = 14
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
TH32CS_SNAPPROCESS = 0x00000002
ERROR_ALREADY_EXISTS = 183

MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_F13 = 0x7C
WM_HOTKEY = 0x0312
HOTKEY_ID_REFRESH = 1
PM_REMOVE = 0x0001

WOW_PROCESS_NAMES = {
    "wow.exe",
    "wow_forever.exe",
    "wowforever.exe",
    "wowclassic.exe",
}
SPOTIFY_PROCESS_NAMES = {
    "spotify.exe",
}

# Players the companion can follow. Each one is found among Windows' media
# sessions by its app id (session_ids), and is "running" when one of its
# processes is open. YouTube Music is followed only as an installed app (the
# web app installed from Chrome or Edge, or the desktop app), never a browser
# tab, so another tab's video can't be picked up by mistake.
MUSIC_SOURCES = {
    "spotify": {
        "name": "Spotify",
        "session_ids": ("spotify",),
        "processes": SPOTIFY_PROCESS_NAMES,
        "start_apps": ("Spotify",),
    },
    "apple_music": {
        "name": "Apple Music",
        "session_ids": ("applemusic", "itunes"),
        "processes": {"applemusic.exe", "itunes.exe"},
        "start_apps": ("Apple Music", "iTunes"),
    },
    "youtube_music": {
        "name": "YouTube Music",
        "session_ids": (
            "cinhimbnkkaeohfgghhklpknlkffjgod",  # YouTube Music installed from Chrome or Edge
            "youtube-music",                     # th-ch YouTube Music desktop app
            "youtubemusic",
            "ytmdesktop",
        ),
        # The web app runs inside chrome.exe / msedge.exe, so it counts as running
        # once Windows shows its media session; the desktop app also by process.
        "processes": {"youtube music.exe", "youtube music desktop app.exe"},
        "start_apps": ("YouTube Music",),
        "missing_hint": (
            "Couldn't find the YouTube Music app.\n\n"
            "Open music.youtube.com in Chrome or Edge and click Install in the "
            "address bar, then try again."
        ),
    },
}
DEFAULT_MUSIC_SOURCE = "spotify"
MUSIC_PROCESS_NAMES = set().union(
    *(s["processes"] for s in MUSIC_SOURCES.values() if s["processes"])
)


def source_info(source):
    return MUSIC_SOURCES.get(source) or MUSIC_SOURCES[DEFAULT_MUSIC_SOURCE]

# ---------------------------------------------------------------------------
# Logging (the app usually runs without a console, so errors go to a file)
# ---------------------------------------------------------------------------

logger = logging.getLogger("spotifybridge")


def setup_logging():
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        file_handler = RotatingFileHandler(
            LOG_PATH, maxBytes=256 * 1024, backupCount=1, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s"))
        logger.addHandler(file_handler)
    except OSError:
        pass
    try:
        logger.addHandler(logging.StreamHandler(sys.stdout))
    except Exception:
        pass


def log_msg(msg):
    try:
        logger.info(msg)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Single instance
# ---------------------------------------------------------------------------

_instance_mutex = None


def acquire_single_instance():
    """Return False if another copy of the companion is already running."""
    global _instance_mutex
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _instance_mutex = kernel32.CreateMutexW(None, False, "Local\\SpotifyBridgeCompanion")
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class HoverTooltip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip_window = None
        self.bg = "#2b2b2b"
        self.fg = "#f0f0f0"
        self.border = "#555555"
        self.widget.bind("<Enter>", self._show, add="+")
        self.widget.bind("<Leave>", self._hide, add="+")
        self.widget.bind("<ButtonPress>", self._hide, add="+")
        self.widget.bind("<Destroy>", self._on_destroy, add="+")

    def set_text(self, text):
        self.text = text
        if self.tip_window and self.tip_window.winfo_exists():
            for child in self.tip_window.winfo_children():
                if isinstance(child, tk.Label):
                    child.config(text=self.text)

    def set_theme(self, bg, fg, border):
        self.bg = bg
        self.fg = fg
        self.border = border
        if self.tip_window and self.tip_window.winfo_exists():
            self.tip_window.configure(bg=self.border)
            for child in self.tip_window.winfo_children():
                if isinstance(child, tk.Label):
                    child.config(bg=self.bg, fg=self.fg)

    def _show(self, _event=None):
        if self.tip_window or not self.text:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tw.configure(bg=self.border)
        label = tk.Label(
            tw,
            text=self.text,
            justify="left",
            background=self.bg,
            foreground=self.fg,
            padx=6,
            pady=4,
            font=("Segoe UI", 9),
        )
        label.pack(padx=1, pady=1)
        self.tip_window = tw

    def _hide(self, _event=None):
        if self.tip_window:
            try:
                self.tip_window.destroy()
            except Exception:
                pass
            self.tip_window = None

    def _on_destroy(self, _event=None):
        self._hide()


def is_windows_dark_mode():
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
    except OSError:
        return False


def apply_titlebar_theme(window, is_dark):
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        use_dark = ctypes.c_int(1 if is_dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(use_dark),
            ctypes.sizeof(use_dark),
        )
    except Exception:
        pass


def launch_spotify():
    candidates = [
        os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "Spotify.exe"),
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                subprocess.Popen([exe], shell=False)
                return True
            except OSError:
                pass
    try:
        os.startfile("spotify:")
        return True
    except OSError:
        return False


def _find_start_app_id(names):
    """App id of the first Start menu entry whose name matches, or None."""
    wanted = ",".join("'" + n.replace("'", "''") + "'" for n in names)
    script = (
        f"$n=@({wanted}); "
        "foreach($x in $n){ $a = Get-StartApps | Where-Object { $_.Name -eq $x } | "
        "Select-Object -First 1; if($a){ $a.AppID; break } }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out.splitlines()[0].strip() if out else None


def launch_source(source):
    """Start the chosen player. Returns True if a launch was attempted."""
    if source == "spotify":
        return launch_spotify()
    names = source_info(source)["start_apps"]
    if not names:
        return False
    app_id = _find_start_app_id(names)
    try:
        if app_id:
            os.startfile("shell:AppsFolder\\" + app_id)
            return True
    except OSError:
        pass
    return False


def _run_refresh_hotkey_listener(app_ui, stop_event):
    user32 = ctypes.windll.user32
    registered = user32.RegisterHotKey(
        None, HOTKEY_ID_REFRESH, MOD_CONTROL | MOD_SHIFT, VK_F13
    )
    if not registered:
        log_msg("Could not register global refresh hotkey (Ctrl+Shift+F13).")
        return

    msg = wintypes.MSG()
    try:
        while not stop_event.is_set():
            has_msg = user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE)
            if has_msg:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID_REFRESH:
                    app_ui.request_hotkey_refresh()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                time.sleep(0.05)
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID_REFRESH)


def parse_version(text):
    """'v1.2.0' -> (1, 2, 0); None if it isn't a plain version number."""
    text = (text or "").strip().lstrip("vV")
    parts = text.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def fetch_latest_version():
    """Newest published release on GitHub, as a version string, or None."""
    request = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"MusicBridgeCompanion/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        data = json.load(response)
    tag = data.get("tag_name") if isinstance(data, dict) else None
    return tag.strip().lstrip("vV") if parse_version(tag) else None


def is_newer_version(latest, current=None):
    a, b = parse_version(latest), parse_version(current or UPDATE_COMPARE_VERSION)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def load_config():
    """All saved settings as a dict (empty if there is no usable file)."""
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def update_config(**changes):
    """Merge changes into the saved settings and return the result."""
    data = load_config()
    data.update(changes)
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        tmp_path = CONFIG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        log_msg("Could not save settings:\n" + traceback.format_exc())
    return data


def load_saved_addon_dir():
    saved = load_config().get("addon_dir", "")
    if saved and os.path.isdir(saved):
        return saved
    return None


def save_addon_dir(addon_dir):
    update_config(addon_dir=addon_dir)


# ---------------------------------------------------------------------------
# Start with Windows (a value under the current user's Run key; no admin needed)
# ---------------------------------------------------------------------------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE = "SpotifyBridgeCompanion"
TRAY_ARG = "--tray"   # start hidden in the tray (used when Windows starts the app)


def _autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {TRAY_ARG}'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pythonw if os.path.isfile(pythonw) else sys.executable
    return f'"{exe}" "{os.path.abspath(__file__)}" {TRAY_ARG}'


def is_autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_VALUE)
            return True
    except OSError:
        return False


def refresh_autostart():
    """Point an existing Start with Windows entry at this copy of the app
    (the .exe was renamed from SpotifyBridgeCompanion to MusicBridgeCompanion)."""
    try:
        if is_autostart_enabled():
            set_autostart(True)
    except Exception:
        log_msg("Updating Start with Windows failed:" + "\n" + traceback.format_exc())


def set_autostart(enabled):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_VALUE, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        log_msg("Could not change Start with Windows:\n" + traceback.format_exc())
        return False


# ---------------------------------------------------------------------------
# System tray icon (plain Win32 through ctypes, so no extra packages)
# ---------------------------------------------------------------------------

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_TRAYICON = 0x0400 + 20   # WM_USER + 20
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
NIIF_INFO = 0x01
MF_STRING, MF_CHECKED, MF_SEPARATOR = 0x0000, 0x0008, 0x0800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x0002, 0x0080, 0x0100
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010
SM_CXSMICON, SM_CYSMICON = 49, 50
IDI_APPLICATION = 32512

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_TRAY_API = None


def _tray_api():
    """Private user32/shell32/kernel32 handles with 64-bit-safe signatures."""
    global _TRAY_API
    if _TRAY_API is not None:
        return _TRAY_API
    u = ctypes.WinDLL("user32", use_last_error=True)
    s = ctypes.WinDLL("shell32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    W = wintypes
    u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u.DefWindowProcW.restype = LRESULT
    u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    u.RegisterClassW.restype = W.ATOM
    u.CreateWindowExW.argtypes = [
        W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID,
    ]
    u.CreateWindowExW.restype = W.HWND
    u.DestroyWindow.argtypes = [W.HWND]
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    u.GetMessageW.restype = W.BOOL
    u.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
    u.DispatchMessageW.restype = LRESULT
    u.PostQuitMessage.argtypes = [ctypes.c_int]
    u.RegisterWindowMessageW.argtypes = [W.LPCWSTR]
    u.RegisterWindowMessageW.restype = W.UINT
    u.CreatePopupMenu.restype = W.HMENU
    u.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_size_t, W.LPCWSTR]
    u.SetMenuDefaultItem.argtypes = [W.HMENU, W.UINT, W.UINT]
    u.TrackPopupMenu.argtypes = [
        W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, W.LPVOID,
    ]
    u.TrackPopupMenu.restype = W.BOOL
    u.DestroyMenu.argtypes = [W.HMENU]
    u.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
    u.SetForegroundWindow.argtypes = [W.HWND]
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    u.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, ctypes.c_int, ctypes.c_int, W.UINT]
    u.LoadImageW.restype = W.HANDLE
    u.LoadIconW.argtypes = [W.HINSTANCE, W.LPVOID]
    u.LoadIconW.restype = W.HICON
    u.DestroyIcon.argtypes = [W.HICON]
    s.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    s.Shell_NotifyIconW.restype = W.BOOL
    k.GetModuleHandleW.argtypes = [W.LPCWSTR]
    k.GetModuleHandleW.restype = W.HMODULE
    _TRAY_API = (u, s, k)
    return _TRAY_API


class TrayIcon:
    """Notification-area icon with its own hidden window and message loop.

    menu_items() and on_command(cmd_id) / on_left_click() run on the tray
    thread; callers hand work to Tk with root.after.
    """

    CLASS_NAME = "SpotifyBridgeTrayWindow"

    def __init__(self, icon_path, tooltip, menu_items, on_command, on_left_click):
        self.icon_path = icon_path
        self.tooltip = tooltip
        self.menu_items = menu_items
        self.on_command = on_command
        self.on_left_click = on_left_click
        self.hwnd = None
        self.hicon = None
        self._own_icon = False
        self._taskbar_created = None
        self._wndproc = WNDPROC(self._wnd_proc)   # keep a reference for the callback
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        self._ready.wait(timeout=5.0)
        return bool(self.hwnd)

    def stop(self):
        if self.hwnd:
            u, _, _ = _tray_api()
            u.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(timeout=2.0)

    def set_tooltip(self, text):
        self.tooltip = text
        if self.hwnd:
            self._notify_icon(NIM_MODIFY, NIF_TIP)

    def notify(self, title, text):
        """Show a Windows notification from the tray icon."""
        if self.hwnd:
            self._notify_icon(NIM_MODIFY, NIF_INFO, info_title=title, info_text=text)

    def _notify_icon(self, action, flags, info_title="", info_text=""):
        _, s, _ = _tray_api()
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self.hicon
        nid.szTip = (self.tooltip or "")[:127]
        if flags & NIF_INFO:
            nid.szInfoTitle = info_title[:63]
            nid.szInfo = info_text[:255]
            nid.dwInfoFlags = NIIF_INFO
        return s.Shell_NotifyIconW(action, ctypes.byref(nid))

    def _load_icon(self, u):
        try:
            cx = u.GetSystemMetrics(SM_CXSMICON) or 16
            cy = u.GetSystemMetrics(SM_CYSMICON) or 16
            handle = u.LoadImageW(None, self.icon_path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
            if handle:
                self._own_icon = True
                return handle
        except Exception:
            pass
        return u.LoadIconW(None, IDI_APPLICATION)

    def _run(self):
        try:
            u, _, k = _tray_api()
            hinst = k.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = self.CLASS_NAME
            u.RegisterClassW(ctypes.byref(wc))
            self._taskbar_created = u.RegisterWindowMessageW("TaskbarCreated")
            hwnd = u.CreateWindowExW(
                0, self.CLASS_NAME, "SpotifyBridge tray", 0, 0, 0, 0, 0, None, None, hinst, None
            )
            if not hwnd:
                log_msg(f"Tray: could not create window (error {ctypes.get_last_error()}).")
                return
            self.hicon = self._load_icon(u)
            self.hwnd = hwnd
            if not self._notify_icon(NIM_ADD, NIF_MESSAGE | NIF_ICON | NIF_TIP):
                log_msg("Tray: Shell_NotifyIcon(NIM_ADD) failed; will retry when Explorer restarts.")
        except Exception:
            log_msg("Tray icon setup failed:\n" + traceback.format_exc())
            self.hwnd = None
            return
        finally:
            self._ready.set()

        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))

    def _show_menu(self, hwnd):
        u, _, _ = _tray_api()
        menu = u.CreatePopupMenu()
        try:
            default_id = None
            for item in self.menu_items():
                if item is None:
                    u.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                    continue
                cmd_id, text, checked = item
                if default_id is None:
                    default_id = cmd_id
                u.AppendMenuW(menu, MF_STRING | (MF_CHECKED if checked else 0), cmd_id, text)
            if default_id is not None:
                u.SetMenuDefaultItem(menu, default_id, 0)
            pt = wintypes.POINT()
            u.GetCursorPos(ctypes.byref(pt))
            u.SetForegroundWindow(hwnd)   # so the menu closes when you click elsewhere
            cmd = u.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None
            )
            u.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            u.DestroyMenu(menu)
        if cmd:
            self.on_command(cmd)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        u, s, _ = _tray_api()
        try:
            if msg == WM_TRAYICON:
                event = (lparam or 0) & 0xFFFF
                if event == WM_LBUTTONUP:
                    self.on_left_click()
                elif event == WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # Explorer restarted: put the icon back.
                self._notify_icon(NIM_ADD, NIF_MESSAGE | NIF_ICON | NIF_TIP)
                return 0
            if msg == WM_CLOSE:
                self._notify_icon(NIM_DELETE, 0)
                if self._own_icon and self.hicon:
                    u.DestroyIcon(self.hicon)
                    self._own_icon = False
                u.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self.hwnd = None
                u.PostQuitMessage(0)
                return 0
        except Exception:
            log_msg("Tray message failed:\n" + traceback.format_exc())
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)


def _normalize_addon_selection(selected_path):
    if not selected_path:
        return None
    norm = os.path.normpath(selected_path)
    if os.path.basename(norm).lower() != "spotifybridge":
        nested = os.path.join(norm, "SpotifyBridge")
        if os.path.isdir(nested):
            return nested
    return norm


DEFAULT_WOW_ROOT = r"C:\Program Files (x86)\World of Warcraft"
# Preferred order when several games have the addon and none is running.
GAME_FOLDER_ORDER = ["_forever_", "_retail_", "_classic_era_", "_anniversary_", "_classic_"]


def wow_install_roots():
    """Every World of Warcraft install folder we can find (registry first)."""
    roots = []
    for key_path in (r"SOFTWARE\WOW6432Node\Blizzard Entertainment\World of Warcraft",
                     r"SOFTWARE\Blizzard Entertainment\World of Warcraft"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                path = winreg.QueryValueEx(key, "InstallPath")[0]
        except OSError:
            continue
        path = os.path.normpath(path)
        # InstallPath can point at a game folder such as ..._retail_; use its parent.
        name = os.path.basename(path)
        if name.startswith("_") and name.endswith("_"):
            path = os.path.dirname(path)
        roots.append(path)
    roots.append(DEFAULT_WOW_ROOT)
    unique = []
    for r in roots:
        if os.path.isdir(r) and os.path.normcase(r) not in [os.path.normcase(u) for u in unique]:
            unique.append(r)
    return unique


def _addon_dir_in(game_dir):
    d = os.path.join(game_dir, "Interface", "AddOns", "SpotifyBridge")
    return d if os.path.isfile(os.path.join(d, "SpotifyBridge.lua")) else None


def find_all_addon_folders():
    """The MusicBridge addon folder of every installed game that has it."""
    found = []
    for root in wow_install_roots():
        try:
            names = os.listdir(root)
        except OSError:
            continue
        games = [n for n in names if n.startswith("_") and n.endswith("_")]
        games.sort(key=lambda n: (GAME_FOLDER_ORDER.index(n) if n in GAME_FOLDER_ORDER else 99, n))
        for game in games:
            d = _addon_dir_in(os.path.join(root, game))
            if d:
                found.append(d)
    return found


def running_wow_addon_folder():
    """The addon folder of the WoW game that is running right now, if it has the addon."""
    for pid in sorted(get_process_state(max_age=0)[0]):
        exe = _process_image_path(pid)
        if exe:
            d = _addon_dir_in(os.path.dirname(exe))
            if d:
                return d
    return None


def find_addon_folder(parent=None, force_prompt=False):
    if not force_prompt:
        running = running_wow_addon_folder()
        if running:
            save_addon_dir(running)
            return running

        saved = load_saved_addon_dir()
        if saved and os.path.isfile(os.path.join(saved, "SpotifyBridge.lua")):
            return saved

        for p in find_all_addon_folders():
            if os.path.isdir(p) and os.path.isfile(os.path.join(p, "SpotifyBridge.lua")):
                save_addon_dir(p)
                return p

        change_now = messagebox.askyesno(
            "MusicBridge Folder Not Detected",
            "Could not automatically detect the MusicBridge addon folder (named SpotifyBridge).\n\n"
            "Would you like to choose or change the destination folder now?",
            parent=parent,
        )
        if not change_now:
            return saved

    while True:
        messagebox.showinfo(
            "Locate the MusicBridge Addon Folder",
            "Please direct app to WoW AddOns folder.\n\n"
            "Typical path:\n"
            "World of Warcraft\\<version>\\Interface\\AddOns\\SpotifyBridge\n"
            "(for example: _forever_, _classic_, or _retail_)\n\n"
            "Click OK to open the folder browser.",
            parent=parent,
        )

        chosen = filedialog.askdirectory(
            parent=parent,
            title="Select your WoW Interface\\AddOns\\SpotifyBridge folder",
        )
        if not chosen:
            return None

        resolved = _normalize_addon_selection(chosen)
        lua_file = os.path.join(resolved, "SpotifyBridge.lua")
        if os.path.isfile(lua_file):
            save_addon_dir(resolved)
            return resolved

        retry = messagebox.askyesno(
            "SpotifyBridge.lua Not Found",
            f"Could not find SpotifyBridge.lua inside:\n{resolved}\n\n"
            "Make sure you selected the addon's folder (still named SpotifyBridge) inside Interface\\AddOns.\n"
            "Do you want to try selecting it again?",
            parent=parent,
        )
        if not retry:
            save_addon_dir(resolved)
            return resolved


def get_slots_dir(addon_dir):
    slots_dir = os.path.join(addon_dir, SLOTS_SUBFOLDER)
    os.makedirs(slots_dir, exist_ok=True)
    return slots_dir


def set_companion_status(slots_dir, active):
    status_path = os.path.join(slots_dir, STATUS_FILE)
    if active:
        try:
            img = Image.new("RGBA", (8, 8), (29, 185, 84, 255))
            img.save(status_path, format="TGA")
            version_path = os.path.join(slots_dir, VERSION_FILE)
            try:
                with Image.open(version_path) as old:
                    current = old.size
            except Exception:
                current = None
            if current != version_image_size():
                Image.new("RGBA", version_image_size(), (0, 0, 0, 0)).save(version_path, format="TGA")
            ink_path = os.path.join(slots_dir, INK_FILE)
            if not os.path.exists(ink_path):
                Image.new("RGBA", (4, 2), INK).save(ink_path, format="TGA")
        except OSError:
            pass
    else:
        try:
            if os.path.exists(status_path):
                os.remove(status_path)
        except OSError:
            pass


def _blank_image_bytes():
    buf = io.BytesIO()
    Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buf, format="TGA")
    return buf.getvalue()


BLANK_BYTES = _blank_image_bytes()
SLOT_FILE_KINDS = ("", "c", "a", "d", "p")  # full, compact, art, song length, song start


def write_blank_slot(path):
    """A 1x1 transparent TGA (about 50 bytes) -- unused slots cost almost no disk."""
    with open(path, "wb") as f:
        f.write(BLANK_BYTES)


def slot_path(slots_dir, slot, kind=""):
    return os.path.join(slots_dir, f"slot_{slot}{kind}.tga")


def compact_slot_path(slots_dir, slot):
    return slot_path(slots_dir, slot, "c")


def blank_slot_files(slots_dir, slot):
    """Blank every image of a slot."""
    for kind in SLOT_FILE_KINDS:
        write_blank_slot(slot_path(slots_dir, slot, kind))


def _file_sizes(folder):
    """{file name: size} for a folder, read in one go (much faster than asking per file)."""
    try:
        with os.scandir(folder) as entries:
            return {e.name: e.stat().st_size for e in entries}
    except OSError:
        return {}


def ensure_texture_pool(slots_dir, force_reset=False, log_fn=None):
    log_fn = log_fn or log_msg
    action = "Resetting" if force_reset else "Checking"
    log_fn(f"{action} {MAX_SLOTS} texture slots in {slots_dir}...")
    sizes = _file_sizes(slots_dir)
    written = 0
    for i in range(1, MAX_SLOTS + 1):
        for kind in SLOT_FILE_KINDS:
            size = sizes.get(f"slot_{i}{kind}.tga")
            # Only a 1x1 image has exactly this size, so it is already blank.
            if size == len(BLANK_BYTES) or (size is not None and not force_reset):
                continue
            path = slot_path(slots_dir, i, kind)
            try:
                write_blank_slot(path)
                written += 1
            except OSError as e:
                log_fn(f"Could not write {path}: {e}")
    if written:
        log_fn(f"Wrote {written} blank slot images in {slots_dir}.")


def blank_unseen_slots(slots_dir, keep_slot=None, log_fn=None):
    """Blank every slot except the one the addon is showing.

    Used when the companion stops or quits while WoW is still open. WoW has
    already cached the slots it loaded, so rewriting them changes nothing in
    game, but the slots it has not loaded yet would otherwise still hold songs
    from earlier sessions. Blank slots let the addon tell that the companion
    is not running.
    """
    log_fn = log_fn or log_msg
    sizes = _file_sizes(slots_dir)
    count = 0
    for i in range(1, MAX_SLOTS + 1):
        if i == keep_slot:
            continue
        for kind in SLOT_FILE_KINDS:
            size = sizes.get(f"slot_{i}{kind}.tga")
            if size is None or size == len(BLANK_BYTES):
                continue
            try:
                write_blank_slot(slot_path(slots_dir, i, kind))
                count += 1
            except OSError:
                pass
    log_fn(f"Blanked {count} old song images (kept slot {keep_slot}).")


def reset_pool_if_safe(slots_dir):
    """Blank all slot textures, but only while WoW is not running.

    WoW caches textures by path, so rewriting slot files under a running game
    gives stale or blank images. While WoW is open we only create missing files.
    """
    if is_wow_open(max_age=0):
        log_msg("WoW is running: leaving existing slot textures untouched.")
        ensure_texture_pool(slots_dir, force_reset=False)
    else:
        ensure_texture_pool(slots_dir, force_reset=True)


def _is_window_cloaked(hwnd):
    try:
        cloaked = ctypes.c_int(0)
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return res == 0 and cloaked.value != 0
    except Exception:
        return False


def _scan_processes():
    """One process snapshot -> (set of WoW pids, set of open music player exe names)."""
    wow_pids = set()
    music_open = set()
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return wow_pids, music_open

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return wow_pids, music_open

        while True:
            exe_name = (entry.szExeFile or "").lower()
            if exe_name in WOW_PROCESS_NAMES:
                wow_pids.add(entry.th32ProcessID)
            elif exe_name in MUSIC_PROCESS_NAMES:
                music_open.add(exe_name)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return wow_pids, music_open
    finally:
        kernel32.CloseHandle(snapshot)


_PROC_LOCK = threading.Lock()
_PROC_CACHE = {"time": -1e9, "wow": set(), "music": set()}


def get_process_state(max_age=PROCESS_CACHE_SECONDS):
    """Cached process lookup so the 50 ms loop doesn't snapshot every tick."""
    with _PROC_LOCK:
        now = time.monotonic()
        if now - _PROC_CACHE["time"] >= max_age:
            wow_pids, music_open = _scan_processes()
            _PROC_CACHE["wow"] = wow_pids
            _PROC_CACHE["music"] = music_open
            _PROC_CACHE["time"] = now
        return set(_PROC_CACHE["wow"]), set(_PROC_CACHE["music"])


def is_source_open(source, max_age=PROCESS_CACHE_SECONDS):
    """True when the chosen player's process is open."""
    processes = source_info(source)["processes"]
    if not processes:
        return True
    return bool(get_process_state(max_age)[1] & processes)


def is_spotify_open(max_age=PROCESS_CACHE_SECONDS):
    return is_source_open("spotify", max_age)


def is_wow_open(max_age=PROCESS_CACHE_SECONDS):
    return len(get_process_state(max_age)[0]) > 0


def is_wow_focused():
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if not hwnd or not ctypes.windll.user32.IsWindowVisible(hwnd) or _is_window_cloaked(hwnd):
        return False

    wow_pids = get_process_state()[0]
    if not wow_pids:
        return False

    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value in wow_pids


def round_corners(im, radius=6):
    mask = Image.new("L", im.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, im.size[0], im.size[1]), radius=radius, fill=255)
    out = im.copy()
    out.putalpha(mask)
    return out


def _fit_text(draw, text, font, max_width):
    """Trim text with an ellipsis so it fits max_width pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(text + "...", font=font) > max_width:
        text = text[:-1]
    return text.rstrip() + "..."


def render_song_tga(slots_dir, slot, title, artist):
    """Song text for the full view, plus the compact view's image."""
    img = Image.new("RGBA", (TGA_W, TGA_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    try:
        font_title = ImageFont.truetype("arialbd.ttf", 18)
        font_artist = ImageFont.truetype("arial.ttf", 15)
    except IOError:
        font_title = ImageFont.load_default()
        font_artist = ImageFont.load_default()

    max_w = TGA_W - 24
    draw.text((12, 12), _fit_text(draw, title, font_title, max_w), fill=INK, font=font_title)
    draw.text((12, 40), _fit_text(draw, artist, font_artist, max_w), fill=INK, font=font_artist)

    if UPDATE_AVAILABLE:
        try:
            font_notice = ImageFont.truetype("arial.ttf", 12)
        except IOError:
            font_notice = ImageFont.load_default()
        text = f"Companion update available: v{UPDATE_AVAILABLE}"
        draw.text((12, 59), _fit_text(draw, text, font_notice, max_w), fill=(255, 209, 0, 255), font=font_notice)

    img.save(os.path.join(slots_dir, f"slot_{slot}.tga"), format="TGA")
    render_compact_tga(slots_dir, slot, title, artist)


def _draw_compact_row(draw, row_fixed, row_scroll, text, font, color):
    width = draw.textlength(text, font=font)
    size = getattr(font, "size", 16)
    def y_for(row):
        return row * COMPACT_ROW_H + max(0, (COMPACT_ROW_H - size) // 2 - 1)
    if width <= COMPACT_VIEW_PX - 4:
        draw.text((2, y_for(row_fixed)), text, fill=color, font=font)
        return
    max_text = COMPACT_W - COMPACT_GAP_PX
    if width > max_text:
        text = _fit_text(draw, text, font, max_text)
        width = draw.textlength(text, font=font)
    repeats = max(1, int(COMPACT_W // (width + COMPACT_GAP_PX)))
    period = COMPACT_W / repeats  # divides the width exactly, so the loop is seamless
    for i in range(repeats):
        draw.text((round(i * period), y_for(row_scroll)), text, fill=color, font=font)


def render_compact_tga(slots_dir, slot, title, artist):
    img = Image.new("RGBA", (COMPACT_W, COMPACT_ROW_H * 4), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    try:
        font_title = ImageFont.truetype("arialbd.ttf", 13)
        font_artist = ImageFont.truetype("arial.ttf", 12)
    except IOError:
        font_title = ImageFont.load_default()
        font_artist = ImageFont.load_default()
    _draw_compact_row(draw, 0, 1, title, font_title, INK)
    _draw_compact_row(draw, 2, 3, artist, font_artist, INK)
    img.save(compact_slot_path(slots_dir, slot), format="TGA")



def _without_spotify_frame(im):
    """Spotify hands Windows a 300x300 picture: the cover with margins and its logo below.

    Cut the cover out, but only when the left and right margins really are plain.
    """
    if im.size != (300, 300):
        return im
    for box in ((0, 0, 30, 300), (270, 0, 300, 300)):
        if any(high - low > 12 for low, high in im.crop(box).getextrema()):
            return im
    return im.crop((33, 0, 267, 234))


def make_art_image(cover_bytes, source):
    """A square ART_SIZE cover from the player's picture, or None."""
    if not cover_bytes:
        return None
    try:
        with Image.open(io.BytesIO(cover_bytes)) as original:
            im = original.convert("RGB")
        if source == "spotify":
            im = _without_spotify_frame(im)
        return ImageOps.fit(im, (ART_SIZE, ART_SIZE), Image.LANCZOS).convert("RGBA")
    except Exception as e:
        log_msg(f"Album art could not be read: {e}")
        return None


def write_art(slots_dir, slot, art):
    path = slot_path(slots_dir, slot, "a")
    if art is None:
        write_blank_slot(path)
    else:
        art.save(path, format="TGA")


def time_image_size(value):
    return value % TIME_UNIT + 1, value // TIME_UNIT + 1


def time_image_sizes(timing):
    """Sizes of the length and start images for (length, playing, start or position)."""
    length, playing, value = timing
    w, h = time_image_size(length)
    return (w, h + (TIME_PLAYING_ROWS if playing else 0)), time_image_size(int(round(value)) % TIME_LIMIT)


def write_song_time(slots_dir, slot, timing):
    paths = slot_path(slots_dir, slot, "d"), slot_path(slots_dir, slot, "p")
    if timing is None:
        for path in paths:
            write_blank_slot(path)
        return
    for path, size in zip(paths, time_image_sizes(timing)):
        Image.new("RGBA", size, (0, 0, 0, 0)).save(path, format="TGA")


def timing_changed(old, new):
    if old is None or new is None:
        return old is not new
    return old[1] != new[1] or abs(old[0] - new[0]) > 1 or abs(old[2] - new[2]) > TIME_CHANGE_SECONDS


def get_timing(session):
    """(length, playing, start clock time or paused position), or None if unknown."""
    try:
        line = session.get_timeline_properties()
        info = session.get_playback_info()
        length = (line.end_time - line.start_time).total_seconds()
        if not 1 <= length < TIME_LIMIT - 1:
            return None
        position = (line.position - line.start_time).total_seconds()
        playing = int(info.playback_status) == 4
        # Players report the position now and then, with the time they did so.
        if playing and line.last_updated_time.year > 2000:
            since = (datetime.now(timezone.utc) - line.last_updated_time).total_seconds()
            position += max(0.0, since) * (info.playback_rate or 1.0)
        position = min(max(position, 0.0), length)
        return int(round(length)), playing, (time.time() - position) if playing else position
    except Exception:
        return None


async def read_thumbnail_bytes(thumbnail_ref):
    if not thumbnail_ref:
        return None
    try:
        stream = await thumbnail_ref.open_read_async()
        size = stream.size
        if size == 0:
            return None
        reader = DataReader(stream)
        await reader.load_async(size)
        buf = bytearray(size)
        reader.read_bytes(buf)
        return bytes(buf)
    except Exception:
        return None


async def _source_sessions(source):
    sessions = await MediaManager.request_async()
    all_sessions = list(sessions.get_sessions() or [])
    current = sessions.get_current_session()

    candidates = []
    if current:
        candidates.append(current)
    for s in all_sessions:
        if s not in candidates:
            candidates.append(s)

    ids = source_info(source)["session_ids"]
    if not ids:
        return candidates

    def rank(s):
        aumid = (s.source_app_user_model_id or "").lower()
        for index, i in enumerate(ids):
            if i in aumid:
                return index
        return None

    matched = [(rank(s), n, s) for n, s in enumerate(candidates)]
    matched = [m for m in matched if m[0] is not None]
    matched.sort(key=lambda m: (m[0], m[1]))  # dedicated apps before browsers
    return [m[2] for m in matched]


def not_playing_text(source):
    return f"Open {source_info(source)['name']} to start"


async def get_track(source):
    """(title, artist, timing, session_found) for the chosen music source."""
    sessions = await _source_sessions(source)
    for session in sessions:
        info = await session.try_get_media_properties_async()
        if info and (info.title or info.artist):
            title = info.title or "Unknown Track"
            artist = info.artist or "Unknown Artist"
            return title, artist, get_timing(session), True

    return "Not Playing", not_playing_text(source), None, bool(sessions)


async def get_cover_bytes(source, title, artist):
    """The current song's cover, or None if the player has moved on to another song."""
    for session in await _source_sessions(source):
        info = await session.try_get_media_properties_async()
        if info and (info.title or info.artist):
            if (info.title or "Unknown Track", info.artist or "Unknown Artist") != (title, artist):
                return None
            return await read_thumbnail_bytes(info.thumbnail)
    return None


async def control_player(action, source):
    """Play/pause or skip the chosen player through Windows' media-session API.

    No key presses are sent, so nothing reaches the game window.
    action: "play_pause", "next" or "prev".
    """
    name = source_info(source)["name"]
    try:
        sessions = await _source_sessions(source)
        if not sessions:
            log_msg(f"No {name} media session found for '{action}'.")
            return False
        session = sessions[0]
        if action == "next":
            ok = await session.try_skip_next_async()
        elif action == "prev":
            ok = await session.try_skip_previous_async()
        else:
            ok = await session.try_toggle_play_pause_async()
        if not ok:
            log_msg(f"{name} did not accept '{action}'.")
        return bool(ok)
    except Exception:
        log_msg(f"{name} control '{action}' failed:\n" + traceback.format_exc())
        return False


# ----- Music app volume -----
# Changes only the music app's own volume (its slider in the Windows volume
# mixer) through the Core Audio session API, called with plain ctypes COM.
# WoW's volume and the system volume are never touched.
# Steps follow loudness, not a straight line: ears hear the bottom of the range
# as nearly silent, so the low end gets smaller steps. The lowest step is 4%,
# never 0: volume down shouldn't mute (Play / Pause does that).
VOLUME_LEVELS = (0.04, 0.07, 0.10, 0.14, 0.19, 0.25, 0.32, 0.40, 0.50, 0.62, 0.75, 0.87, 1.0)


def next_volume_level(current, direction):
    if direction > 0:
        return next((v for v in VOLUME_LEVELS if v > current + 0.005), VOLUME_LEVELS[-1])
    if direction < 0:
        return next((v for v in reversed(VOLUME_LEVELS) if v < current - 0.005), VOLUME_LEVELS[0])
    return current


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        h = text.strip("{}").replace("-", "")
        self.Data1 = int(h[0:8], 16)
        self.Data2 = int(h[8:12], 16)
        self.Data3 = int(h[12:16], 16)
        for i in range(8):
            self.Data4[i] = int(h[16 + 2 * i:18 + 2 * i], 16)


_CLSID_MMDeviceEnumerator = _GUID("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_IAudioSessionManager2 = _GUID("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
_IID_IAudioSessionControl2 = _GUID("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
_IID_ISimpleAudioVolume = _GUID("87CE5498-68D6-44E5-9215-6DA47EF883D8")


def _com_call(obj, index, restype, *args):
    """Call method number `index` of a COM interface pointer."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    # Plain ctypes values keep their type; byref() arguments go as pointers.
    argtypes = [ctypes.c_void_p] + [type(a) if isinstance(a, ctypes._SimpleCData) else ctypes.c_void_p for a in args]
    fn = ctypes.WINFUNCTYPE(restype, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _com_release(obj):
    if obj:
        _com_call(obj, 2, ctypes.c_ulong)


def _process_image_path(pid):
    """Full path of a process's exe, or "" if Windows won't say."""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint32(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _process_exe_name(pid):
    return os.path.basename(_process_image_path(pid)).lower()


def change_app_volume(source, direction, target=None, mute=None):
    """Step the music app's volume up (+1) or down (-1), just read it (0), or
    set it to `target` (0.0-1.0, which also unmutes). With mute="toggle" it
    mutes or unmutes instead and returns "muted" or "unmuted". Returns None if
    the app has no audio session right now."""
    names = {n.lower() for n in source_info(source)["processes"]}
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; fine if already set up
    enumerator = ctypes.c_void_p()
    device = ctypes.c_void_p()
    manager = ctypes.c_void_p()
    sessions = ctypes.c_void_p()
    new_level = None
    try:
        hr = ole32.CoCreateInstance(ctypes.byref(_CLSID_MMDeviceEnumerator), None, 0x17,
                                    ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enumerator))
        if hr != 0:
            raise OSError(f"CoCreateInstance failed: {hr & 0xFFFFFFFF:#x}")
        # GetDefaultAudioEndpoint(eRender, eMultimedia)
        _com_call(enumerator, 4, ctypes.HRESULT, ctypes.c_int(0), ctypes.c_int(1), ctypes.byref(device))
        # Activate(IID_IAudioSessionManager2, CLSCTX_ALL)
        _com_call(device, 3, ctypes.HRESULT, ctypes.byref(_IID_IAudioSessionManager2),
                  ctypes.c_uint32(0x17), ctypes.c_void_p(None), ctypes.byref(manager))
        _com_call(manager, 5, ctypes.HRESULT, ctypes.byref(sessions))  # GetSessionEnumerator
        count = ctypes.c_int()
        _com_call(sessions, 3, ctypes.HRESULT, ctypes.byref(count))
        for i in range(count.value):
            control = ctypes.c_void_p()
            control2 = ctypes.c_void_p()
            volume = ctypes.c_void_p()
            try:
                _com_call(sessions, 4, ctypes.HRESULT, ctypes.c_int(i), ctypes.byref(control))
                _com_call(control, 0, ctypes.HRESULT, ctypes.byref(_IID_IAudioSessionControl2), ctypes.byref(control2))
                pid = ctypes.c_uint32()
                try:
                    _com_call(control2, 14, ctypes.HRESULT, ctypes.byref(pid))  # GetProcessId
                except OSError:
                    continue  # sessions shared by several processes
                if not pid.value or _process_exe_name(pid.value) not in names:
                    continue
                _com_call(control, 0, ctypes.HRESULT, ctypes.byref(_IID_ISimpleAudioVolume), ctypes.byref(volume))
                level = ctypes.c_float()
                _com_call(volume, 4, ctypes.HRESULT, ctypes.byref(level))  # GetMasterVolume
                if mute == "toggle":
                    muted = wintypes.BOOL()
                    _com_call(volume, 6, ctypes.HRESULT, ctypes.byref(muted))  # GetMute
                    now_muted = not muted.value
                    _com_call(volume, 5, ctypes.HRESULT, wintypes.BOOL(now_muted), ctypes.c_void_p(None))  # SetMute
                    new_level = "muted" if now_muted else "unmuted"
                    continue
                if target is not None:
                    new = min(1.0, max(0.0, float(target)))
                elif direction == 0:
                    new_level = level.value
                    continue
                else:
                    new = next_volume_level(level.value, direction)
                _com_call(volume, 3, ctypes.HRESULT, ctypes.c_float(new), ctypes.c_void_p(None))  # SetMasterVolume
                if target is not None:
                    _com_call(volume, 5, ctypes.HRESULT, wintypes.BOOL(False), ctypes.c_void_p(None))  # SetMute
                new_level = new
            finally:
                _com_release(volume)
                _com_release(control2)
                _com_release(control)
    finally:
        _com_release(sessions)
        _com_release(manager)
        _com_release(device)
        _com_release(enumerator)
    return new_level


# The addon changes the music app's volume in the Windows mixer, which Windows
# remembers. So the level from before the first change is saved, and put back
# once WoW is closed (also after a crash: on the next start).
def remember_volume_before_change(source):
    saved = load_config().get("volume_restore") or {}
    if source in saved:
        return
    level = change_app_volume(source, 0)
    if level is not None:
        saved[source] = round(level, 3)
        update_config(volume_restore=saved)


def has_volume_to_restore():
    return bool(load_config().get("volume_restore"))


def restore_changed_volumes():
    """Put back volumes the addon changed. Ones whose app isn't running stay
    saved and are tried again later."""
    saved = load_config().get("volume_restore") or {}
    if not saved:
        return
    left = {}
    for source, level in saved.items():
        if source not in MUSIC_SOURCES:
            continue
        try:
            done = change_app_volume(source, 0, target=level)
        except Exception:
            log_msg("Restoring the volume failed:\n" + traceback.format_exc())
            done = None
        if done is None:
            left[source] = level
        else:
            log_msg(f"Put {source_info(source)['name']} volume back to {round(float(level) * 100)}%.")
    update_config(volume_restore=left)


_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_user32.GetDC.restype = ctypes.c_void_p
_user32.GetDC.argtypes = [ctypes.c_void_p]
_user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
_gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
_gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
_gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
_gdi32.SelectObject.restype = ctypes.c_void_p
_gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
_gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
_gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
_gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_DPI_PER_MONITOR_V2 = ctypes.c_void_p(-4)
_SRCCOPY = 0x00CC0020
_GW_OWNER = 4
_WOW_WINDOW = {"hwnd": None, "checked": 0.0}


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _DpiAware:
    """Use real screen pixels on this thread, so window positions and the screen
    capture agree when Windows display scaling is above 100%."""
    def __enter__(self):
        try:
            fn = _user32.SetThreadDpiAwarenessContext
            fn.restype = ctypes.c_void_p
            fn.argtypes = [ctypes.c_void_p]
            self.old = fn(_DPI_PER_MONITOR_V2)
        except AttributeError:
            self.old = None
        return self

    def __exit__(self, *exc):
        if self.old:
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(self.old))
        return False


def _find_wow_window():
    """The largest visible top-level window that belongs to WoW."""
    wow_pids = get_process_state()[0]
    if not wow_pids:
        return None
    best = [None, 0]

    def visit(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.GetWindow(hwnd, _GW_OWNER) or _is_window_cloaked(hwnd):
            return True
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in wow_pids:
            rect = wintypes.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            area = (rect.right - rect.left) * (rect.bottom - rect.top)
            if area > best[1]:
                best[0], best[1] = hwnd, area
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return best[0]


def wow_signal_origin():
    """Screen position of the top-left corner of WoW's game area, where the addon
    paints its signal. Works in fullscreen, borderless and windowed mode, on any
    monitor. Returns None while WoW is minimized."""
    now = time.monotonic()
    hwnd = _WOW_WINDOW["hwnd"]
    if not hwnd or not _user32.IsWindow(hwnd) or now - _WOW_WINDOW["checked"] > 3:
        hwnd = _find_wow_window()
        _WOW_WINDOW["hwnd"], _WOW_WINDOW["checked"] = hwnd, now
    if not hwnd:
        return 0, 0
    if _user32.IsIconic(hwnd):
        return None
    point = wintypes.POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return 0, 0
    return point.x, point.y


def read_signal_patch():
    """Average color of the 2x2 pixels at the top-left of WoW's game area."""
    try:
        with _DpiAware():
            origin = wow_signal_origin()
            if origin is None:
                return None
            x, y = origin
            screen = _user32.GetDC(None)
            if not screen:
                return None
            memory = _gdi32.CreateCompatibleDC(screen)
            bitmap = _gdi32.CreateCompatibleBitmap(screen, 2, 2)
            previous = _gdi32.SelectObject(memory, bitmap)
            try:
                if not _gdi32.BitBlt(memory, 0, 0, 2, 2, screen, x, y, _SRCCOPY):
                    return None
                header = _BITMAPINFOHEADER()
                header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                header.biWidth, header.biHeight = 2, -2
                header.biPlanes, header.biBitCount = 1, 32
                buffer = (ctypes.c_ubyte * 16)()
                _gdi32.SelectObject(memory, previous)
                if _gdi32.GetDIBits(memory, bitmap, 0, 2, buffer, ctypes.byref(header), 0) != 2:
                    return None
            finally:
                _gdi32.DeleteObject(bitmap)
                _gdi32.DeleteDC(memory)
                _user32.ReleaseDC(None, screen)
        blues, greens, reds = buffer[0::4], buffer[1::4], buffer[2::4]
        return sum(reds) / 4, sum(greens) / 4, sum(blues) / 4
    except Exception:
        log_msg("Reading the signal pixel failed:\n" + traceback.format_exc())
        return None


def decode_slot(rgb):
    """Decode the addon's idle signal color into a slot number.

    The addon paints R = slot % 256, G = 255 - R, B = 80 + 10 * (slot // 256).
    Returns None when the pixel doesn't look like that (command flash, loading
    screen, WoW covered, old addon version, ...).
    """
    if rgb is None:
        return None
    r, g, b = rgb
    lo = int(round(r))
    if lo != 255 - int(round(g)):
        return None
    hi = int(round((b - SLOT_B_BASE) / SLOT_B_STEP))
    if hi < 0 or abs((SLOT_B_BASE + SLOT_B_STEP * hi) - b) > 4:
        return None
    slot = hi * 256 + lo
    if 0 <= slot <= MAX_SLOTS:
        return slot
    return None


class CompanionAppUI:
    STOP_TOOLTIP_RUNNING = "Pause music polling and signal checks."
    STOP_TOOLTIP_STOPPED = "Resume music polling and signal checks."
    REFRESH_TOOLTIP = "Re-check your music player and re-render the next TGA slots."
    SOURCE_TOOLTIP = "Which music player MusicBridge follows and controls."

    TRAY_SHOW = 1001
    TRAY_START_SPOTIFY = 1002
    TRAY_CLOSE_QUITS = 1003
    TRAY_CLOSE_HIDES = 1004
    TRAY_AUTOSTART = 1005
    TRAY_QUIT = 1006
    TRAY_UPDATE_CHECK = 1007
    TRAY_UPDATE_DOWNLOAD = 1008
    TRAY_SOURCE_BASE = 1100  # + index into MUSIC_SOURCES

    def __init__(self, root, slots_dir, start_hidden=False):
        self.root = root
        self.slots_dir = slots_dir
        self.config = load_config()
        saved_source = self.config.get("music_source")
        self.music_source = saved_source if saved_source in MUSIC_SOURCES else DEFAULT_MUSIC_SOURCE
        self._source_session_seen = False
        self.update_version = None
        self._update_thread = None
        self.tray = None
        self._closing = False
        self._close_dialog = None
        self.root.title(f"MusicBridge Companion v{APP_VERSION}")
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        self.icon_path = os.path.join(base, "MusicBridge.ico")
        try:
            self.root.iconbitmap(self.icon_path)
        except Exception:
            pass
        self.root.geometry("620x380")
        self.root.minsize(560, 320)

        self.running = True
        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()
        self.force_refresh_requested = False
        self.pending_toggle_running = None
        self.pending_slots_dir = None
        self._refresh_reenable_after_id = None
        self._theme_after_id = None
        self._is_dark_theme = None

        self._build_widgets()
        self._apply_windows_theme(force=True)
        self._theme_after_id = self.root.after(THEME_POLL_INTERVAL_MS, self._poll_windows_theme)

        self.worker_thread = threading.Thread(target=self._run_async_worker, daemon=True)
        self.worker_thread.start()

        self.hotkey_thread = threading.Thread(
            target=_run_refresh_hotkey_listener,
            args=(self, self.stop_event),
            daemon=True,
        )
        self.hotkey_thread.start()

        self.root.protocol("WM_DELETE_WINDOW", self.on_window_close)
        self._start_tray()

        # Keep the Start with Windows entry pointing at wherever the app lives now.
        if is_autostart_enabled():
            set_autostart(True)

        if start_hidden and self.tray is not None:
            log_msg("Started in the tray.")
        else:
            self.root.deiconify()

        # First launch: ask which music player to follow (once the window is showing).
        self._source_dialog = None
        self._source_question_pending = "music_source" not in self.config
        if self._source_question_pending and not (start_hidden and self.tray is not None):
            self.root.after(400, self._ask_music_source)

        # When the window opens and the chosen music app isn't running, offer to start it
        # (after the first-launch question, if that shows). Not when starting hidden in the tray.
        self._startup_start_prompt_pending = not (start_hidden and self.tray is not None)
        if self._startup_start_prompt_pending and not self._source_question_pending:
            self.root.after(900, self._startup_start_prompt)

        self._start_update_checks()

    # ----- update check -----

    def _update_checks_enabled(self):
        return self.config.get("update_check", True)

    def _start_update_checks(self):
        if not self._update_checks_enabled():
            return
        if self._update_thread and self._update_thread.is_alive():
            return
        self._update_thread = threading.Thread(target=self._update_check_loop, daemon=True)
        self._update_thread.start()

    def _update_check_loop(self):
        time.sleep(5)  # let the app finish starting first
        while self.running and self._update_checks_enabled():
            try:
                latest = fetch_latest_version()
                if latest and is_newer_version(latest):
                    log_msg(f"Update available: v{latest} (running v{APP_VERSION})")
                    self.root.after(0, lambda v=latest: self._on_update_found(v))
                else:
                    log_msg(f"Update check: up to date (latest release v{latest})")
            except Exception as e:
                log_msg(f"Update check failed: {e}")
            waited = 0
            while waited < UPDATE_CHECK_INTERVAL and self.running and self._update_checks_enabled():
                time.sleep(5)
                waited += 5

    def _on_update_found(self, version):
        global UPDATE_AVAILABLE
        if not self.running or not self._update_checks_enabled():
            return
        self.update_version = version
        UPDATE_AVAILABLE = version
        self._show_update_label()
        if self.tray is not None and self.config.get("update_notified") != version:
            self.tray.notify(
                f"MusicBridge Companion v{version} is available",
                "Right-click the tray icon and choose Download update.",
            )
            self.config = update_config(update_notified=version)

    def _show_update_label(self):
        label = getattr(self, "version_label", None)
        if label is None:
            return
        if self.update_version:
            label.configure(text=f"Update available: v{self.update_version}", cursor="hand2", style="Link.TLabel")
            label.bind("<Button-1>", lambda e: self.open_download_page())
            tip = getattr(self, "version_tooltip", None)
            if tip is None:
                self.version_tooltip = HoverTooltip(label, "Click to open the download page on GitHub.")
        else:
            label.configure(text=f"v{APP_VERSION}", cursor="", style="TLabel")
            label.unbind("<Button-1>")

    def open_download_page(self):
        try:
            webbrowser.open(RELEASES_PAGE_URL)
        except Exception:
            log_msg("Could not open the download page:\n" + traceback.format_exc())

    def _toggle_update_checks(self):
        global UPDATE_AVAILABLE
        enabled = not self._update_checks_enabled()
        self.config = update_config(update_check=enabled)
        if enabled:
            self._start_update_checks()
        else:
            self.update_version = None
            UPDATE_AVAILABLE = None
            self._show_update_label()

    # ----- tray, close and startup behaviour -----

    def _start_tray(self):
        tray = TrayIcon(
            self.icon_path,
            f"MusicBridge Companion v{APP_VERSION}",
            self._tray_menu_items,
            self._on_tray_command,
            lambda: self.root.after(0, self.show_window),
        )
        if tray.start():
            self.tray = tray
            self.root.bind("<Unmap>", self._on_unmap)
        else:
            log_msg("Tray icon unavailable; minimize and close work as normal.")
        self._refresh_hint()

    def _tray_menu_items(self):
        # Runs on the tray thread when the menu opens.
        close_action = self.config.get("close_action")
        items = [(self.TRAY_SHOW, "Show MusicBridge", False)]
        source = self.music_source
        if self.running and self._can_start_source(source) and not is_source_open(source):
            items.append((self.TRAY_START_SPOTIFY, f"Start {source_info(source)['name']}", False))
        items.append(None)
        for index, (key, info) in enumerate(MUSIC_SOURCES.items()):
            items.append((self.TRAY_SOURCE_BASE + index, f"Music: {info['name']}", key == source))
        if self.update_version:
            items.insert(1, (self.TRAY_UPDATE_DOWNLOAD, f"Download update (v{self.update_version})", False))
        items += [
            None,
            (self.TRAY_CLOSE_QUITS, "When I click X: Quit", close_action == "quit"),
            (self.TRAY_CLOSE_HIDES, "When I click X: Minimize to tray", close_action == "tray"),
            (self.TRAY_AUTOSTART, "Start with Windows", is_autostart_enabled()),
            (self.TRAY_UPDATE_CHECK, "Check for updates", self._update_checks_enabled()),
            None,
            (self.TRAY_QUIT, "Quit MusicBridge", False),
        ]
        return items

    def _on_tray_command(self, cmd_id):
        actions = {
            self.TRAY_SHOW: self.show_window,
            self.TRAY_START_SPOTIFY: self._tray_start_spotify,
            self.TRAY_CLOSE_QUITS: lambda: self._set_close_action("quit"),
            self.TRAY_CLOSE_HIDES: lambda: self._set_close_action("tray"),
            self.TRAY_AUTOSTART: self._toggle_autostart,
            self.TRAY_UPDATE_CHECK: self._toggle_update_checks,
            self.TRAY_UPDATE_DOWNLOAD: self.open_download_page,
            self.TRAY_QUIT: self.on_close,
        }
        keys = list(MUSIC_SOURCES)
        if self.TRAY_SOURCE_BASE <= cmd_id < self.TRAY_SOURCE_BASE + len(keys):
            chosen = keys[cmd_id - self.TRAY_SOURCE_BASE]
            self.root.after(0, lambda: self.set_music_source(chosen))
            return
        action = actions.get(cmd_id)
        if action:
            self.root.after(0, action)

    def _on_unmap(self, event):
        if event.widget is self.root and not self._closing:
            self.root.after_idle(self._hide_if_minimized)

    def _hide_if_minimized(self):
        try:
            if not self._closing and self.root.state() == "iconic":
                self.hide_to_tray()
        except tk.TclError:
            pass

    def hide_to_tray(self):
        if self.tray is None:
            self.root.iconify()
            return
        self.root.withdraw()
        if not self.config.get("tray_notice_shown"):
            self.tray.notify(
                "MusicBridge is still running",
                "It's in the system tray. Right-click the icon to show it or quit.",
            )
            self.config = update_config(tray_notice_shown=True)

    def show_window(self):
        if self._closing:
            return
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        if getattr(self, "_source_question_pending", False):
            self.root.after(200, self._ask_music_source)

    def _ask_music_source(self):
        if self._closing or not self._source_question_pending:
            return
        if self._source_dialog is not None and self._source_dialog.winfo_exists():
            self._source_dialog.lift()
            return
        dlg = tk.Toplevel(self.root)
        self._source_dialog = dlg
        dlg.withdraw()
        dlg.title("MusicBridge")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        dlg.configure(bg=self.root.cget("bg"))
        try:
            dlg.iconbitmap(self.icon_path)
        except Exception:
            pass

        body = ttk.Frame(dlg, padding=(18, 16, 18, 14))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Which music player do you use?", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(
            body,
            text="MusicBridge will show its songs in WoW. You can change this any time "
                 "under Music source, or from the tray icon.",
            wraplength=360,
            justify="left",
        ).pack(anchor="w", pady=(6, 10))

        choice = tk.StringVar(value=self.music_source)
        for key, info in MUSIC_SOURCES.items():
            ttk.Radiobutton(body, text=info["name"], value=key, variable=choice).pack(anchor="w", pady=2)

        def finish():
            picked = choice.get()
            self._source_question_pending = False
            dlg.destroy()
            self._source_dialog = None
            self.set_music_source(picked)
            self.config = update_config(music_source=picked)
            if getattr(self, "_startup_start_prompt_pending", False):
                self.root.after(300, self._startup_start_prompt)

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(12, 0))
        ok_btn = ttk.Button(buttons, text="OK", width=10, command=finish)
        ok_btn.pack(side="right")

        dlg.protocol("WM_DELETE_WINDOW", finish)
        dlg.bind("<Return>", lambda _e: finish())
        dlg.bind("<Escape>", lambda _e: finish())
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dlg.deiconify()
        apply_titlebar_theme(dlg, bool(self._is_dark_theme))
        dlg.grab_set()
        ok_btn.focus_set()

    def _startup_start_prompt(self):
        """Ask once, when the app opens, to start the chosen music app if it isn't running."""
        if self._closing or not self._startup_start_prompt_pending:
            return
        self._startup_start_prompt_pending = False
        source = self.music_source
        if not self._can_start_source(source) or is_source_open(source, max_age=0):
            return
        self.prompt_start_spotify(ask=True)

    def _tray_start_spotify(self):
        source = self.music_source
        name = source_info(source)["name"]
        if is_source_open(source, max_age=0):
            return
        if launch_source(source):
            self.status_var.set(f"Status: Starting {name}...")
        else:
            self.show_window()
            messagebox.showwarning(
                f"Could Not Launch {name}",
                source_info(source).get("missing_hint")
                or f"Could not automatically launch {name}.\nPlease open {name} manually.",
                parent=self.root,
            )

    def _set_close_action(self, action):
        self.config = update_config(close_action=action)
        self._refresh_hint()

    def _toggle_autostart(self):
        enable = not is_autostart_enabled()
        if not set_autostart(enable):
            self.show_window()
            messagebox.showwarning(
                "Start with Windows",
                "Windows didn't allow that change. Details are in companion.log.",
                parent=self.root,
            )
            return
        log_msg("Start with Windows " + ("on." if enable else "off."))

    def _refresh_hint(self):
        if not hasattr(self, "hint_var"):
            return
        if self.tray is None:
            self.hint_var.set("")
        elif self.config.get("close_action") == "tray":
            self.hint_var.set("Minimize or close to hide in the tray  ·  Quit from the tray icon")
        else:
            self.hint_var.set("Minimize to hide in the tray  ·  Close to quit")

    def on_window_close(self):
        """The window's X button."""
        if self._closing:
            return
        if self.tray is None:
            self.on_close()
            return
        action = self.config.get("close_action")
        if action == "tray":
            self.hide_to_tray()
        elif action == "quit":
            self.on_close()
        else:
            self._ask_close_action()

    def _ask_close_action(self):
        if self._close_dialog is not None and self._close_dialog.winfo_exists():
            self._close_dialog.lift()
            return
        dlg = tk.Toplevel(self.root)
        self._close_dialog = dlg
        dlg.withdraw()
        dlg.title("MusicBridge")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        dlg.configure(bg=self.root.cget("bg"))
        try:
            dlg.iconbitmap(self.icon_path)
        except Exception:
            pass

        body = ttk.Frame(dlg, padding=(18, 16, 18, 14))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Close MusicBridge?", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(
            body,
            text="Songs will stop updating in WoW while the companion is closed.",
            wraplength=360,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        remember = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="Remember my choice", variable=remember).pack(anchor="w", pady=(0, 14))

        def finish(action):
            dlg.destroy()
            self._close_dialog = None
            if remember.get():
                self._set_close_action(action)
            if action == "quit":
                self.on_close()
            else:
                self.hide_to_tray()

        def cancel():
            dlg.destroy()
            self._close_dialog = None

        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        tray_btn = ttk.Button(buttons, text="Minimize to tray", command=lambda: finish("tray"))
        tray_btn.pack(side="right")
        ttk.Button(buttons, text="Quit", width=10, command=lambda: finish("quit")).pack(side="right", padx=(0, 8))

        dlg.protocol("WM_DELETE_WINDOW", cancel)
        dlg.bind("<Escape>", lambda _e: cancel())
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dlg.deiconify()
        apply_titlebar_theme(dlg, bool(self._is_dark_theme))
        dlg.grab_set()
        tray_btn.focus_set()

    def _apply_windows_theme(self, force=False):
        is_dark = is_windows_dark_mode()
        if not force and is_dark == self._is_dark_theme:
            return
        self._is_dark_theme = is_dark

        if is_dark:
            bg = "#1e1e1e"
            surface = "#252526"
            fg = "#e6e6e6"
            muted = "#b5b5b5"
            btn_bg = "#2d2d30"
            btn_active = "#3e3e42"
            border = "#3f3f46"
            select_bg = "#094771"
            disabled_fg = "#777777"
            tip_bg = "#2b2b2b"
            tip_fg = "#f0f0f0"
            tip_border = "#555555"
        else:
            bg = "#f3f3f3"
            surface = "#ffffff"
            fg = "#111111"
            muted = "#444444"
            btn_bg = "#e1e1e1"
            btn_active = "#d0d0d0"
            border = "#cccccc"
            select_bg = "#0078d4"
            disabled_fg = "#888888"
            tip_bg = "#ffffe1"
            tip_fg = "#111111"
            tip_border = "#999999"

        self.root.configure(bg=bg)
        apply_titlebar_theme(self.root, is_dark)

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg)
        style.configure("TLabelframe", background=bg, foreground=fg, bordercolor=border)
        style.configure("TLabelframe.Label", background=bg, foreground=muted)
        style.configure("Hint.TLabel", background=bg, foreground=disabled_fg)
        style.configure("Link.TLabel", background=bg, foreground="#1db954", font=("Segoe UI", 9, "underline"))
        style.configure("TCheckbutton", background=bg, foreground=fg)
        style.map("TCheckbutton", background=[("active", bg)])
        style.configure("TRadiobutton", background=bg, foreground=fg)
        style.map("TRadiobutton", background=[("active", bg)])
        style.configure(
            "TButton",
            background=btn_bg,
            foreground=fg,
            bordercolor=border,
            lightcolor=btn_bg,
            darkcolor=btn_bg,
        )
        style.map(
            "TButton",
            background=[("active", btn_active), ("disabled", bg)],
            foreground=[("disabled", disabled_fg)],
        )
        style.configure(
            "TCombobox",
            fieldbackground=surface,
            background=btn_bg,
            foreground=fg,
            arrowcolor=fg,
            bordercolor=border,
            lightcolor=surface,
            darkcolor=surface,
            selectbackground=surface,
            selectforeground=fg,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", surface)],
            foreground=[("readonly", fg)],
            selectbackground=[("readonly", surface)],
            selectforeground=[("readonly", fg)],
            background=[("active", btn_active)],
        )
        self.root.option_add("*TCombobox*Listbox.background", surface)
        self.root.option_add("*TCombobox*Listbox.foreground", fg)
        self.root.option_add("*TCombobox*Listbox.selectBackground", select_bg)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        if hasattr(self, "songs_listbox"):
            self.songs_listbox.configure(
                bg=surface,
                fg=fg,
                selectbackground=select_bg,
                selectforeground="#ffffff",
                highlightbackground=border,
                highlightcolor=border,
            )

        if hasattr(self, "toggle_tooltip"):
            self.toggle_tooltip.set_theme(tip_bg, tip_fg, tip_border)
        if hasattr(self, "refresh_tooltip"):
            self.refresh_tooltip.set_theme(tip_bg, tip_fg, tip_border)
        if hasattr(self, "start_spotify_tooltip"):
            self.start_spotify_tooltip.set_theme(tip_bg, tip_fg, tip_border)
        if hasattr(self, "source_tooltip"):
            self.source_tooltip.set_theme(tip_bg, tip_fg, tip_border)

    def _poll_windows_theme(self):
        if self.stop_event.is_set():
            return
        self._apply_windows_theme()
        self._theme_after_id = self.root.after(THEME_POLL_INTERVAL_MS, self._poll_windows_theme)

    def _build_widgets(self):
        top_bar = ttk.Frame(self.root, padding=(10, 10, 10, 6))
        top_bar.pack(fill="x")

        self.toggle_btn = ttk.Button(top_bar, text="Stop", width=10, command=self.toggle_running)
        self.toggle_btn.pack(side="left", padx=(0, 6))
        self.toggle_tooltip = HoverTooltip(self.toggle_btn, self.STOP_TOOLTIP_RUNNING)

        self.refresh_btn = ttk.Button(top_bar, text="Refresh", width=10, command=self.trigger_refresh)
        self.refresh_btn.pack(side="left", padx=(0, 6))
        self.refresh_tooltip = HoverTooltip(self.refresh_btn, self.REFRESH_TOOLTIP)

        source_name = source_info(self.music_source)["name"]
        self.start_spotify_btn = ttk.Button(
            top_bar,
            text=f"Start {source_name}",
            width=16,
            command=self.prompt_start_spotify,
        )
        self.start_spotify_tooltip = HoverTooltip(
            self.start_spotify_btn, f"Launch {source_name} when it is not currently running."
        )

        self.status_var = tk.StringVar(value="Status: Running")
        self.status_label = ttk.Label(top_bar, textvariable=self.status_var, anchor="w")
        self.status_label.pack(side="left", padx=(6, 0), fill="x", expand=True)

        source_bar = ttk.Frame(self.root, padding=(10, 2, 10, 4))
        source_bar.pack(fill="x")
        ttk.Label(source_bar, text="Music source:").pack(side="left", padx=(0, 6))
        self.source_var = tk.StringVar(value=source_name)
        self.source_combo = ttk.Combobox(
            source_bar,
            textvariable=self.source_var,
            values=[info["name"] for info in MUSIC_SOURCES.values()],
            state="readonly",
            width=14,
        )
        self.source_combo.pack(side="left")
        self.source_combo.bind("<<ComboboxSelected>>", self._on_source_picked)
        self.source_tooltip = HoverTooltip(self.source_combo, self.SOURCE_TOOLTIP)

        folder_bar = ttk.Frame(self.root, padding=(10, 2, 10, 8))
        folder_bar.pack(fill="x")

        self.folder_btn = ttk.Button(
            folder_bar,
            text="Change Folder",
            width=14,
            command=self.change_addon_folder,
        )
        self.folder_btn.pack(side="left", padx=(0, 10))

        self.path_var = tk.StringVar(value=self._folder_label_text(self.slots_dir))
        self.version_label = ttk.Label(folder_bar, text=f"v{APP_VERSION}", anchor="e")
        self.version_label.pack(side="right", padx=(10, 0))
        self.path_label = ttk.Label(folder_bar, textvariable=self.path_var, anchor="w")
        self.path_label.pack(side="left", fill="x", expand=True)

        self.hint_var = tk.StringVar(value="")
        self.hint_label = ttk.Label(self.root, textvariable=self.hint_var, style="Hint.TLabel", anchor="w")
        self.hint_label.pack(side="bottom", fill="x", padx=12, pady=(0, 6))

        list_frame = ttk.LabelFrame(self.root, text="Songs Played", padding=(8, 6, 8, 8))
        list_frame.pack(fill="both", expand=True, padx=10, pady=(0, 4))

        scrollbar = ttk.Scrollbar(list_frame, orient="vertical")
        self.songs_listbox = tk.Listbox(
            list_frame,
            yscrollcommand=scrollbar.set,
            activestyle="none",
            selectmode=tk.SINGLE,
        )
        scrollbar.config(command=self.songs_listbox.yview)

        self.songs_listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def set_start_spotify_visible(self, visible):
        def _apply():
            if self.stop_event.is_set() or not hasattr(self, "start_spotify_btn"):
                return
            is_packed = bool(self.start_spotify_btn.winfo_manager())
            if visible and not is_packed:
                self.start_spotify_btn.pack(side="left", padx=(0, 6), before=self.status_label)
            elif not visible and is_packed:
                self.start_spotify_tooltip._hide()
                self.start_spotify_btn.pack_forget()

        self.root.after(0, _apply)

    def _source_running(self, source, max_age=PROCESS_CACHE_SECONDS):
        """Process open, or (for non-Spotify players) a media session was seen."""
        if is_source_open(source, max_age):
            return True
        return source != "spotify" and self._source_session_seen

    @staticmethod
    def _can_start_source(source):
        return bool(source_info(source)["start_apps"])

    def _on_source_picked(self, _event=None):
        picked = self.source_var.get()
        for key, info in MUSIC_SOURCES.items():
            if info["name"] == picked:
                self.set_music_source(key)
                break
        self.source_combo.selection_clear()

    def set_music_source(self, source):
        if source not in MUSIC_SOURCES:
            return
        name = source_info(source)["name"]
        if hasattr(self, "source_var"):
            self.source_var.set(name)
        if source == self.music_source:
            return
        self.music_source = source
        self._source_session_seen = False
        self.config = update_config(music_source=source)
        self.start_spotify_btn.config(text=f"Start {name}")
        self.start_spotify_tooltip.set_text(f"Launch {name} when it is not currently running.")
        log_msg(f"Music source set to {name}.")
        with self.state_lock:
            self.force_refresh_requested = True

    def prompt_start_spotify(self, ask=True):
        source = self.music_source
        name = source_info(source)["name"]
        if is_source_open(source, max_age=0):
            self.set_start_spotify_visible(False)
            self.status_var.set("Status: Running")
            return

        if ask:
            should_launch = messagebox.askyesno(
                f"Start {name}",
                f"{name} is not currently running.\n\nWould you like to start {name} now?",
                parent=self.root,
            )
            if not should_launch:
                return

        if launch_source(source):
            self.status_var.set(f"Status: Starting {name}...")
        else:
            messagebox.showwarning(
                f"Could Not Launch {name}",
                source_info(source).get("missing_hint")
                or f"Could not automatically launch {name}.\nPlease open {name} manually.",
                parent=self.root,
            )

    def _prepare_other_games(self, active_slots_dir):
        """Create the blank slot files in every other game that has the addon."""
        for addon_dir in find_all_addon_folders():
            slots = get_slots_dir(addon_dir)
            if os.path.normcase(slots) == os.path.normcase(active_slots_dir):
                continue
            try:
                ensure_texture_pool(slots, force_reset=False)
                # Text colour and version images, so the addon has them when that game starts.
                set_companion_status(slots, True)
            except Exception:
                log_msg(f"Could not prepare {slots}:\n" + traceback.format_exc())

    def change_addon_folder(self):
        new_dir = find_addon_folder(parent=self.root, force_prompt=True)
        if not new_dir:
            return
        new_slots = get_slots_dir(new_dir)
        with self.state_lock:
            self.pending_slots_dir = new_slots
            self.force_refresh_requested = True
        self.path_var.set(self._folder_label_text(new_slots))

    @staticmethod
    def _folder_label_text(slots_dir):
        """Short label for the addon folder the app is writing to."""
        addon_dir = os.path.dirname(os.path.normpath(slots_dir))
        parts = addon_dir.split(os.sep)
        short = os.sep.join(parts[-3:]) if len(parts) > 3 else addon_dir
        return f"Addon folder: ...{os.sep}{short}"

    def _reenable_refresh_btn(self):
        self._refresh_reenable_after_id = None
        if self.running:
            self.refresh_btn.state(["!disabled"])

    def toggle_running(self):
        with self.state_lock:
            new_state = not self.running
            self.running = new_state
            self.pending_toggle_running = new_state

        if new_state:
            self.toggle_btn.config(text="Stop")
            self.toggle_tooltip.set_text(self.STOP_TOOLTIP_RUNNING)
            if self._refresh_reenable_after_id is None:
                self.refresh_btn.state(["!disabled"])
            spotify_open = is_spotify_open(max_age=0)
            self.set_start_spotify_visible(not spotify_open)
            self.status_var.set("Status: Running" if spotify_open else "Status: Spotify not running")
        else:
            self.toggle_btn.config(text="Start")
            self.toggle_tooltip.set_text(self.STOP_TOOLTIP_STOPPED)
            if self._refresh_reenable_after_id is not None:
                self.root.after_cancel(self._refresh_reenable_after_id)
                self._refresh_reenable_after_id = None
            self.refresh_btn.state(["disabled"])
            self.set_start_spotify_visible(False)
            self.status_var.set("Status: Stopped")

    def trigger_refresh(self):
        with self.state_lock:
            if not self.running:
                return
            self.force_refresh_requested = True

        self.refresh_btn.state(["disabled"])
        if self._refresh_reenable_after_id is not None:
            self.root.after_cancel(self._refresh_reenable_after_id)
        self._refresh_reenable_after_id = self.root.after(
            REFRESH_COOLDOWN_MS, self._reenable_refresh_btn
        )
        self.status_var.set("Status: Refreshing...")

    def request_hotkey_refresh(self):
        def _on_ui_thread():
            with self.state_lock:
                if not self.running:
                    return
                self.force_refresh_requested = True

            self.refresh_btn.state(["disabled"])
            if self._refresh_reenable_after_id is not None:
                self.root.after_cancel(self._refresh_reenable_after_id)
            self._refresh_reenable_after_id = self.root.after(
                REFRESH_COOLDOWN_MS, self._reenable_refresh_btn
            )
            self.status_var.set("Status: Refreshing...")

        self.root.after(0, _on_ui_thread)

    def append_song_history(self, title, artist):
        def _update():
            stamp = datetime.now().strftime("%H:%M:%S")
            entry = f"[{stamp}]  {title} — {artist}"
            self.songs_listbox.insert(tk.END, entry)
            self.songs_listbox.see(tk.END)
            if self.tray is not None:
                self.tray.set_tooltip(f"MusicBridge: {title} — {artist}")
            if self.running:
                self.status_var.set("Status: Running")

        self.root.after(0, _update)

    def _notify_addon_not_seen(self):
        if self.tray is not None and not self._closing:
            self.tray.notify(
                "MusicBridge can't see the addon",
                "Make sure MusicBridge is enabled on WoW's AddOns screen, then type /reload. "
                "Keep WoW on your main monitor in windowed or borderless mode.",
            )

    def set_status_text(self, text):
        self.root.after(0, lambda: self.status_var.set(text))

    def on_close(self):
        """Quit for real (tray Quit, or the X button when set to quit)."""
        if self._closing:
            return
        self._closing = True
        if self._close_dialog is not None:
            try:
                self._close_dialog.destroy()
            except Exception:
                pass
            self._close_dialog = None
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                log_msg("Removing the tray icon failed:\n" + traceback.format_exc())
        self.stop_event.set()
        if hasattr(self, "toggle_tooltip"):
            self.toggle_tooltip._hide()
        if hasattr(self, "refresh_tooltip"):
            self.refresh_tooltip._hide()
        if hasattr(self, "start_spotify_tooltip"):
            self.start_spotify_tooltip._hide()
        if self._theme_after_id is not None:
            try:
                self.root.after_cancel(self._theme_after_id)
            except Exception:
                pass
            self._theme_after_id = None
        if self._refresh_reenable_after_id is not None:
            try:
                self.root.after_cancel(self._refresh_reenable_after_id)
            except Exception:
                pass
            self._refresh_reenable_after_id = None

        # Let the worker loop exit so it doesn't write files while we clean up.
        try:
            self.worker_thread.join(timeout=2.0)
        except Exception:
            pass

        # Quitting: put back any music volume changed in game.
        try:
            restore_changed_volumes()
        except Exception:
            log_msg("Restoring the volume on quit failed:\n" + traceback.format_exc())

        # Clear slot textures and the status file on close. While WoW is open,
        # only the slots it hasn't loaded yet are blanked.
        try:
            if is_wow_open(max_age=0):
                blank_unseen_slots(self.slots_dir, getattr(self, "last_seen_slot", None))
            else:
                reset_pool_if_safe(self.slots_dir)
            set_companion_status(self.slots_dir, False)
        except Exception:
            log_msg("Cleanup on close failed:\n" + traceback.format_exc())

        self.root.destroy()

    def _run_async_worker(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_loop())
        except Exception:
            log_msg("Worker crashed:\n" + traceback.format_exc())
        finally:
            loop.close()

    async def _async_loop(self):
        active_slots_dir = self.slots_dir
        # Clear all slot textures on load (only while WoW is closed).
        reset_pool_if_safe(active_slots_dir)
        set_companion_status(active_slots_dir, True)
        last_status_write = time.monotonic()
        log_msg(f"Connected to Slots folder: {active_slots_dir}")
        self._prepare_other_games(active_slots_dir)

        last_track = None
        latest_track_data = None   # newest track seen (may still be settling)
        committed_data = None      # track that has settled and should be staged
        committed_version = 0      # bumps every time committed_data changes
        staged = {}                # slot -> (song, art, time) versions it was written for
        art = None                 # cover of the committed song (128x128 image)
        art_bytes = None           # the player's picture it was made from
        art_version = 0
        art_checks = []            # times to look for the cover again
        timing = None              # song length and position, see get_timing
        timing_version = 0
        last_restore_try = 0.0
        last_seen_slot = None      # last slot read back from the addon's signal pixel
        last_poll = 0.0
        last_change_time = 0.0
        last_idle_read = 0.0
        last_flash, last_flash_time = None, 0.0
        has_unflushed_change = False
        # Start as "closed" so a game that is already open is picked up on the
        # first pass, and the app switches to that game's folder.
        wow_was_open = False
        wow_open_since = None
        wow_pids_seen = set()      # game processes seen last pass; a change means a different game
        warned_no_readback = False
        current_source = self.music_source
        spotify_was_open = self._source_running(current_source, max_age=0)
        self.set_start_spotify_visible(not spotify_was_open and self._can_start_source(current_source))

        try:
            while not self.stop_event.is_set():
                try:
                    now = time.monotonic()

                    with self.state_lock:
                        is_running = self.running
                        force_refresh = self.force_refresh_requested
                        self.force_refresh_requested = False
                        toggled_state = self.pending_toggle_running
                        self.pending_toggle_running = None
                        new_slots_dir = self.pending_slots_dir
                        self.pending_slots_dir = None

                    if new_slots_dir and new_slots_dir != active_slots_dir:
                        reset_pool_if_safe(active_slots_dir)
                        set_companion_status(active_slots_dir, False)
                        active_slots_dir = new_slots_dir
                        self.slots_dir = new_slots_dir
                        reset_pool_if_safe(active_slots_dir)
                        if is_running:
                            set_companion_status(active_slots_dir, True)
                            last_status_write = now
                        staged.clear()
                        has_unflushed_change = False
                        log_msg(f"Switched Slots folder to: {active_slots_dir}")

                    if toggled_state is not None:
                        if toggled_state:
                            set_companion_status(active_slots_dir, True)
                            last_status_write = now
                            last_poll = 0.0
                            current_source = self.music_source
                            spotify_was_open = self._source_running(current_source, max_age=0)
                            self.set_start_spotify_visible(
                                not spotify_was_open and self._can_start_source(current_source)
                            )
                            self.set_status_text(
                                "Status: Running" if spotify_was_open
                                else f"Status: {source_info(current_source)['name']} not running"
                            )
                        else:
                            set_companion_status(active_slots_dir, False)
                            has_unflushed_change = False
                            if is_wow_open(max_age=0):
                                await asyncio.get_running_loop().run_in_executor(
                                    None, blank_unseen_slots, active_slots_dir, last_seen_slot)
                                staged.clear()
                            self.set_start_spotify_visible(False)
                            self.set_status_text("Status: Stopped")

                    if is_running:
                        if now - last_status_write >= STATUS_INTERVAL_SECONDS:
                            set_companion_status(active_slots_dir, True)
                            last_status_write = now

                        # Read the corner pixel every tick while WoW is in front, and
                        # a few times a second while it is open but in the background.
                        wow_running = is_wow_open()
                        now_focused = is_wow_focused() if wow_running else False
                        rgb = None
                        read_gap = FOCUSED_READ_INTERVAL_SECONDS if now_focused else IDLE_READ_INTERVAL_SECONDS
                        if wow_running and now - last_idle_read >= read_gap:
                            last_idle_read = now
                            rgb = read_signal_patch()

                        # Prev / Play / Next flashes only count while WoW is in front, so a
                        # colored pixel in some other window can't trigger them.
                        if now_focused and rgb is not None:
                            avg_r, avg_g, avg_b = rgb
                            action = None
                            if avg_r > 180 and avg_g < 60 and avg_b < 60:
                                action = "play_pause"
                            elif avg_g > 180 and avg_r < 60 and avg_b < 60:
                                action = "next"
                            elif avg_b > 180 and avg_r < 60 and avg_g < 60:
                                action = "prev"
                            # Yellow / white: volume. The idle color always has
                            # R + G = 255, so it can never look like these.
                            elif avg_r > 180 and avg_g > 180 and avg_b < 60:
                                action = "volume_up"
                            elif avg_r > 180 and avg_g > 180 and avg_b > 180:
                                action = "volume_down"
                            # Magenta: mute. Tight limits, because idle colors can be
                            # high in red and blue too (their blue never passes 234).
                            elif avg_r > 245 and avg_g < 10 and avg_b > 245:
                                action = "mute"
                            # A flash lasts longer than the gap between reads, so the
                            # same flash can be seen twice: act once per flash. A held
                            # colour still repeats every 0.5s (back-to-back volume steps).
                            if action is not None:
                                if action == last_flash and now - last_flash_time < 0.5:
                                    action = None
                                else:
                                    last_flash, last_flash_time = action, now
                            elif rgb is not None:
                                last_flash = None
                            if action == "mute":
                                source = self.music_source
                                try:
                                    loop_ = asyncio.get_running_loop()
                                    await loop_.run_in_executor(None, remember_volume_before_change, source)
                                    state = await loop_.run_in_executor(
                                        None, lambda: change_app_volume(source, 0, mute="toggle"))
                                    name = source_info(source)["name"]
                                    if state is None:
                                        log_msg(f"Mute: no {name} audio playing to mute.")
                                    else:
                                        log_msg(f"{name} {state}.")
                                        self.set_status_text(f"Status: {name} {state}")
                                except Exception:
                                    log_msg("Mute failed:\n" + traceback.format_exc())
                                await asyncio.sleep(0.35)
                                rgb = None
                            elif action in ("volume_up", "volume_down"):
                                direction = 1 if action == "volume_up" else -1
                                source = self.music_source
                                try:
                                    loop_ = asyncio.get_running_loop()
                                    await loop_.run_in_executor(None, remember_volume_before_change, source)
                                    level = await loop_.run_in_executor(
                                        None, change_app_volume, source, direction)
                                    name = source_info(source)["name"]
                                    if level is None:
                                        log_msg(f"Volume: no {name} audio playing to change.")
                                    else:
                                        log_msg(f"{name} volume set to {round(level * 100)}%.")
                                        self.set_status_text(f"Status: {name} volume {round(level * 100)}%")
                                except Exception:
                                    log_msg("Volume change failed:\n" + traceback.format_exc())
                                await asyncio.sleep(0.28)
                                rgb = None
                            elif action:
                                await control_player(action, self.music_source)
                                await asyncio.sleep(0.35)
                                rgb = None

                        now = time.monotonic()
                        source = self.music_source
                        if source != current_source:
                            current_source = source
                            spotify_was_open = None  # re-announce the status for the new source
                            last_track = None
                        spotify_now_open = self._source_running(source)
                        if not spotify_now_open:
                            if spotify_was_open:
                                last_track = None
                                if timing is not None:
                                    timing = None
                                    timing_version += 1
                                has_unflushed_change = False
                            self.set_start_spotify_visible(self._can_start_source(source))
                            self.set_status_text(f"Status: {source_info(source)['name']} not running")
                        else:
                            if not spotify_was_open:
                                last_poll = 0.0
                                self.set_status_text("Status: Running")
                            self.set_start_spotify_visible(False)
                        spotify_was_open = spotify_now_open

                        # Spotify is only polled while it runs. Other players are always
                        # polled, since their process names vary (store app, browser).
                        should_poll = spotify_now_open or source != "spotify"
                        if should_poll and (force_refresh or (now - last_poll >= POLL_INTERVAL_SECONDS)):
                            last_poll = time.monotonic()
                            try:
                                title, artist, new_timing, found = await get_track(source)
                                self._source_session_seen = found
                                if timing_changed(timing, new_timing):
                                    timing = new_timing
                                    timing_version += 1
                                track_key = (title, artist)
                                if force_refresh or track_key != last_track:
                                    last_track = track_key
                                    latest_track_data = (title, artist)
                                    if force_refresh:
                                        has_unflushed_change = False
                                        committed_data = latest_track_data
                                        committed_version += 1
                                        staged.clear()
                                        art_checks = [now + d for d in ART_CHECK_DELAYS]
                                        if title != "Not Playing":
                                            self.append_song_history(title, artist)
                                        else:
                                            self.set_status_text("Status: Running")
                                        log_msg(
                                            f"Refresh requested: {title} - {artist}"
                                        )
                                    else:
                                        last_change_time = time.monotonic()
                                        has_unflushed_change = True
                            except Exception as e:
                                log_msg(f"Poll error: {e}")

                        if has_unflushed_change and (time.monotonic() - last_change_time) >= DEBOUNCE_SECONDS:
                            has_unflushed_change = False
                            committed_data = latest_track_data
                            committed_version += 1
                            title, artist = committed_data
                            if art is not None:
                                art = None
                                art_version += 1
                            art_checks = [time.monotonic() + d for d in ART_CHECK_DELAYS]
                            if title != "Not Playing":
                                self.append_song_history(title, artist)
                            log_msg(f"Now Playing: {title} - {artist}")

                        # Look for the cover now and twice more: some players still
                        # hand out the previous song's cover right after a change.
                        if art_checks and committed_data and time.monotonic() >= art_checks[0]:
                            art_checks.pop(0)
                            first_look = len(art_checks) == len(ART_CHECK_DELAYS) - 1
                            try:
                                found_bytes = await get_cover_bytes(source, *committed_data)
                            except Exception as e:
                                found_bytes = None
                                log_msg(f"Album art error: {e}")
                            unchanged = found_bytes == art_bytes
                            if found_bytes and not (unchanged and (first_look or art is not None)):
                                art_bytes = found_bytes
                                art = make_art_image(found_bytes, source)
                                art_version += 1

                        # ---- Keep the slots the addon will load next filled with the current song
                        slot_now = decode_slot(rgb)
                        if slot_now is not None:
                            if last_seen_slot is not None and slot_now < last_seen_slot - 100:
                                log_msg("Addon slot counter restarted (UI reloaded).")
                            last_seen_slot = slot_now
                            self.last_seen_slot = slot_now

                        if last_seen_slot is not None and committed_data is not None:
                            title, artist = committed_data
                            want = (committed_version, art_version, timing_version)
                            for i in range(1, STAGE_AHEAD + 1):
                                target = ((last_seen_slot + i - 1) % MAX_SLOTS) + 1
                                have = staged.get(target) or (None, None, None)
                                if have == want:
                                    continue
                                if have[0] != want[0]:
                                    render_song_tga(active_slots_dir, target, title, artist)
                                    log_msg(f"[Slot {target}] Staged: {title} - {artist}")
                                if have[1] != want[1]:
                                    write_art(active_slots_dir, target, art)
                                if have[2] != want[2]:
                                    write_song_time(active_slots_dir, target, timing)
                                staged[target] = want

                        # Shrink slots the addon has moved past back to a tiny blank.
                        if last_seen_slot is not None:
                            for s_idx in list(staged):
                                ahead = (s_idx - last_seen_slot) % MAX_SLOTS
                                behind = (last_seen_slot - s_idx) % MAX_SLOTS
                                if (0 < ahead <= STAGE_AHEAD) or behind <= KEEP_BEHIND:
                                    continue
                                try:
                                    blank_slot_files(active_slots_dir, s_idx)
                                except OSError:
                                    pass
                                del staged[s_idx]

                        # Tell the user once if the addon's pixel can never be read.
                        if (
                            wow_running
                            and last_seen_slot is None
                            and not warned_no_readback
                            and wow_open_since is not None
                            and now - wow_open_since >= NO_READBACK_WARN_SECONDS
                        ):
                            warned_no_readback = True
                            log_msg(
                                "WoW is open but the addon's slot pixel can't be read. Check that "
                                "MusicBridge is loaded, WoW is on the primary monitor in windowed or "
                                "borderless mode, and nothing covers the top-left corner of the screen."
                            )
                            self.set_status_text("Status: Can't see the addon. Is MusicBridge enabled in game?")
                            self.root.after(0, self._notify_addon_not_seen)

                    wow_pids_now = get_process_state()[0]
                    wow_now_open = bool(wow_pids_now)
                    game_changed = wow_now_open and wow_was_open and wow_pids_now != wow_pids_seen
                    wow_pids_seen = wow_pids_now
                    if wow_now_open and (not wow_was_open or game_changed):
                        log_msg("WoW detected as open." if not game_changed else "A different WoW game is running.")
                        # Follow the game that was started: write to its addon folder.
                        game_addon = running_wow_addon_folder()
                        if game_addon:
                            game_slots = get_slots_dir(game_addon)
                            if os.path.normcase(game_slots) != os.path.normcase(active_slots_dir):
                                old_slots = active_slots_dir
                                set_companion_status(old_slots, False)
                                if game_changed:
                                    # The old game closed while the new one opened: blank its songs.
                                    ensure_texture_pool(old_slots, force_reset=True)
                                active_slots_dir = game_slots
                                self.slots_dir = game_slots
                                ensure_texture_pool(active_slots_dir, force_reset=False)
                                staged.clear()
                                has_unflushed_change = False
                                save_addon_dir(game_addon)
                                self.root.after(0, lambda d=game_slots: self.path_var.set(self._folder_label_text(d)))
                                log_msg(f"Switched to the running game's Slots folder: {active_slots_dir}")
                        wow_open_since = time.monotonic()
                        warned_no_readback = False
                        if is_running:
                            set_companion_status(active_slots_dir, True)
                            last_status_write = time.monotonic()
                    elif wow_was_open and not wow_now_open:
                        ensure_texture_pool(active_slots_dir, force_reset=True)
                        set_companion_status(active_slots_dir, False)
                        staged.clear()
                        last_seen_slot = None
                        self.last_seen_slot = None
                        wow_open_since = None
                        log_msg("WoW closed: reset all slot textures to blank.")
                    wow_was_open = wow_now_open

                    # Volume changed in game: put it back once WoW is closed.
                    if not wow_now_open and time.monotonic() - last_restore_try >= 5.0:
                        last_restore_try = time.monotonic()
                        if has_volume_to_restore():
                            await asyncio.get_running_loop().run_in_executor(None, restore_changed_volumes)

                    await asyncio.sleep(0.05)
                except Exception:
                    log_msg("Loop error:\n" + traceback.format_exc())
                    await asyncio.sleep(1.0)
        finally:
            set_companion_status(active_slots_dir, False)


def main():
    setup_logging()
    log_msg(f"MusicBridge Companion v{APP_VERSION} starting")

    root = tk.Tk()
    root.withdraw()

    if not acquire_single_instance():
        messagebox.showinfo(
            "MusicBridge Companion",
            "MusicBridge Companion is already running.\n\n"
            "If you can't see its window, look for its icon in the system tray.",
            parent=root,
        )
        root.destroy()
        return

    if getattr(sys, "frozen", False):  # only the .exe, never a run from source
        refresh_autostart()

    addon_dir = find_addon_folder(parent=root)
    if not addon_dir:
        log_msg("No AddOn folder selected. Exiting.")
        root.destroy()
        return

    slots_dir = get_slots_dir(addon_dir)
    start_hidden = TRAY_ARG in sys.argv[1:]
    CompanionAppUI(root, slots_dir, start_hidden=start_hidden)   # shows the window unless start_hidden
    root.mainloop()


if __name__ == "__main__":
    main()
