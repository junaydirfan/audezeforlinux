#!/usr/bin/env python3
"""
maxwell-ctl: Linux CLI control tool for Audeze Maxwell 2 headset and USB dongle.
Supports device status, preset switching, custom 10-band EQ import/export,
sidetone, chat mix, noise reduction, state backups, and interactive dashboard.
"""

import sys
import os
import json
import argparse
from typing import Optional

from maxwell2.transport import Transport, DeviceNotFoundError, DevicePermissionError, list_maxwell_devices
from maxwell2.client import (
    MaxwellClient,
    describe_battery,
    LINK_OK,
    LINK_DONGLE_SILENT,
    LINK_HEADSET_SILENT,
    LINK_USB_SILENT,
)
from maxwell2.protocol import PRESET_NAMES
from maxwell2.backup import list_backups, load_backup

# Rich UI integration
try:
    from maxwell2.ui import (
        print_rich_status,
        render_eq_spectrum,
        print_rich_preset_success,
        create_console,
        RICH_AVAILABLE,
    )
except ImportError:
    RICH_AVAILABLE = False


def format_plain_status(status: dict) -> str:
    lines = []
    # Fields that didn't answer hold placeholders: show them as unknown, never as readings
    unread = set(status.get("unreadable") or [])
    unknown = "Unknown (no reply)"
    lines.append("=" * 60)
    lines.append(f"  AUDEZE {status.get('model', 'MAXWELL').upper()} - DEVICE STATUS")
    lines.append("=" * 60)

    preset = status.get("preset", {})
    if "preset" in unread:
        lines.append(f"  Active Preset      : {unknown}")
    else:
        p_name = preset.get("name", "Unknown")
        p_idx = preset.get("index", "?")
        p_custom = " (Custom Slot " + str(preset.get("slot") + 1) + ")" if preset.get("is_custom") else ""
        lines.append(f"  Active Preset      : [{p_idx}] {p_name}{p_custom}")

    lines.append(f"  Battery Level      : {describe_battery(status)}")

    fw = status.get("firmware", {}).get("firmware", "Unknown")
    lines.append(f"  Firmware Version   : {unknown if 'firmware' in unread else fw}")

    mute = status.get("mic_muted")
    mute_str = "MUTED" if mute is True else ("UNMUTED" if mute is False else unknown)
    lines.append(f"  Hardware Mic Switch: {unknown if 'mic_muted' in unread else mute_str}")

    st = status.get("sidetone", {})
    if "sidetone" in unread:
        lines.append(f"  Sidetone           : {unknown}")
    else:
        st_state = "ON" if st.get("enabled") else "OFF"
        lines.append(f"  Sidetone           : {st_state} (Level {st.get('level', 0)}/{st.get('max_level', 31)})")

    cm = status.get("chat_mix", {})
    if "chat_mix" in unread:
        lines.append(f"  Game / Chat Mix    : {unknown}")
    else:
        lines.append(f"  Game / Chat Mix    : Game {cm.get('game_pct', 50)}% | Chat {cm.get('chat_pct', 50)}%")

    nr = status.get("noise_reduction", {}).get("name", "Unknown")
    lines.append(f"  AI Noise Reduction : {unknown if 'noise_reduction' in unread else nr}")
    lines.append("=" * 60)
    return "\n".join(lines)


def silent_advice(status: dict) -> str:
    """What to do when the headset didn't answer, from the link check and any reset already tried."""
    link = status.get("link")
    recovery = status.get("recovery") or {}
    action = recovery.get("action")
    head = "[!] No response from the headset: nothing below is a reading.\n    "
    if link == LINK_DONGLE_SILENT:
        if action == "reset":
            return head + ("The dongle stopped answering and resetting it didn't help. Unplug it, wait 5 seconds\n"
                           "    and plug it back in.")
        if action == "no_permission":
            return head + ("The dongle stopped answering (Maxwell dongles can get stuck until they're replugged).\n"
                           "    Replug it, or run 'audezeforlinux setup-udev' once so the app can reset it for you.")
        return head + "The dongle stopped answering: unplug it, wait 5 seconds and plug it back in."
    if link == LINK_HEADSET_SILENT:
        return head + ("The dongle answers, but the headset doesn't. Check that it is switched on and linked to\n"
                       "    the dongle. If it is, run 'audezeforlinux reset-dongle' or replug the dongle.")
    if link == LINK_USB_SILENT:
        return head + "The headset's USB-C connection doesn't answer: replug the cable or try another port."
    return head + ("Check that it is powered on and linked to the dongle. If it is, unplug the dongle,\n"
                   "    wait 5 seconds and plug it back in: Maxwell dongles can get stuck answering\n"
                   "    nothing until they're replugged. Run 'audezeforlinux doctor' for a full check.")


