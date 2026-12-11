import unittest
import threading
import curses
from unittest import mock

from maxwell2.client import LINK_DONGLE_SILENT, MaxwellClient
from maxwell2.interactive import CursesTUI
from maxwell2.transport import DONGLE_PIDS, KNOWN_PIDS, DevicePermissionError, Transport


class FakeScreen:
    def __init__(self, events, keys=None, before_input=None):
        self.events = events
        self.keys = iter(keys or [ord("q")])
        self.before_input = before_input

    def erase(self):
        self.events.append("erase")

    def refresh(self):
        self.events.append("refresh")

    def getch(self):
        if self.before_input:
            self.before_input.wait(timeout=2)
        return next(self.keys)


class InteractiveStartupTests(unittest.TestCase):
    def test_dashboard_navigates_and_quits_while_hardware_state_loads(self):
        events = []
        load_started = threading.Event()
        finish_load = threading.Event()
        screen = FakeScreen(events, [curses.KEY_DOWN, ord("q")], load_started)
        tui = CursesTUI(screen, client=None)
        tui.init_curses_terminal = lambda: events.append("init")

        def render():
            events.append(("render", tui.message))

        def load_state():
            load_started.set()
            finish_load.wait(timeout=2)

        tui.render = render
        tui.load_initial_hardware_state = load_state

        try:
            tui.run()
            self.assertTrue(load_started.is_set())
            self.assertFalse(tui.running)
            self.assertEqual(tui.selected_row, 1)
            self.assertLess(events.index(("render", "Reading headset status...")), events.index("refresh"))
        finally:
            finish_load.set()

    def test_dashboard_handles_keyboard_interrupt_during_input(self):
        class InterruptingScreen(FakeScreen):
            def getch(self):
                raise KeyboardInterrupt

        tui = CursesTUI(InterruptingScreen([]), client=None)
        tui.init_curses_terminal = lambda: None
        tui.render = lambda: None
        tui.load_initial_hardware_state = lambda: None

        tui.run()

        self.assertFalse(tui.running)


class HardwareStateTests(unittest.TestCase):
    def test_hardware_actions_wait_for_background_load(self):
        class NoCallsClient:
            def __getattr__(self, name):
                raise AssertionError(f"transport used during load: {name}")

        tui = CursesTUI(None, NoCallsClient())
        tui.loading = True

        tui.activate_preset(3)
        tui.toggle_sidetone()
        tui.refresh_telemetry()

        self.assertIn("Still reading", tui.message)

    def test_silent_headset_is_reported_and_preset_cursor_follows_click(self):
        class SilentClient:
            def set_preset(self, target):
                raise TimeoutError("no reply")

        tui = CursesTUI(None, SilentClient())

        tui.activate_preset(3)

        self.assertEqual(tui.selected_row, 2)
        self.assertIn("No response", tui.message)
        self.assertFalse(tui.has_live_status())

    def test_unacknowledged_writes_are_not_reported_as_done(self):
        class FastClient:
            def set_sidetone_fast(self, enabled=None, level=None):
                pass

        tui = CursesTUI(None, FastClient())
        tui.status["device_responding"] = False

        tui.toggle_sidetone()

        self.assertIn("unconfirmed", tui.message)


class SilentDeviceStatusTests(unittest.TestCase):
    def test_choosing_an_eq_slot_plays_it_and_flags_an_outdated_record(self):
        from maxwell2.protocol import build_coefficient_blob
        flat = [{"band_index": 513, "frequency_hz": f, "gain_db": 0.0, "q": f / 2.0}
                for f in (32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)]

        class SlotClient:
            def __init__(self, stored):
                self.stored, self.selected = stored, []

            def read_custom_eq(self, slot):
                return {"bands": flat}

            def set_preset(self, index):
                self.selected.append(index)
                return {"preset": {"index": index}}

            def read_coefficients(self, slot):
                return self.stored

        for stored, outdated in ((build_coefficient_blob(flat), False), (b"older afl record", True)):
            client = SlotClient(stored)
            tui = CursesTUI(None, client)
            tui.handle_input(ord("\t"))  # EQ Studio
            tui.handle_input(ord("3"))
            self.assertEqual(client.selected, [9])  # custom slot 3 is preset 9
            self.assertIn("playing", tui.message)
            self.assertEqual("re-save" in tui.message, outdated)

    def test_get_status_flags_defaults_when_device_is_silent(self):
        class SilentTransport:
            dry_run = False
            is_dongle = True

            def exchange(self, packet, timeout_sec=1.5):
                raise TimeoutError("no reply")

            def query_notification(self, packet, timeout_sec=2.0):
                return None

            def node_answers(self, packet, timeout_sec=1.5):
                return False

            def reset_usb_device(self):
                raise DevicePermissionError("no access")

        with mock.patch("maxwell2.client.record_event"):
            status = MaxwellClient(SilentTransport()).get_status()

        self.assertFalse(status["device_responding"])
        self.assertEqual(status["link"], LINK_DONGLE_SILENT)
        self.assertEqual(status["recovery"]["action"], "no_permission")

    def test_get_status_is_live_in_dry_run(self):
        self.assertTrue(MaxwellClient(Transport(dry_run=True)).get_status()["device_responding"])


