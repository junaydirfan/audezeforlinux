"""
High-level control client for Audeze Maxwell 2.
Implements status queries, control adjustments, EQ profile management,
and pre-write backup snapshots.
"""

import copy
import time
from typing import Dict, Any, Optional, Union, List
from maxwell2.protocol import (
    build_read_preset_command,
    build_select_preset_command,
    build_battery_command,
    build_firmware_command,
    build_read_control_command,
    build_write_control_command,
    build_read_ui_eq_command,
    build_read_coefficients_command,
    build_write_ui_eq_command,
    build_write_coefficients_command,
    build_coefficient_blob,
    validate_coefficient_blob,
    parse_preset_index,
    parse_battery_notification,
    parse_firmware_notification,
    parse_control_response,
    parse_ui_eq_preset,
    parse_coefficient_blob,
    parse_nvdm_write_ack,
    KEY_COEFF_BASE,
    KEY_UI_BASE,
    SUB_MIC_MUTE,
    SUB_NOISE_REDUCTION,
    SUB_SIDETONE_LEVEL,
    SUB_MAX_SIDETONE,
    SUB_SIDETONE_ON,
    SUB_CHAT_MIX,
    PRESET_NAMES,
    ProtocolError,
)
from maxwell2.transport import (
    PID_MODELS,
    DeviceBusyError,
    DeviceNotFoundError,
    DevicePermissionError,
    Transport,
    list_maxwell_devices,
)
from maxwell2.backup import create_backup, load_backup
from maxwell2.events import record_event

COEFFICIENT_READ_ATTEMPTS = 6
BATTERY_READ_ATTEMPTS = 2

BATTERY_CHARGING = "charging"
BATTERY_CHARGED = "charged"

# What check_link() finds when the headset doesn't answer
LINK_OK = "ok"
LINK_HEADSET_SILENT = "headset_silent"  # the dongle answers, the headset doesn't: off, asleep or unlinked
LINK_DONGLE_SILENT = "dongle_silent"    # not even the dongle answers: it's stuck until reset or replugged
LINK_USB_SILENT = "usb_silent"          # the headset's own USB-C node doesn't answer

# After a reset the dongle re-links with the headset; give it a few checks to do so
RELINK_CHECKS = 3
RELINK_INTERVAL_SEC = 1.5

STATUS_FIELDS = ("preset", "battery", "firmware", "mic_muted", "sidetone", "chat_mix", "noise_reduction")
# Values get_status() stores for fields that didn't answer (the dashboard's controls need one); such
# fields are always listed in "unreadable" and never shown as readings.
STATUS_PLACEHOLDERS: Dict[str, Any] = {
    "preset": {"index": 4, "name": "Immersive", "is_custom": False, "slot": None},
    "firmware": {"firmware": "Unknown", "dongle": "Unknown", "headset": "Unknown", "match": True},
    "mic_muted": None,
    "sidetone": {"enabled": False, "level": 5, "max_level": 31},
    "chat_mix": {"raw": 10, "game_pct": 50, "chat_pct": 50},
    "noise_reduction": {"code": 1, "name": "Low"},
}


def model_name(product_id: Optional[int]) -> str:
    """Connected model for display, e.g. 'Maxwell 1 (PlayStation Dongle)'; 'Audeze Maxwell' if unknown."""
    return PID_MODELS.get(product_id, "Audeze Maxwell") if product_id is not None else "Audeze Maxwell"


def battery_state(percent: Optional[int], usb_powered: bool) -> Optional[str]:
    """'charging' or 'charged' while the headset is on USB-C power, else None (state unknown)."""
    if not usb_powered:
        return None
    return BATTERY_CHARGED if percent is not None and percent >= 100 else BATTERY_CHARGING


