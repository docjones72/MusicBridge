import asyncio
import ctypes
from ctypes import wintypes
from datetime import datetime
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
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg
from PIL import Image, ImageDraw, ImageFont, ImageGrab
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

APP_VERSION = "1.0.0"  # keep in step with ADDON_VERSION in SpotifyBridge.lua
MAX_SLOTS = 4000
TGA_W = 320
TGA_H = 74
SLOTS_SUBFOLDER = "Slots"
STATUS_FILE = "status.tga"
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
}
SPOTIFY_PROCESS_NAMES = {
    "spotify.exe",
}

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


def load_saved_addon_dir():
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                saved = data.get("addon_dir", "")
                if saved and os.path.isdir(saved):
                    return saved
    except Exception:
        pass
    return None


def save_addon_dir(addon_dir):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"addon_dir": addon_dir}, f, indent=2)
    except Exception:
        pass


def _normalize_addon_selection(selected_path):
    if not selected_path:
        return None
    norm = os.path.normpath(selected_path)
    if os.path.basename(norm).lower() != "spotifybridge":
        nested = os.path.join(norm, "SpotifyBridge")
        if os.path.isdir(nested):
            return nested
    return norm


def find_addon_folder(parent=None, force_prompt=False):
    if not force_prompt:
        saved = load_saved_addon_dir()
        if saved and os.path.isfile(os.path.join(saved, "SpotifyBridge.lua")):
            return saved

        common_paths = [
            r"C:\Program Files (x86)\World of Warcraft\_forever_\Interface\AddOns\SpotifyBridge",
            r"C:\Program Files (x86)\World of Warcraft\_classic_\Interface\AddOns\SpotifyBridge",
            r"C:\Program Files (x86)\World of Warcraft\_retail_\Interface\AddOns\SpotifyBridge",
        ]
        for p in common_paths:
            if os.path.isdir(p) and os.path.isfile(os.path.join(p, "SpotifyBridge.lua")):
                save_addon_dir(p)
                return p

        change_now = messagebox.askyesno(
            "SpotifyBridge Folder Not Detected",
            "Could not automatically detect a valid SpotifyBridge AddOn folder.\n\n"
            "Would you like to choose or change the destination folder now?",
            parent=parent,
        )
        if not change_now:
            return saved

    while True:
        messagebox.showinfo(
            "Locate SpotifyBridge AddOn Folder",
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
            "Make sure you selected the SpotifyBridge folder inside Interface\\AddOns.\n"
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
        except OSError:
            pass
    else:
        try:
            if os.path.exists(status_path):
                os.remove(status_path)
        except OSError:
            pass


def write_blank_slot(path):
    """A 1x1 transparent TGA (about 30 bytes) -- unused slots cost almost no disk."""
    Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(path, format="TGA")


def ensure_texture_pool(slots_dir, force_reset=False, log_fn=None):
    log_fn = log_fn or log_msg
    action = "Resetting" if force_reset else "Checking"
    log_fn(f"{action} {MAX_SLOTS} texture slots in {slots_dir}...")
    reset_count = 0
    for i in range(1, MAX_SLOTS + 1):
        path = os.path.join(slots_dir, f"slot_{i}.tga")
        if force_reset or not os.path.exists(path):
            try:
                write_blank_slot(path)
                reset_count += 1
            except OSError as e:
                log_fn(f"Could not write {path}: {e}")
    if force_reset:
        log_fn(f"Cleared {reset_count}/{MAX_SLOTS} slot textures in {slots_dir}.")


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
    """One process snapshot -> (set of WoW pids, spotify running)."""
    wow_pids = set()
    spotify_open = False
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return wow_pids, spotify_open

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return wow_pids, spotify_open

        while True:
            exe_name = (entry.szExeFile or "").lower()
            if exe_name in WOW_PROCESS_NAMES:
                wow_pids.add(entry.th32ProcessID)
            elif exe_name in SPOTIFY_PROCESS_NAMES:
                spotify_open = True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return wow_pids, spotify_open
    finally:
        kernel32.CloseHandle(snapshot)


_PROC_LOCK = threading.Lock()
_PROC_CACHE = {"time": -1e9, "wow": set(), "spotify": False}


def get_process_state(max_age=PROCESS_CACHE_SECONDS):
    """Cached process lookup so the 50 ms loop doesn't snapshot every tick."""
    with _PROC_LOCK:
        now = time.monotonic()
        if now - _PROC_CACHE["time"] >= max_age:
            wow_pids, spotify_open = _scan_processes()
            _PROC_CACHE["wow"] = wow_pids
            _PROC_CACHE["spotify"] = spotify_open
            _PROC_CACHE["time"] = now
        return set(_PROC_CACHE["wow"]), _PROC_CACHE["spotify"]


def is_spotify_open(max_age=PROCESS_CACHE_SECONDS):
    return get_process_state(max_age)[1]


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


def render_song_tga(slots_dir, slot, title, artist, cover_bytes=None):
    """Text-only song image (no album art). cover_bytes is accepted but ignored."""
    img = Image.new("RGBA", (TGA_W, TGA_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    try:
        font_title = ImageFont.truetype("arialbd.ttf", 18)
        font_artist = ImageFont.truetype("arial.ttf", 15)
    except IOError:
        font_title = ImageFont.load_default()
        font_artist = ImageFont.load_default()

    max_w = TGA_W - 24
    draw.text((12, 12), _fit_text(draw, title, font_title, max_w), fill=(29, 185, 84, 255), font=font_title)
    draw.text((12, 40), _fit_text(draw, artist, font_artist, max_w), fill=(230, 230, 230, 255), font=font_artist)

    img.save(os.path.join(slots_dir, f"slot_{slot}.tga"), format="TGA")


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


async def _spotify_sessions():
    sessions = await MediaManager.request_async()
    all_sessions = list(sessions.get_sessions() or [])
    current = sessions.get_current_session()

    candidates = []
    if current:
        candidates.append(current)
    for s in all_sessions:
        if s not in candidates:
            candidates.append(s)

    return [
        s for s in candidates
        if "spotify" in (s.source_app_user_model_id or "").lower()
    ]


async def get_spotify_track():
    for session in await _spotify_sessions():
        info = await session.try_get_media_properties_async()
        if info and (info.title or info.artist):
            title = info.title or "Unknown Track"
            artist = info.artist or "Unknown Artist"
            return title, artist, None  # album art is not used

    return "Not Playing", "Open Spotify to start", None


async def control_spotify(action):
    """Play/pause or skip Spotify through Windows' media-session API.

    No key presses are sent, so nothing reaches the game window.
    action: "play_pause", "next" or "prev".
    """
    try:
        sessions = await _spotify_sessions()
        if not sessions:
            log_msg(f"No Spotify media session found for '{action}'.")
            return False
        session = sessions[0]
        if action == "next":
            ok = await session.try_skip_next_async()
        elif action == "prev":
            ok = await session.try_skip_previous_async()
        else:
            ok = await session.try_toggle_play_pause_async()
        if not ok:
            log_msg(f"Spotify did not accept '{action}'.")
        return bool(ok)
    except Exception:
        log_msg(f"Spotify control '{action}' failed:\n" + traceback.format_exc())
        return False


def read_signal_patch():
    try:
        patch = ImageGrab.grab(bbox=(0, 0, 2, 2))
        raw_pixels = patch.get_flattened_data() if hasattr(patch, "get_flattened_data") else patch.getdata()
        pixels = list(raw_pixels)
        if not pixels:
            return None
        avg_r = sum(p[0] for p in pixels) / len(pixels)
        avg_g = sum(p[1] for p in pixels) / len(pixels)
        avg_b = sum(p[2] for p in pixels) / len(pixels)
        return avg_r, avg_g, avg_b
    except OSError:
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
    STOP_TOOLTIP_RUNNING = "Pause Spotify polling and signal checks."
    STOP_TOOLTIP_STOPPED = "Resume Spotify polling and signal checks."
    REFRESH_TOOLTIP = "Force re-check Spotify and re-render the next TGA slots."
    START_SPOTIFY_TOOLTIP = "Launch Spotify when it is not currently running."

    def __init__(self, root, slots_dir):
        self.root = root
        self.slots_dir = slots_dir
        self.root.title(f"SpotifyBridge Companion v{APP_VERSION}")
        try:
            base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            self.root.iconbitmap(os.path.join(base, "SpotifyBridge.ico"))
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

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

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

        self.start_spotify_btn = ttk.Button(
            top_bar,
            text="Start Spotify",
            width=13,
            command=self.prompt_start_spotify,
        )
        self.start_spotify_tooltip = HoverTooltip(self.start_spotify_btn, self.START_SPOTIFY_TOOLTIP)

        self.status_var = tk.StringVar(value="Status: Running")
        self.status_label = ttk.Label(top_bar, textvariable=self.status_var, anchor="w")
        self.status_label.pack(side="left", padx=(6, 0), fill="x", expand=True)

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

        list_frame = ttk.LabelFrame(self.root, text="Songs Played", padding=(8, 6, 8, 8))
        list_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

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

    def prompt_start_spotify(self):
        if is_spotify_open(max_age=0):
            self.set_start_spotify_visible(False)
            self.status_var.set("Status: Running")
            return

        should_launch = messagebox.askyesno(
            "Start Spotify",
            "Spotify is not currently running.\n\nWould you like to start Spotify now?",
            parent=self.root,
        )
        if not should_launch:
            return

        if launch_spotify():
            self.status_var.set("Status: Starting Spotify...")
        else:
            messagebox.showwarning(
                "Could Not Launch Spotify",
                "Could not automatically launch Spotify.\nPlease open Spotify manually.",
                parent=self.root,
            )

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
            if self.running:
                self.status_var.set("Status: Running")

        self.root.after(0, _update)

    def set_status_text(self, text):
        self.root.after(0, lambda: self.status_var.set(text))

    def on_close(self):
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

        # Clear slot textures and the status file on close (only while WoW is closed).
        try:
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

        last_track = None
        latest_track_data = None   # newest track seen (may still be settling)
        committed_data = None      # track that has settled and should be staged
        committed_version = 0      # bumps every time committed_data changes
        staged = {}                # slot -> committed_version it was rendered for
        last_seen_slot = None      # last slot read back from the addon's signal pixel
        last_poll = 0.0
        last_change_time = 0.0
        last_idle_read = 0.0
        has_unflushed_change = False
        wow_was_open = is_wow_open(max_age=0)
        wow_open_since = time.monotonic() if wow_was_open else None
        warned_no_readback = False
        spotify_was_open = is_spotify_open(max_age=0)
        self.set_start_spotify_visible(not spotify_was_open)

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
                            spotify_was_open = is_spotify_open(max_age=0)
                            self.set_start_spotify_visible(not spotify_was_open)
                            self.set_status_text(
                                "Status: Running" if spotify_was_open else "Status: Spotify not running"
                            )
                        else:
                            set_companion_status(active_slots_dir, False)
                            has_unflushed_change = False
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
                        if now_focused or (wow_running and now - last_idle_read >= IDLE_READ_INTERVAL_SECONDS):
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
                            if action:
                                await control_spotify(action)
                                await asyncio.sleep(0.35)
                                rgb = None

                        now = time.monotonic()
                        spotify_now_open = is_spotify_open()
                        if not spotify_now_open:
                            if spotify_was_open:
                                last_track = None
                                has_unflushed_change = False
                            self.set_start_spotify_visible(True)
                            self.set_status_text("Status: Spotify not running")
                        else:
                            if not spotify_was_open:
                                last_poll = 0.0
                                self.set_status_text("Status: Running")
                            self.set_start_spotify_visible(False)
                        spotify_was_open = spotify_now_open

                        if spotify_now_open and (force_refresh or (now - last_poll >= POLL_INTERVAL_SECONDS)):
                            last_poll = time.monotonic()
                            try:
                                title, artist, cover_bytes = await get_spotify_track()
                                track_key = (title, artist, cover_bytes is not None)
                                if force_refresh or track_key != last_track:
                                    last_track = track_key
                                    latest_track_data = (title, artist, cover_bytes)
                                    if force_refresh:
                                        has_unflushed_change = False
                                        committed_data = latest_track_data
                                        committed_version += 1
                                        staged.clear()
                                        if title != "Not Playing":
                                            self.append_song_history(title, artist)
                                        else:
                                            self.set_status_text("Status: Running")
                                        log_msg(
                                            f"Refresh requested: {title} - {artist} (Art: {cover_bytes is not None})"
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
                            title, artist, cover_bytes = committed_data
                            if title != "Not Playing":
                                self.append_song_history(title, artist)
                            log_msg(
                                f"Now Playing: {title} - {artist} (Art: {cover_bytes is not None})"
                            )

                        # ---- Keep the slots the addon will load next filled with the current song
                        slot_now = decode_slot(rgb)
                        if slot_now is not None:
                            if last_seen_slot is not None and slot_now < last_seen_slot - 100:
                                log_msg("Addon slot counter restarted (UI reloaded).")
                            last_seen_slot = slot_now

                        if last_seen_slot is not None and committed_data is not None:
                            title, artist, cover_bytes = committed_data
                            for i in range(1, STAGE_AHEAD + 1):
                                target = ((last_seen_slot + i - 1) % MAX_SLOTS) + 1
                                if staged.get(target) != committed_version:
                                    render_song_tga(active_slots_dir, target, title, artist, cover_bytes)
                                    staged[target] = committed_version
                                    log_msg(f"[Slot {target}] Staged: {title} - {artist}")

                        # Shrink slots the addon has moved past back to a tiny blank.
                        if last_seen_slot is not None:
                            for s_idx in list(staged):
                                ahead = (s_idx - last_seen_slot) % MAX_SLOTS
                                behind = (last_seen_slot - s_idx) % MAX_SLOTS
                                if (0 < ahead <= STAGE_AHEAD) or behind <= KEEP_BEHIND:
                                    continue
                                try:
                                    write_blank_slot(os.path.join(active_slots_dir, f"slot_{s_idx}.tga"))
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
                                "SpotifyBridge is loaded, WoW is on the primary monitor in windowed or "
                                "borderless mode, and nothing covers the top-left corner of the screen."
                            )
                            self.set_status_text("Status: Can't read addon (see companion.log)")

                    wow_now_open = is_wow_open()
                    if wow_now_open and not wow_was_open:
                        log_msg("WoW Forever detected as open.")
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
                        wow_open_since = None
                        log_msg("WoW Forever closed: reset all slot textures to blank.")
                    wow_was_open = wow_now_open

                    await asyncio.sleep(0.05)
                except Exception:
                    log_msg("Loop error:\n" + traceback.format_exc())
                    await asyncio.sleep(1.0)
        finally:
            set_companion_status(active_slots_dir, False)


def main():
    setup_logging()
    log_msg(f"SpotifyBridge Companion v{APP_VERSION} starting")

    root = tk.Tk()
    root.withdraw()

    if not acquire_single_instance():
        messagebox.showinfo(
            "SpotifyBridge Companion",
            "SpotifyBridge Companion is already running.",
            parent=root,
        )
        root.destroy()
        return

    addon_dir = find_addon_folder(parent=root)
    if not addon_dir:
        log_msg("No AddOn folder selected. Exiting.")
        root.destroy()
        return

    slots_dir = get_slots_dir(addon_dir)
    root.deiconify()
    CompanionAppUI(root, slots_dir)
    root.mainloop()


if __name__ == "__main__":
    main()
