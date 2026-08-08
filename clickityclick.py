#!/usr/bin/env python3
"""
Clickityclick - autoclicker for Linux, Wayland and X11.

Clicks are emitted through a virtual mouse created with /dev/uinput, so they
arrive as ordinary kernel input events. No XTEST, and therefore no Remote
Desktop portal prompt under Wayland.

The global hotkey is registered with GNOME as a custom keyboard shortcut that
runs "clickityclick --toggle". The compositor owns the key grab, which is the
only way to get a genuinely global hotkey on Wayland.
"""

__version__ = "3.3.0"

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

APP_ID = "clickityclick"
SOCKET_PATH = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/{os.getuid()}", f"{APP_ID}.sock"
)
STATS_DIR = os.path.join(
    os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), APP_ID
)
STATS_PATH = os.path.join(STATS_DIR, "stats.json")
SAVE_EVERY = 10.0         # seconds between disk writes while clicking

MAX_CPS = 200.0
MAX_DELAY = 10            # seconds
CLICK_HOLD = 0.012        # seconds a button stays down; some apps ignore shorter
BUTTONS = ("Left", "Middle", "Right")
BANNER_SECONDS = 4.0
UNLOCK_SOUND = "complete"

# ------------------------------------------------------------------ palette

INK = "#141414"
VANILLA = "#FFF3DC"
CREAM = "#FFFCF2"
GREY = "#CFC7B8"
DIM = "#8A8378"
PISTACHIO = "#8FD694"
STRAWBERRY = "#FF6FA5"
MANGO = "#FFC93C"
BLUEBERRY = "#8B7BE8"
MINT = "#6FD9C8"
SORBET = "#FF8A5B"

SCOOPS = [STRAWBERRY, MANGO, MINT, BLUEBERRY, PISTACHIO, SORBET]

FONT = "DejaVu Sans"
F_LABEL = (FONT, 10, "bold")
F_BUTTON = (FONT, 11, "bold")
F_BIG = (FONT, 13, "bold")
F_TITLE = (FONT, 20, "bold")
F_SMALL = (FONT, 8, "bold")
F_TINY = (FONT, 7, "bold")

BORDER = 3
SHADOW = 4

# ------------------------------------------------------------- achievements
# (id, name, blurb). Milestone and endurance ones are evaluated on the tick
# loop; the rest are unlocked at the moment the thing happens.

ACHIEVEMENTS = [
    ("m1k",       "FIRST SCOOP",      "1,000 clicks. You made none of them."),
    ("m5k",       "SPRINKLES",        "5,000 clicks."),
    ("m10k",      "DOUBLE SCOOP",     "10,000 clicks."),
    ("m50k",      "BRAIN FREEZE",     "50,000 clicks."),
    ("m100k",     "SIX FIGURES",      "100,000 clicks. Finger still mint."),
    ("m500k",     "INDUSTRIAL CHURN", "500,000 clicks."),
    ("m1m",       "THE MILLIONTH",    "Nobody watched. It happened anyway."),
    ("e10min",    "SLOW MELT",        "Ten minutes without stopping."),
    ("e1hour",    "LEFT IN THE SUN",  "One hour without stopping."),
    ("s10k",      "ONE SITTING",      "10,000 clicks in a single session."),
    ("worst",     "PERSONAL WORST",   "Beat your own longest session."),
    ("neapolitan", "NEAPOLITAN",      "Used all three mouse buttons."),
    ("whisk",     "WHISK SETTING",    "Ran at the full 200 per second."),
    ("artisanal", "ARTISANAL",        "One click per minute. Small batch."),
    ("dramatic",  "DRAMATIC PAUSE",   "Used the full ten second delay."),
    ("coldfeet",  "COLD FEET",        "Cancelled a countdown."),
    ("custom",    "CUSTOM ORDER",     "Rebound the hotkey."),
    ("tasting",   "TASTING SPOON",    "Started and stopped within a second."),
]

ACHIEVEMENT_INDEX = {a[0]: a for a in ACHIEVEMENTS}

CLICK_MILESTONES = [
    ("m1k", 1_000), ("m5k", 5_000), ("m10k", 10_000), ("m50k", 50_000),
    ("m100k", 100_000), ("m500k", 500_000), ("m1m", 1_000_000),
]

# ---------------------------------------------------------------- GNOME keys

GSD_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GSD_CHILD = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
GSD_PATH = (
    f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/{APP_ID}/"
)

TK_MODIFIERS = [
    (0x0004, "<Control>"), (0x0008, "<Alt>"), (0x0001, "<Shift>"), (0x0040, "<Super>"),
]