def format_reset_result(res: dict) -> str:
    """Outcome of 'reset-dongle' in plain words."""
    action, link = res["action"], res.get("link_after", res["link"])
    if action == "none":
        if res["link"] == LINK_OK:
            return "[+] The dongle and headset answer normally: no reset needed."
        return "[-] Nothing to reset: this isn't a dongle."
    if action == "no_permission":
        return f"[-] {res['detail']}"
    if action == "failed":
        return f"[-] Reset failed: {res['detail']}"
    if res["recovered"]:
        return "[+] Dongle reset: the headset answers again."
    if link == LINK_HEADSET_SILENT:
        return "[!] Dongle reset and answering, but the headset doesn't: check that it is on and linked."
    return "[-] The dongle still doesn't answer after the reset: unplug it, wait 5 seconds and plug it back in."


def format_plain_eq(eq_data: dict) -> str:
    lines = []
    slot = eq_data.get("slot", 0)
    lines.append("=" * 60)
    lines.append(f"  CUSTOM EQ PROFILE (Preset {slot + 1} / Slot {slot})")
    lines.append("=" * 60)
    lines.append(f"  {'Band':<6} | {'Frequency':<12} | {'Gain (dB)':<12} | {'Width (Hz)':<10}")
    lines.append("  " + "-" * 46)

    for idx, band in enumerate(eq_data.get("bands", []), 1):
        freq = band.get("frequency_hz", 0)
        freq_str = f"{freq:.0f} Hz" if freq < 1000 else f"{freq/1000:.1f} kHz"
        gain = band.get("gain_db", 0.0)
        gain_str = f"{gain:+.1f} dB"
        width = band.get("q", freq / 2)  # the record's "q" field is the bandwidth in Hz (f/2), not the filter Q
        lines.append(f"  {idx:<6} | {freq_str:<12} | {gain_str:<12} | {width:<10.1f}")

    lines.append("=" * 60)
    return "\n".join(lines)


