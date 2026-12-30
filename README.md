# PID Tuner — Motor PID Tuning Dashboard

Desktop dashboard (PySide6 + pyqtgraph) for tuning the speed PI(D) loops of DC motors with
encoders. It uploads its own test firmware to your board (ESP32 series or Arduino), you tell it
the wiring, and it identifies each motor, computes gains, verifies them on the real motor and
saves them as `tuned_gains.json` (plus C header / Arduino / STM32 / ROS exports).

It ships as a **portable Windows app**: unzip, run `PIDTuner.exe`, no installs (it also runs from a
flash drive). It has a built-in simulator, so everything below also works without hardware.

---

## What it does

| Area | Details |
|------|---------|
| **Live view** | RPM of every motor + target at the firmware rate (20 Hz), hover readout, pan/zoom, pause, CSV / PNG export |
| **Manual tuning** | Per motor, separate forward / reverse gain sets: Kp, Ki, Kd, FF, Offset (slider + exact value), sent on release / Enter |
| **Setpoint** | Closed-loop target for one motor or all, quick presets, Stop |
| **Autotune** | Open-loop steps → FOPDT least-squares fit (K, dead-band, τ, L) → extra low-speed steps → PI tuning → closed-loop verification → automatic detuning on overshoot/ripple → feed-forward speed-up trials |
| **Tuning rules** | Ms-target (default Ms 1.4, computed for the sampled 50 ms loop), SIMC (per motor or shared τc), IMC/λ, AMIGO, Cohen–Coon. Gain/phase/delay margins and Ms predicted from the model |
| **Verification** | Step test (rise 90 %, overshoot, settle, ripple, steady error) and a speed sweep of all motors forward + reverse, flagging spread between wheels |
| **Gains files** | `tuned_gains.json` + C header on every save; import JSON; export to C header, Arduino, STM32 HAL, MicroPython, ROS 2 YAML |
| **Reports** | HTML + PDF + ZIP (all export formats, telemetry CSV, session JSON) with identification plots, tuning table, step plots and sweep table |
| **Firmware upload** | Prebuilt PID_TEST firmware for ESP32-series and Arduino boards built into the app: pick the board, pick the port, Upload (esptool and avrdude bundled) |
| **Motor wiring** | Driver type (IN1/IN2, PWM+DIR, two PWM, EN+IN1+IN2), pins, encoder pins, direction and CPR per motor, sent over serial and stored in the board's EEPROM; the board checks PWM / interrupt capability of every pin |
| **Safety** | Space / Esc = emergency stop (all targets 0, aborts any test), confirmation before tests that spin motors, safety state in the status bar |

---

## Quick start

### Portable app (end users)

1. Unzip `PIDTuner-2.0.0-win64-portable.zip` anywhere (or onto a flash drive) and run `PIDTuner.exe`.
2. Plug the board in. **Board › Upload Firmware** (`Ctrl+U`): pick the board and its COM port, press *Upload firmware*.
3. **Board › Motor Wiring** (`Ctrl+Shift+W`): for each motor pick the driver and type the pins, press *Write to board*.
4. Lift the wheels and tune. `Ctrl+S` saves `data\tuned_gains.json` next to the exe.

Settings, gains, the robot profile and reports stay in the `data\` folder of the app, so nothing is
written to the laptop. (An empty `installed.txt` next to the exe switches to per-user settings.)

### From source (developers)

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e .[dev]

pid-tuner --sim                   # simulated 4-motor robot
pid-tuner --port COM5             # real board running PID_TEST
```

Without installing: `cd host && python -m motor_tuner --sim`.

Command-line options (they are remembered for the next start):

| Option | Meaning |
|--------|---------|
| `--sim` / `--sim-speed N` | simulated motors, optionally N× faster than real time (≤ 10 recommended) |
| `--port`, `--baud` | serial port and baud rate (default 115200) |
| `--profile file.yaml` | robot profile: motor names and CPR |
| `--theme auto\|light\|dark` | colour theme (auto follows the OS) |
| `--no-connect` | start without connecting |