MOD_DISPLAY = {
    "<Control>": "Ctrl", "<Alt>": "Alt", "<Shift>": "Shift", "<Super>": "Super",
}

MODIFIER_KEYSYMS = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
    "Super_L", "Super_R", "Meta_L", "Meta_R", "ISO_Level3_Shift", "Caps_Lock",
}


def accel_to_label(accel):
    if not accel:
        return "NONE"
    rest = accel
    parts = []
    for token, name in MOD_DISPLAY.items():
        if token in rest:
            parts.append(name.upper())
            rest = rest.replace(token, "")
    parts.append(rest.upper())
    return " + ".join(parts)


def play_unlock_sound():
    """Fire and forget. Silent if the player or theme is missing."""
    player = shutil.which("canberra-gtk-play")
    if not player:
        return

    def run():
        try:
            subprocess.run(
                [player, "-i", UNLOCK_SOUND],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


# ------------------------------------------------------------------ widgets


class ChunkyButton(tk.Frame):
    """A flat block with a hard offset shadow that shifts when pressed."""

    def __init__(self, parent, text, command, colour, fg=INK, width=None, font=F_BUTTON):
        super().__init__(parent, bg=INK)
        self.command = command
        self.colour = colour
        self.fg = fg
        self.enabled = True

        self.button = tk.Label(
            self, text=text.upper(), bg=colour, fg=fg, font=font,
            padx=10, pady=6, width=width, cursor="hand2",
        )
        self._rest()
        self.button.bind("<Enter>", self._on_enter)
        self.button.bind("<Leave>", self._on_leave)
        self.button.bind("<ButtonPress-1>", self._on_press)
        self.button.bind("<ButtonRelease-1>", self._on_release)

    def _rest(self):
        self.button.pack(padx=(0, SHADOW), pady=(0, SHADOW), fill="both", expand=True)

    def _pressed(self):
        self.button.pack(padx=(SHADOW, 0), pady=(SHADOW, 0), fill="both", expand=True)

    def _on_enter(self, _):
        if self.enabled:
            self.button.config(bg=CREAM)

    def _on_leave(self, _):
        if self.enabled:
            self.button.config(bg=self.colour)
            self._rest()

    def _on_press(self, _):
        if self.enabled:
            self._pressed()

    def _on_release(self, _):
        if not self.enabled:
            return
        self._rest()
        self.button.config(bg=self.colour)
        if self.command:
            self.command()

    def set_text(self, text):
        self.button.config(text=text.upper())

    def set_colour(self, colour):
        self.colour = colour
        if self.enabled:
            self.button.config(bg=colour)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.button.config(
            bg=self.colour if enabled else GREY,
            fg=self.fg if enabled else DIM,
            cursor="hand2" if enabled else "",
        )


def outlined(parent, **kwargs):
    return tk.Frame(
        parent, bg=kwargs.pop("bg", CREAM),
        highlightbackground=INK, highlightcolor=INK, highlightthickness=BORDER,
        bd=0, **kwargs
    )


def caption(parent, text, bg=VANILLA):
    return tk.Label(parent, text=text.upper(), bg=bg, fg=INK, font=F_LABEL, anchor="w")


class Picker(tk.Frame):
    """A chunky replacement for a dropdown - cycles through its options."""

    def __init__(self, parent, variable, values, colour):
        super().__init__(parent, bg=INK)
        self.variable = variable
        self.values = list(values)
        self.colour = colour
        self.label = tk.Label(
            self, textvariable=variable, bg=colour, fg=INK, font=F_LABEL,
            padx=8, pady=5, cursor="hand2",
        )
        self.label.pack(padx=(0, SHADOW), pady=(0, SHADOW), fill="both", expand=True)
        self.label.bind("<Button-1>", lambda _: self.step(1))
        self.label.bind("<Button-3>", lambda _: self.step(-1))
        self.label.bind("<Enter>", lambda _: self.label.config(bg=CREAM))
        self.label.bind("<Leave>", lambda _: self.label.config(bg=self.colour))

    def step(self, direction):
        current = self.variable.get()
        index = self.values.index(current) if current in self.values else 0
        self.variable.set(self.values[(index + direction) % len(self.values)])


class MedalTile(tk.Frame):
    """One achievement. Grey and mute until earned, then it takes a colour."""

    def __init__(self, parent, achievement, colour):
        super().__init__(parent, bg=INK)
        self.achievement = achievement
        self.colour = colour
        self.inner = tk.Frame(self, bg=CREAM)
        self.inner.pack(padx=(0, 3), pady=(0, 3), fill="both", expand=True)

        _, name, blurb = achievement
        self.title = tk.Label(
            self.inner, text=name, bg=GREY, fg=DIM, font=F_TINY,
            pady=3, wraplength=104,
        )
        self.title.pack(fill="x")
        self.body = tk.Label(
            self.inner, text=blurb, bg=CREAM, fg=DIM, font=F_TINY,
            wraplength=104, justify="center", pady=4, height=3,
        )
        self.body.pack(fill="both", expand=True)

    def set_unlocked(self, unlocked):
        if unlocked:
            self.title.config(bg=self.colour, fg=INK)
            self.body.config(fg=INK)
        else:
            self.title.config(bg=GREY, fg=DIM)
            self.body.config(fg=DIM)


# --------------------------------------------------------------------- data


class Stats:
    """Lifetime totals and unlocks, persisted to disk.

    Writes are batched: counts accumulate in memory and are flushed every few
    seconds, so a 200/second run does not mean 200 disk writes a second.
    """

    def __init__(self):
        self.total = 0
        self.unlocked = []
        self.buttons_used = []
        self.longest_session = 0.0
        self.muted = False
        self.dirty = False
        self.last_save = time.monotonic()
        self.load()

    def load(self):
        try:
            with open(STATS_PATH) as handle:
                data = json.load(handle)
        except (FileNotFoundError, ValueError, OSError):
            return
        if not isinstance(data, dict):
            return

        # Each field is read independently: one corrupt value should not cost
        # the user their whole history.
        try:
            self.total = max(0, int(data.get("total_clicks", 0)))
        except (ValueError, TypeError):
            pass
        try:
            self.unlocked = [
                a for a in data.get("unlocked", []) if a in ACHIEVEMENT_INDEX
            ]
        except TypeError:
            pass
        try:
            self.buttons_used = [
                b for b in data.get("buttons_used", []) if b in BUTTONS
            ]
        except TypeError:
            pass
        try:
            self.longest_session = max(0.0, float(data.get("longest_session", 0.0)))
        except (ValueError, TypeError):
            pass
        self.muted = bool(data.get("muted", False))

    def add(self, count):
        if count > 0:
            self.total += count
            self.dirty = True

    def note_button(self, name):
        if name in BUTTONS and name not in self.buttons_used:
            self.buttons_used.append(name)
            self.dirty = True

    def note_session_length(self, seconds):
        if seconds > self.longest_session:
            self.longest_session = seconds
            self.dirty = True

    def unlock(self, achievement_id):
        """Returns True if this is newly unlocked."""
        if achievement_id in self.unlocked or achievement_id not in ACHIEVEMENT_INDEX:
            return False
        self.unlocked.append(achievement_id)
        self.dirty = True
        return True

    def set_muted(self, muted):
        self.muted = muted
        self.dirty = True

    def maybe_save(self, force=False):
        if not self.dirty:
            return
        if not force and time.monotonic() - self.last_save < SAVE_EVERY:
            return
        self.save()

    def save(self):
        try:
            os.makedirs(STATS_DIR, exist_ok=True)
            temp = STATS_PATH + ".tmp"
            with open(temp, "w") as handle:
                json.dump({
                    "total_clicks": self.total,
                    "unlocked": self.unlocked,
                    "buttons_used": self.buttons_used,
                    "longest_session": round(self.longest_session, 1),
                    "muted": self.muted,
                }, handle)
            os.replace(temp, STATS_PATH)   # atomic; a crash cannot truncate it
            self.dirty = False
            self.last_save = time.monotonic()
        except OSError:
            pass   # stats are a nicety, never worth interrupting the app


# ------------------------------------------------------------ virtual mouse


class VirtualMouse:
    """A uinput virtual pointer. Works identically on Wayland and X11."""

    def __init__(self):
        self.device = None
        self.error = None
        try:
            from evdev import UInput, ecodes

            self._ecodes = ecodes
            self._codes = {
                "Left": ecodes.BTN_LEFT,
                "Middle": ecodes.BTN_MIDDLE,
                "Right": ecodes.BTN_RIGHT,
            }
            capabilities = {
                ecodes.EV_KEY: list(self._codes.values()),
                ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y],
            }
            self.device = UInput(capabilities, name="Clickityclick virtual mouse")
            time.sleep(0.2)   # give the compositor a moment to notice the device
        except PermissionError:
            self.error = (
                "No permission to open /dev/uinput.\n\n"
                "The installer adds a udev rule for this. A reboot applies it "
                "if it has not taken effect yet."
            )
        except FileNotFoundError:
            self.error = (
                "/dev/uinput is missing. Load the module with:\n"
                "    sudo modprobe uinput"
            )
        except Exception as exc:
            self.error = f"Could not create the virtual mouse: {exc}"

    @property
    def ready(self):
        return self.device is not None

    def click(self, button_name):
        code = self._codes[button_name]
        self.device.write(self._ecodes.EV_KEY, code, 1)
        self.device.syn()
        time.sleep(CLICK_HOLD)
        self.device.write(self._ecodes.EV_KEY, code, 0)
        self.device.syn()

    def close(self):
        if self.device is not None:
            try:
                self.device.close()
            except Exception:
                pass


