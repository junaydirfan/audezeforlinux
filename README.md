<h1 align="center">Audeze for Linux</h1>

<p align="center">
  <a href="https://github.com/junaydirfan/audezeforlinux/actions/workflows/codeql.yml"><img alt="CodeQL Security Scan" src="https://img.shields.io/github/actions/workflow/status/junaydirfan/audezeforlinux/codeql.yml?branch=master&label=CodeQL%20Scan&style=flat-square&logo=github&logoColor=white"></a>
  <a href="https://python.org"><img alt="Python 3.8+" src="https://img.shields.io/badge/Python-3.8+-3776AB?style=flat-square&logo=python&logoColor=white"></a>
  <a href="https://pipewire.org"><img alt="PipeWire & WirePlumber" src="https://img.shields.io/badge/Audio-PipeWire%20%7C%20WirePlumber-brightgreen?style=flat-square"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue?style=flat-square"></a>
</p>

<p align="center"><strong>The definitive native Linux companion and studio control suite for Audeze Maxwell 2 & 1 gaming headsets.</strong></p>

<!-- Hero Demo Video or Animated GIF:
     Replace the link below with your uploaded GitHub release asset or demo video URL:
     Example: https://github.com/junaydirfan/audezeforlinux/assets/.../dashboard_demo.mp4 -->

<p align="center">
  <a href="#interactive-live-studio-dashboard"><img src="docs/assets/db.png" alt="Audeze for Linux Studio Dashboard" width="850"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#show-dont-tell-studio-features">Studio Features</a> ·
  <a href="#supported-hardware">Supported Hardware</a> ·
  <a href="#firmware-diagnostics--safety-suite">Firmware Suite</a> ·
  <a href="#distro-compatibility--system-doctor">Distro Doctor</a> ·
  <a href="#documentation">Documentation</a>
</p>

---

**Audeze for Linux** (`audezeforlinux`) gives Linux gamers, audiophiles, and sound engineers native hardware-level control over their **Audeze Maxwell 2** headsets, with the original **Maxwell** expected to work through the same protocol (not yet confirmed on Linux by us). Built with zero external dependencies in pure Python, it operates out-of-the-box on **Arch Linux, CachyOS, Fedora, Ubuntu, Debian, openSUSE, and Steam Deck**.

No proprietary Windows or macOS companion apps required. Configure custom 10-band graphic EQ curves, switch factory presets, fine-tune sidetone and Game/Chat balance, inspect firmware releases, and verify hardware safety directly from a high-performance terminal UI or command line.

---

## Show, Don't Tell: Studio Features

Every feature is designed around safe, low-latency communication over Linux `hidraw` USB endpoints.

### Interactive Live Studio Dashboard (TUI)
A unified 4-tab keyboard and mouse-driven terminal studio. Monitor real-time battery status, live mic mute switch, dongle firmware, and toggle all 10 onboard presets and hardware sliders in real-time.

**Keybindings:** `Tab` switch views · `↑`/`↓` row cursor · `←`/`→` adjust sliders · `Enter` toggle · `v` theme

**Themes:** `v` cycles *studio* (default), *terminal*, *ocean*, *amber*, *forest* and *rose*, and the dashboard remembers your choice. On a transparent or light terminal, use *terminal*: it draws in your terminal's own colors and uses no faint text.

<p align="center">
  <img src="docs/assets/db.png" width="800" alt="Controls Studio Preview">
</p>

### Horizontal 10-Band Graphic Equalizer
A true DAW-style horizontal graphic EQ (32 Hz to 16 kHz). Tune in precision ±0.5 dB steps (-12.0 dB to +12.0 dB), cycle pre-tuned audiophile targets (*Harman Target*, *FPS Footsteps*, *Bass Boost*, *V-Shape*, *Vocal Clarity*), and write custom curves directly to headset hardware NVDM memory.

Curves use the same record format as Audeze's own app, but with wider filters, so neighbouring sliders add up to what they show. The same sliders therefore sound stronger here than in Audeze's Windows app. Boosts raise those bands above flat, so very large boosts can distort on loud tracks; cut other bands instead if they do. Slots saved before this change keep their old curve until you re-save them (`[s]` in EQ Studio).

**Keybindings:** `←`/`→` select frequency · `↑`/`↓` gain dB · `1`–`4` custom slots · `s` save to hardware

<p align="center">
  <img src="docs/assets/eq.png" width="800" alt="Graphic EQ Studio Preview">
