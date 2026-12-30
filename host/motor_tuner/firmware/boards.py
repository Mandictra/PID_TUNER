"""
PID Tuner — supported boards and how each one is flashed.

Every board runs the same PID_TEST firmware, built once per board family (see firmware/platformio.ini).
The wiring is not compiled in: the app sends it over serial after the upload (see wiring.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Upload methods
ESPTOOL = "esptool"          # ESP32: USB cable, auto-reset into the ROM bootloader
AVRDUDE = "avrdude"          # AVR with a serial bootloader (Uno, Nano, Mega): USB cable
AVR109 = "avr109"            # ATmega32u4 (Leonardo, Micro): 1200-baud touch, bootloader on a new COM port
STM32_SERIAL = "stm32_serial"  # STM32 ROM bootloader on USART1 (PA9/PA10) through a USB-serial adapter
STM32_DFU = "stm32_dfu"      # STM32 ROM bootloader on USB (Black Pill): USB cable, dfu-util
STLINK = "stlink"            # ST-Link programmer (SWD), OpenOCD
NUCLEO_MSD = "nucleo_msd"    # Nucleo: copy the .bin to the NODE_xxx drive of the on-board ST-Link

METHOD_LABELS = {
    ESPTOOL: "USB cable",
    AVRDUDE: "USB cable",
    AVR109: "USB cable",
    STM32_SERIAL: "USB-serial adapter (BOOT0 jumper)",
    STM32_DFU: "USB cable (DFU mode)",
    STLINK: "ST-Link programmer",
    NUCLEO_MSD: "USB cable (on-board ST-Link drive)",
}

METHOD_NEEDS_PORT = {ESPTOOL: True, AVRDUDE: True, AVR109: True, STM32_SERIAL: True,
                     STM32_DFU: False, STLINK: False, NUCLEO_MSD: False}

METHOD_HELP = {
    ESPTOOL: "Plug the board in with a USB data cable and pick its COM port. If the upload cannot "
             "connect, hold the BOOT button while it starts.",
    AVRDUDE: "Plug the board in with a USB cable and pick its COM port.",
    AVR109: "Plug the board in with a USB cable and pick its COM port. The board restarts into its "
            "bootloader, which appears on a new COM port for a few seconds; the app finds it.",
    STM32_SERIAL: "Connect a USB-serial adapter (3.3 V): adapter TX → PA10, adapter RX → PA9, GND → GND. "
                  "Set the BOOT0 jumper to 1, press RESET, then Upload. Afterwards set BOOT0 back to 0 and "
                  "press RESET. The board then talks over its own USB port and over the adapter.",
    STM32_DFU: "Plug the board in by USB. Hold BOOT0, tap NRST, release BOOT0: the board is now in DFU "
               "mode. The first time on a PC, Windows needs the WinUSB driver for 'STM32 BOOTLOADER' "
               "(drivers folder, needs administrator rights once).",
    STLINK: "Connect the ST-Link: SWDIO, SWCLK, GND (and 3.3 V if the board is not powered). Needs the "
            "ST-Link USB driver on this PC (drivers folder, administrator rights once).",
    NUCLEO_MSD: "Plug the Nucleo in by USB. It shows up as a drive called NODE_…; the app copies the "
                "firmware onto it. No driver needed.",
}


@dataclass(frozen=True)
class Board:
    id: str
    label: str
    family: str                  # "esp32" | "avr" | "stm32"
    binary: str                  # file in firmware_bin/
    methods: tuple[str, ...]     # first = recommended
    max_motors: int
    # esptool
    esp_chip: str = ""
    # avrdude
    avr_mcu: str = ""
    avr_programmer: str = ""
    avr_baud: int = 115200
    # openocd
    ocd_target: str = ""
    pin_hint: str = ""
    example: tuple = field(default_factory=tuple)   # example wiring, one tuple per motor (see wiring.py)


_ESP_HINT = ("Pins are GPIO numbers. Any output GPIO can do PWM, any GPIO can count an encoder. "
             "Avoid strapping / flash pins (0, 2, 6–12, 15) for motors; 34–39 are input only (encoders "
             "need external pull-ups there).")
_UNO_HINT = ("PWM pins: 3 5 6 9 10 11. Encoder A: 2 or 3 are best (hardware interrupts); any other pin works "
             "through pin-change interrupts. Analog pins can be written A0–A5. Pins 0/1 are the USB serial.")
_MEGA_HINT = ("PWM pins: 2–13, 44–46. Encoder interrupt pins: 2 3 18 19 20 21, pin-change: 10–15, 50–53, "
              "A8–A15. Pins 0/1 are the USB serial.")
_32U4_HINT = ("PWM pins: 3 5 6 9 10 11 13. Encoder interrupt pins: 0 1 2 3 7, pin-change: 8 9 10 11 14 15 16.")
_STM_HINT = ("Type pins as PA8, PB6, … PWM needs a timer pin (e.g. PA8–PA11, PB6–PB9, PA0–PA3). Any pin can "
             "count an encoder, but the encoder pins must all have different numbers (PA3 and PB3 clash). "
             "{extra}")

_EX_ESP = (("in1pwm_in2dir", "25", "26", "-", "32", "33"), ("in1pwm_in2dir", "27", "14", "-", "18", "19"))
_EX_UNO = (("en_in1_in2", "5", "7", "8", "2", "4"), ("en_in1_in2", "6", "9", "10", "3", "11"))
_EX_MEGA = (("en_in1_in2", "5", "22", "23", "2", "24"), ("en_in1_in2", "6", "25", "26", "3", "27"),
            ("en_in1_in2", "7", "28", "29", "18", "30"), ("en_in1_in2", "8", "31", "32", "19", "33"))
_EX_STM = (("in1pwm_in2dir", "PA8", "PB12", "-", "PB6", "PB7"),
           ("in1pwm_in2dir", "PA9", "PB13", "-", "PB8", "PB9"))
_EX_STM_USB = (("in1pwm_in2dir", "PA8", "PB12", "-", "PB6", "PB7"),
               ("in1pwm_in2dir", "PA0", "PB13", "-", "PB4", "PB5"))

BOARDS: tuple[Board, ...] = (
    # ESP32
    Board("esp32", "ESP32 (DevKit, WROOM / WROVER, NodeMCU-32S)", "esp32", "esp32.bin", (ESPTOOL,), 8,
          esp_chip="esp32", pin_hint=_ESP_HINT, example=_EX_ESP),
    Board("esp32s3", "ESP32-S3 DevKitC (UART / COM port)", "esp32", "esp32s3.bin", (ESPTOOL,), 8,
          esp_chip="esp32s3", pin_hint=_ESP_HINT.replace("0, 2, 6–12, 15", "0, 3, 19, 20, 26–37, 45, 46")
          .replace("; 34–39 are input only (encoders need external pull-ups there).", "."),
          example=(("in1pwm_in2dir", "4", "5", "-", "6", "7"), ("in1pwm_in2dir", "15", "16", "-", "17", "18"))),
    Board("esp32s3_usb", "ESP32-S3, native USB port (DevKitC 'USB' port, S3 SuperMini, XIAO S3, N16R8 boards)",
          "esp32", "esp32s3_usb.bin", (ESPTOOL,), 8, esp_chip="esp32s3",
          pin_hint=_ESP_HINT.replace("0, 2, 6–12, 15", "0, 3, 19, 20 (USB), 26–37, 45, 46")
          .replace("; 34–39 are input only (encoders need external pull-ups there).", "."),
          example=(("in1pwm_in2dir", "4", "5", "-", "6", "7"), ("in1pwm_in2dir", "15", "16", "-", "17", "18"))),
    Board("esp32c3_usb", "ESP32-C3 SuperMini / USB-only C3 boards", "esp32", "esp32c3_usb.bin", (ESPTOOL,), 6,
          esp_chip="esp32c3", pin_hint="Pins are GPIO numbers 0–10, 20, 21. Avoid 2, 8, 9 (strapping) "
          "and 18/19 (USB).", example=(("in1pwm_in2dir", "0", "1", "-", "3", "4"),
                                         ("in1pwm_in2dir", "5", "6", "-", "7", "10"))),
    Board("esp32c3_uart", "ESP32-C3 DevKitM-1 / DevKitC-02 (USB-serial chip)", "esp32", "esp32c3_uart.bin",
          (ESPTOOL,), 6, esp_chip="esp32c3", pin_hint="Pins are GPIO numbers 0–10, 18–21. Avoid 2, 8, 9 "
          "(strapping) and 20/21 (serial).", example=(("in1pwm_in2dir", "0", "1", "-", "3", "4"),
                                                       ("in1pwm_in2dir", "5", "6", "-", "7", "10"))),
    # AVR
    Board("uno", "Arduino Uno (R3, clones with CH340)", "avr", "atmega328p.hex", (AVRDUDE,), 4,
          avr_mcu="atmega328p", avr_programmer="arduino", avr_baud=115200, pin_hint=_UNO_HINT, example=_EX_UNO),
    Board("nano", "Arduino Nano (ATmega328P)", "avr", "atmega328p.hex", (AVRDUDE,), 4,
          avr_mcu="atmega328p", avr_programmer="arduino", avr_baud=115200, pin_hint=_UNO_HINT, example=_EX_UNO),
    Board("nano_old", "Arduino Nano, old bootloader (most cheap clones)", "avr", "atmega328p.hex", (AVRDUDE,), 4,
          avr_mcu="atmega328p", avr_programmer="arduino", avr_baud=57600, pin_hint=_UNO_HINT, example=_EX_UNO),
    Board("promini", "Arduino Pro Mini 5 V / 16 MHz (FTDI adapter with DTR)", "avr", "atmega328p.hex", (AVRDUDE,), 4,
          avr_mcu="atmega328p", avr_programmer="arduino", avr_baud=57600, pin_hint=_UNO_HINT, example=_EX_UNO),
    Board("mega", "Arduino Mega 2560", "avr", "mega2560.hex", (AVRDUDE,), 8,
          avr_mcu="atmega2560", avr_programmer="wiring", avr_baud=115200, pin_hint=_MEGA_HINT, example=_EX_MEGA),
    Board("leonardo", "Arduino Leonardo / Micro / Pro Micro 5 V", "avr", "atmega32u4.hex", (AVR109,), 4,
          avr_mcu="atmega32u4", avr_programmer="avr109", avr_baud=57600, pin_hint=_32U4_HINT,
          example=(("en_in1_in2", "5", "4", "6", "2", "8"), ("en_in1_in2", "9", "10", "16", "3", "14"))),
)

# STM32: firmware support exists (firmware/platformio.ini) but the boards are not offered yet; planned for a
# later release. Add STM32_BOARDS to BOARDS and build them with tools/build_firmware.py to enable.
STM32_BOARDS: tuple[Board, ...] = (
    Board("bluepill", "STM32 Blue Pill (STM32F103C8 / C6, CKS32 clones)", "stm32", "bluepill_f103c8.bin",
          (STM32_SERIAL, STLINK), 8, ocd_target="stm32f1x",
          pin_hint=_STM_HINT.format(extra="PA9/PA10 are the serial port, PA11/PA12 the USB port."),
          example=(("in1pwm_in2dir", "PA8", "PB12", "-", "PB6", "PB7"),
                   ("in1pwm_in2dir", "PA0", "PB13", "-", "PB8", "PB9"))),
    Board("blackpill_f401", "STM32 Black Pill F401 (STM32F401CC)", "stm32", "blackpill_f401cc.bin",
          (STM32_DFU, STM32_SERIAL, STLINK), 8, ocd_target="stm32f4x",
          pin_hint=_STM_HINT.format(extra="PA9/PA10 serial, PA11/PA12 USB."), example=_EX_STM_USB),
    Board("blackpill_f411", "STM32 Black Pill F411 (STM32F411CE)", "stm32", "blackpill_f411ce.bin",
          (STM32_DFU, STM32_SERIAL, STLINK), 8, ocd_target="stm32f4x",
          pin_hint=_STM_HINT.format(extra="PA9/PA10 serial, PA11/PA12 USB."), example=_EX_STM_USB),
    Board("nucleo_f103rb", "STM32 Nucleo-F103RB", "stm32", "nucleo_f103rb.bin", (NUCLEO_MSD, STLINK), 8,
          ocd_target="stm32f1x", pin_hint=_STM_HINT.format(extra="PA2/PA3 are the ST-Link serial port."),
          example=_EX_STM),
    Board("nucleo_f401re", "STM32 Nucleo-F401RE", "stm32", "nucleo_f401re.bin", (NUCLEO_MSD, STLINK), 8,
          ocd_target="stm32f4x", pin_hint=_STM_HINT.format(extra="PA2/PA3 are the ST-Link serial port."),
          example=_EX_STM),
    Board("nucleo_f411re", "STM32 Nucleo-F411RE", "stm32", "nucleo_f411re.bin", (NUCLEO_MSD, STLINK), 8,
          ocd_target="stm32f4x", pin_hint=_STM_HINT.format(extra="PA2/PA3 are the ST-Link serial port."),
          example=_EX_STM),
    Board("nucleo_f446re", "STM32 Nucleo-F446RE", "stm32", "nucleo_f446re.bin", (NUCLEO_MSD, STLINK), 8,
          ocd_target="stm32f4x", pin_hint=_STM_HINT.format(extra="PA2/PA3 are the ST-Link serial port."),
          example=_EX_STM),
)

FAMILY_LABELS = {"esp32": "ESP32", "avr": "Arduino (AVR)", "stm32": "STM32"}

ALL_BOARDS = BOARDS + STM32_BOARDS

# firmware 'board=' value (BOARD_VARIANT in platformio.ini) -> binary it was built from
VARIANT_BINARY = {
    "esp32": "esp32.bin", "esp32s3": None, "esp32c3": None,   # two builds each: matched by chip
    "atmega328p": "atmega328p.hex", "mega2560": "mega2560.hex", "atmega32u4": "atmega32u4.hex",
    "bluepill_f103c8": "bluepill_f103c8.bin", "blackpill_f401cc": "blackpill_f401cc.bin",
    "blackpill_f411ce": "blackpill_f411ce.bin", "nucleo_f103rb": "nucleo_f103rb.bin",
    "nucleo_f401re": "nucleo_f401re.bin", "nucleo_f411re": "nucleo_f411re.bin",
    "nucleo_f446re": "nucleo_f446re.bin",
}


def get_board(board_id: str) -> Board | None:
    return next((b for b in BOARDS if b.id == board_id), None)


def boards_for_variant(variant: str) -> list[Board]:
    """Boards that run the binary reported by a connected board ('board=' in #INFO)."""
    if variant in ("esp32c3", "esp32s3"):
        return [b for b in BOARDS if b.esp_chip == variant]
    binary = VARIANT_BINARY.get(variant)
    return [b for b in BOARDS if b.binary == binary]


# USB vendor / product IDs -> a guess at what is plugged in (only used to sort the port list)
USB_HINTS = {
    (0x2341, None): "Arduino", (0x2A03, None): "Arduino", (0x1A86, None): "CH340 USB-serial",
    (0x10C4, 0xEA60): "CP210x USB-serial", (0x0403, None): "FTDI USB-serial", (0x303A, None): "ESP32 native USB",
    (0x0483, 0x5740): "STM32 USB serial", (0x0483, 0x374B): "ST-Link (Nucleo)", (0x0483, 0x3752): "ST-Link (Nucleo)",
    (0x0483, 0x374E): "ST-Link (Nucleo)", (0x2341, 0x8036): "Arduino Leonardo", (0x2341, 0x8037): "Arduino Micro",
    (0x1B4F, None): "SparkFun Pro Micro",
}


def usb_hint(vid: int | None, pid: int | None) -> str:
    if vid is None:
        return ""
    return USB_HINTS.get((vid, pid)) or USB_HINTS.get((vid, None)) or ""