Everything is also in **Connection › Settings** (`Ctrl+,`).

### Building the portable app

```bash
python -m venv .venv-fw && .venv-fw\Scripts\pip install platformio     # firmware toolchain, once
.venv\Scripts\pip install pyinstaller esptool
.venv\Scripts\python tools\build_portable.py --firmware --tools
```

* `tools/build_firmware.py` builds `firmware/` for every board with PlatformIO (toolchains in `.pio-core/`)
  and writes the binaries to `firmware_bin/`.
* `tools/fetch_flash_tools.py` collects avrdude into `flash_tools/` (`--stm32` adds the STM32 tools for the later STM32 release).
* `tools/build_portable.py` runs PyInstaller and produces `dist/PIDTuner/` and `dist/PIDTuner-<version>-win64-portable.zip`.

### `.env` (optional, source checkout)

Read from the current directory or `host/` the first time; afterwards the values in Settings win.

```bash
SERIAL_PORT=COM5
BAUD_RATE=115200
GAINS_FILE=tuned_gains.json
GAINS_HEADER=                      # default: next to the JSON file
AUTOLOAD_GAINS=1
```

---

## Using the dashboard

1. **Connect.** The dashboard connects at start-up (F5 reconnects) and pushes the current gains
   to the board.
2. **Choose a motor** in *Motors* (or *All motors*). The gain editor shows that motor's
   forward or reverse set (*Fwd / Rev*).
3. **Tune by hand.** Set a target in *Setpoint*, press *Run* and adjust the gains while watching
   the live plot.
4. **Autotune** (`Ctrl+T`), with the wheels lifted. Results appear in the log, in the
   *Step response* view and in the KPI tiles. Gains are saved automatically (configurable).
5. **Verify** with *Step test* (`Ctrl+R`) and *Speed sweep* (`Ctrl+Shift+R`).
6. **Deploy.** Save gains (`Ctrl+S`, writes `tuned_gains.json` + C header) or *File › Export Gains*,
   and use them in your robot firmware.
7. **Report.** Use `Ctrl+E`.

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `Space` / `Esc` | **Emergency stop** |
| `Ctrl+T` / `Ctrl+R` / `Ctrl+Shift+R` | Autotune / step test / speed sweep |
| `Ctrl+S` / `Ctrl+O` | Save gains / import gains |
| `Ctrl+E` | Export report |
| `Ctrl+L` | Load robot profile (or drop a `.yaml` / gains `.json` on the window) |
| `Ctrl+Shift+L` | Robot setup: drive type, number of motors, names, channel order |
| `Ctrl+Shift+E` | Encoder CPR: measure by turning the wheels, or calculate from the datasheet |
| `F5` | Connect / reconnect |
| `Ctrl+,` | Settings |
| `P` | Pause / resume live plot |
| `F`, `Home`, `Ctrl+0`, double-click, **Fit graph** button | Jump back to the traces after panning / zooming (live and step-response views, also while paused) |
| `Ctrl+1` / `Ctrl+2` | Live / step response view |
| `Ctrl+J` | Show / hide activity log |
| `Ctrl+Shift+S` | Save plot snapshot |
| `Ctrl+K` | Command palette (every menu command) |
| `F1` | Shortcut list |

---

## Firmware (PID_TEST)

`firmware/src/PID_TEST.cpp` is one speed-loop test firmware for every supported board. The app carries a
prebuilt binary per board family, so users never compile anything. **Nothing robot-specific is compiled
in**: after the upload the app sends the wiring over serial and the board keeps it in EEPROM / flash.