</p>

### Firmware Diagnostics & Pre-Flight Flasher
Live dual-node telemetry monitoring Dongle & Headset version parity, battery safety reserve (>= 50%), and transport routes. Browse the complete official Maxwell 2 changelog (`v1.0.5.9.1` to `v1.0.2.49`) with keyboard scrolling, and inspect and verify official firmware packages, including the separate **Maxwell 2 ANC** firmware track.

> **Firmware flashing is dry-run only for now.** Maxwell 2 firmware targets the Airoha AB1565_ULL2 (dongle) and AB1585 (headset) chips. The FOTA transfer hasn't been verified against the official updater on any chip, so live flashing is refused until USB captures confirm it. When it is enabled, flashing will fail closed: it refuses unless the version, firmware track, route and battery can all be read, asks for extra confirmation on downgrades, and reads the version back afterwards. Regular and ANC Maxwell 2 firmware use the same chips but are not interchangeable: the tool refuses to flash or recommend firmware from the wrong track.

**Keybindings:** `↑`/`↓` scroll changelog · `r` refresh telemetry

<p align="center">
  <img src="docs/assets/fw.png" width="800" alt="Firmware Studio Preview">
</p>

### Automated Pre-Write Backups & Dry-Run Safety
Before any hardware change (preset, EQ curve, sidetone, chat mix) is transmitted to hardware memory, a timestamped snapshot is saved to `~/.config/maxwell2/backups/`. Every command supports `--dry-run` to inspect exact hex report packets without hardware writes.

**Run:** `./audezeforlinux backup list` · `./audezeforlinux --dry-run status`

<p align="center">
  <img src="docs/assets/backup.png" width="800" alt="Backups Preview">
</p>

---


## Quick Start

`audezeforlinux` has **zero external package dependencies** (uses only the Python standard library) and requires no compilation.

### 1. Automated Setup (1 Step)
Run the automated configuration to grant your normal user account non-root access to the headset and install the application shortcut:

```bash
# Clone the repository
git clone https://github.com/junaydirfan/audezeforlinux.git
cd audezeforlinux

# 1. Install udev rules for non-root hardware access (auto-prompts sudo & reloads udev)
./audezeforlinux setup-udev

# 2. Install desktop launcher and user PATH symlinks (~/.local/bin/audezeforlinux, and the short 'afl')
./audezeforlinux install-system

# 3. Verify your Linux audio environment and device permissions
./audezeforlinux doctor
```
*(Unplug and replug the USB dongle once after running `setup-udev`).*