class Clicker(threading.Thread):
    def __init__(self, mouse):
        super().__init__(daemon=True)
        self.mouse = mouse
        self.enabled = threading.Event()
        self.shutdown = threading.Event()
        self.interval = 0.1
        self.button = "Left"
        self.clicks = 0
        self.fault = None

    def run(self):
        while not self.shutdown.is_set():
            if not self.enabled.wait(timeout=0.2):
                continue
            next_click = time.perf_counter()
            while self.enabled.is_set() and not self.shutdown.is_set():
                try:
                    self.mouse.click(self.button)
                    self.clicks += 1
                except Exception as exc:
                    self.fault = str(exc)
                    self.enabled.clear()
                    break
                next_click += self.interval
                delay = next_click - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_click = time.perf_counter()

    def stop(self):
        self.enabled.clear()
        self.shutdown.set()


# --------------------------------------------------------------- GNOME keys


class ShortcutManager:
    def __init__(self):
        self.settings = None
        self.error = None
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio

            self._Gio = Gio
            source = Gio.SettingsSchemaSource.get_default()
            if source is None or source.lookup(GSD_SCHEMA, True) is None:
                self.error = "GNOME shortcut settings not found."
                return
            self.settings = Gio.Settings.new(GSD_SCHEMA)
        except Exception as exc:
            self.error = f"Cannot reach GNOME settings: {exc}"

    @property
    def available(self):
        return self.settings is not None

    def get(self):
        if not self.available:
            return ""
        try:
            entry = self._Gio.Settings.new_with_path(GSD_CHILD, GSD_PATH)
            return entry.get_string("binding")
        except Exception:
            return ""

    def set(self, accel):
        if not self.available:
            return self.error or "GNOME settings unavailable."
        try:
            paths = list(self.settings.get_strv("custom-keybindings"))
            if GSD_PATH not in paths:
                paths.append(GSD_PATH)
                self.settings.set_strv("custom-keybindings", paths)
            entry = self._Gio.Settings.new_with_path(GSD_CHILD, GSD_PATH)
            entry.set_string("name", "Clickityclick toggle")
            entry.set_string("command", f"{sys.argv[0]} --toggle")
            entry.set_string("binding", accel)
            self._Gio.Settings.sync()
            return None
        except Exception as exc:
            return f"Could not register the shortcut: {exc}"