def describe_battery(status: Dict[str, Any]) -> str:
    """One-line battery summary for a status dict, e.g. '70% (charging over USB-C)'."""
    percent = status.get("battery_percent")
    state = status.get("battery_state")
    text = f"{percent}%" if percent is not None else "Unknown"
    if state == BATTERY_CHARGING:
        text += " (charging over USB-C)"
    elif state == BATTERY_CHARGED:
        text += " (fully charged, on USB-C)"
    elif percent is None:
        text += " (headset off or out of range)"
    return text


class MaxwellClient:
    """
    Main interface for inspecting and controlling the Audeze Maxwell 2.
    """

    def __init__(self, transport: Transport):
        self.transport = transport
        # One automatic reset per stuck episode: re-armed once the headset is seen answering, so a
        # dongle that a reset doesn't fix isn't reset (dropping audio) over and over
        self.auto_reset_armed = True

    # --------------------------------------------------------------------------
    # Connection checks & stuck-dongle recovery
    # --------------------------------------------------------------------------

    def _node_is_dongle(self) -> bool:
        kind = getattr(self.transport, "node_is_dongle", None)
        return bool(self.transport.is_dongle if kind is None else kind)

    def check_link(self) -> str:
        """
        Works out which part isn't answering (one of the LINK_* values). Read-only: asks the
        opened node for its firmware version, then, through a dongle, the headset for its battery.
        """
        if self.transport.dry_run:
            return LINK_OK
        dongle = self._node_is_dongle()
        if not self.transport.node_answers(build_firmware_command()):
            return LINK_DONGLE_SILENT if dongle else LINK_USB_SILENT
        if dongle and self.get_battery(attempts=1, timeout_sec=1.2) is None:
            return LINK_HEADSET_SILENT
        self.auto_reset_armed = True
        return LINK_OK

    def recover_stuck_dongle(self, force: bool = False) -> Dict[str, Any]:
        """
        Checks the link and, if the dongle itself has stopped answering, resets it over USB (what a
        replug does) and checks again. Without force this happens once per stuck episode: not again
        until the headset has answered in between. force (the reset-dongle command) also resets a
        dongle whose headset is silent. Returns:
          link        what check_link() found first
          action      "none" (nothing to fix), "reset", "already_tried", "no_permission" or "failed"
          link_after  check_link() after the reset (only when reset)
          recovered   True if the headset answers now
          detail      error text for no_permission / failed
        """
        link = self.check_link()
        result: Dict[str, Any] = {"link": link, "action": "none", "recovered": link == LINK_OK, "detail": ""}
        if link != LINK_DONGLE_SILENT and not (force and link != LINK_OK and self._node_is_dongle()):
            return result
        if not force and not self.auto_reset_armed:
            result["action"] = "already_tried"
            return result

        self.auto_reset_armed = False
        try:
            self.transport.reset_usb_device()
        except DevicePermissionError as e:
            result.update(action="no_permission", detail=str(e))
        except (DeviceNotFoundError, DeviceBusyError, OSError) as e:
            result.update(action="failed", detail=str(e))
        else:
            result["action"] = "reset"
            after = self.check_link()
            for _ in range(RELINK_CHECKS - 1):
                if after != LINK_HEADSET_SILENT:
                    break  # answering, or still stuck: waiting longer won't change that
                time.sleep(RELINK_INTERVAL_SEC)
                after = self.check_link()
            result["link_after"] = after
            result["recovered"] = after == LINK_OK
        record_event("dongle_silent" if link == LINK_DONGLE_SILENT else link, action=result["action"],
                     recovered=result["recovered"], link_after=result.get("link_after"),
                     detail=result["detail"] or None, forced=force or None)
        return result

    # --------------------------------------------------------------------------
    # Telemetry & Status Reads
    # --------------------------------------------------------------------------

    def get_preset(self) -> Dict[str, Any]:
        """Reads the currently active onboard preset."""
        packet = build_read_preset_command()
        resp = self.transport.exchange(packet)
        if self.transport.dry_run:
            return {"index": 1, "name": "Audeze (Simulated)", "is_custom": False, "slot": None}
        return parse_preset_index(resp)

    def get_battery(self, attempts: int = BATTERY_READ_ATTEMPTS, timeout_sec: float = 2.0) -> Optional[int]:
        """Queries battery level percentage (0..100). Returns None if the headset doesn't answer."""
        if self.transport.dry_run:
            return 85
        packet = build_battery_command()
        for _ in range(attempts):
            notif = self.transport.query_notification(packet, timeout_sec=timeout_sec)
            if notif:
                try:
                    return parse_battery_notification(notif)
                except ProtocolError:
                    pass
        return None

    def is_usb_powered(self) -> bool:
        """
        True when the headset is connected to this computer over USB-C, which also charges it.
        The headset only shows up as its own USB device (not the dongle) on a data cable, so
        charging from a wall adapter or a charge-only cable can't be detected.
        """
        if self.transport.dry_run:
            return False
        return any(not dev["is_dongle"] for dev in list_maxwell_devices())

    def get_power(self, attempts: int = BATTERY_READ_ATTEMPTS, timeout_sec: float = 2.0) -> Dict[str, Any]:
        """Battery level plus charging state, as stored under the same keys by get_status()."""
        percent = self.get_battery(attempts=attempts, timeout_sec=timeout_sec)
        usb_powered = self.is_usb_powered()
        return {
            "battery_percent": percent,
            "usb_powered": usb_powered,
            "battery_state": battery_state(percent, usb_powered),
        }

    def get_firmware(self) -> Dict[str, Any]:
        """Queries both dongle and headset firmware versions."""
        if self.transport.dry_run:
            return {
                "dongle": "v1.0.5.7.4 (Simulated)",
                "headset": "v1.0.5.7.4 (Simulated)",
                "match": True,
                "firmware": "v1.0.5.7.4",
            }

        packet = build_firmware_command()

        # 1. Query Dongle firmware (route 0x00). The route is overridden for this request only:
        #    setting and restoring transport.is_dongle around it would undo the route a reconnect
        #    re-detects in between (headset unplugged from USB-C, now reached via the dongle).
        fw_dongle = "Unknown"
        try:
            notif = self.transport.query_notification(packet, timeout_sec=1.2, is_dongle=False)
            if notif:
                fw_dongle = parse_firmware_notification(notif)
        except Exception:
            pass

        # 2. Query Headset firmware (the node's own route: 0x80 relay through a dongle, 0x00 over USB-C)
        fw_headset = "Unknown"
        try:
            notif = self.transport.query_notification(packet, timeout_sec=1.2)
            if notif:
                fw_headset = parse_firmware_notification(notif)
        except Exception:
            pass

        primary_fw = fw_headset if fw_headset != "Unknown" else fw_dongle
        is_match = (fw_dongle == fw_headset) if (fw_dongle != "Unknown" and fw_headset != "Unknown") else True

        return {
            "dongle": fw_dongle,
            "headset": fw_headset,
            "match": is_match,
            "firmware": primary_fw,
        }

    def get_mic_mute(self) -> Optional[bool]:
        """Reads hardware microphone mute switch state (True = muted, False = unmuted)."""
        packet = build_read_control_command(SUB_MIC_MUTE)
        resp = self.transport.exchange(packet)
        if self.transport.dry_run:
            return False
        val = parse_control_response(resp, SUB_MIC_MUTE)
        return val == 0x00

    def get_sidetone(self) -> Dict[str, Any]:
        """Reads sidetone toggle state and current volume level."""
        if self.transport.dry_run:
            return {"enabled": True, "level": 15, "max_level": 31}

        # Sidetone toggle
        resp_on = self.transport.exchange(build_read_control_command(SUB_SIDETONE_ON))
        enabled = (parse_control_response(resp_on, SUB_SIDETONE_ON) == 1)

        # Sidetone level
        resp_lvl = self.transport.exchange(build_read_control_command(SUB_SIDETONE_LEVEL))
        level = parse_control_response(resp_lvl, SUB_SIDETONE_LEVEL)

        # Max level
        max_level = 31
        try:
            resp_max = self.transport.exchange(build_read_control_command(SUB_MAX_SIDETONE))
            max_level = parse_control_response(resp_max, SUB_MAX_SIDETONE)
        except Exception:
            pass

        return {"enabled": enabled, "level": level, "max_level": max_level}

    def get_chat_mix(self) -> Dict[str, Any]:
        """Reads Game / Chat mix ratio (0 = 100% Game, 10 = 50/50, 20 = 100% Chat)."""
        if self.transport.dry_run:
            return {"raw": 10, "game_pct": 50, "chat_pct": 50}

        resp = self.transport.exchange(build_read_control_command(SUB_CHAT_MIX))
        raw = parse_control_response(resp, SUB_CHAT_MIX)
        # raw is 0..20: 0 = 100% Game, 20 = 100% Chat
        chat_pct = int((raw / 20.0) * 100)
        game_pct = 100 - chat_pct
        return {"raw": raw, "game_pct": game_pct, "chat_pct": chat_pct}

    def get_noise_reduction(self) -> Dict[str, Any]:
        """Reads AI noise suppression mode (0 = Off, 1 = Low, 2 = High)."""
        if self.transport.dry_run:
            return {"code": 1, "name": "Low"}

        resp = self.transport.exchange(build_read_control_command(SUB_NOISE_REDUCTION))
        code = parse_control_response(resp, SUB_NOISE_REDUCTION)
        names = {0: "Off", 1: "Low", 2: "High"}
        return {"code": code, "name": names.get(code, f"Unknown ({code})")}

    def _silent_status(self, link: str, recovery: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Status for a headset that can't answer anything: every field a placeholder, flagged unreadable."""
        status = copy.deepcopy(STATUS_PLACEHOLDERS)
        try:
            usb_powered = self.is_usb_powered()
        except Exception:
            usb_powered = False
        status.update({
            "battery_percent": None,
            "usb_powered": usb_powered,
            "battery_state": None,
            "device_responding": False,
            "unreadable": list(STATUS_FIELDS),
            "link": link,
            "recovery": recovery,
            "model": model_name(getattr(self.transport, "product_id", None)),
        })
        return status

    def get_status(self, recover: bool = True) -> Dict[str, Any]:
        """
        Collects full status information in one dictionary with per-field resilience.
        If the first read gets no reply, the link is checked straight away: when nothing can answer
        (headset off, or the dongle stuck) the remaining reads are skipped instead of each waiting
        out its timeout, and with recover a stuck dongle is reset first (see recover_stuck_dongle).
        The result's "link" and "recovery" keys say what was found and done.
        """
        status: Dict[str, Any] = {"link": LINK_OK, "recovery": None}
        responded = False
        unreadable = []  # fields below that hold placeholders, not readings

        try:
            status["preset"] = self.get_preset()
            responded = True
        except Exception:
            status["preset"] = None
        if status["preset"] is None and not self.transport.dry_run:
            recovery = self.recover_stuck_dongle() if recover else None
            link = recovery.get("link_after", recovery["link"]) if recovery else self.check_link()
            status["link"], status["recovery"] = link, recovery
            if link == LINK_OK:
                try:
                    status["preset"] = self.get_preset()
                    responded = True
                except Exception:
                    pass
            else:
                # A reset attempt was already logged by recover_stuck_dongle; a dongle that is still
                # stuck after one isn't logged on every retry
                if link != LINK_DONGLE_SILENT and (recovery is None or recovery["action"] == "none"):
                    record_event(link)
                return self._silent_status(link, recovery)
        if status["preset"] is None:
            status["preset"] = copy.deepcopy(STATUS_PLACEHOLDERS["preset"])
            unreadable.append("preset")

        try:
            status.update(self.get_power())
            responded = responded or status["battery_percent"] is not None
        except Exception:
            # Never a made-up level: an unknown battery reads as unknown
            status.update({"battery_percent": None, "usb_powered": False, "battery_state": None})
            unreadable.append("battery")

        try:
            status["firmware"] = self.get_firmware()
            responded = responded or status["firmware"]["firmware"] != "Unknown"
        except Exception:
            status["firmware"] = {"firmware": "Unknown", "dongle": "Unknown", "headset": "Unknown", "match": True}
        if status["firmware"].get("firmware") == "Unknown":
            unreadable.append("firmware")

        try:
            status["mic_muted"] = self.get_mic_mute()
            responded = True
        except Exception:
            status["mic_muted"] = None
            unreadable.append("mic_muted")

        try:
            status["sidetone"] = self.get_sidetone()
            responded = True
        except Exception:
            status["sidetone"] = {"enabled": False, "level": 5, "max_level": 31}
            unreadable.append("sidetone")

        try:
            status["chat_mix"] = self.get_chat_mix()
            responded = True
        except Exception:
            status["chat_mix"] = {"raw": 10, "game_pct": 50, "chat_pct": 50}
            unreadable.append("chat_mix")

        try:
            status["noise_reduction"] = self.get_noise_reduction()
            responded = True
        except Exception:
            status["noise_reduction"] = {"code": 1, "name": "Low"}
            unreadable.append("noise_reduction")

        if status.get("battery_percent") is None and "battery" not in unreadable:
            unreadable.append("battery")
        # Fields that failed keep a placeholder (the dashboard's controls need a value), so callers
        # must check these before showing a field as a reading.
        status["device_responding"] = responded
        if responded:
            self.auto_reset_armed = True  # this stuck episode is over
        status["unreadable"] = unreadable
        status["model"] = model_name(getattr(self.transport, "product_id", None))
        return status

    # --------------------------------------------------------------------------
    # Custom EQ Profile Reads & Writes
    # --------------------------------------------------------------------------

    def read_custom_eq(self, slot: int) -> Dict[str, Any]:
        """Reads 10-band slider configuration for a custom slot (0..3)."""
        if not (0 <= slot <= 3):
            raise ValueError(f"Custom EQ slot must be 0..3 (representing Presets 1..4), got {slot}")

        cmd = build_read_ui_eq_command(slot)
        resp = self.transport.exchange(cmd)
        if self.transport.dry_run:
            freqs = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
            bands = [{"band_index": 513, "frequency_hz": f, "gain_db": 0.0, "q": f / 2.0} for f in freqs]
            return {"slot": slot, "preset_num": slot + 1, "bands": bands, "is_simulated": True}

        return parse_ui_eq_preset(resp, expected_slot=slot)

    def read_coefficients(self, slot: int) -> bytes:
        """Reads a slot's 844-byte DSP coefficients, skipping late replies to earlier requests."""
        last_error: Optional[Exception] = None
        for _ in range(COEFFICIENT_READ_ATTEMPTS):
            try:
                resp = self.transport.exchange(build_read_coefficients_command(slot), timeout_sec=4.0)
                return parse_coefficient_blob(resp, slot)
            except (ProtocolError, TimeoutError) as e:
                last_error = e
        raise RuntimeError(f"Could not read EQ coefficients for slot {slot}: {last_error}")

    def _write_coefficients(self, slot: int, blob: bytes) -> None:
        """Writes a slot's DSP coefficients and confirms them by reading them back."""
        resp = self.transport.exchange(build_write_coefficients_command(slot, blob), timeout_sec=6.0)
        parse_nvdm_write_ack(resp, KEY_COEFF_BASE + slot)
        time.sleep(0.3)
        if self.read_coefficients(slot) != blob:
            raise RuntimeError(f"EQ coefficients for slot {slot} did not verify after writing")

    def _reload_preset(self, preset_idx: int) -> None:
        """Selects a preset, moving off it first so the DSP loads the new coefficients."""
        if self.get_preset()["index"] == preset_idx:
            other = 7 + (preset_idx - 7 + 1) % 4
            self.transport.write_race_packet(build_select_preset_command(other))
            time.sleep(0.15)
            self.transport.poll_input_report()

        self.transport.write_race_packet(build_select_preset_command(preset_idx))
        time.sleep(0.15)
        self.transport.poll_input_report()

        active = self.get_preset()["index"]
        if active != preset_idx:
            raise RuntimeError(f"Preset change verification failed: expected {preset_idx}, got {active}")

    def write_custom_eq(self, slot: int, bands: List[Dict[str, Any]], activate: bool = True,
                        coefficients: Optional[bytes] = None) -> Dict[str, Any]:
        """
        Saves a 10-band custom EQ to a slot (0..3): the DSP coefficients that shape the sound
        (NVDM key 0xE42C + slot) and the slider record the UI reads back (0xEF00 + slot).
        Takes a pre-write backup snapshot, restores the coefficients if the save fails, and
        optionally activates the custom preset so the DSP loads the new curve.
        coefficients writes a saved record as is (restoring a backup) instead of building one from bands.
        """
        if not (0 <= slot <= 3):
            raise ValueError(f"Custom EQ slot must be 0..3 (representing Presets 1..4), got {slot}")

        # Build first, so that invalid bands are refused before the device is touched
        blob = build_coefficient_blob(bands) if coefficients is None else coefficients
        validate_coefficient_blob(blob)
        ui_cmd = build_write_ui_eq_command(slot, bands)

        # 1. Snapshot previous state
        current = self.read_custom_eq(slot)
        previous_blob = None if self.transport.dry_run else self.read_coefficients(slot)
        if previous_blob is not None:
            validate_coefficient_blob(previous_blob)
        backup_path = create_backup(
            f"write_custom_eq_slot_{slot+1}",
            {
                "previous_eq": current,
                "previous_coefficients_hex": previous_blob.hex() if previous_blob else None,
                "target_bands": bands,
            },
        )

        if self.transport.dry_run:
            self.transport.write_race_packet(build_write_coefficients_command(slot, blob))
            self.transport.write_race_packet(ui_cmd)
        else:
            # 2. Write the DSP curve, then the sliders, undoing the curve if either step fails
            try:
                self._write_coefficients(slot, blob)
                parse_nvdm_write_ack(self.transport.exchange(ui_cmd, timeout_sec=3.0), KEY_UI_BASE + slot)
            except Exception:
                self._write_coefficients(slot, previous_blob)
                raise

            if activate:
                self._reload_preset(7 + slot)

        return {
            "success": True,
            "slot": slot,
            "preset_num": slot + 1,
            "backup_file": backup_path,
            "dry_run": self.transport.dry_run,
        }

    def dump_all(self) -> Dict[str, Any]:
        """Dumps all headset status and all 4 custom EQ profiles as a single JSON export."""
        status = self.get_status()
        custom_eqs = {}
        for s in range(4):
            try:
                custom_eqs[f"custom_slot_{s + 1}"] = self.read_custom_eq(s)
            except Exception as e:
                custom_eqs[f"custom_slot_{s + 1}"] = {"error": str(e)}

        return {
            "status": status,
            "custom_eq_profiles": custom_eqs,
        }

    # --------------------------------------------------------------------------
    # Settings Writes (With Pre-Write Backup & Verification)
    # --------------------------------------------------------------------------

    def set_preset(self, target: Union[int, str]) -> Dict[str, Any]:
        """
        Switches active preset (1..10 or preset name).
        Takes a pre-write backup snapshot before sending the write.
        """
        # Resolve target index
        if isinstance(target, str) and target.strip().isdigit():
            target = int(target)

        if isinstance(target, str):
            target_clean = target.strip().lower()
            matched_idx = None
            for idx, name in enumerate(PRESET_NAMES, 1):
                if target_clean == name.lower() or target_clean in name.lower():
                    matched_idx = idx
                    break
            if matched_idx is None:
                raise ValueError(f"Unknown preset name '{target}'. Valid names: {PRESET_NAMES}")
            preset_idx = matched_idx
        else:
            preset_idx = int(target)
            if not (1 <= preset_idx <= 10):
                raise ValueError(f"Preset index must be 1..10, got {preset_idx}")

        # 1. Take snapshot of current state
        current_preset = self.get_preset()
        backup_path = create_backup("set_preset", {"previous_preset": current_preset, "target": preset_idx})

        # 2. Build and transmit write command
        cmd = build_select_preset_command(preset_idx)
        self.transport.write_race_packet(cmd)

        if self.transport.dry_run:
            return {
                "success": True,
                "preset": {"index": preset_idx, "name": PRESET_NAMES[preset_idx - 1]},
                "backup_file": backup_path,
                "dry_run": True,
            }

        # Allow DSP brief settling time to reload preset and drain write ACK
        time.sleep(0.06)
        self.transport.poll_input_report()

        # 3. Read back to verify
        new_preset = self.get_preset()
        if new_preset["index"] != preset_idx:
            raise RuntimeError(f"Preset change verification failed: expected {preset_idx}, got {new_preset['index']}")

        return {
            "success": True,
            "preset": new_preset,
            "backup_file": backup_path,
            "dry_run": False,
        }

    def set_sidetone(self, enabled: Optional[bool] = None, level: Optional[int] = None) -> Dict[str, Any]:
        """
        Updates sidetone enable state or volume level.
        Takes a pre-write backup snapshot before applying.
        """
        current = self.get_sidetone()
        backup_path = create_backup("set_sidetone", {"previous_sidetone": current})

        if enabled is not None:
            cmd_toggle = build_write_control_command(SUB_SIDETONE_ON, 1 if enabled else 0)
            self.transport.write_race_packet(cmd_toggle)

        if level is not None:
            cmd_level = build_write_control_command(SUB_SIDETONE_LEVEL, int(level))
            self.transport.write_race_packet(cmd_level)

        if self.transport.dry_run:
            return {"success": True, "sidetone": {"enabled": enabled, "level": level}, "backup_file": backup_path}

        updated = self.get_sidetone()
        return {"success": True, "sidetone": updated, "backup_file": backup_path}

    def set_chat_mix(self, value: int) -> Dict[str, Any]:
        """
        Updates Game/Chat balance (0..20, 10 = 50/50 center).
        """
        if not (0 <= value <= 20):
            raise ValueError(f"Chat mix value must be 0..20, got {value}")

        current = self.get_chat_mix()
        backup_path = create_backup("set_chat_mix", {"previous_chat_mix": current, "target": value})

        cmd = build_write_control_command(SUB_CHAT_MIX, value)
        self.transport.write_race_packet(cmd)

        if self.transport.dry_run:
            return {"success": True, "chat_mix": value, "backup_file": backup_path}

        updated = self.get_chat_mix()
        return {"success": True, "chat_mix": updated, "backup_file": backup_path}

    # --------------------------------------------------------------------------
    # Fast Low-Latency Control Writes (Interactive TUI Slider Mode)
    # --------------------------------------------------------------------------

    def set_sidetone_fast(self, enabled: Optional[bool] = None, level: Optional[int] = None):
        """Low-latency hardware write for interactive TUI sidetone adjustments."""
        if enabled is not None:
            self.transport.write_control_fast(SUB_SIDETONE_ON, 1 if enabled else 0)
        if level is not None:
            lvl = max(0, min(31, int(level)))
            self.transport.write_control_fast(SUB_SIDETONE_LEVEL, lvl)

    def set_chat_mix_fast(self, value: int):
        """Low-latency hardware write for interactive TUI Game/Chat slider."""
        val = max(0, min(20, int(value)))
        self.transport.write_control_fast(SUB_CHAT_MIX, val)

    def set_noise_reduction_fast(self, code: int):
        """Low-latency hardware write for interactive TUI AI noise reduction mode."""
        c = max(0, min(2, int(code)))
        self.transport.write_control_fast(SUB_NOISE_REDUCTION, c)