| Family | Boards | Upload |
|--------|--------|--------|
| ESP32 | ESP32 DevKit / WROOM; ESP32-S3 (UART port, or native USB port: DevKitC "USB", S3 SuperMini, XIAO S3); ESP32-C3 (SuperMini or DevKitM) | USB cable (esptool) |
| Arduino AVR | Uno, Nano (new and old bootloader), Pro Mini 5 V, Mega 2560, Leonardo / Micro / Pro Micro | USB cable (avrdude) |

**STM32** (Blue Pill, Black Pill, Nucleo) is planned for a later release. The firmware source and the
uploader already contain the STM32 code, but those boards are not built, bundled or offered in the app yet.

ESP32-S3 and ESP32-C3 firmware answers on both USB sockets (the USB-serial chip's UART and the chip's own
USB), so boards with two sockets work through either one.
Encoders are counted with interrupts on every board (AVR: hardware INT pins first, otherwise pin-change
interrupts). Motors per board: 4 on ATmega328P / 32u4, 6 on ESP32-C3, 8 otherwise.

**Motor drivers** (per motor):

| Driver | Pins | Typical modules |
|--------|------|-----------------|
| IN1 = PWM, IN2 = direction | 2 | 2-pin H-bridges (the v1 behaviour) |
| PWM + DIR | 2 | Cytron MD10C / MDD10A |
| Two PWM inputs | 2 (both PWM) | DRV8833, L9110S, MX1508, BTS7960 (RPWM/LPWM) |
| EN + IN1 + IN2 | 3 (EN = PWM) | L298N, L293D, TB6612FNG |

Pins are typed as printed on the board: `25`, `A3`, `PA8`. Before saving, the board checks that every
PWM pin can do PWM, every encoder pin can interrupt, and no pin is used twice; problems come back as
`#ERR` lines and are shown in the dialog.

**Tuning commands** (unchanged from v1) are `<cmd><motor><value>`, with motor `1`…`N` or `A` for all:

| Cmd | Meaning |
|-----|---------|
| `T` | target rpm (closed loop) |
| `P I D F B` | forward Kp, Ki, Kd, feed-forward, dead-band offset |
| `p i d f b` | the same for the reverse set |
| `M` | open-loop PWM (used by autotune identification) |

**Configuration commands** start with `#`: `#?` (board info and stored wiring), `#N <n>`,
`#G <sample_ms> <rpm_limit>`, `#M<i> <name> <driver> <p1> <p2> <p3> <encA> <encB> <dir> <x2|x4> <cpr>`,
`#C` (check), `#W` (save and run), `#X` (forget). Replies: `#OK`, `#SAVED`, `#ERR …`, `#INFO …`.

Telemetry, every sample period: `Target:30.00 FL:29.80 FR:30.10 RL:29.90 RR:30.00`. A board without
wiring sends `#INFO … cfg=none` every 2 s instead, and the app offers to open Motor Wiring.

The v1 single-board firmware is kept in `firmware/legacy/` for reference.

---

## Robot setup and profiles

**File › Robot Setup…** (`Ctrl+Shift+L`, or *Setup…* in the Motors panel) defines the robot:

- **Drive type.** *Differential* asks for the number of motors per side: 1 gives LEFT, RIGHT; 2 gives
  FL, FR, RL, RR; and so on. *Custom* takes any count from 1 to 8.
- **Channel table.** Row *n* is motor *n* on the board (commands `T1`, `P1` …). Type the names in
  your wiring order (e.g. FL, FR, RR, RL), or use *Move up / Move down*, and set the encoder CPR and
  PWM range per motor.
- **Apply** switches the dashboard to that robot, and it is loaded again at the next start.
  **Save as profile…** writes a YAML file you can share or keep in version control.

### Encoder CPR

**Run › Encoder CPR…** (`Ctrl+Shift+E`, or *Measure / calculate…* in Robot Setup) finds each
encoder's counts per wheel revolution:

- **Measure (turn by hand).** Lift the robot, press *Start* (motors stop, counts reset), turn each
  wheel exactly *N* turns, then press *Stop*. PID_TEST sends rpm, not raw counts, so the
  counts are recovered exactly from each rpm sample using the CPR the board was given in Motor Wiring.