# ------------------------------------------------------------- toggle socket


def send_toggle():
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(2.0)
        client.connect(SOCKET_PATH)
        client.sendall(b"toggle")
        client.close()
        return 0
    except (FileNotFoundError, ConnectionRefusedError):
        print("Clickityclick is not running.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Could not reach Clickityclick: {exc}", file=sys.stderr)
        return 1


class ToggleServer(threading.Thread):
    def __init__(self, on_toggle):
        super().__init__(daemon=True)
        self.on_toggle = on_toggle
        self.server = None
        try:
            if os.path.exists(SOCKET_PATH):
                os.unlink(SOCKET_PATH)
            self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.server.bind(SOCKET_PATH)
            os.chmod(SOCKET_PATH, 0o600)
            self.server.listen(4)
        except Exception:
            self.server = None

    def run(self):
        if self.server is None:
            return
        while True:
            try:
                conn, _ = self.server.accept()
                with conn:
                    if conn.recv(32).strip() == b"toggle":
                        self.on_toggle()
            except OSError:
                return

    def stop(self):
        if self.server is not None:
            try:
                self.server.close()
            except Exception:
                pass
        try:
            os.unlink(SOCKET_PATH)
        except OSError:
            pass


# --------------------------------------------------------------------- app


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(f"Clickityclick {__version__}")
        self.root.configure(bg=VANILLA)
        self.root.resizable(False, False)

        self.mouse = VirtualMouse()
        self.clicker = Clicker(self.mouse)
        self.clicker.start()

        self.shortcuts = ShortcutManager()
        self.stats = Stats()
        self.capturing = False
        self.countdown_ends = None
        self.pending_interval = None
        self.counted = 0            # session clicks already added to the lifetime
        self.session_start = None
        self.banner_queue = []
        self.banner_until = None
        self.banner_text = ""

        self.rate_var = tk.StringVar(value="10")
        self.unit_var = tk.StringVar(value="PER SECOND")
        self.button_var = tk.StringVar(value="LEFT")
        self.delay_var = tk.StringVar(value="0")
        self.status_var = tk.StringVar(value="STOPPED")
        self.session_var = tk.StringVar(value="0")
        self.total_var = tk.StringVar(value=f"{self.stats.total:,}")
        self.medal_var = tk.StringVar(value="")
        self.accel = self.shortcuts.get()
        self.hotkey_var = tk.StringVar(value=accel_to_label(self.accel))

        self._build_ui()
        self._catch_up_unlocks()
        self._refresh_medals()

        self.server = ToggleServer(self._toggle_from_hotkey)
        self.server.start()

        if not self.accel and self.shortcuts.available:
            if self.shortcuts.set("<Alt>g") is None:
                self.accel = "<Alt>g"
                self.hotkey_var.set(accel_to_label(self.accel))

        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self.root.after(300, self._startup_checks)
        self._tick()

    # ---------- UI ----------

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=VANILLA, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        banner = tk.Frame(outer, bg=INK)
        banner.pack(fill="x", pady=(0, 10))
        tk.Label(
            banner, text="CLICKITYCLICK", bg=STRAWBERRY, fg=INK, font=F_TITLE, pady=8,
        ).pack(padx=(0, SHADOW), pady=(0, SHADOW), fill="x")

        tabs = tk.Frame(outer, bg=VANILLA)
        tabs.pack(fill="x", pady=(0, 10))
        self.tab_clicker = ChunkyButton(
            tabs, "Clicker", lambda: self._show("clicker"), MANGO, font=F_LABEL
        )
        self.tab_clicker.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.tab_medals = ChunkyButton(
            tabs, "Medals", lambda: self._show("medals"), CREAM, font=F_LABEL
        )
        self.tab_medals.pack(side="left", expand=True, fill="x", padx=(4, 0))

        self.pages = tk.Frame(outer, bg=VANILLA)
        self.pages.pack(fill="both", expand=True)
        self.page_clicker = tk.Frame(self.pages, bg=VANILLA)
        self.page_medals = tk.Frame(self.pages, bg=VANILLA)
        self._build_clicker_page(self.page_clicker)
        self._build_medals_page(self.page_medals)
        self.page_clicker.pack(fill="both", expand=True)
        self.current_page = "clicker"

        tk.Label(
            outer, text=f"V{__version__}", bg=VANILLA, fg=DIM, font=F_SMALL
        ).pack(anchor="e", pady=(6, 0))

    def _build_clicker_page(self, page):
        grid = tk.Frame(page, bg=VANILLA)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        pad = {"pady": 6}

        caption(grid, "Rate").grid(row=0, column=0, sticky="w", padx=(0, 10), **pad)
        rate_box = outlined(grid)
        rate_box.grid(row=0, column=1, sticky="ew", **pad)
        tk.Entry(
            rate_box, textvariable=self.rate_var, font=F_BIG, bg=CREAM, fg=INK,
            relief="flat", justify="center", insertbackground=INK, width=6,
        ).pack(fill="both", expand=True, ipady=3)
        Picker(grid, self.unit_var, ["PER SECOND", "PER MINUTE"], MINT).grid(
            row=0, column=2, sticky="ew", padx=(10, 0), **pad
        )

        caption(grid, "Button").grid(row=1, column=0, sticky="w", padx=(0, 10), **pad)
        Picker(grid, self.button_var, [b.upper() for b in BUTTONS], MANGO).grid(
            row=1, column=1, columnspan=2, sticky="ew", **pad
        )

        caption(grid, "Delay").grid(row=2, column=0, sticky="w", padx=(0, 10), **pad)
        delay_row = tk.Frame(grid, bg=VANILLA)
        delay_row.grid(row=2, column=1, columnspan=2, sticky="ew", **pad)
        ChunkyButton(
            delay_row, "-", lambda: self._nudge_delay(-1), SORBET, width=2
        ).pack(side="left")
        delay_box = outlined(delay_row)
        delay_box.pack(side="left", padx=8)
        tk.Label(
            delay_box, textvariable=self.delay_var, font=F_BIG, bg=CREAM, fg=INK, width=3
        ).pack(fill="both", expand=True, ipady=4)
        ChunkyButton(
            delay_row, "+", lambda: self._nudge_delay(1), SORBET, width=2
        ).pack(side="left")
        tk.Label(delay_row, text="SEC", bg=VANILLA, fg=INK, font=F_SMALL).pack(
            side="left", padx=(8, 0)
        )

        caption(grid, "Hotkey").grid(row=3, column=0, sticky="w", padx=(0, 10), **pad)
        key_box = outlined(grid, bg=BLUEBERRY)
        key_box.grid(row=3, column=1, sticky="ew", **pad)
        tk.Label(
            key_box, textvariable=self.hotkey_var, font=F_LABEL, bg=BLUEBERRY, fg=CREAM
        ).pack(fill="both", expand=True, ipady=6)
        self.rebind_btn = ChunkyButton(
            grid, "Rebind", self._start_capture, BLUEBERRY, fg=CREAM
        )
        self.rebind_btn.grid(row=3, column=2, sticky="ew", padx=(10, 0), **pad)

        self.toggle_btn = ChunkyButton(page, "Start", self._toggle, PISTACHIO)
        self.toggle_btn.pack(fill="x", pady=(12, 10))
        self.toggle_btn.button.config(font=F_TITLE, pady=10)

        self.status_wrap = tk.Frame(page, bg=INK)
        self.status_wrap.pack(fill="x")
        self.status_label = tk.Label(
            self.status_wrap, textvariable=self.status_var, bg=CREAM, fg=INK,
            font=F_BIG, pady=8, wraplength=340,
        )
        self.status_label.pack(padx=(0, SHADOW), pady=(0, SHADOW), fill="x")

        stats_row = tk.Frame(page, bg=VANILLA)
        stats_row.pack(fill="x", pady=(10, 0))
        for column in range(3):
            stats_row.columnconfigure(column, weight=1)
        self._stat_block(stats_row, 0, "SESSION", self.session_var, MINT, (0, 4))
        self._stat_block(stats_row, 1, "ALL TIME", self.total_var, BLUEBERRY, (4, 4))
        self.medal_block = self._stat_block(
            stats_row, 2, "MEDALS", self.medal_var, MANGO, (4, 0)
        )

        self.hint = tk.Label(
            page, text="HOTKEY WORKS ANYWHERE  //  CLICK PICKERS TO CYCLE",
            bg=VANILLA, fg=DIM, font=F_SMALL, wraplength=380,
        )
        self.hint.pack(pady=(10, 0))

    def _stat_block(self, parent, column, title, variable, colour, padx):
        wrap = tk.Frame(parent, bg=INK)
        wrap.grid(row=0, column=column, sticky="ew", padx=padx)
        inner = tk.Frame(wrap, bg=CREAM)
        inner.pack(padx=(0, SHADOW), pady=(0, SHADOW), fill="both", expand=True)
        tk.Label(inner, text=title, bg=colour, fg=INK, font=F_TINY, pady=3).pack(
            fill="x"
        )
        value = tk.Label(
            inner, textvariable=variable, bg=CREAM, fg=INK, font=F_LABEL, pady=6
        )
        value.pack(fill="x")
        return value

    def _build_medals_page(self, page):
        self.tiles = {}
        grid = tk.Frame(page, bg=VANILLA)
        grid.pack(fill="both", expand=True)
        for column in range(3):
            grid.columnconfigure(column, weight=1, uniform="medal")

        for index, achievement in enumerate(ACHIEVEMENTS):
            tile = MedalTile(grid, achievement, SCOOPS[index % len(SCOOPS)])
            tile.grid(
                row=index // 3, column=index % 3, sticky="nsew", padx=3, pady=3
            )
            self.tiles[achievement[0]] = tile

        footer = tk.Frame(page, bg=VANILLA)
        footer.pack(fill="x", pady=(10, 0))
        self.medal_count_label = tk.Label(
            footer, text="", bg=VANILLA, fg=INK, font=F_LABEL
        )
        self.medal_count_label.pack(side="left")
        self.mute_btn = ChunkyButton(
            footer, self._mute_text(), self._toggle_mute, MINT, font=F_SMALL
        )
        self.mute_btn.pack(side="right")

    def _show(self, page):
        if page == self.current_page:
            return
        self.page_clicker.pack_forget()
        self.page_medals.pack_forget()
        if page == "medals":
            self.page_medals.pack(fill="both", expand=True)
            self.tab_medals.set_colour(MANGO)
            self.tab_clicker.set_colour(CREAM)
        else:
            self.page_clicker.pack(fill="both", expand=True)
            self.tab_clicker.set_colour(MANGO)
            self.tab_medals.set_colour(CREAM)
        self.current_page = page

    def _mute_text(self):
        return "SOUND: OFF" if self.stats.muted else "SOUND: ON"

    def _toggle_mute(self):
        self.stats.set_muted(not self.stats.muted)
        self.mute_btn.set_text(self._mute_text())
        self.mute_btn.set_colour(GREY if self.stats.muted else MINT)
        self.stats.maybe_save(force=True)

    def _startup_checks(self):
        if not self.mouse.ready:
            messagebox.showerror("Cannot click", self.mouse.error)
            self._set_status("NO INPUT DEVICE", STRAWBERRY)
        elif not self.shortcuts.available:
            self.hint.config(
                text="GLOBAL HOTKEY UNAVAILABLE OUTSIDE GNOME  //  "
                     "BIND A SHORTCUT TO: clickityclick --toggle"
            )

    def _set_status(self, text, colour):
        self.status_var.set(text)
        self.status_label.config(bg=colour)

    # ---------- achievements ----------

    def _catch_up_unlocks(self):
        """Award anything already earned, quietly - no banner queue, no sound."""
        for achievement_id, threshold in CLICK_MILESTONES:
            if self.stats.total >= threshold:
                self.stats.unlock(achievement_id)
        if len(self.stats.buttons_used) == len(BUTTONS):
            self.stats.unlock("neapolitan")
        if self.stats.longest_session >= 600:
            self.stats.unlock("e10min")
        if self.stats.longest_session >= 3600:
            self.stats.unlock("e1hour")

    def _unlock(self, achievement_id):
        if not self.stats.unlock(achievement_id):
            return
        _, name, _ = ACHIEVEMENT_INDEX[achievement_id]
        self.banner_queue.append(name)
        if not self.stats.muted:
            play_unlock_sound()
        self._refresh_medals()

    def _refresh_medals(self):
        earned = len(self.stats.unlocked)
        self.medal_var.set(f"{earned}/{len(ACHIEVEMENTS)}")
        for achievement_id, tile in self.tiles.items():
            tile.set_unlocked(achievement_id in self.stats.unlocked)
        if hasattr(self, "medal_count_label"):
            self.medal_count_label.config(
                text=f"{earned} OF {len(ACHIEVEMENTS)} EARNED"
            )

    def _check_progress(self):
        total = self.stats.total
        for achievement_id, threshold in CLICK_MILESTONES:
            if total >= threshold:
                self._unlock(achievement_id)

        session = self.clicker.clicks
        if session >= 10_000:
            self._unlock("s10k")

        if self.session_start is not None and self.clicker.enabled.is_set():
            elapsed = time.monotonic() - self.session_start
            if elapsed >= 600:
                self._unlock("e10min")
            if elapsed >= 3600:
                self._unlock("e1hour")
            if self.stats.longest_session >= 60 and elapsed > self.stats.longest_session:
                self._unlock("worst")

        if len(self.stats.buttons_used) == len(BUTTONS):
            self._unlock("neapolitan")

    # ---------- settings ----------

    def _nudge_delay(self, step):
        try:
            current = int(self.delay_var.get())
        except ValueError:
            current = 0
        value = max(0, min(MAX_DELAY, current + step))
        self.delay_var.set(str(value))
        if value == MAX_DELAY:
            self._unlock("dramatic")

    def _interval_from_ui(self):
        try:
            rate = float(self.rate_var.get().replace(",", "."))
        except ValueError:
            raise ValueError("Rate must be a number.")
        if rate <= 0:
            raise ValueError("Rate must be greater than zero.")
        per_second = self.unit_var.get().upper().endswith("SECOND")
        cps = rate if per_second else rate / 60.0
        if cps > MAX_CPS:
            raise ValueError(f"Rate too high. Maximum is {MAX_CPS:.0f} clicks/second.")
        return 1.0 / cps

    def _delay_from_ui(self):
        raw = self.delay_var.get().strip() or "0"
        try:
            delay = int(float(raw.replace(",", ".")))
        except ValueError:
            raise ValueError("Start delay must be a whole number of seconds.")
        if not 0 <= delay <= MAX_DELAY:
            raise ValueError(f"Start delay must be between 0 and {MAX_DELAY} seconds.")
        return delay

    # ---------- clicking ----------

    def _toggle(self):
        if self.clicker.enabled.is_set() or self.countdown_ends is not None:
            was_counting = self.countdown_ends is not None
            was_clicking = self.clicker.enabled.is_set()
            self.clicker.enabled.clear()
            self.countdown_ends = None
            self._update_counters()

            if was_counting and not was_clicking:
                self._unlock("coldfeet")
            if was_clicking and self.session_start is not None:
                elapsed = time.monotonic() - self.session_start
                if elapsed < 1.0:
                    self._unlock("tasting")
                self.stats.note_session_length(elapsed)
            self.session_start = None
            self.stats.maybe_save(force=True)
            return

        if not self.mouse.ready:
            messagebox.showerror("Cannot click", self.mouse.error)
            return
        try:
            self.pending_interval = self._interval_from_ui()
            delay = self._delay_from_ui()
        except ValueError as exc:
            messagebox.showerror("Invalid setting", str(exc))
            return

        cps = 1.0 / self.pending_interval
        if cps >= MAX_CPS:
            self._unlock("whisk")
        if cps <= 1.0 / 60.0 + 1e-9:
            self._unlock("artisanal")

        if delay > 0:
            self.countdown_ends = time.monotonic() + delay
        else:
            self._begin_clicking()

    def _begin_clicking(self):
        self.clicker.interval = self.pending_interval
        button = self.button_var.get().title()
        self.clicker.button = button
        self.clicker.clicks = 0
        self.counted = 0
        self.session_var.set("0")
        self.session_start = time.monotonic()
        self.clicker.fault = None
        self.stats.note_button(button)
        self.clicker.enabled.set()

    def _toggle_from_hotkey(self):
        self.root.after(0, self._toggle)

    # ---------- hotkey capture ----------

    def _start_capture(self):
        self.capturing = True
        self.clicker.enabled.clear()
        self.countdown_ends = None
        self.rebind_btn.set_enabled(False)
        self.hotkey_var.set("PRESS KEYS")
        self.root.bind("<KeyPress>", self._on_capture_key)
        self.root.focus_force()

    def _on_capture_key(self, event):
        if event.keysym in MODIFIER_KEYSYMS:
            held = [n for bit, n in TK_MODIFIERS if event.state & bit]
            self.hotkey_var.set(
                " + ".join([MOD_DISPLAY[m].upper() for m in held] + ["..."])
            )
            return "break"

        if event.keysym == "Escape":
            self._end_capture()
            return "break"

        mods = "".join(token for bit, token in TK_MODIFIERS if event.state & bit)
        key = event.keysym
        if len(key) == 1:
            key = key.lower()
        accel = f"{mods}{key}"

        error = self.shortcuts.set(accel)
        if error:
            messagebox.showerror("Hotkey", error)
        else:
            self.accel = accel
            self._unlock("custom")
        self._end_capture()
        return "break"

    def _end_capture(self):
        self.root.unbind("<KeyPress>")
        self.capturing = False
        self.rebind_btn.set_enabled(True)
        self.hotkey_var.set(accel_to_label(self.accel))

    # ---------- loop ----------

    def _update_counters(self):
        session = self.clicker.clicks
        new = session - self.counted
        if new > 0:
            self.stats.add(new)
            self.counted = session
        self.session_var.set(f"{session:,}")
        self.total_var.set(f"{self.stats.total:,}")
        self.stats.maybe_save()

    def _banner_active(self):
        now = time.monotonic()
        if self.banner_until is not None:
            if now < self.banner_until:
                return True
            self.banner_until = None
        if self.banner_queue:
            self.banner_text = self.banner_queue.pop(0)
            self.banner_until = now + BANNER_SECONDS
            return True
        return False

    def _tick(self):
        self._update_counters()
        self._check_progress()

        if self.clicker.fault:
            messagebox.showerror("Clicking stopped", self.clicker.fault)
            self.clicker.fault = None

        if self.countdown_ends is not None:
            remaining = self.countdown_ends - time.monotonic()
            if remaining <= 0:
                self.countdown_ends = None
                self._begin_clicking()
            else:
                self.toggle_btn.set_text("Cancel")
                self.toggle_btn.set_colour(MANGO)
        elif self.clicker.enabled.is_set():
            self.toggle_btn.set_text("Stop")
            self.toggle_btn.set_colour(STRAWBERRY)
        else:
            self.toggle_btn.set_text("Start")
            self.toggle_btn.set_colour(PISTACHIO)

        # The banner borrows the status band, then hands it back.
        if self._banner_active():
            self._set_status(f"UNLOCKED  {self.banner_text}", MANGO)
        elif self.countdown_ends is not None:
            remaining = self.countdown_ends - time.monotonic()
            self._set_status(f"STARTING IN {int(max(0, remaining)) + 1}", MANGO)
        elif self.clicker.enabled.is_set():
            self._set_status("CLICKING", STRAWBERRY)
        elif self.mouse.ready:
            self._set_status("STOPPED", CREAM)

        self.root.after(100, self._tick)

    def _quit(self):
        self.clicker.stop()
        if self.session_start is not None:
            self.stats.note_session_length(time.monotonic() - self.session_start)
        self._update_counters()
        self.stats.maybe_save(force=True)
        self.server.stop()
        self.mouse.close()
        self.root.destroy()


def main():
    if "--toggle" in sys.argv[1:]:
        return send_toggle()
    if "--version" in sys.argv[1:]:
        print(f"clickityclick {__version__}")
        return 0
    # className sets WM_CLASS, which GNOME matches against StartupWMClass.
    root = tk.Tk(className="Clickityclick")
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