def main():
    prog_name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "audezeforlinux"
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="audezeforlinux: Safe Linux control tool for Audeze Maxwell 2 headset and USB dongle. "
                    "Without a command it opens the dashboard ('afl' is the short name, 'db' short for dashboard).",
    )
    parser.add_argument("--device", help="Direct path to /dev/hidraw node (auto-detected by default)")
    parser.add_argument("--dry-run", action="store_true", help="Simulate commands and print bytes without sending")
    parser.add_argument("--json", action="store_true", help="Format CLI output as JSON")
    parser.add_argument("--plain", action="store_true", help="Disable rich terminal colors and formatting")

    # No command opens the dashboard (in a terminal), the thing people run most
    subparsers = parser.add_subparsers(dest="command")

    # 1. status
    subparsers.add_parser("status", help="Read headset status (battery, preset, mic, controls)")

    # 2. dashboard / interactive
    subparsers.add_parser("dashboard", aliases=["db"], help="Open live interactive keyboard-controlled dashboard "
                                                            "(also: db, or no command at all)")
    subparsers.add_parser("interactive", help="Alias for dashboard")

    # 3. eq
    eq_parser = subparsers.add_parser("eq", help="Equalizer controls")
    eq_sub = eq_parser.add_subparsers(dest="eq_action", required=True)

    # eq preset <name_or_number>
    eq_preset = eq_sub.add_parser("preset", help="Select active preset")
    eq_preset.add_argument("name", help="Preset name or index (1..10, e.g. 'Audeze', 'Bass Boost', '1', '7')")

    # eq list
    eq_sub.add_parser("list", help="List all available preset names")

    # eq custom <slot> [--file profile.json] [--export out.json]
    eq_custom = eq_sub.add_parser("custom", help="View, import, or export custom 10-band EQ")
    eq_custom.add_argument("slot", type=int, choices=[1, 2, 3, 4], help="Custom preset slot number (1..4)")
    eq_custom.add_argument("--file", help="JSON profile, or a backup file ('backup list') to undo a save, to write to the slot")
    eq_custom.add_argument("--export", help="Save the slot's current EQ profile to a JSON file")

    # 4. sidetone
    st_parser = subparsers.add_parser("sidetone", help="Control sidetone")
    st_parser.add_argument("value", help="Level (0..31), 'on', or 'off'")

    # 5. chatmix
    cm_parser = subparsers.add_parser("chatmix", help="Adjust Game/Chat balance (0..100 percent Chat)")
    cm_parser.add_argument("value", type=int, help="Chat percentage (0 = 100 percent Game, 50 = 50/50, 100 = 100 percent Chat)")

    # 6. dump
    dump_parser = subparsers.add_parser("dump", help="Dump complete state and all 4 custom EQ slots as JSON")
    dump_parser.add_argument("--out", help="Save dump to specified JSON file")

    # 7. backup
    bk_parser = subparsers.add_parser("backup", help="Manage automated pre-write configuration backups")
    bk_sub = bk_parser.add_subparsers(dest="backup_action", required=True)
    bk_sub.add_parser("list", help="List all available backups")
    bk_show = bk_sub.add_parser("show", help="Display details of a backup file")
    bk_show.add_argument("file", help="Filename or path of backup")

    # 8. firmware
    fw_parser = subparsers.add_parser("firmware", help="Firmware diagnostics, parity verification, and package inspection")
    fw_sub = fw_parser.add_subparsers(dest="firmware_action")
    fw_sub.add_parser("status", help="Read dual dongle & headset firmware status, parity, and safety readiness")
    fw_check = fw_sub.add_parser("check", help="Check official firmware catalog and changelog against installed version")
    fw_check.add_argument("--package", "-p", default=None, help="Optional path to a .bin package to verify against installed version")
    fw_check.add_argument("--offline", action="store_true", help="Don't contact Audeze's update server; use the local catalog only")
    fw_inspect = fw_sub.add_parser("inspect", help="Offline inspection and validation of a firmware .bin package")
    fw_inspect.add_argument("file", help="Path to firmware .bin file to inspect")
    fw_unpack = fw_sub.add_parser("unpack", help="Decompress and extract firmware partitions to directory")
    fw_unpack.add_argument("file", help="Path to firmware .bin file to unpack")
    fw_flash = fw_sub.add_parser(
        "flash",
        help="Update dongle or headset firmware from an official .bin package (simulated unless --confirm-risk)",
        description="Without --confirm-risk this only simulates the update. A live update erases the device's "
                    "separate firmware staging area, writes the package there, reads every page back, has the "
                    "device check it, then commits; the device reboots and installs it. Nothing is installed "
                    "before the commit, so a run that stops earlier leaves the current firmware in place.",
    )
    fw_flash.add_argument("file", help="Path to firmware .bin file to flash")
    fw_flash.add_argument("--target", choices=["dongle", "headset"], default="dongle", help="Target node")
    fw_flash.add_argument("--confirm-risk", action="store_true", help="Write to real hardware (otherwise the update is simulated)")
    fw_flash.add_argument("--experimental", action="store_true",
                          help="Allow live updates of Maxwell 2 chips whose update commands are confirmed but a complete "
                               "update has not been verified yet")
    fw_flash.add_argument("--stage-only", action="store_true",
                          help="Write and verify the package in the staging area, then stop without committing: "
                               "nothing is installed")
    fw_flash.add_argument("--pages-per-write", type=int, choices=[1, 2, 3], default=1,
                          help="256-byte pages per write request (default 1; more is faster if the device accepts it)")
    fw_flash.add_argument("--dry-run", action="store_true", help="Simulate FOTA flash without transmitting live hardware writes")
    fw_flash.add_argument("--allow-downgrade", action="store_true", help="Permit flashing a package older than the installed firmware")

    # 9. system utilities (doctor, setup-udev, install-system)
    subparsers.add_parser("doctor", help="Run comprehensive Linux audio environment and permissions diagnostics")
    subparsers.add_parser("setup-udev", help="Install /etc/udev/rules.d rules for non-root hardware access")
    subparsers.add_parser("reset-dongle", help="Reset a dongle that stopped answering (like replugging it; audio "
                                               "drops for a second)")
    subparsers.add_parser("install-system", help="Install desktop application entry and user PATH symlink to ~/.local/bin")

    args = parser.parse_args()
    if args.command is None:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.print_help()
            sys.exit(2)
        args.command = "dashboard"

    # Handle system tools (doctor, setup-udev, install-system)
    if args.command == "doctor":
        from maxwell2.system import run_doctor, format_doctor_report
        report = run_doctor()
        if getattr(args, "json", False):
            print(json.dumps(report, indent=2))
        else:
            print(format_doctor_report(report))
        return

    if args.dry_run and args.command in ("setup-udev", "install-system"):
        print(f"[DRY-RUN] '{args.command}' installs files; nothing was changed.")
        return

    if args.command == "setup-udev":
        from maxwell2.system import setup_udev
        ok, msg = setup_udev()
        print(msg)
        return

    if args.command == "install-system":
        from maxwell2.system import install_desktop_integration
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        ok, msg = install_desktop_integration(repo_dir)
        print(msg)
        return

    # Handle offline commands first (backups, eq list, firmware inspect/unpack/check)
    if args.command == "eq" and args.eq_action == "list":
        if args.json:
            print(json.dumps([{"index": i, "name": n} for i, n in enumerate(PRESET_NAMES, 1)], indent=2))
        else:
            print("\nAvailable Onboard Presets:")
            for idx, name in enumerate(PRESET_NAMES, 1):
                custom_tag = " [Custom Slot " + str(idx - 6) + "]" if idx >= 7 else ""
                print(f"  {idx:2d}. {name}{custom_tag}")
            print()
        return

    if args.command == "backup":
        if args.backup_action == "list":
            backups = list_backups()
            if args.json:
                print(json.dumps(backups, indent=2))
            else:
                if not backups:
                    print("No backups found in ~/.config/maxwell2/backups/.")
                else:
                    print(f"\nAvailable Backups ({len(backups)}):")
                    for b in backups:
                        print(f"  - {b['filename']} (Action: {b['action']}, Time: {b['timestamp']})")
                    print()
            return
        elif args.backup_action == "show":
            data = load_backup(args.file)
            print(json.dumps(data, indent=2))
            return

    if args.command == "firmware":
        if args.firmware_action == "inspect":
            from maxwell2.firmware import FirmwarePackage, format_firmware_inspect_plain
            pkg = FirmwarePackage(args.file)
            pkg.verify_partitions()
            info = pkg.to_dict()
            if args.json:
                print(json.dumps(info, indent=2))
            else:
                print(format_firmware_inspect_plain(info))
            return

        elif args.firmware_action == "unpack":
            from maxwell2.firmware import FirmwarePackage
            pkg = FirmwarePackage(args.file)
            out_files = pkg.unpack_to_directory(args.out)
            print(f"[+] Decompressed and extracted {len(out_files)} partitions to {args.out}:")
            for f in out_files:
                print(f"  - {f} ({os.path.getsize(f)} bytes)")
            return

        elif args.firmware_action == "check":
            from maxwell2.firmware import (check_available_updates, format_firmware_check_plain,
                                           parse_version_tuple, track_from_pid)
            # A failed read stays "Unknown": assuming a version would report "up to date" for no reason.
            current_ver, track, nodes = "Unknown", None, {}
            try:
                transport = Transport(hidraw_path=args.device, dry_run=args.dry_run)
                with transport:
                    fw = MaxwellClient(transport).get_firmware()
                    # Over USB-C the "dongle" query reaches the headset itself, so only a dongle has two nodes.
                    nodes = {n: fw.get(n, "Unknown") for n in (("dongle", "headset") if transport.is_dongle else ("headset",))}
                    track = track_from_pid(transport.product_id)
            except Exception:
                pass
            known = [v for v in nodes.values() if v != "Unknown"]
            if known:
                # The older node decides whether an update is due.
                current_ver = min(known, key=parse_version_tuple)
            res = check_available_updates(current_ver, package_path=args.package,
                                          online=not args.offline, track=track)
            if len(nodes) > 1:
                res["installed_nodes"] = nodes
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(format_firmware_check_plain(res))
            return

        elif args.firmware_action == "flash":
            from maxwell2.firmware import FirmwarePackage, FotaEngine, FotaSafetyError, FotaTransferError
            from maxwell2.transport import DeviceBusyError
            pkg = FirmwarePackage(args.file)
            is_dry = args.dry_run or not args.confirm_risk
            phase_names = {"erase": "Erasing staging area", "write": "Writing", "verify": "Reading back",
                           "install": "Installing"}
            shown = {"phase": None}

            def progress(p):
                if p["phase"] != shown["phase"]:
                    if shown["phase"] is not None:
                        sys.stdout.write("\n")
                    shown["phase"] = p["phase"]
                label = phase_names.get(p["phase"], p["phase"])
                if p["phase"] == "erase":
                    sys.stdout.write(f"\r    {label}... {'done' if p['done'] else '(can take a minute)'}  ")
                elif p["phase"] == "install":
                    seen = p.get("reported_version") or "Unknown"
                    state = "rebooting / installing" if seen == "Unknown" else f"reports {seen}"
                    sys.stdout.write(f"\r    Installing   {p['elapsed_sec']:5.0f}s: {state}. Do NOT unplug or power off.  ")
                else:
                    pct = p["percent"]
                    bar = "█" * (pct // 4) + "░" * (25 - pct // 4)
                    sys.stdout.write(f"\r    {label:<12} [{bar}] {pct:3d}% ({p['done']}/{p['total']} pages) "
                                     f"{p['speed_kb_s']} KB/s, ETA {p['eta_sec']}s  ")
                sys.stdout.flush()

            try:
                transport = Transport(hidraw_path=args.device, dry_run=is_dry)
                with transport:
                    client = MaxwellClient(transport)
                    engine = FotaEngine(
                        pkg, target=args.target, client=client, dry_run=is_dry, allow_downgrade=args.allow_downgrade,
                        experimental=args.experimental, stage_only=args.stage_only,
                        pages_per_write=args.pages_per_write,
                    )

                    # Run every safety check before asking for confirmation.
                    pre = engine.preflight_check()

                    if not is_dry:
                        part = pre["fota_partition"]
                        print("⚠ WARNING: You are about to write to physical hardware.")
                        print(f"           {args.target.upper()}: {pre['installed_version']} -> {pkg.version_string}")
                        print(f"           Staging area 0x{part['address']:08X} (+0x{part['length']:X}) will be erased "
                              f"and {pre['total_pages']} pages written to it.")
                        if args.stage_only:
                            print("           STAGE ONLY: the update stops before the commit, so nothing is installed.")
                        else:
                            print("           Do NOT unplug the USB cable or power off the headset until it finishes.")
                        if pre["experimental"]:
                            print("⚠ EXPERIMENTAL: a complete update of this chip has not been verified yet.")
                        word = "CONFIRM"
                        if pre["is_downgrade"]:
                            print("⚠ This is a DOWNGRADE to an older firmware version.")
                            word = "DOWNGRADE"
                        try:
                            confirm = input(f"Type '{word}' to proceed: ").strip()
                        except (KeyboardInterrupt, EOFError):
                            confirm = ""
                        if confirm != word:
                            print("\n[-] Flash aborted by user. Nothing was written.")
                            return

                    mode = "DRY RUN" if is_dry else ("LIVE, STAGE ONLY" if args.stage_only else "LIVE HARDWARE")
                    print(f"[*] Starting firmware update ({mode}):")
                    print(f"    File: {pkg.filename} (Version: {pkg.version_string})")
                    print(f"    Target: {args.target.upper()} • {engine.total_pages} pages of 256 bytes")

                    res = engine.execute(progress_callback=progress)
            except FotaTransferError as e:
                print(f"\n✖ {e}")
                sys.exit(3)
            except FotaSafetyError as e:
                print(f"[-] Flash refused: {e}")
                sys.exit(1)
            except KeyboardInterrupt:
                print("\n[-] Flash aborted by user before the update started. Nothing was written.")
                sys.exit(1)
            except (DeviceNotFoundError, DevicePermissionError, DeviceBusyError) as e:
                print(f"[-] {e}")
                sys.exit(1)

            print(f"\n✔ Finished in {res['duration_sec']}s ({res['chunks_sent']} pages "
                  f"{'simulated' if is_dry else 'written'}).")
            if res.get("backup_file"):
                print(f"  Settings saved beforehand to {res['backup_file']} ('backup show' to view).")
            if is_dry:
                print("  Note: Dry-run simulation completed. No hardware flash bytes were modified.")
            elif res["staged_only"]:
                print(f"  ✔ Staged and verified: all {res['pages_verified']} pages read back identical and the device "
                      "accepted the package.")
                print(f"  Not committed, so nothing was installed: the {args.target} is still on {res['previous_version']}.")
            elif res["verification"] == "confirmed":
                print(f"  ✔ {args.target.capitalize()} now reports {res['reported_version']}.")
                if res.get("eq_restored"):
                    slots = ", ".join(str(s) for s in res["eq_restored"])
                    print(f"  ✔ The update reset custom EQ slot(s) {slots}; restored them from the pre-update snapshot.")
                for err in res.get("eq_restore_errors") or []:
                    print(f"  ✖ Could not restore {err}. The saved curves are in the backup above "
                          "('eq custom <slot> --file' can write one back).")
            elif res["verification"] == "still_staged":
                print(f"  ✖ The {args.target} answers, but the package is still in its staging area, so it hasn't "
                      "been installed yet. Leave it connected and powered for a few minutes, then run "
                      "'firmware status'.")
                sys.exit(4)
            elif res["verification"] == "no_reboot_seen":
                print(f"  ✖ Could not confirm the update: the {args.target} reports {res['reported_version']}, the same "
                      "version as before, but it was never seen rebooting, so the install isn't proven. "
                      "Power-cycle it and run 'firmware status'.")
                sys.exit(4)
            else:
                print(f"  ✖ Could not confirm the update: {args.target} reports {res['reported_version']} "
                      f"(expected {pkg.version_string}). Run 'firmware status' once the device has reconnected.")
                sys.exit(4)
            return

    # Initialize transport and client
    device = args.device
    if args.command == "reset-dongle" and device is None:
        # The headset's own USB-C node is preferred elsewhere; this command is about the dongle
        dongles = [d for d in list_maxwell_devices() if d["is_dongle"]]
        if not dongles:
            print("[-] No Audeze dongle found.")
            sys.exit(1)
        device = dongles[0]["path"]
    try:
        transport = Transport(hidraw_path=device, dry_run=args.dry_run)
        with transport:
            client = MaxwellClient(transport)

            if args.command in ("dashboard", "db", "interactive"):
                from maxwell2.interactive import run_interactive_dashboard
                run_interactive_dashboard(client)
                return

            if args.command == "reset-dongle":
                res = client.recover_stuck_dongle(force=True)
                if args.json:
                    print(json.dumps(res, indent=2))
                else:
                    print(format_reset_result(res))
                if not (res["recovered"] or res["action"] == "none" and res["link"] == LINK_OK):
                    sys.exit(1)
                return

            if args.command == "status":
                status = client.get_status()
                recovery = status.get("recovery") or {}
                if recovery.get("action") == "reset" and recovery.get("recovered"):
                    print("[+] The dongle had stopped answering, so it was reset (like a replug).", file=sys.stderr)
                if not status["device_responding"]:
                    print(silent_advice(status), file=sys.stderr)
                elif status.get("unreadable"):
                    print(f"[!] No reply for: {', '.join(status['unreadable'])} (shown as Unknown).", file=sys.stderr)
                if args.json:
                    print(json.dumps(status, indent=2))
                elif RICH_AVAILABLE and not args.plain and sys.stdout.isatty():
                    print_rich_status(status)
                else:
                    print(format_plain_status(status))

            elif args.command == "eq" and args.eq_action == "preset":
                res = client.set_preset(args.name)
                if args.json:
                    print(json.dumps(res, indent=2))
                elif RICH_AVAILABLE and not args.plain and sys.stdout.isatty():
                    print_rich_preset_success(res["preset"], res["backup_file"], res.get("dry_run"))
                else:
                    p = res["preset"]
                    dry = " [DRY-RUN]" if res.get("dry_run") else ""
                    print(f"[+] Preset switched successfully to: [{p['index']}] {p['name']}{dry}")
                    print(f"    Backup saved to: {res['backup_file']}")

            elif args.command == "eq" and args.eq_action == "custom":
                slot_idx = args.slot - 1  # 0..3
                if args.file:
                    profile = load_backup(args.file)
                    saved = profile.get("state", {})
                    coefficients = None
                    if "previous_eq" in saved:  # a pre-save backup: put back the exact curve it replaced
                        profile = saved["previous_eq"]
                        if saved.get("previous_coefficients_hex"):
                            coefficients = bytes.fromhex(saved["previous_coefficients_hex"])
                    res = client.write_custom_eq(slot_idx, profile["bands"], coefficients=coefficients)
                    dry = " [DRY-RUN]" if res.get("dry_run") else ""
                    print(f"[+] Saved and activated Custom Preset {args.slot}{dry}")
                    print(f"    Backup saved to: {res['backup_file']}")
                    return

                eq_data = client.read_custom_eq(slot_idx)

                if args.export:
                    with open(args.export, "w", encoding="utf-8") as f:
                        json.dump(eq_data, f, indent=2)
                    print(f"[+] Exported Custom Preset {args.slot} to {args.export}")
                elif args.json:
                    print(json.dumps(eq_data, indent=2))
                elif RICH_AVAILABLE and not args.plain and sys.stdout.isatty():
                    console = create_console()
                    console.print()
                    console.print(render_eq_spectrum(eq_data.get("bands", [])))
                    console.print()
                else:
                    print(format_plain_eq(eq_data))

            elif args.command == "sidetone":
                val_str = args.value.strip().lower()
                if val_str in ("on", "enable", "true"):
                    res = client.set_sidetone(enabled=True)
                    print("[+] Sidetone enabled.")
                elif val_str in ("off", "disable", "false"):
                    res = client.set_sidetone(enabled=False)
                    print("[+] Sidetone disabled.")
                else:
                    try:
                        lvl = int(val_str)
                        res = client.set_sidetone(level=lvl)
                        print(f"[+] Sidetone level set to {lvl}.")
                    except ValueError:
                        print(f"[-] Invalid sidetone value '{args.value}'. Use 'on', 'off', or a number.")
                        sys.exit(1)

            elif args.command == "chatmix":
                raw_val = int((args.value / 100.0) * 20)
                raw_val = max(0, min(20, raw_val))
                res = client.set_chat_mix(raw_val)
                print(f"[+] Game/Chat mix adjusted to {args.value}% Chat (Raw: {raw_val}/20).")

            elif args.command == "dump":
                full_dump = client.dump_all()
                if args.out:
                    with open(args.out, "w", encoding="utf-8") as f:
                        json.dump(full_dump, f, indent=2)
                    print(f"[+] Complete configuration dumped to {args.out}")
                else:
                    print(json.dumps(full_dump, indent=2))

            elif args.command == "firmware":
                from maxwell2.firmware import get_firmware_diagnostics, format_firmware_status_plain
                diag = get_firmware_diagnostics(client)
                if args.json:
                    print(json.dumps(diag, indent=2))
                else:
                    print(format_firmware_status_plain(diag))

    except DeviceNotFoundError as e:
        print(f"[-] {e}")
        sys.exit(1)
    except DevicePermissionError as e:
        print(f"[-] {e}")
        sys.exit(2)
    except Exception as e:
        print(f"[-] Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