- **From datasheet.** Encoder PPR × counted edges (x4 / x2 / x1) × gear ratio, e.g. 11 × 4 × 17 = 748.

*Use these values* writes the CPR into the robot profile. Then press *Write to board* in
**Board › Motor Wiring** so the board converts with the new CPR, and retune.

Profiles are YAML files. Examples are in `profiles/`: `quad_4wd` (four-wheel skid steer) and
`rover_diff` (two-wheel rover). Load one with `Ctrl+L`, by dropping it on the window, or with `--profile`.

```yaml
robot_name: "MyBot"
firmware: "pid_test_v1"
drive: "differential"          # or "custom"
motors:                        # list order = firmware channel order
  - { id: "1", name: "FL", cpr: 748, driver: "h_bridge", pwm_max: 255 }
  - { id: "2", name: "FR", cpr: 748, driver: "h_bridge", pwm_max: 255 }
  - { id: "3", name: "RR", cpr: 748, driver: "h_bridge", pwm_max: 255 }
  - { id: "4", name: "RL", cpr: 748, driver: "h_bridge", pwm_max: 255 }
```

The robot profile also stores the board and the wiring of every motor (`board:` and per-motor `wiring:`).

Settings are stored in `data\settings.ini` of the portable app, or per user in a source checkout. To use
another file (tests), set `PID_TUNER_SETTINGS=C:\path\pid_tuner.ini`.

---

## Reports

**File › Export Report** (`Ctrl+E`) writes to the chosen folder:

| File | Contents |
|------|----------|
| `pid_report_<robot>_<id>.html` | Self-contained report (plots embedded) |
| `pid_report_<robot>_<id>.pdf` | Print version. Uses WeasyPrint if installed (`pip install .[pdf]`, needs GTK on Windows), otherwise headless Microsoft Edge / Google Chrome |
| `pid_report_<robot>_<id>_artifacts.zip` | All gain export formats, `telemetry.csv`, session JSON |
| `pid_report_<robot>_<id>_session.json` | Raw run data |

To regenerate a report from a saved session, run `pid-tuner-report session.json -o out/`.

---

## Project layout

```
host/motor_tuner/
  main.py, __main__.py   entry point / CLI
  main_window.py         window, menus, wiring
  config.py, paths.py    settings (QSettings, portable data folder), app folders
  dialogs.py             settings, robot setup, command palette, shortcuts, sweep results
  encoder_dialog.py      encoder CPR: hand-turn measurement, datasheet calculator
  firmware/              board catalog, uploader (esptool / avrdude; STM32 tools for later),
                         runtime wiring protocol, Board & firmware dialog
  procedures.py          autotune / step test / speed sweep (background thread)
  math/                  FOPDT fit, tuning rules, encoder maths
  transport/             serial (PID_TEST), simulator, Qt bridge
  widgets/, styles/      sidebar cards, plots, theme
  export/                gain file formats, HTML/PDF/ZIP report + templates
  profiles/loader.py     robot profile YAML
firmware/                PID_TEST source + platformio.ini (one env per board family)
firmware_bin/            prebuilt binaries bundled with the app (tools/build_firmware.py)
flash_tools/             bundled upload tools (tools/fetch_flash_tools.py; not in git)
packaging/, tools/       PyInstaller spec, build scripts
tests/                   unit tests (pytest)
profiles/                example robot profiles
docs/manual/             user manual (LaTeX source, figures, PDF)
```

---

## Tests

```bash
pip install -e .[dev]
pytest
```

---

## Safety checklist

- Lift the wheels before autotune or a speed sweep.
- Check that Space stops the motors.
- Verify the encoder direction: a positive target must give positive rpm.
- Keep the firmware's target clamp and PWM limit appropriate for the motors.

MIT License · SIMC tuning: Skogestad (2003) · Relay autotune: Åström & Hägglund (1984)
