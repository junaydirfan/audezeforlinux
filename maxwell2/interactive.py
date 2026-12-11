"""
audezeforlinux: Interactive live TUI studio dashboard, Custom EQ Studio,
Firmware Management, and System Diagnostics.
Uses curses with alternate screen buffer and mouse support for zero scrollback,
rock-solid arrow key navigation, and real-time hardware synchronization.
Designed with a sleek, minimalist Studio Grayscale aesthetic.
"""

import os
import sys
import copy
import time
import json
import math
import threading
from functools import wraps
from typing import Optional, List, Dict, Any, Callable

# Prevent escape sequence delay for arrow keys
os.environ.setdefault("ESCDELAY", "25")

try:
    import curses
    CURSES_AVAILABLE = True
except ImportError:
    CURSES_AVAILABLE = False

from maxwell2.client import (
    MaxwellClient,
    BATTERY_CHARGING,
    BATTERY_CHARGED,
    LINK_DONGLE_SILENT,
    LINK_HEADSET_SILENT,
    LINK_USB_SILENT,
    model_name,
)
from maxwell2.protocol import (
    PRESET_NAMES,
    EQ_FILTER_Q,
    build_coefficient_blob,
    build_write_control_command,
    SUB_NOISE_REDUCTION,
)
from maxwell2.firmware import (
    FIRMWARE_CATALOG,
    get_firmware_diagnostics,
    track_from_pid,
    FirmwarePackage,
    FotaEngine,
    FotaSafetyError,
)
from maxwell2.backup import DEFAULT_CONFIG_DIR, create_backup, list_backups

SETTINGS_FILE = os.path.join(DEFAULT_CONFIG_DIR, "settings.json")

# name: (text, highlight, secondary text, faint secondary). Curses color numbers: 0 black, 2 green,
# 3 yellow, 5 magenta, 6 cyan, 7 white; -1 is the terminal's own color, readable on any background.
THEMES = {
    "studio": (7, 7, 7, True),
    "terminal": (-1, -1, -1, False),  # for transparent or light terminals: no faint text
    "ocean": (6, 6, -1, False),
    "amber": (3, 3, -1, False),
    "forest": (2, 2, -1, False),
    "rose": (5, 5, -1, False),
}
DEFAULT_THEME = "studio"


def load_theme() -> str:
    """The theme saved by the dashboard's [v] key, or the default."""
    try:
        with open(SETTINGS_FILE) as f:
            name = json.load(f).get("theme")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_THEME
    return name if name in THEMES else DEFAULT_THEME


def save_theme(name: str):
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump({"theme": name}, f)

STANDARD_FREQS = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]

# How often the dashboard re-reads battery and charging state in the background
POWER_POLL_INTERVAL_SEC = 30.0

CURVE_PROFILES: Dict[str, List[float]] = {
    "Flat (0 dB)": [0.0] * 10,
    "Harman Target": [4.0, 3.5, 2.0, 0.5, 0.0, 0.5, 1.5, 2.5, 1.0, 0.5],
    "Bass Boost": [5.5, 4.5, 3.5, 2.0, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0],
    "FPS Footsteps": [-3.0, -2.0, -1.0, 0.5, 2.0, 3.5, 4.0, 3.0, 1.5, 0.0],
    "V-Shape Audiophile": [4.5, 3.5, 2.0, 0.0, -1.5, -1.0, 1.0, 2.5, 4.0, 4.5],
    "Vocal Clarity": [0.5, 1.0, 1.5, 2.5, 3.0, 2.5, 1.5, 0.5, -0.5, -1.0],
}

DEFAULT_STATUS = {
    "preset": {"index": 4, "name": "Immersive", "is_custom": False, "slot": None},
    "battery_percent": None,
    "usb_powered": False,
    "battery_state": None,
    "firmware": {"firmware": "v1.0.5.7.4", "dongle": "v1.0.5.7.4", "headset": "v1.0.5.7.4", "match": True},
    "mic_muted": False,
    "sidetone": {"enabled": False, "level": 5, "max_level": 31},
    "chat_mix": {"raw": 10, "game_pct": 50, "chat_pct": 50},
    "noise_reduction": {"code": 1, "name": "Low"},
}


def requires_hardware(action):
    """Skips a hardware action while the background status load owns the transport."""
    @wraps(action)
    def guarded(self, *args, **kwargs):
        if self.loading:
            self.message = "Still reading headset status, try again in a moment."
            return None
        return action(self, *args, **kwargs)
    return guarded


class ClickableRegion:
    """Defines an interactive on-screen mouse-clickable bounding box."""
    def __init__(self, y: int, x1: int, x2: int, callback: Callable[[], None], desc: str = ""):
        self.y = y
        self.x1 = x1
        self.x2 = x2
        self.callback = callback
        self.desc = desc

    def hit_test(self, my: int, mx: int) -> bool:
        return self.y == my and self.x1 <= mx <= self.x2


def safe_addstr(stdscr, y: int, x: int, text: str, attr: int = 0):
    """Safely writes text to curses screen without throwing errors on boundary wrapping."""
    max_y, max_x = stdscr.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    avail = max_x - x
    if avail <= 0:
        return
    if len(text) > avail:
        text = text[:avail]
    if y == max_y - 1 and len(text) == avail:
        text = text[:-1]
        if not text:
            return
    try:
        stdscr.addstr(y, x, text, attr)
    except curses.error:
        pass