**Arch Linux:** build the package instead. It installs `afl` system-wide along with the udev rule, so you can skip `setup-udev`. Run `afl install-system` only if you want a menu entry. (It isn't on the AUR yet, because AUR sign-ups are paused.)
```bash
git clone https://github.com/junaydirfan/audezeforlinux.git
cd audezeforlinux/packaging/aur && makepkg -si
```
Replug the dongle after installing.

### 2. Launch the Interactive Studio Dashboard
```bash
afl              # short for: audezeforlinux dashboard
afl db           # same thing
# or from the cloned directory:
./audezeforlinux dashboard
```
`afl` works for every command (`afl status`, `afl eq preset 3`, ...). `install-system` leaves it out if another program on your system is already called `afl`.

---

## Supported Hardware

| Headset / Dongle Model | USB VID:PID | Connection Interface | Status |
| :--------------------- | :---------: | :------------------: | :----: |
| **Maxwell 2 (Xbox Dongle)** | `3329:4B28` | Wireless 2.4 GHz Dongle | **Verified on hardware** (controls, battery, firmware update) |
| **Maxwell 2 (Xbox USB-C)** | `3329:4B2E` | Direct USB Audio / HID | **Verified on hardware** (controls, battery, firmware update) |
| **Maxwell 2 (PlayStation / PC Dongle)** | `3329:4B29` | Wireless 2.4 GHz Dongle | Same protocol; works for [HeadsetControl](https://github.com/Sapd/HeadsetControl) users, not yet confirmed here |
| **Maxwell 2 (PlayStation USB-C)** | `3329:4B2A` | Direct USB Audio / HID | Expected to work (product ID inferred) |
| **Maxwell 2 ANC (Xbox Dongle)** | `3329:4BA8` | Wireless 2.4 GHz Dongle | Detected (ID from [#3](https://github.com/junaydirfan/audezeforlinux/issues/3)); controls untested |
| **Maxwell 2 ANC (PlayStation Dongle)** | `3329:4BA9` | Wireless 2.4 GHz Dongle | Detected (ID from [#4](https://github.com/junaydirfan/audezeforlinux/issues/4); ANC inferred from the ID, not yet confirmed); controls untested |
| **Maxwell 2 ANC (Direct USB-C)** | Unknown | — | Device IDs needed ([open an issue](https://github.com/junaydirfan/audezeforlinux/issues) with your `lsusb` output) |
| **Maxwell 1 (Xbox Dongle)** | `3329:4B18` | Wireless 2.4 GHz Dongle | **Confirmed by a user** (`status` and dashboard). If it reads nothing, replug the dongle (see [Troubleshooting](#troubleshooting)) |
| **Maxwell 1 (PlayStation Dongle)** | `3329:4B19` | Wireless 2.4 GHz Dongle | Expected to work: same protocol as the Maxwell 1 Xbox dongle; please report |
| **Maxwell 1 (PlayStation USB-C)** | `3329:4B1A` | Direct USB Audio / HID | Expected to work: same protocol; please report |
| **Maxwell 1 (Xbox USB-C)** | `3329:4B1E` | Direct USB Audio / HID | Expected to work: same protocol; please report |

Firmware updates are verified only on the Maxwell 2 (Xbox) and need `--experimental`; Maxwell 1 packages are refused.

---

## Troubleshooting

### Nothing is read / everything shows "Unknown"

Run the doctor first. It sends a few **read-only** queries to the dongle and the headset and says which part isn't answering:

```bash
audezeforlinux doctor
```

| Doctor says | What it means | Fix |
| :---------- | :------------ | :-- |
| *Nothing answers, not even the dongle itself* | The dongle is stuck. Maxwell dongles (original and Maxwell 2) can get into a state where they keep playing audio and even apply setting changes, but answer every query with an empty report, until they're replugged. It tends to happen when the headset is switched on and the dongle re-connects to it. Also seen by HeadsetControl users ([#460](https://github.com/Sapd/HeadsetControl/issues/460), [#573](https://github.com/Sapd/HeadsetControl/issues/573)) | The app resets the dongle over USB by itself (audio drops for a second), once you've run `setup-udev` with this version. If that doesn't help, unplug the dongle, wait 5 seconds, plug it back in (straight into the PC if you use the short USB-C extension) |
| *The dongle answers, but the headset doesn't* | The headset is off, asleep, or not linked to the dongle | Switch it on; re-pair it if it stays silent. If it is on and linked, try `audezeforlinux reset-dongle` |
| *Permission denied* | No udev rule for your user | `audezeforlinux setup-udev`, then replug the device |
| *Other programs have this device open* | Another tool (HeadsetControl, a battery widget, Audeze HQ under Wine...) is polling the dongle and can take the replies | Close it and retry |
| *Udev Configuration: out of date* | The rule predates automatic dongle resets | Run `audezeforlinux setup-udev` again |

`status` and the dashboard check this themselves: when the headset doesn't answer, they find out whether the dongle itself is stuck and reset it once, instead of making you replug it. Each time that happens is logged to `~/.local/state/audezeforlinux/events.log`, and `doctor` shows the latest under *Recent Problems*. Please include it when you report a dongle that keeps getting stuck.

### Bazzite, Silverblue, SteamOS and other immutable systems

`/etc/udev/rules.d` is writable on these systems, so `setup-udev` works when run **on the host**. If you run audezeforlinux inside **distrobox** or **toolbox**, the rule it installs lands in the container and the host never sees it. `doctor` tells you when it's running inside a container. Install the rule on the host instead:

```bash
# on the host, from the repository folder
sudo cp udev/70-audeze-maxwell.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Then replug the dongle. audezeforlinux itself has no dependencies beyond Python 3.8+, so it can run directly on the host.

### Reporting a problem

Please include the output of `audezeforlinux --json doctor` and `lsusb | grep 3329` in your [issue](https://github.com/junaydirfan/audezeforlinux/issues). The doctor output contains device IDs, the replies to its queries and the names of programs that have the device open; nothing else.

---

## Command-Line Interface (CLI) Quick Reference

For scripting, shortcuts, and headless configurations, every feature is also accessible via standard CLI subcommands:

### 1. Real-time Status & Telemetry
```bash
# Rich terminal status table (Battery gauge, preset, mic switch, sidetone, balance)
audezeforlinux status

# Export raw machine-readable JSON status for scripts or polybar/waybar:
audezeforlinux status --json
```

### 2. Equalizer & Presets
```bash
# List all 10 onboard presets (6 factory + 4 custom hardware slots)
audezeforlinux eq list

# Switch active preset by name or index
audezeforlinux eq preset "Immersive"
audezeforlinux eq preset 3

# Read custom EQ curve from hardware Slot 1
audezeforlinux eq custom 1

# Export Slot 1, edit the gain_db values, then save and activate the curve
audezeforlinux eq custom 1 --export curve.json
audezeforlinux eq custom 1 --file curve.json

# Undo a save: write back the exact curve it replaced (file names from 'backup list')
audezeforlinux eq custom 1 --file backup_write_custom_eq_slot_1_<time>.json
```

### 3. Hardware Audio Controls
```bash
# Adjust Sidetone monitor (0 = Muted, 1..31 = Volume)
audezeforlinux sidetone level 21
audezeforlinux sidetone off
audezeforlinux sidetone on

# Balance Game and Chat audio (0 = 100% Game, 50 = 50/50 Balance, 100 = 100% Chat)
audezeforlinux chatmix 50
```

### 4. Firmware Diagnostics & Safety Suite
```bash
# Dual-node version parity verification and battery safety gate
audezeforlinux firmware status

# Check Audeze's live update manifest (falls back to the local catalog; --offline skips the network)
audezeforlinux firmware check

# Compare a downloaded package against the installed version (flags wrong-track ANC/regular packages)
audezeforlinux firmware check --package path/to/maxwell_firmware.bin

# Inspect an official .bin firmware package (chip id, firmware track, SHA-256 partition verification)
audezeforlinux firmware inspect path/to/maxwell_firmware.bin

# Simulate a firmware update (live flashing is refused for now; see docs/FIRMWARE.md)
audezeforlinux firmware flash path/to/maxwell_firmware.bin --target dongle --dry-run
```

### 5. Diagnostics & Automated Backups
```bash
# Run comprehensive Linux audio stack doctor
audezeforlinux doctor

# List pre-write configuration snapshots
audezeforlinux backup list

# Export complete headset configuration and all 4 custom EQ slots
audezeforlinux dump --out maxwell_backup.json
```

---

## Code Quality & Automated Security Scanning

To maintain production stability and security, `audezeforlinux` incorporates continuous automated code scanning:

1. **GitHub CodeQL (Static Analysis & Vulnerability Scanning)**:
   - Evaluated weekly and on every pull request via [.github/workflows/codeql.yml](.github/workflows/codeql.yml).
   - Scans Python code against OWASP vulnerabilities, CWE security risks, and unsafe buffer operations.
2. **Ruff & Python Typing**:
   - Zero-dependency architecture strictly validated across Python 3.8, 3.9, 3.10, 3.11, 3.12, and 3.13 via [.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## Safety-First Architecture

1. **Grounded in Official Hardware Truth**: No experimental or non-functional opcodes. Only genuine, verified Audeze Maxwell 2 features are implemented.
2. **Strict Packet Validation**: Outgoing packets are validated against strict length and range envelopes before transmission to `/dev/hidraw`.
3. **Automated Pre-Write Snapshots**: Modifying any hardware state triggers an automatic backup snapshot in `~/.config/maxwell2/backups/`.
4. **Dry-Run Mode**: Test commands with `--dry-run` to print exact hex reports without touching physical hardware.

---

## Documentation

- [docs/PROTOCOL.md](docs/PROTOCOL.md): Detailed breakdown of Airoha RACE protocol framing, opcode reference, and memory layouts.
- [docs/DEVICE.md](docs/DEVICE.md): USB interface tree, endpoint addresses, and report descriptor breakdown.
- [docs/FIRMWARE.md](docs/FIRMWARE.md): Firmware architecture, chip ids, regular vs ANC firmware tracks, container format, and the dual-bank safety model.
- [docs/CAPTURE_WORKFLOW.md](docs/CAPTURE_WORKFLOW.md): USB packet capture and isolation methodology.
- [docs/NOTES.md](docs/NOTES.md): Hardware discovery log and technical observations.

---

## License

This project is licensed under the [MIT License](LICENSE).
Copyright (c) 2026 Junayd Irfan and contributors.