class SystemViewTests(unittest.TestCase):
    def render_system_lines(self, transport):
        tui = CursesTUI(None, mock.Mock(transport=transport))
        tui.system_backups = []
        lines = []
        with mock.patch("maxwell2.interactive.safe_addstr", lambda _s, _y, _x, text, *a: lines.append(text)):
            tui.render_system_view(40, 120, 0)
        return lines

    def test_system_view_shows_the_connected_model(self):
        # Issue #11: a Maxwell 1 Xbox dongle was shown as a Maxwell 2 (0x4B28)
        transport = mock.Mock(hidraw_path="/dev/hidraw2", is_dongle=True, product_id=0x4B18)
        lines = self.render_system_lines(transport)
        self.assertIn("Hardware Target : Maxwell 1 (Xbox Dongle)", lines)
        self.assertIn("USB VID:PID     : 0x3329:0x4B18 (Audeze LLC)", lines)
        self.assertFalse(any("0x4B28" in l or "Balance" in l for l in lines))

    def test_system_view_without_a_known_device(self):
        lines = self.render_system_lines(mock.Mock(hidraw_path=None, is_dongle=True, product_id=None))
        self.assertIn("USB VID:PID     : unknown", lines)


class DeviceSelectionTests(unittest.TestCase):
    DONGLE = {"path": "/dev/hidraw1", "pid": 0x4B28, "is_dongle": True, "model": "dongle"}
    HEADSET = {"path": "/dev/hidraw2", "pid": 0x4B2E, "is_dongle": False, "model": "headset"}

    def test_xbox_usb_headset_is_a_known_direct_device(self):
        self.assertIn(0x4B2E, KNOWN_PIDS)
        self.assertNotIn(0x4B2E, DONGLE_PIDS)

    def test_direct_usb_headset_is_preferred_over_dongle(self):
        with mock.patch("maxwell2.transport.list_maxwell_devices", return_value=[self.DONGLE, self.HEADSET]):
            self.assertEqual(Transport.find_device(), ("/dev/hidraw2", 0x4B2E, False))

    def test_explicit_device_path_uses_that_devices_route(self):
        transport = Transport(hidraw_path="/dev/hidraw2")
        with mock.patch("maxwell2.transport.list_maxwell_devices", return_value=[self.DONGLE, self.HEADSET]), \
             mock.patch("os.path.exists", return_value=True), \
             mock.patch("os.open", return_value=99), \
             mock.patch.object(Transport, "drain"):
            transport.open()
        self.assertFalse(transport.is_dongle)


if __name__ == "__main__":
    unittest.main()

class ThemeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from maxwell2 import interactive
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.interactive = interactive
        self.path = f"{tmp.name}/sub/settings.json"
        patcher = mock.patch.object(interactive, "SETTINGS_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_v_cycles_and_remembers_the_theme(self):
        tui = CursesTUI(None, client=None)
        with mock.patch.object(curses, "has_colors", return_value=False):
            tui.handle_input(ord("v"))
        self.assertEqual(tui.theme, list(self.interactive.THEMES)[1])
        self.assertEqual(self.interactive.load_theme(), tui.theme)

    def test_a_bad_settings_file_falls_back_to_the_default(self):
        import os
        os.makedirs(os.path.dirname(self.path))
        for content in ("not json", '["list"]', '{"theme": "nope"}'):
            with open(self.path, "w") as f:
                f.write(content)
            self.assertEqual(self.interactive.load_theme(), self.interactive.DEFAULT_THEME)