class CursesTUI:
    """Full-featured studio dashboard for audezeforlinux."""

    def __init__(self, stdscr, client: MaxwellClient):
        self.stdscr = stdscr
        self.client = client
        self.running = True
        # True while a background thread reads full status: hardware actions wait for it
        self.loading = False
        # Background battery/charging poll
        self.power_poll_thread: Optional[threading.Thread] = None
        self.last_power_poll = time.time()

        # Active view:
        # 0 = Controls & Presets
        # 1 = Horizontal 10-Band EQ Studio
        # 2 = Firmware & Flasher
        # 3 = System & Backups
        self.active_tab = 0
        self.TOTAL_TABS = 4

        # Tab 0: Dashboard state
        # 0..9: presets, 10: sidetone, 11: chatmix, 12: noise_reduction
        self.selected_row = 0
        self.TOTAL_ROWS = 13

        # Tab 1: Horizontal Graphic EQ Studio state
        self.active_eq_slot = 0  # 0..3 (Presets 1..4)
        self.selected_band = 5   # 0..9 (default 1 kHz)
        self.current_eq_bands: List[Dict[str, Any]] = [
            {"band_index": 513, "frequency_hz": f, "gain_db": 0.0, "q": f / 2.0}
            for f in STANDARD_FREQS
        ]
        self.eq_dirty = False
        self.profile_cycle_idx = 0
        self.active_curve_name = "Hardware Stored"

        # Tab 2: Firmware state
        self.fw_selected_release = 0
        self.fw_target = "dongle"  # "dongle" or "headset"
        self.confirm_flash_open = False

        # Tab 3: System state
        self.system_backups: List[Dict[str, Any]] = []

        # Telemetry & Status
        self.status: Dict[str, Any] = copy.deepcopy(DEFAULT_STATUS)
        self.message = "Hardware connected. Use Arrow Keys to navigate, Enter or Mouse Click to activate."
        self.msg_attr = 0

        # Clickable regions registered during the last render
        self.click_regions: List[ClickableRegion] = []

        # Color pair indices
        self.C_NORMAL = 0
        self.C_HEADER = 0
        self.C_DIM = 0
        self.C_ACTIVE = 0
        self.C_WARN = 0
        self.C_SUCCESS = 0
        self.theme = DEFAULT_THEME

    def init_curses_terminal(self):
        """Initializes terminal colors and settings."""
        curses.curs_set(0)  # Hide cursor
        self.stdscr.keypad(True)
        self.stdscr.timeout(100)  # Non-blocking poll every 100ms for high responsiveness

        # Enable mouse events
        try:
            curses.mousemask(curses.BUTTON1_CLICKED | curses.BUTTON1_RELEASED | curses.BUTTON1_DOUBLE_CLICKED)
        except Exception:
            pass

        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
        self.apply_theme(load_theme())

    def apply_theme(self, name: str):
        """Sets the text styles from THEMES; a terminal without colors gets plain attributes."""
        self.theme = name if name in THEMES else DEFAULT_THEME
        if not curses.has_colors():
            self.C_NORMAL = curses.A_NORMAL
            self.C_HEADER = curses.A_REVERSE | curses.A_BOLD
            self.C_DIM = curses.A_DIM
            self.C_ACTIVE = curses.A_REVERSE | curses.A_BOLD
            self.C_WARN = curses.A_BOLD
            self.C_SUCCESS = curses.A_REVERSE
            return
        text, accent, secondary, faint = THEMES[self.theme]
        curses.init_pair(1, text, -1)
        curses.init_pair(3, secondary, -1)
        if accent == -1:
            curses.init_pair(2, -1, -1)
            highlight = curses.color_pair(2) | curses.A_REVERSE
        else:
            curses.init_pair(2, curses.COLOR_BLACK, accent)
            highlight = curses.color_pair(2)
        self.C_NORMAL = curses.color_pair(1)
        self.C_HEADER = self.C_ACTIVE = self.C_SUCCESS = highlight | curses.A_BOLD
        self.C_DIM = curses.color_pair(3) | (curses.A_DIM if faint else 0)
        self.C_WARN = curses.color_pair(1) | curses.A_BOLD

    def cycle_theme(self):
        """Switches to the next theme and remembers it for the next launch."""
        names = list(THEMES)
        self.apply_theme(names[(names.index(self.theme) + 1) % len(names)])
        try:
            save_theme(self.theme)
            note = ""
        except OSError as e:
            note = f" (not saved: {e})"
        self.message = f"Theme: {self.theme}{note}. Press [v] for the next one."

    def load_initial_hardware_state(self):
        """Fetches full state from headset with fallback defaults."""
        try:
            live = self.client.get_status()
            self.status.update(live)
        except Exception as e:
            self.message = f"Hardware note: using initial baseline state ({e})"

        # A silent headset would only make every EQ read wait out its timeouts
        if self.status.get("device_responding") is not False:
            try:
                raw_eq = self.client.read_custom_eq(self.active_eq_slot)
                bands = raw_eq.get("bands", [])
                if bands:
                    self.current_eq_bands = copy.deepcopy(bands)
            except Exception:
                pass

        try:
            self.system_backups = list_backups()
        except Exception:
            self.system_backups = []

    def has_live_status(self) -> bool:
        """False while self.status still holds defaults rather than headset readings."""
        return not self.loading and self.status.get("device_responding") is not False

    def no_response_message(self) -> str:
        """Says which part is silent (from get_status's link check) and what was already tried."""
        link = self.status.get("link")
        action = (self.status.get("recovery") or {}).get("action")
        if link == LINK_DONGLE_SILENT:
            if action == "no_permission":
                return ("The dongle stopped answering (it can get stuck). Replug it, or run "
                        "'audezeforlinux setup-udev' once so the app can reset it for you. [r] retry")
            if action == "reset":
                return "The dongle stopped answering and a reset didn't help: unplug it for 5 seconds. [r] retry"
            return "The dongle stopped answering (it can get stuck): replug it. [r] retry"
        if link == LINK_HEADSET_SILENT:
            if action == "reset":
                return "Dongle reset: it answers again, but the headset doesn't yet. Is it on? [r] retry"
            return ("The dongle answers, but the headset doesn't: is it on and linked? If it is, run "
                    "'audezeforlinux reset-dongle' or replug the dongle. [r] retry")
        if link == LINK_USB_SILENT:
            return "The headset's USB-C connection doesn't answer: replug the cable. [r] retry"
        return ("No response: is the headset on and linked? If so, replug the dongle (it can get stuck). "
                "[r] retry; 'audezeforlinux doctor' diagnoses it.")

    def loaded_message(self) -> Optional[str]:
        """Message once status was read, mentioning an automatic dongle reset that made it work."""
        if self.status.get("device_responding") is False:
            return self.no_response_message()
        if (self.status.get("recovery") or {}).get("recovered") and self.status["recovery"]["action"] == "reset":
            return "The dongle had stopped answering, so it was reset: status loaded."
        return None

    def sent_message(self, text: str) -> str:
        """Fast writes aren't acknowledged, so don't claim success to a silent headset."""
        if self.status.get("device_responding") is False:
            return f"{text} (unconfirmed: headset not responding)"
        return text

    def maybe_poll_power(self):
        """Starts a background battery/charging read every POWER_POLL_INTERVAL_SEC."""
        if self.client is None or self.loading or not hasattr(self.client, "get_power"):
            return
        if self.power_poll_thread is not None and self.power_poll_thread.is_alive():
            return
        if time.time() - self.last_power_poll < POWER_POLL_INTERVAL_SEC:
            return
        self.last_power_poll = time.time()
        self.power_poll_thread = threading.Thread(target=self.poll_power, daemon=True)
        self.power_poll_thread.start()

    def poll_power(self):
        """
        Re-reads battery level and charging state. One short attempt, so a key pressed meanwhile
        waits at most about a second for the transport. If a silent headset starts answering
        (switched on, or plugged in), the rest of the status is reloaded too.
        """
        try:
            power = self.client.get_power(attempts=1, timeout_sec=1.0)
        except Exception:
            return
        was_silent = self.status.get("device_responding") is False
        self.status.update(power)
        recovered = False
        if was_silent and power.get("battery_percent") is None and hasattr(self.client, "recover_stuck_dongle"):
            # Still silent: if the dongle itself got stuck (e.g. when the headset was switched on
            # while the dashboard was open), reset it. Rate-limited by the client.
            try:
                recovery = self.client.recover_stuck_dongle()
            except Exception:
                return
            self.status["link"] = recovery.get("link_after", recovery["link"])
            if recovery["action"] != "already_tried":
                self.status["recovery"] = recovery
            recovered = recovery["recovered"]
            if not recovered:
                if recovery["action"] in ("reset", "no_permission", "failed"):
                    self.message = self.no_response_message()
                return
        if was_silent and (recovered or power.get("battery_percent") is not None):
            self.loading = True
            try:
                self.status.update(self.client.get_status())
                self.message = ("The dongle had stopped answering, so it was reset: status reloaded." if recovered
                                else "Headset is answering again: status reloaded.")
            except Exception as e:
                self.message = f"Refresh note: {e}"
            finally:
                self.loading = False

    def set_tab(self, tab_idx: int):
        """Switches active view tab cleanly."""
        self.active_tab = tab_idx % self.TOTAL_TABS
        tab_names = ["Controls & Presets", "10-Band EQ Studio", "Firmware Management", "System Diagnostics"]
        self.message = f"Switched to {tab_names[self.active_tab]}."

    def run(self):
        """Main event loop."""
        self.init_curses_terminal()
        self.loading = True
        self.message = "Reading headset status..."
        self.click_regions.clear()
        self.stdscr.erase()
        try:
            self.render()
        except Exception as e:
            safe_addstr(self.stdscr, 1, 2, f"Render notice: {e}", self.C_WARN)
        self.stdscr.refresh()

        def load_hardware_state():
            try:
                self.load_initial_hardware_state()
                self.message = self.loaded_message() or "Hardware status loaded. Use Arrow Keys to navigate."
            except Exception as e:
                self.message = f"Hardware status notice: {e}"
            finally:
                self.loading = False

        hardware_thread = threading.Thread(target=load_hardware_state, daemon=True)
        hardware_thread.start()

        while self.running:
            self.click_regions.clear()
            self.stdscr.erase()
            try:
                self.render()
            except Exception as e:
                safe_addstr(self.stdscr, 1, 2, f"Render notice: {e}", self.C_WARN)
            self.stdscr.refresh()
            self.maybe_poll_power()

            try:
                ch = self.stdscr.getch()
            except KeyboardInterrupt:
                self.running = False
                break

            if ch == -1:
                continue

            try:
                self.handle_input(ch)
            except Exception as e:
                self.message = f"Notice: {e}"

    # ==========================================================================
    # RENDERING ENGINE
    # ==========================================================================

    def render(self):
        """Draws current view based on terminal geometry."""
        max_y, max_x = self.stdscr.getmaxyx()

        if max_y < 22 or max_x < 76:
            msg1 = "AUDEZE FOR LINUX"
            msg2 = f"Please enlarge terminal (Current: {max_x}x{max_y}, Min: 76x22)"
            msg3 = "Press [q] to exit."
            safe_addstr(self.stdscr, max_y // 2 - 1, max(0, (max_x - len(msg1)) // 2), msg1, self.C_HEADER)
            safe_addstr(self.stdscr, max_y // 2, max(0, (max_x - len(msg2)) // 2), msg2, self.C_NORMAL)
            safe_addstr(self.stdscr, max_y // 2 + 1, max(0, (max_x - len(msg3)) // 2), msg3, self.C_DIM)
            return

        # 1. Top Title Banner
        self.render_header(max_y, max_x)

        # 2. View Tabs
        self.render_tab_bar(max_x, y=3)

        # 3. Main View Area
        if self.active_tab == 0:
            self.render_dashboard_view(max_y, max_x, start_y=5)
        elif self.active_tab == 1:
            self.render_horizontal_eq_view(max_y, max_x, start_y=5)
        elif self.active_tab == 2:
            self.render_firmware_view(max_y, max_x, start_y=5)
        elif self.active_tab == 3:
            self.render_system_view(max_y, max_x, start_y=5)

        # 4. Status Message & Bottom Help Bar
        self.render_footer(max_y, max_x)

    def render_header(self, max_y: int, max_x: int):
        """Renders sleek top telemetry bar."""
        unread = set(self.status.get("unreadable") or [])
        fw = "--" if "firmware" in unread else self.status.get("firmware", {}).get("firmware", "--")
        batt = self.status.get("battery_percent")
        mute = self.status.get("mic_muted")

        # Battery block: an unknown level reads as "--", never as an empty 0% battery
        if batt is None:
            batt_bar = "[??????????] --%"
        else:
            pct = max(0, min(100, batt))
            filled = int(pct / 10)
            batt_bar = f"[{'■' * filled}{'□' * (10 - filled)}] {pct}%"
        charge = {BATTERY_CHARGING: " CHARGING", BATTERY_CHARGED: " FULL"}.get(self.status.get("battery_state"), "")
        mic_tag = "MUTED" if mute is True else ("LIVE" if mute is False and "mic_muted" not in unread else "--")

        title_left = " AUDEZE FOR LINUX — STUDIO DASHBOARD "
        safe_addstr(self.stdscr, 0, 0, "┌" + "─" * (max_x - 2) + "┐", self.C_DIM)
        safe_addstr(self.stdscr, 1, 0, "│", self.C_DIM)
        safe_addstr(self.stdscr, 1, 2, title_left, self.C_HEADER)

        if self.loading:
            telemetry = "Reading headset status... "
        elif not self.has_live_status():
            telemetry = "HEADSET NOT RESPONDING "
        else:
            telemetry = f"FW: {fw}  •  Mic: {mic_tag}  •  Batt: {batt_bar}{charge} "
            if len(title_left) + 4 + len(telemetry) + 2 > max_x:
                # Narrow terminal: drop the firmware and the bar, battery first so it is never cut off
                pct_text = f"{batt}%" if batt is not None else "--%"
                telemetry = f"Batt: {pct_text}{charge}  •  Mic: {mic_tag} "
        telemetry_x = max(len(title_left) + 4, max_x - len(telemetry) - 2)
        safe_addstr(self.stdscr, 1, telemetry_x, telemetry, self.C_NORMAL)
        safe_addstr(self.stdscr, 1, max_x - 1, "│", self.C_DIM)
        safe_addstr(self.stdscr, 2, 0, "└" + "─" * (max_x - 2) + "┘", self.C_DIM)

    def render_tab_bar(self, max_x: int, y: int):
        """Renders view navigation tabs."""
        tabs = [
            (" [ 1. CONTROLS ] ", "Tab 0"),
            (" [ 2. EQ STUDIO ] ", "Tab 1"),
            (" [ 3. FIRMWARE ] ", "Tab 2"),
            (" [ 4. SYSTEM & BACKUPS ] ", "Tab 3"),
        ]
        curr_x = 2
        for idx, (label, desc) in enumerate(tabs):
            attr = self.C_ACTIVE if self.active_tab == idx else self.C_DIM
            safe_addstr(self.stdscr, y, curr_x, label, attr)
            self.click_regions.append(ClickableRegion(y, curr_x, curr_x + len(label), lambda i=idx: self.set_tab(i), desc))
            curr_x += len(label) + 2

        hint = "(Tab or Click to switch)"
        if curr_x + len(hint) < max_x - 2:
            safe_addstr(self.stdscr, y, curr_x + 2, hint, self.C_DIM)

    # --------------------------------------------------------------------------
    # VIEW 0: DASHBOARD & HARDWARE CONTROLS
    # --------------------------------------------------------------------------

    def render_dashboard_view(self, max_y: int, max_x: int, start_y: int):
        """Renders two-column layout: Presets matrix on left, hardware sliders on right."""
        # Left Column: Presets
        safe_addstr(self.stdscr, start_y, 2, "┌─ ONBOARD PRESET MATRIX ──────────┐", self.C_DIM)
        curr_preset = self.status.get("preset", {})
        curr_idx = curr_preset.get("index", 1)

        for i, name in enumerate(PRESET_NAMES, 1):
            row_y = start_y + 1 + (i - 1)
            is_active = (i == curr_idx) and self.has_live_status()
            is_cursor = (self.selected_row == i - 1)

            cursor_marker = " > " if is_cursor else "   "
            num_str = f"[{i:02d}]"
            active_badge = " [ACTIVE]" if is_active else "         "

            name_display = name[:17].ljust(17)
            line = f"│{cursor_marker}{num_str} {name_display}{active_badge}│"

            if is_cursor:
                attr = self.C_ACTIVE
            elif is_active:
                attr = self.C_NORMAL | curses.A_BOLD
            else:
                attr = self.C_DIM

            safe_addstr(self.stdscr, row_y, 2, line, attr)

            target_preset = i
            self.click_regions.append(
                ClickableRegion(row_y, 2, 2 + len(line), lambda p=target_preset: self.activate_preset(p), f"Preset {i}")
            )

        safe_addstr(self.stdscr, start_y + 11, 2, "└──────────────────────────────────┘", self.C_DIM)

        # Right Column: Controls & Sliders
        col2_x = 40
        col2_width = max(34, max_x - col2_x - 2)
        safe_addstr(self.stdscr, start_y, col2_x, "┌─ LIVE HARDWARE CONTROLS " + "─" * (col2_width - 26) + "┐", self.C_DIM)

        # Sidetone row (Row 10)
        st_y = start_y + 2
        st_cursor = " > " if self.selected_row == 10 else "   "
        st = self.status.setdefault("sidetone", {"enabled": False, "level": 5, "max_level": 31})
        st_on = st.get("enabled", False)
        st_lvl = st.get("level", 5)
        st_bars = int((st_lvl / 31.0) * 10)
        st_slider = f"[{'■' * st_bars}{'□' * (10 - st_bars)}] {st_lvl:2d}/31"
        st_state = "ON " if st_on else "OFF"

        st_attr = self.C_ACTIVE if self.selected_row == 10 else self.C_NORMAL
        safe_addstr(self.stdscr, st_y, col2_x + 2, f"{st_cursor}Sidetone Monitor", st_attr)
        safe_addstr(self.stdscr, st_y + 1, col2_x + 6, f"State: [ {st_state} ]  Level: {st_slider}", self.C_NORMAL)

        self.click_regions.append(
            ClickableRegion(st_y, col2_x + 2, col2_x + col2_width - 2, lambda: self.toggle_sidetone(), "Sidetone Toggle")
        )
        self.click_regions.append(
            ClickableRegion(st_y + 1, col2_x + 6, col2_x + 22, lambda: self.toggle_sidetone(), "Sidetone State Click")
        )

        # Game / Chat Balance row (Row 11)
        cm_y = start_y + 5
        cm_cursor = " > " if self.selected_row == 11 else "   "
        cm = self.status.setdefault("chat_mix", {"raw": 10, "game_pct": 50, "chat_pct": 50})
        game_p = cm.get("game_pct", 50)
        chat_p = cm.get("chat_pct", 50)
        cm_bars = int((chat_p / 100.0) * 10)
        cm_slider = f"[{'□' * cm_bars}█{'□' * (10 - cm_bars)}]"

        cm_attr = self.C_ACTIVE if self.selected_row == 11 else self.C_NORMAL
        safe_addstr(self.stdscr, cm_y, col2_x + 2, f"{cm_cursor}Game / Chat Balance", cm_attr)
        safe_addstr(self.stdscr, cm_y + 1, col2_x + 6, f"Game {game_p:2d}%  {cm_slider}  {chat_p:2d}% Chat", self.C_NORMAL)

        self.click_regions.append(
            ClickableRegion(cm_y, col2_x + 2, col2_x + col2_width - 2, lambda: self.step_chatmix(1), "Chatmix Click")
        )

        # AI Noise Reduction Filter (Row 12)
        nr_y = start_y + 8
        nr_cursor = " > " if self.selected_row == 12 else "   "
        nr_dict = self.status.setdefault("noise_reduction", {"code": 1, "name": "Low"})
        nr = nr_dict.get("name", "Low")
        nr_attr = self.C_ACTIVE if self.selected_row == 12 else self.C_NORMAL
        safe_addstr(self.stdscr, nr_y, col2_x + 2, f"{nr_cursor}AI Noise Reduction Filter", nr_attr)
        safe_addstr(self.stdscr, nr_y + 1, col2_x + 6, f"Active Profile: [ {nr.upper()} ]  (Click or ←/→ to cycle)", self.C_NORMAL)

        self.click_regions.append(
            ClickableRegion(nr_y, col2_x + 2, col2_x + col2_width - 2, lambda: self.cycle_noise_reduction(), "NR Click")
        )
        self.click_regions.append(
            ClickableRegion(nr_y + 1, col2_x + 6, col2_x + 36, lambda: self.cycle_noise_reduction(), "NR Click Profile")
        )

        safe_addstr(self.stdscr, start_y + 11, col2_x, "└" + "─" * (col2_width - 1) + "┘", self.C_DIM)

    # --------------------------------------------------------------------------
    # VIEW 1: HORIZONTAL 10-BAND GRAPHIC EQUALIZER STUDIO
    # --------------------------------------------------------------------------

    def render_horizontal_eq_view(self, max_y: int, max_x: int, start_y: int):
        """
        Renders an authentic, professional horizontal graphic equalizer.
        10 vertical columns placed side-by-side across the frequency spectrum.
        Left/Right moves between frequency bands.
        Up/Down adjusts the gain level up/down naturally!
        """
        # Slot selector bar
        safe_addstr(self.stdscr, start_y, 2, "Custom Hardware Slot: ", self.C_HEADER)
        slot_x = 24
        for s in range(4):
            slot_num = s + 1
            is_active = (s == self.active_eq_slot)
            tag = f" [Preset {slot_num}] "
            attr = self.C_ACTIVE if is_active else self.C_DIM
            safe_addstr(self.stdscr, start_y, slot_x, tag, attr)

            target_slot = s
            self.click_regions.append(
                ClickableRegion(start_y, slot_x, slot_x + len(tag), lambda sl=target_slot: self.select_eq_slot(sl), f"Slot {slot_num}")
            )
            slot_x += len(tag) + 2

        dirty_tag = " • [UNSAVED CHANGES]" if self.eq_dirty else " • [SAVED IN HARDWARE]"
        d_attr = self.C_WARN if self.eq_dirty else self.C_DIM
        safe_addstr(self.stdscr, start_y, slot_x + 2, dirty_tag, d_attr)

        # EQ Frame Box
        box_y = start_y + 2
        box_w = min(max_x - 4, 86)
        safe_addstr(self.stdscr, box_y, 2, "┌─ 10-BAND GRAPHIC EQUALIZER (←/→ Select Band • ↑/↓ Adjust Gain) " + "─" * (box_w - 65) + "┐", self.C_DIM)

        # Scale levels: 9 vertical tiers (+12, +9, +6, +3, 0, -3, -6, -9, -12 dB)
        scale_db = [12.0, 9.0, 6.0, 3.0, 0.0, -3.0, -6.0, -9.0, -12.0]
        axis_x = 4
        col_start_x = 14
        col_width = 7  # 7 chars per frequency band column

        # Draw dB values on top of each column
        gain_row_y = box_y + 1
        safe_addstr(self.stdscr, gain_row_y, axis_x, "  Gain: ", self.C_DIM)
        for idx in range(10):
            bx = col_start_x + idx * col_width
            g = self.current_eq_bands[idx].get("gain_db", 0.0) if idx < len(self.current_eq_bands) else 0.0
            g_str = f"{g:+4.1f}".center(col_width)
            attr = self.C_ACTIVE if idx == self.selected_band else self.C_NORMAL
            safe_addstr(self.stdscr, gain_row_y, bx, g_str, attr)

        # Draw vertical grid and slider thumbs
        for tier_idx, level_db in enumerate(scale_db):
            row_y = box_y + 2 + tier_idx
            # Draw axis tick
            tick = "┼" if level_db == 0.0 else "┤"
            axis_label = f"{level_db:+5.0f} dB {tick}"
            safe_addstr(self.stdscr, row_y, axis_x, axis_label, self.C_DIM)

            # Draw 10 frequency columns
            for band_idx in range(10):
                bx = col_start_x + band_idx * col_width
                g = self.current_eq_bands[band_idx].get("gain_db", 0.0) if band_idx < len(self.current_eq_bands) else 0.0

                # The thumb sits on the nearest 3 dB tier; halfway values (e.g. +1.5) round up, so it is drawn once
                is_thumb = math.floor(g / 3.0 + 0.5) * 3.0 == level_db
                is_sel = (band_idx == self.selected_band)

                if is_thumb:
                    char_render = "[■]" if is_sel else "[█]"
                    cell = char_render.center(col_width)
                    attr = self.C_ACTIVE if is_sel else self.C_HEADER
                else:
                    if level_db == 0.0:
                        cell = "──┼──".center(col_width)
                    else:
                        cell = "  │  ".center(col_width)
                    attr = self.C_NORMAL if is_sel else self.C_DIM

                safe_addstr(self.stdscr, row_y, bx, cell, attr)

                # Mouse click on cell to jump directly to this tier's gain
                target_b = band_idx
                target_g = level_db
                self.click_regions.append(
                    ClickableRegion(row_y, bx, bx + col_width - 1, lambda b=target_b, val=target_g: self.set_band_gain(b, val), f"B{band_idx} L{level_db}")
                )

        # Bottom Selection Markers
        marker_y = box_y + 11
        safe_addstr(self.stdscr, marker_y, axis_x, "        ", self.C_DIM)
        for idx in range(10):
            bx = col_start_x + idx * col_width
            arrow = "  ▲  ".center(col_width) if idx == self.selected_band else "     ".center(col_width)
            safe_addstr(self.stdscr, marker_y, bx, arrow, self.C_ACTIVE)

        # Bottom Frequency Labels
        freq_row_y = box_y + 12
        safe_addstr(self.stdscr, freq_row_y, axis_x, "  Freq: ", self.C_DIM)
        for idx, f in enumerate(STANDARD_FREQS):
            bx = col_start_x + idx * col_width
            f_str = f"{f//1000}k" if f >= 1000 else f"{f}"
            lbl = f_str.center(col_width)
            attr = self.C_ACTIVE if idx == self.selected_band else self.C_NORMAL
            safe_addstr(self.stdscr, freq_row_y, bx, lbl, attr)

            target_b = idx
            self.click_regions.append(
                ClickableRegion(freq_row_y, bx, bx + col_width - 1, lambda b=target_b: self.select_band(b), f"Band {f_str}")
            )

        safe_addstr(self.stdscr, box_y + 13, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

        # Quick Actions Bar
        actions_y = box_y + 14
        act_text = " [s] Save to Headset  •  [p] Cycle Preset Curve  •  [0] Reset to 0 dB  •  [e] Export JSON "
        safe_addstr(self.stdscr, actions_y, 4, act_text, self.C_DIM)

    # --------------------------------------------------------------------------
    # VIEW 2: FIRMWARE MANAGEMENT STUDIO
    # --------------------------------------------------------------------------

    def render_firmware_view(self, max_y: int, max_x: int, start_y: int):
        """Renders live firmware telemetry, official changelog browser, and package flasher."""
        box_w = min(max_x - 4, 96)

        # Top Box: Dual-Node Hardware Telemetry
        safe_addstr(self.stdscr, start_y, 2, "┌─ DUAL-NODE FIRMWARE & HARDWARE TELEMETRY " + "─" * (box_w - 43) + "┐", self.C_DIM)

        d_fw = self.status.get("firmware", {}).get("dongle", "v1.0.5.7.4")
        h_fw = self.status.get("firmware", {}).get("headset", "v1.0.5.7.4")
        parity = (d_fw == h_fw and d_fw != "Unknown")
        batt = self.status.get("battery_percent")
        batt_safe = (batt is not None and batt >= 50)

        p_str = "MATCHED (Synchronized)" if parity else "MISMATCH WARNING"
        if batt is None:
            b_str = "Unknown (Flashing Blocked)"
        else:
            b_str = f"{batt}% (Pass >= 50%)" if batt_safe else f"{batt}% (LOW - Flashing Blocked)"
        charge = {BATTERY_CHARGING: ", charging", BATTERY_CHARGED: ", fully charged"}.get(self.status.get("battery_state"))
        if charge:
            b_str = b_str[:-1] + charge + ")"

        safe_addstr(self.stdscr, start_y + 1, 4, f"USB Dongle Firmware       : {d_fw:<24} [Operational]", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 2, 4, f"Wireless Headset Firmware : {h_fw:<24} [Operational]", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 3, 4, f"Version Parity Check      : {p_str}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 4, 4, f"Headset Battery Level     : {b_str}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 5, 4, f"Live Flashing             : Disabled (FOTA protocol not yet verified)", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 6, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

        # Middle Box: Official Changelog Browser
        cl_y = start_y + 7
        releases = self.fw_catalog()["releases"]
        title = f"┌─ {self.fw_catalog()['model'].upper()} CHANGELOG (↑/↓ to scroll releases) "
        safe_addstr(self.stdscr, cl_y, 2, title + "─" * (box_w - 1 - len(title)) + "┐", self.C_DIM)

        # Release selector row
        sel_str = ""
        for idx, r in enumerate(releases):
            marker = "●" if idx == self.fw_selected_release else "○"
            tag = f" {marker} {r['version']} "
            attr = self.C_ACTIVE if idx == self.fw_selected_release else self.C_DIM
            safe_addstr(self.stdscr, cl_y + 1, 4 + len(sel_str), tag, attr)

            target_idx = idx
            self.click_regions.append(
                ClickableRegion(cl_y + 1, 4 + len(sel_str), 4 + len(sel_str) + len(tag), lambda i=target_idx: self.select_release(i), f"Rel {r['version']}")
            )
            sel_str += tag + " "

        # Detailed card for highlighted release
        if 0 <= self.fw_selected_release < len(releases):
            rel = releases[self.fw_selected_release]
            tag = " (Latest Official Release)" if rel.get("latest") else ""
            safe_addstr(self.stdscr, cl_y + 3, 4, f"Selected: {rel['version']}{tag}  [{rel['date']}]", self.C_HEADER)
            notes = rel.get("notes", "")
            safe_addstr(self.stdscr, cl_y + 4, 4, notes[:box_w - 6], self.C_NORMAL)
            if len(notes) > box_w - 6:
                safe_addstr(self.stdscr, cl_y + 5, 4, notes[box_w - 6: (box_w - 6) * 2], self.C_NORMAL)

        safe_addstr(self.stdscr, cl_y + 6, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

        # Bottom Box: Firmware Actions & Verification
        act_y = cl_y + 7
        safe_addstr(self.stdscr, act_y, 2, "┌─ FIRMWARE VERIFICATION & FLASHING SUITE " + "─" * (box_w - 42) + "┐", self.C_DIM)

        tgt_str = f"Target Node: [ {self.fw_target.upper()} ]  (Press [t] to toggle Dongle/Headset)"
        safe_addstr(self.stdscr, act_y + 1, 4, tgt_str, self.C_NORMAL)

        actions_line = " [t] Toggle Target Node  •  [f] Flash Firmware Package  •  [c] Check Catalog "
        safe_addstr(self.stdscr, act_y + 2, 4, actions_line, self.C_DIM)
        safe_addstr(self.stdscr, act_y + 3, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

    # --------------------------------------------------------------------------
    # VIEW 3: SYSTEM DIAGNOSTICS & BACKUPS
    # --------------------------------------------------------------------------

    def render_system_view(self, max_y: int, max_x: int, start_y: int):
        """Renders system diagnostics, backup list, and JSON dump actions."""
        box_w = min(max_x - 4, 96)

        # Top Box: System Diagnostics
        safe_addstr(self.stdscr, start_y, 2, "┌─ SYSTEM HARDWARE DIAGNOSTICS & AUDIO STACK " + "─" * (box_w - 45) + "┐", self.C_DIM)
        node = getattr(self.client.transport, "hidraw_path", "/dev/hidraw1")
        is_d = getattr(self.client.transport, "is_dongle", True)
        conn = "Wireless Dongle (2.4 GHz RF)" if is_d else "Direct USB-C Cable"
        pid = getattr(self.client.transport, "product_id", None)
        usb_id = f"0x3329:0x{pid:04X} (Audeze LLC)" if pid is not None else "unknown"

        safe_addstr(self.stdscr, start_y + 1, 4, f"Hardware Target : {model_name(pid)}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 2, 4, f"USB VID:PID     : {usb_id}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 3, 4, f"Active HID Node : {node}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 4, 4, f"Transport Path  : {conn}", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 5, 4, f"Linux Audio     : PipeWire / WirePlumber Compatible", self.C_NORMAL)
        safe_addstr(self.stdscr, start_y + 6, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

        # Middle Box: Backups Browser
        bk_y = start_y + 7
        safe_addstr(self.stdscr, bk_y, 2, "┌─ RECENT CONFIGURATION SNAPSHOTS & BACKUPS " + "─" * (box_w - 44) + "┐", self.C_DIM)

        if not self.system_backups:
            safe_addstr(self.stdscr, bk_y + 1, 4, "No previous backups found in ~/.config/maxwell2/backups", self.C_DIM)
        else:
            for idx, b in enumerate(self.system_backups[:3]):
                row_y = bk_y + 1 + idx
                ts = b.get("timestamp", "Unknown")
                act = b.get("action", "Snapshot")
                fname = b.get("filename", "")
                safe_addstr(self.stdscr, row_y, 4, f"• [{ts}] {act:<26} ({fname})", self.C_NORMAL)
        safe_addstr(self.stdscr, bk_y + 4, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

        # Bottom Actions Bar
        act_y = bk_y + 5
        safe_addstr(self.stdscr, act_y, 2, "┌─ QUICK SYSTEM ACTIONS " + "─" * (box_w - 24) + "┐", self.C_DIM)
        actions = " [b] Create Snapshot Backup  •  [d] Export Full JSON Dump (./maxwell_dump.json)  •  [r] Refresh "
        safe_addstr(self.stdscr, act_y + 1, 4, actions, self.C_NORMAL)
        safe_addstr(self.stdscr, act_y + 2, 2, "└" + "─" * (box_w - 2) + "┘", self.C_DIM)

    # --------------------------------------------------------------------------
    # FOOTER & HELP BAR
    # --------------------------------------------------------------------------

    def render_footer(self, max_y: int, max_x: int):
        """Renders bottom message box and contextual key shortcuts."""
        box_y = max_y - 3
        safe_addstr(self.stdscr, box_y, 0, "┌" + "─" * (max_x - 2) + "┐", self.C_DIM)
        theme_label = f" [v] Theme: {self.theme} "
        theme_x = max_x - len(theme_label) - 2
        safe_addstr(self.stdscr, box_y, theme_x, theme_label, self.C_DIM)
        self.click_regions.append(ClickableRegion(box_y, theme_x, theme_x + len(theme_label), self.cycle_theme, "Theme"))
        safe_addstr(self.stdscr, box_y + 1, 0, "│", self.C_DIM)

        msg = self.message[:max_x - 4]
        safe_addstr(self.stdscr, box_y + 1, 2, msg, self.C_NORMAL)
        safe_addstr(self.stdscr, box_y + 1, max_x - 1, "│", self.C_DIM)

        if self.active_tab == 0:
            help_text = " [↑/↓] Select Row  •  [←/→] Adjust  •  [Enter/Click] Toggle  •  [Tab] Next View  •  [q] Exit "
        elif self.active_tab == 1:
            help_text = " [←/→] Select Band  •  [↑/↓] Tune Gain (±0.5dB)  •  [1-4] Slot  •  [p] Curves  •  [s] Save  •  [0] Flat "
        elif self.active_tab == 2:
            help_text = " [↑/↓] Changelog  •  [t] Toggle Target  •  [f] Flash HW  •  [Tab] Next View  •  [q] Exit "
        else:
            help_text = " [b] Create Backup  •  [d] Export JSON Dump  •  [r] Refresh Telemetry  •  [Tab] Next View  •  [q] Exit "

        safe_addstr(self.stdscr, box_y + 2, 0, "└" + "─" * (max_x - 2) + "┘", self.C_DIM)
        safe_addstr(self.stdscr, box_y + 2, max(0, (max_x - len(help_text)) // 2), help_text, self.C_DIM)

    # ==========================================================================
    # INPUT HANDLING (KEYBOARD & MOUSE)
    # ==========================================================================

    def handle_input(self, ch: int):
        """Handles keypresses and mouse clicks cleanly."""
        # Mouse click handling
        if ch == curses.KEY_MOUSE:
            try:
                _, mx, my, _, bstate = curses.getmouse()
                for region in self.click_regions:
                    if region.hit_test(my, mx):
                        region.callback()
                        return
            except Exception:
                pass
            return

        # Global exit keys
        if ch in (ord('q'), ord('Q'), 27):  # 'q', 'Q', or Esc
            self.running = False
            return

        # Switch View Tab
        if ch in (ord('\t'), curses.KEY_BTAB):
            self.set_tab((self.active_tab + 1) % self.TOTAL_TABS)
            return

        # Direct tab jump keys: 1..4 (when outside Tab 1)
        if self.active_tab != 1 and ch in (ord('1'), ord('2'), ord('3'), ord('4')):
            self.set_tab(int(chr(ch)) - 1)
            return

        if ch in (ord('v'), ord('V')):
            self.cycle_theme()
            return

        # Refresh hardware status
        if ch in (ord('r'), ord('R')):
            self.refresh_telemetry()
            return

        # Window Resize
        if ch == curses.KEY_RESIZE:
            return

        # ----------------------------------------------------------------------
        # VIEW 0: CONTROLS & PRESETS
        # ----------------------------------------------------------------------
        if self.active_tab == 0:
            if ch in (curses.KEY_UP, ord('k')):
                self.selected_row = (self.selected_row - 1) % self.TOTAL_ROWS
            elif ch in (curses.KEY_DOWN, ord('j')):
                self.selected_row = (self.selected_row + 1) % self.TOTAL_ROWS
            elif ch in (curses.KEY_ENTER, ord('\n'), ord('\r'), ord(' ')):
                if self.selected_row < 10:
                    self.activate_preset(self.selected_row + 1)
                elif self.selected_row == 10:
                    self.toggle_sidetone()
                elif self.selected_row == 12:
                    self.cycle_noise_reduction(1)
            elif ch in (curses.KEY_LEFT, ord('h')):
                if self.selected_row == 10:
                    self.step_sidetone(-1)
                elif self.selected_row == 11:
                    self.step_chatmix(-1)
                elif self.selected_row == 12:
                    self.cycle_noise_reduction(-1)
            elif ch in (curses.KEY_RIGHT, ord('l')):
                if self.selected_row == 10:
                    self.step_sidetone(1)
                elif self.selected_row == 11:
                    self.step_chatmix(1)
                elif self.selected_row == 12:
                    self.cycle_noise_reduction(1)
            elif ch == ord('['):
                self.step_sidetone(-1)
            elif ch == ord(']'):
                self.step_sidetone(1)

        # ----------------------------------------------------------------------
        # VIEW 1: HORIZONTAL 10-BAND GRAPHIC EQ STUDIO
        # ----------------------------------------------------------------------
        elif self.active_tab == 1:
            if ch in (ord('1'), ord('2'), ord('3'), ord('4')):
                self.select_eq_slot(int(chr(ch)) - 1)
            # Left/Right navigates between frequency bands
            elif ch in (curses.KEY_LEFT, ord('h')):
                self.selected_band = (self.selected_band - 1) % 10
                f = STANDARD_FREQS[self.selected_band]
                f_str = f"{f//1000} kHz" if f >= 1000 else f"{f} Hz"
                self.message = f"Selected Frequency Band: {f_str}"
            elif ch in (curses.KEY_RIGHT, ord('l')):
                self.selected_band = (self.selected_band + 1) % 10
                f = STANDARD_FREQS[self.selected_band]
                f_str = f"{f//1000} kHz" if f >= 1000 else f"{f} Hz"
                self.message = f"Selected Frequency Band: {f_str}"
            # Up/Down tunes gain vertically
            elif ch in (curses.KEY_UP, ord('k'), ord('+'), ord('=')):
                self.adjust_gain(0.5)
            elif ch in (curses.KEY_DOWN, ord('j'), ord('-'), ord('_')):
                self.adjust_gain(-0.5)
            elif ch in (ord('s'), ord('S')):
                self.save_custom_eq()
            elif ch in (ord('p'), ord('P')):
                self.cycle_curve_profile()
            elif ch in (ord('0'), ord('f'), ord('F')):
                self.flatten_eq()
            elif ch in (ord('e'), ord('E')):
                self.export_eq_to_file()

        # ----------------------------------------------------------------------
        # VIEW 2: FIRMWARE MANAGEMENT
        # ----------------------------------------------------------------------
        elif self.active_tab == 2:
            releases = self.fw_catalog()["releases"]
            if ch in (curses.KEY_UP, ord('k'), curses.KEY_LEFT):
                self.fw_selected_release = max(0, self.fw_selected_release - 1)
            elif ch in (curses.KEY_DOWN, ord('j'), curses.KEY_RIGHT):
                self.fw_selected_release = min(len(releases) - 1, self.fw_selected_release + 1)
            elif ch in (ord('t'), ord('T')):
                self.fw_target = "headset" if self.fw_target == "dongle" else "dongle"
                self.message = f"Target Node toggled to: {self.fw_target.upper()}"
            elif ch in (ord('f'), ord('F')):
                self.message = "Live flashing is disabled until verified. Simulate: ./audezeforlinux firmware flash <file.bin> --dry-run"
            elif ch in (ord('c'), ord('C')):
                self.message = (f"Latest known {self.fw_catalog()['model']} release: {self.fw_catalog()['current_stable']}. "
                                "'./audezeforlinux firmware check' asks Audeze online.")
                if self.fw_catalog() is FIRMWARE_CATALOG["maxwell1"]:
                    self.message += " Flashing a Maxwell 1 isn't supported here: kats1123/maxwell-balance-and-firmware-tool (Windows) can."

        # ----------------------------------------------------------------------
        # VIEW 3: SYSTEM & BACKUPS
        # ----------------------------------------------------------------------
        elif self.active_tab == 3:
            if ch in (ord('b'), ord('B')):
                self.create_snapshot_backup()
            elif ch in (ord('d'), ord('D')):
                self.export_system_dump()

    # ==========================================================================
    # HARDWARE ACTIONS
    # ==========================================================================

    @requires_hardware
    def activate_preset(self, preset_idx: int):
        """Activates a preset on hardware."""
        self.selected_row = preset_idx - 1
        p_name = PRESET_NAMES[preset_idx - 1]
        self.message = f"Activating [{preset_idx}] {p_name} on hardware..."
        try:
            res = self.client.set_preset(preset_idx)
            self.status["preset"] = res["preset"]
            self.status["device_responding"] = True
            self.message = f"✔ Preset switched to: [{preset_idx}] {p_name}"
        except TimeoutError:
            self.status["device_responding"] = False
            self.message = self.no_response_message()
        except Exception as e:
            self.message = f"Preset activation error: {e}"

    @requires_hardware
    def toggle_sidetone(self):
        """Toggles hardware sidetone on/off."""
        st = self.status.setdefault("sidetone", {"enabled": False, "level": 5, "max_level": 31})
        curr = st.get("enabled", False)
        new_val = not curr
        st["enabled"] = new_val
        try:
            self.client.set_sidetone_fast(enabled=new_val)
            self.message = self.sent_message(f"Sidetone switched {'ON' if new_val else 'OFF'}.")
        except Exception as e:
            self.message = f"Sidetone toggle failed: {e}"

    @requires_hardware
    def step_sidetone(self, delta: int):
        """Adjusts sidetone volume smoothly (0..31)."""
        st = self.status.setdefault("sidetone", {"enabled": False, "level": 5, "max_level": 31})
        curr = st.get("level", 5)
        new_lvl = max(0, min(31, curr + delta))
        st["level"] = new_lvl
        try:
            self.client.set_sidetone_fast(level=new_lvl)
            self.message = self.sent_message(f"Sidetone volume: {new_lvl}/31")
        except Exception as e:
            self.message = f"Sidetone volume failed: {e}"

    @requires_hardware
    def step_chatmix(self, delta: int):
        """Adjusts game/chat balance smoothly (0..20)."""
        cm = self.status.setdefault("chat_mix", {"raw": 10, "game_pct": 50, "chat_pct": 50})
        raw = cm.get("raw", 10)
        new_raw = max(0, min(20, raw + delta))
        chat_p = int((new_raw / 20.0) * 100)
        cm["raw"] = new_raw
        cm["chat_pct"] = chat_p
        cm["game_pct"] = 100 - chat_p
        try:
            self.client.set_chat_mix_fast(new_raw)
            self.message = self.sent_message(f"Game/Chat Balance: {100 - chat_p}% Game / {chat_p}% Chat")
        except Exception as e:
            self.message = f"Chat mix failed: {e}"

    @requires_hardware
    def cycle_noise_reduction(self, direction: int = 1):
        """Cycles AI noise reduction mode."""
        modes = ["Off", "Low", "High"]
        nr = self.status.setdefault("noise_reduction", {"code": 1, "name": "Low"})
        curr = nr.get("code", 1)
        new_code = (curr + direction) % 3
        nr["code"] = new_code
        nr["name"] = modes[new_code]
        try:
            self.client.set_noise_reduction_fast(new_code)
            self.message = self.sent_message(f"AI Noise Reduction set to {modes[new_code]}.")
        except Exception as e:
            self.message = f"Noise reduction failed: {e}"

    @requires_hardware
    def select_eq_slot(self, slot_idx: int):
        """Loads a custom slot and plays it, so the curve being edited is the one being heard."""
        self.active_eq_slot = slot_idx
        if self.status.get("device_responding") is False:
            return  # every EQ read would only wait out its timeouts
        try:
            raw_eq = self.client.read_custom_eq(self.active_eq_slot)
            self.current_eq_bands = copy.deepcopy(raw_eq.get("bands", []))
            self.eq_dirty = False
        except Exception as e:
            self.message = f"Failed to load slot {slot_idx + 1}: {e}"
            return
        self.activate_preset(7 + slot_idx)
        if self.status.get("preset", {}).get("index") != 7 + slot_idx:
            return  # activate_preset's message says why it couldn't switch
        self.message = f"✔ Custom Preset {slot_idx + 1} loaded and playing."
        try:
            # afl's wider curve, or Audeze's own: anything else is a level-lowered save from afl before PR #17
            stored = self.client.read_coefficients(slot_idx)
            if stored not in (build_coefficient_blob(self.current_eq_bands),
                              build_coefficient_blob(self.current_eq_bands, q=EQ_FILTER_Q)):
                self.message += " Its stored curve doesn't match its sliders (older afl save): press [s] to re-save it."
        except Exception:
            pass  # the check is advice only; the slot is loaded and playing

    def select_band(self, band_idx: int):
        """Selects frequency band."""
        self.selected_band = band_idx
        f = STANDARD_FREQS[band_idx]
        f_str = f"{f//1000} kHz" if f >= 1000 else f"{f} Hz"
        g = self.current_eq_bands[band_idx].get("gain_db", 0.0) if band_idx < len(self.current_eq_bands) else 0.0
        self.message = f"Selected band: {f_str} (Gain: {g:+.1f} dB)"

    def set_band_gain(self, band_idx: int, gain: float):
        """Sets absolute gain value for a band directly."""
        self.selected_band = band_idx
        if 0 <= band_idx < len(self.current_eq_bands):
            self.current_eq_bands[band_idx]["gain_db"] = round(gain, 1)
            self.eq_dirty = True
            f = STANDARD_FREQS[band_idx]
            f_str = f"{f//1000} kHz" if f >= 1000 else f"{f} Hz"
            self.message = f"Band {f_str} set to {gain:+.1f} dB. Press 's' to save."

    def adjust_gain(self, delta: float):
        """Adjusts gain for currently selected band."""
        if not (0 <= self.selected_band < len(self.current_eq_bands)):
            return
        curr = self.current_eq_bands[self.selected_band].get("gain_db", 0.0)
        new_g = round(max(-12.0, min(12.0, curr + delta)), 1)
        self.current_eq_bands[self.selected_band]["gain_db"] = new_g
        self.eq_dirty = True
        f = STANDARD_FREQS[self.selected_band]
        f_str = f"{f//1000} kHz" if f >= 1000 else f"{f} Hz"
        self.message = f"Band {f_str}: {new_g:+.1f} dB (Press 's' to write to headset)."

    def fw_catalog(self) -> Dict[str, Any]:
        """Firmware catalog of the connected model, Maxwell 2 when its USB id doesn't say."""
        return FIRMWARE_CATALOG[track_from_pid(getattr(self.client.transport, "product_id", None)) or "maxwell2"]

    def flatten_eq(self):
        """Sets all 10 bands to 0.0 dB."""
        for b in self.current_eq_bands:
            b["gain_db"] = 0.0
        self.eq_dirty = True
        self.message = "EQ curve flattened to 0.0 dB. Press 's' to write to headset."

    def cycle_curve_profile(self):
        """Cycles through pre-tuned curve profiles."""
        curve_names = list(CURVE_PROFILES.keys())
        self.profile_cycle_idx = (self.profile_cycle_idx + 1) % len(curve_names)
        target_name = curve_names[self.profile_cycle_idx]
        gains = CURVE_PROFILES[target_name]
        for idx, g in enumerate(gains):
            if idx < len(self.current_eq_bands):
                self.current_eq_bands[idx]["gain_db"] = g
        self.eq_dirty = True
        self.message = f"Applied curve: '{target_name}'. Press 's' to write to headset."

    @requires_hardware
    def save_custom_eq(self):
        """Saves current 10-band profile directly to headset hardware."""
        self.message = f"Saving Custom Preset {self.active_eq_slot + 1} to headset NVDM..."
        try:
            self.client.write_custom_eq(self.active_eq_slot, self.current_eq_bands, activate=True)
            self.eq_dirty = False
            self.message = f"✔ Saved & activated Custom Preset {self.active_eq_slot + 1} on headset!"
        except Exception as e:
            self.message = f"Save failed: {e}"

    def export_eq_to_file(self):
        """Exports currently loaded EQ bands to a JSON file."""
        out_file = f"custom_eq_slot_{self.active_eq_slot + 1}.json"
        try:
            with open(out_file, "w") as f:
                json.dump({"slot": self.active_eq_slot + 1, "bands": self.current_eq_bands}, f, indent=2)
            self.message = f"✔ Exported EQ curve to ./{out_file}"
        except Exception as e:
            self.message = f"Export failed: {e}"

    def select_release(self, rel_idx: int):
        """Selects a release to view in the changelog browser."""
        self.fw_selected_release = rel_idx

    @requires_hardware
    def refresh_telemetry(self):
        """Re-reads telemetry from headset."""
        try:
            live = self.client.get_status()
            self.status.update(live)
            self.last_power_poll = time.time()
            self.system_backups = list_backups()
            self.message = self.loaded_message() or "Telemetry refreshed from headset."
        except Exception as e:
            self.message = f"Refresh note: {e}"

    def create_snapshot_backup(self):
        """Creates an immediate manual snapshot backup."""
        try:
            path = create_backup("manual_snapshot", self.status)
            self.system_backups = list_backups()
            fname = os.path.basename(path)
            self.message = f"✔ Created snapshot backup: {fname}"
        except Exception as e:
            self.message = f"Backup failed: {e}"

    def export_system_dump(self):
        """Exports full state dump to ./maxwell_dump.json."""
        out_file = "maxwell_dump.json"
        try:
            full_dump = copy.deepcopy(self.status)
            full_dump["custom_eq_current"] = self.current_eq_bands
            with open(out_file, "w") as f:
                json.dump(full_dump, f, indent=2)
            self.message = f"✔ Exported system dump to ./{out_file}"
        except Exception as e:
            self.message = f"Dump export failed: {e}"


def run_interactive_dashboard(client: MaxwellClient):
    """Entry point for live interactive curses TUI."""
    if not sys.stdin.isatty():
        print("[-] Interactive dashboard requires an interactive terminal (TTY).")
        return

    if not CURSES_AVAILABLE:
        print("[-] Python curses library is required for interactive mode.")
        return

    def _curses_main(stdscr):
        tui = CursesTUI(stdscr, client)
        tui.run()

    try:
        curses.wrapper(_curses_main)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"[-] Interactive dashboard notice: {e}")
