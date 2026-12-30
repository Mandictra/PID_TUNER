// =====================================================================
//  PID_TEST.cpp: speed-loop test firmware for the PID Tuner dashboard
//  One source for ESP32, AVR Arduino (Uno, Nano, Mega, Leonardo, ...) and STM32 (stm32duino).
//
//  Nothing in this file has to be edited for a robot: the PID Tuner app uploads a prebuilt binary
//  and then sends the wiring (motor driver type, pins, encoder pins, direction, CPR) over serial.
//  The board stores it in EEPROM / flash and uses it at every start.
// =====================================================================
#include <Arduino.h>
#include <EEPROM.h>
#if defined(ARDUINO_ARCH_AVR)
#include <PinChangeInterrupt.h>
#elif defined(ARDUINO_ARCH_ESP32)
#include "driver/gpio.h"
#endif

#define FW_NAME "PID_TEST"
#define FW_VERSION "2.0"

// ----- board identity / limits ---------------------------------------
#if defined(ARDUINO_ARCH_ESP32)
  #if defined(CONFIG_IDF_TARGET_ESP32S3)
    #define BOARD_ID "esp32s3"
  #elif defined(CONFIG_IDF_TARGET_ESP32C3)
    #define BOARD_ID "esp32c3"
  #elif defined(CONFIG_IDF_TARGET_ESP32S2)
    #define BOARD_ID "esp32s2"
  #else
    #define BOARD_ID "esp32"
  #endif
  #define MAX_MOTORS 8
  #define ISR_ATTR IRAM_ATTR
#elif defined(ARDUINO_ARCH_AVR)
  #if defined(__AVR_ATmega2560__) || defined(__AVR_ATmega1280__)
    #define BOARD_ID "mega"
    #define MAX_MOTORS 8
  #elif defined(__AVR_ATmega32U4__)
    #define BOARD_ID "atmega32u4"
    #define MAX_MOTORS 4
  #else
    #define BOARD_ID "atmega328"
    #define MAX_MOTORS 4
  #endif
  #define ISR_ATTR
#elif defined(ARDUINO_ARCH_STM32)
  #define BOARD_ID "stm32"
  #define MAX_MOTORS 8
  #define ISR_ATTR
#else
  #error "Unsupported board: ESP32, AVR or STM32 (stm32duino) only"
#endif

#ifndef BOARD_VARIANT
#define BOARD_VARIANT BOARD_ID   // set per build in platformio.ini, e.g. "uno", "bluepill"
#endif

const int PWM_MAX = 255;          // 8-bit PWM on every board
const uint32_t CFG_MAGIC = 0x50494432UL;  // "PID2"
const uint8_t CFG_VERSION = 1;

// ----- serial ports ---------------------------------------------------
// STM32 boards with a USB port (Blue Pill, Black Pill) answer on USB (Serial) AND on USART1 (Serial1,
// PA9/PA10), so they work whether they are plugged in by USB or through a USB-serial adapter.
// ESP32-S3 / ESP32-C3 boards often have two USB sockets: one on a USB-serial chip (UART0) and one on the
// chip's own USB (USB-Serial-JTAG). The firmware answers on both, so it works whichever socket is used.
#if defined(ARDUINO_ARCH_STM32) && defined(USBCON) && defined(USBD_USE_CDC)
  #define DUAL_SERIAL 1
  #define PORT2 Serial1
#elif defined(ARDUINO_ARCH_ESP32) && (defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32C3)) \
      && defined(ARDUINO_USB_MODE) && ARDUINO_USB_MODE
  #define DUAL_SERIAL 1
  #define ESP_USB_JTAG 1
  #if ARDUINO_USB_CDC_ON_BOOT
    #define PORT2 Serial0       // Serial = native USB, Serial0 = UART0
    #define USB_PORT Serial
  #else
    #define PORT2 USBSerial     // Serial = UART0, USBSerial = native USB
    #define USB_PORT USBSerial
  #endif
#endif
#if defined(ARDUINO_ARCH_ESP32) && (defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32C3)) \
    && !defined(DUAL_SERIAL)
  #error "ESP32-S3/C3 build must answer on both USB sockets: build with -D ARDUINO_USB_MODE=1"
#endif

class MultiOut : public Print {
public:
  size_t write(uint8_t c) override {
    Serial.write(c);
#ifdef DUAL_SERIAL
    PORT2.write(c);
#endif
    return 1;
  }
  size_t write(const uint8_t* b, size_t n) override {
    Serial.write(b, n);
#ifdef DUAL_SERIAL
    PORT2.write(b, n);
#endif
    return n;
  }
  void flush() override {
    Serial.flush();
#ifdef DUAL_SERIAL
    PORT2.flush();
#endif
  }
};
MultiOut out;

// ----- configuration (stored in EEPROM) -------------------------------
// Motor driver types:
//   0  IN1 = PWM, IN2 = direction, duty inverted in reverse (2-pin H-bridge: L9110, DRV8833 sign-magnitude)
//   1  PWM + DIR   (Cytron MD10C / MDD10A and other "PWM/DIR" drivers)
//   2  IN1 / IN2 both PWM (DRV8833, L9110S, MX1508, BTS7960 RPWM/LPWM)
//   3  EN = PWM, IN1 / IN2 = direction (L298N, L293D, TB6612FNG: PWMA/AIN1/AIN2)
enum DriverType : uint8_t { DRV_IN1PWM_IN2DIR = 0, DRV_PWM_DIR = 1, DRV_TWO_PWM = 2, DRV_EN_IN1_IN2 = 3, DRV_COUNT };

#define PIN_TXT 6   // pin as typed in the app: "25", "A3", "PA8", "-" (unused); 5 chars + NUL

struct MotorCfg {
  char name[9];
  uint8_t driver;
  int8_t dir;          // +1 / -1: flips both the output and the measured speed
  uint8_t enc_mult;    // 2 = both edges of A (half quadrature), 4 = both edges of A and B (full)
  float cpr;           // encoder counts per wheel revolution, at enc_mult
  char pin[5][PIN_TXT];  // p1, p2, p3 (driver), enc A, enc B
};

struct Config {
  uint32_t magic;
  uint8_t version;
  uint8_t n_motors;
  uint16_t sample_ms;
  float rpm_limit;
  MotorCfg m[MAX_MOTORS];
  uint16_t crc;
};

Config cfg;           // what is stored / being edited
Config active;        // what the hardware runs
bool configured = false;

uint16_t crc16(const uint8_t* d, size_t n) {
  uint16_t c = 0xFFFF;
  while (n--) {
    c ^= *d++;
    for (int i = 0; i < 8; i++) c = (c & 1) ? (c >> 1) ^ 0xA001 : c >> 1;
  }
  return c;
}

void cfg_defaults(Config& c) {
  memset(&c, 0, sizeof(c));
  c.magic = CFG_MAGIC;
  c.version = CFG_VERSION;
  c.n_motors = 0;
  c.sample_ms = 50;
  c.rpm_limit = 120.0f;
  for (int i = 0; i < MAX_MOTORS; i++) {
    snprintf(c.m[i].name, sizeof(c.m[i].name), "M%d", i + 1);
    c.m[i].driver = DRV_IN1PWM_IN2DIR;
    c.m[i].dir = 1;
    c.m[i].enc_mult = 2;
    c.m[i].cpr = 748.0f;
    for (int k = 0; k < 5; k++) strcpy(c.m[i].pin[k], "-");
  }
}

void cfg_load() {
#if defined(ARDUINO_ARCH_ESP32)
  EEPROM.begin(sizeof(Config) + 16);
#endif
  EEPROM.get(0, cfg);
  uint16_t want = crc16((const uint8_t*)&cfg, offsetof(Config, crc));
  if (cfg.magic != CFG_MAGIC || cfg.version != CFG_VERSION || cfg.crc != want || cfg.n_motors > MAX_MOTORS) {
    cfg_defaults(cfg);
  }
}

void cfg_save() {
  cfg.magic = CFG_MAGIC;
  cfg.version = CFG_VERSION;
  cfg.crc = crc16((const uint8_t*)&cfg, offsetof(Config, crc));
#if defined(ARDUINO_ARCH_STM32)
  // buffered: one flash page erase for the whole struct instead of one per byte
  eeprom_buffer_fill();
  const uint8_t* p = (const uint8_t*)&cfg;
  for (size_t i = 0; i < sizeof(Config); i++) eeprom_buffered_write_byte(i, p[i]);
  eeprom_buffer_flush();
#else
  EEPROM.put(0, cfg);
#if defined(ARDUINO_ARCH_ESP32)
  EEPROM.commit();
#endif
#endif
}

// ----- pins -----------------------------------------------------------
// "-" = unused (-1). Digits = Arduino pin number. "A3" = analog pin 3. "D7" = 7. "PA8" = STM32 port pin.
int resolve_pin(const char* t) {
  if (!t || !*t || t[0] == '-') return -1;
#if defined(ARDUINO_ARCH_STM32)
  if ((t[0] == 'P' || t[0] == 'p') && isalpha((unsigned char)t[1]) && isdigit((unsigned char)t[2])) {
    int port = toupper((unsigned char)t[1]) - 'A';
    int num = atoi(t + 2);
    if (port < 0 || port > 10 || num < 0 || num > 15) return -1;
    uint32_t p = pinNametoDigitalPin((PinName)((port << 4) | num));
    return (p == NC || p >= NUM_DIGITAL_PINS) ? -1 : (int)p;
  }
#endif
  if ((t[0] == 'A' || t[0] == 'a') && isdigit((unsigned char)t[1])) {
#if defined(ARDUINO_ARCH_ESP32)
    return -1;  // ESP32: use the GPIO number
#else
    int n = atoi(t + 1);
    if (n < 0 || n >= (int)NUM_ANALOG_INPUTS) return -1;
#if defined(ARDUINO_ARCH_STM32)
    return (int)(PIN_A0 + n);
#elif defined(analogInputToDigitalPin)
    return (int)analogInputToDigitalPin(n);
#elif defined(__AVR_ATmega32U4__)
    // Leonardo / Micro: A0-A5 are 18-23, A6-A11 sit on digital pins 4, 6, 8, 9, 10, 12
    static const uint8_t AP[] = {A0, A1, A2, A3, A4, A5, A6, A7, A8, A9, A10, A11};
    return n < (int)sizeof(AP) ? (int)AP[n] : -1;
#else
    return (int)(A0 + n);
#endif
#endif
  }
  if ((t[0] == 'D' || t[0] == 'd') && isdigit((unsigned char)t[1])) t++;
  if (!isdigit((unsigned char)t[0])) return -1;
  int n = atoi(t);
#if defined(ARDUINO_ARCH_ESP32)
  return (n >= 0 && n < 49 && GPIO_IS_VALID_GPIO(n)) ? n : -1;
#else
  return (n >= 0 && n < (int)NUM_DIGITAL_PINS) ? n : -1;
#endif
}

bool pin_has_pwm(int p) {
#if defined(ARDUINO_ARCH_AVR)
  return digitalPinHasPWM(p);
#elif defined(ARDUINO_ARCH_STM32)
  return pin_in_pinmap(digitalPinToPinName(p), PinMap_TIM);
#else
  return GPIO_IS_VALID_OUTPUT_GPIO(p);
#endif
}

bool pin_can_output(int p) {
#if defined(ARDUINO_ARCH_ESP32)
  return GPIO_IS_VALID_OUTPUT_GPIO(p);
#else
  (void)p;
  return true;
#endif
}

// ----- encoders (interrupt counting, any board) -----------------------
struct EncRt {
  volatile int32_t count;
  int a, b;
  uint8_t mult;
  bool a_pcint, b_pcint;
};
EncRt enc[MAX_MOTORS];

static inline int fast_read(int p) { return digitalRead(p); }

template <uint8_t I> void ISR_ATTR isr_a() {
  int a = fast_read(enc[I].a), b = fast_read(enc[I].b);
  enc[I].count += (a == b) ? -1 : 1;
}
template <uint8_t I> void ISR_ATTR isr_b() {
  int a = fast_read(enc[I].a), b = fast_read(enc[I].b);
  enc[I].count += (a == b) ? 1 : -1;
}

typedef void (*IsrFn)();
const IsrFn ISR_A[8] = {isr_a<0>, isr_a<1>, isr_a<2>, isr_a<3>, isr_a<4>, isr_a<5>, isr_a<6>, isr_a<7>};
const IsrFn ISR_B[8] = {isr_b<0>, isr_b<1>, isr_b<2>, isr_b<3>, isr_b<4>, isr_b<5>, isr_b<6>, isr_b<7>};

// Attach an interrupt on any edge. Returns 0 = failed, 1 = external interrupt, 2 = pin-change (AVR).
int attach_edge(int pin, IsrFn fn) {
#if defined(ARDUINO_ARCH_AVR)
  if (digitalPinToInterrupt(pin) != NOT_AN_INTERRUPT) {
    attachInterrupt(digitalPinToInterrupt(pin), fn, CHANGE);
    return 1;
  }
  if (digitalPinToPCINT(pin) != NOT_AN_INTERRUPT) {
    attachPCINT(digitalPinToPCINT(pin), fn, CHANGE);
    return 2;
  }
  return 0;
#else
  attachInterrupt(digitalPinToInterrupt(pin), fn, CHANGE);
  return 1;
#endif
}

void detach_edge(int pin, bool pcint) {
#if defined(ARDUINO_ARCH_AVR)
  if (pcint) detachPCINT(digitalPinToPCINT(pin));
  else detachInterrupt(digitalPinToInterrupt(pin));
#else
  (void)pcint;
  detachInterrupt(digitalPinToInterrupt(pin));
#endif
}

bool can_interrupt(int pin) {
#if defined(ARDUINO_ARCH_AVR)
  return digitalPinToInterrupt(pin) != NOT_AN_INTERRUPT || digitalPinToPCINT(pin) != NOT_AN_INTERRUPT;
#else
  (void)pin;
  return true;
#endif
}

int32_t enc_read(int i) {
  noInterrupts();
  int32_t c = enc[i].count;
  interrupts();
  return c;
}

// ----- PID ------------------------------------------------------------
class SimplePID {
public:
  // Forward gain set, used when the target is positive. Commands P I D F B.
  float kp = 2.0f, ki = 5.0f, kd = 0.0f;
  float ff_gain = 3.4f;    // PWM per rpm of target (= 1/K from autotune)
  float ff_offset = 0.0f;  // PWM needed to overcome the dead-band (pwm0 from autotune)
  // Reverse gain set, used when the target is negative. Commands p i d f b.
  float kp_r = 2.0f, ki_r = 5.0f, kd_r = 0.0f;
  float ff_gain_r = 3.4f;
  float ff_offset_r = 0.0f;

  bool open_loop = false;  // autotune identification: bypass the PID, output open_pwm
  int open_pwm = 0;

  int compute(float tgt, float current, float dt) {
    if (open_loop) {
      reset();
      return open_pwm;
    }
    if (tgt == 0.0f) {       // stopped motor stays stopped
      reset();
      return 0;
    }
    bool rev = tgt < 0.0f;   // pick the gain set for the direction of the target
    float KP = rev ? kp_r : kp, KI = rev ? ki_r : ki, KD = rev ? kd_r : kd;
    float FFG = rev ? ff_gain_r : ff_gain, FFO = rev ? ff_offset_r : ff_offset;
    if (rev != last_rev) {   // direction change: start the new loop clean
      reset();
      last_rev = rev;
    }
    float error = tgt - current;
    integral += error * dt;
    if (KI > 0.0f) {         // anti-windup: KI * integral can never exceed the PWM range
      float lim = PWM_MAX / KI;
      integral = constrain(integral, -lim, lim);
    } else {
      integral = 0.0f;
    }
    float derivative = (dt > 0.0f) ? (error - prev_error) / dt : 0.0f;
    prev_error = error;
    float ff = tgt * FFG + (rev ? -FFO : FFO);
    float output = ff + KP * error + KI * integral + KD * derivative;
    return (int)constrain(output, (float)-PWM_MAX, (float)PWM_MAX);
  }

  void reset() {
    integral = 0.0f;
    prev_error = 0.0f;
  }

private:
  bool last_rev = false;
  float integral = 0.0f;
  float prev_error = 0.0f;
};

SimplePID pid[MAX_MOTORS];
float target[MAX_MOTORS] = {0};
float target_rpm = 0.0f;  // last commanded target, only for the dashboard line
int32_t last_count[MAX_MOTORS] = {0};
unsigned long last_time = 0;
unsigned long last_info = 0;

// ----- motor outputs ----------------------------------------------------
struct MotorRt { int p[3]; };
MotorRt mrt[MAX_MOTORS];

void motor_write(int i, int pwm) {
  const MotorCfg& m = active.m[i];
  int p1 = mrt[i].p[0], p2 = mrt[i].p[1], p3 = mrt[i].p[2];
  int duty = abs(pwm);
  bool rev = pwm < 0;
  switch (m.driver) {
    case DRV_IN1PWM_IN2DIR:
      if (pwm == 0) { digitalWrite(p2, LOW); analogWrite(p1, 0); }
      else if (!rev) { digitalWrite(p2, LOW); analogWrite(p1, duty); }
      else { digitalWrite(p2, HIGH); analogWrite(p1, PWM_MAX - duty); }
      break;
    case DRV_PWM_DIR:
      digitalWrite(p2, rev ? HIGH : LOW);
      analogWrite(p1, duty);
      break;
    case DRV_TWO_PWM:
      if (!rev) { analogWrite(p2, 0); analogWrite(p1, duty); }
      else { analogWrite(p1, 0); analogWrite(p2, duty); }
      break;
    case DRV_EN_IN1_IN2:
      if (pwm == 0) { digitalWrite(p2, LOW); digitalWrite(p3, LOW); }
      else { digitalWrite(p2, rev ? LOW : HIGH); digitalWrite(p3, rev ? HIGH : LOW); }
      analogWrite(p1, duty);
      break;
  }
}

int driver_pin_count(uint8_t d) { return d == DRV_EN_IN1_IN2 ? 3 : 2; }
bool driver_pin_pwm(uint8_t d, int k) { return k == 0 || (d == DRV_TWO_PWM && k == 1); }

// Check a configuration; prints "#ERR ..." lines and returns false on the first problem of each motor.
bool cfg_check(const Config& c, bool print) {
  bool ok = true;
  if (c.n_motors > MAX_MOTORS) {
    if (print) { out.print(F("#ERR too many motors, max ")); out.println(MAX_MOTORS); }
    return false;
  }
  int used[MAX_MOTORS * 5];
  int nused = 0;
#if defined(ARDUINO_ARCH_STM32)
  uint32_t lines[MAX_MOTORS * 2];   // EXTI line of every interrupt pin so far
  int nlines = 0;
#endif
  for (int i = 0; i < c.n_motors; i++) {
    const MotorCfg& m = c.m[i];
    const char* err = nullptr;
    int bad = -1;
    if (m.driver >= DRV_COUNT) err = "unknown driver type";
    else if (!(m.cpr > 0)) err = "CPR must be > 0";
    else if (m.enc_mult != 2 && m.enc_mult != 4) err = "encoder mode must be x2 or x4";
    for (int k = 0; !err && k < 5; k++) {
      bool needed = (k < driver_pin_count(m.driver)) || k >= 3;
      int p = resolve_pin(m.pin[k]);
      if (!needed) continue;
      if (p < 0) { err = "pin missing or not valid on this board"; bad = k; break; }
      if (k < 3 && !pin_can_output(p)) { err = "pin cannot be an output"; bad = k; break; }
      if (k < 3 && driver_pin_pwm(m.driver, k) && !pin_has_pwm(p)) { err = "pin has no PWM"; bad = k; break; }
      bool irq = (k == 3) || (k == 4 && m.enc_mult == 4);   // pins that get an interrupt
      if (irq && !can_interrupt(p)) { err = "encoder pin has no interrupt (use a pin-change capable pin)"; bad = k; break; }
      for (int u = 0; u < nused; u++)
        if (used[u] == p) { err = "pin used twice"; bad = k; break; }
#if defined(ARDUINO_ARCH_STM32)
      if (!err && irq) {   // one EXTI line per pin number: PA3 and PB3 cannot both interrupt
        uint32_t line = STM_PIN(digitalPinToPinName(p));
        for (int j = 0; j < nlines; j++)
          if (lines[j] == line) { err = "encoder pins share an interrupt line (same pin number on another port)"; bad = k; break; }
        if (!err) lines[nlines++] = line;
      }
#endif
      if (!err) used[nused++] = p;
    }
    if (err) {
      ok = false;
      if (print) {
        out.print(F("#ERR M")); out.print(i + 1); out.print(' ');
        if (bad >= 0) {
          static const char* const PN[5] = {"p1", "p2", "p3", "encA", "encB"};
          out.print(PN[bad]); out.print('='); out.print(m.pin[bad]); out.print(' ');
        }
        out.println(err);
      }
    }
  }
  return ok;
}

void hw_release() {
  for (int i = 0; i < active.n_motors; i++) {
    motor_write(i, 0);
    detach_edge(enc[i].a, enc[i].a_pcint);
    if (enc[i].mult == 4) detach_edge(enc[i].b, enc[i].b_pcint);
    for (int k = 0; k < 3; k++)
      if (mrt[i].p[k] >= 0) pinMode(mrt[i].p[k], INPUT);
  }
  active.n_motors = 0;
}

// Make `cfg` the running configuration (or run nothing if it is invalid).
void hw_apply() {
  hw_release();
  configured = cfg.n_motors > 0 && cfg_check(cfg, true);
  active = cfg;
  if (!configured) {
    active.n_motors = 0;
    return;
  }
  for (int i = 0; i < active.n_motors; i++) {
    const MotorCfg& m = active.m[i];
    for (int k = 0; k < 3; k++) {
      mrt[i].p[k] = (k < driver_pin_count(m.driver)) ? resolve_pin(m.pin[k]) : -1;
      if (mrt[i].p[k] >= 0) {
        pinMode(mrt[i].p[k], OUTPUT);
        digitalWrite(mrt[i].p[k], LOW);
      }
    }
    motor_write(i, 0);
    enc[i].a = resolve_pin(m.pin[3]);
    enc[i].b = resolve_pin(m.pin[4]);
    enc[i].mult = m.enc_mult;
    enc[i].count = 0;
    pinMode(enc[i].a, INPUT_PULLUP);
    pinMode(enc[i].b, INPUT_PULLUP);
    enc[i].a_pcint = attach_edge(enc[i].a, ISR_A[i]) == 2;
    enc[i].b_pcint = (m.enc_mult == 4) ? attach_edge(enc[i].b, ISR_B[i]) == 2 : false;
    last_count[i] = 0;
    target[i] = 0;
    pid[i].open_loop = false;
    pid[i].reset();
  }
  target_rpm = 0;
  last_time = millis();
}

// ----- reporting --------------------------------------------------------
void print_info() {
  out.print(F("#INFO fw=" FW_NAME " ver=" FW_VERSION " board=" BOARD_VARIANT " mcu=" BOARD_ID " max="));
  out.print(MAX_MOTORS);
  out.print(F(" n="));
  out.print(active.n_motors);
  out.print(F(" sample="));
  out.print(active.sample_ms);
  out.print(F(" limit="));
  out.print(active.rpm_limit);
  out.print(F(" pwm="));
  out.print(PWM_MAX);
  out.print(F(" cfg="));
  out.println(configured ? F("ok") : F("none"));
}

void print_motor(const Config& c, int i) {
  const MotorCfg& m = c.m[i];
  out.print(F("#M")); out.print(i + 1);
  out.print(' '); out.print(m.name);
  out.print(' '); out.print(m.driver);
  for (int k = 0; k < 5; k++) { out.print(' '); out.print(m.pin[k]); }
  out.print(' '); out.print(m.dir);
  out.print(' '); out.print(m.enc_mult);
  out.print(' '); out.println(m.cpr);
}

void print_config() {
  print_info();
  for (int i = 0; i < cfg.n_motors; i++) print_motor(cfg, i);
  out.println(F("#END"));
}

// ----- commands -----------------------------------------------------------
// Tuning (unchanged from v1), one per line: <cmd><sel><value>   sel = A (all motors) or 1..N
//   T  target rpm (closed loop)          M  open-loop PWM (autotune; negative = reverse), T returns to closed loop
//   P I D F B  forward Kp, Ki, Kd, feed-forward (PWM per rpm), offset (PWM)
//   p i d f b  the same five for the reverse set (target < 0)
// Configuration, lines starting with '#':
//   #?                         info + stored configuration, ends with #END
//   #N <n>                     number of motors (0..max)
//   #G <sample_ms> <rpm_limit> control period and target clamp
//   #M<i> <name> <driver> <p1> <p2> <p3> <encA> <encB> <dir> <x2|x4> <cpr>   one motor ('-' = unused pin)
//   #C                         check the edited configuration without saving
//   #W                         save and run it (ESP32 restarts)
//   #X                         forget the stored configuration
void handle_config(char* s) {
  char c = s[1];
  char* rest = s + 2;
  if (c == '?') { print_config(); return; }
  if (c == 'N') {
    int n = atoi(rest);
    if (n < 0 || n > MAX_MOTORS) { out.print(F("#ERR N max ")); out.println(MAX_MOTORS); return; }
    cfg.n_motors = n;
    out.println(F("#OK"));
    return;
  }
  if (c == 'G') {
    char* e;
    long ms = strtol(rest, &e, 10);
    float lim = strtod(e, nullptr);
    if (ms < 5 || ms > 1000 || !(lim > 0)) { out.println(F("#ERR G <5..1000 ms> <limit>")); return; }
    cfg.sample_ms = (uint16_t)ms;
    cfg.rpm_limit = lim;
    out.println(F("#OK"));
    return;
  }
  if (c == 'M') {
    int i = atoi(rest) - 1;
    if (i < 0 || i >= MAX_MOTORS) { out.println(F("#ERR M index")); return; }
    char* tok[11];
    int nt = 0;
    for (char* t = strtok(rest, " \t"); t && nt < 11; t = strtok(nullptr, " \t")) tok[nt++] = t;
    // tok[0] = index, then name driver p1 p2 p3 encA encB dir mult cpr
    if (nt != 11) { out.println(F("#ERR M needs: <i> <name> <driver> <p1> <p2> <p3> <encA> <encB> <dir> <mult> <cpr>")); return; }
    MotorCfg m;
    memset(&m, 0, sizeof(m));
    strncpy(m.name, tok[1], sizeof(m.name) - 1);
    m.driver = (uint8_t)atoi(tok[2]);
    for (int k = 0; k < 5; k++) strncpy(m.pin[k], tok[3 + k], PIN_TXT - 1);
    m.dir = atoi(tok[8]) < 0 ? -1 : 1;
    m.enc_mult = (uint8_t)atoi(tok[9] + ((tok[9][0] == 'x' || tok[9][0] == 'X') ? 1 : 0));
    m.cpr = atof(tok[10]);
    cfg.m[i] = m;
    out.println(F("#OK"));
    return;
  }
  if (c == 'C') {
    if (cfg_check(cfg, true)) out.println(F("#OK"));
    return;
  }
  if (c == 'W') {
    if (cfg.n_motors > 0 && !cfg_check(cfg, true)) { out.println(F("#ERR not saved")); return; }
    cfg_save();
    out.println(F("#SAVED"));
#if defined(ARDUINO_ARCH_ESP32)
    out.flush();
    delay(100);
    ESP.restart();   // analogWrite channels are only freed by a restart
#else
    hw_apply();
    print_info();
#endif
    return;
  }
  if (c == 'X') {
    cfg_defaults(cfg);
    cfg_save();
    hw_apply();
    out.println(F("#SAVED"));
    return;
  }
  out.println(F("#ERR unknown"));
}

void handle_line(char* s) {
  while (*s == ' ') s++;
  size_t len = strlen(s);
  while (len && (s[len - 1] == ' ' || s[len - 1] == '\r')) s[--len] = 0;
  if (len < 2) return;
  if (s[0] == '#') { handle_config(s); return; }
  if (len <= 2) return;

  char cmd = s[0];
  char sel = s[1];
  float val = atof(s + 2);
  for (int i = 0; i < active.n_motors; i++) {
    if (sel != 'A' && sel != ('1' + i)) continue;
    switch (cmd) {
      case 'T':
        target[i] = constrain(val, -active.rpm_limit, active.rpm_limit);
        target_rpm = target[i];
        pid[i].open_loop = false;
        break;
      case 'P': pid[i].kp = val; break;
      case 'I': pid[i].ki = val; break;
      case 'D': pid[i].kd = val; break;
      case 'F': pid[i].ff_gain = val; break;
      case 'B': pid[i].ff_offset = val; break;
      case 'p': pid[i].kp_r = val; break;
      case 'i': pid[i].ki_r = val; break;
      case 'd': pid[i].kd_r = val; break;
      case 'f': pid[i].ff_gain_r = val; break;
      case 'b': pid[i].ff_offset_r = val; break;
      case 'M':
        pid[i].open_loop = true;
        pid[i].open_pwm = constrain((int)val, -PWM_MAX, PWM_MAX);
        break;
    }
  }
}

struct LineReader {
  char buf[112];
  uint8_t len = 0;
  void feed(Stream& s) {
    while (s.available()) {
      char ch = (char)s.read();
      if (ch == '\n') {
        buf[len] = 0;
        handle_line(buf);
        len = 0;
      } else if (len < sizeof(buf) - 1) {
        buf[len++] = ch;
      }
    }
  }
};
LineReader rx0;
#ifdef DUAL_SERIAL
LineReader rx1;
#endif

// ----- setup / loop -------------------------------------------------------
void setup() {
#ifdef ESP_USB_JTAG
  USB_PORT.setTxTimeoutMs(0);   // never wait for a USB host that is not there (would stall the loop)
#endif
  Serial.begin(115200);
#ifdef DUAL_SERIAL
  PORT2.begin(115200);
#endif
#if defined(ARDUINO_ARCH_ESP32)
  analogWriteFrequency(20000);
#elif defined(ARDUINO_ARCH_STM32)
  analogWriteFrequency(20000);
  analogWriteResolution(8);
#endif
  memset(&active, 0, sizeof(active));
  for (int i = 0; i < MAX_MOTORS; i++) { mrt[i].p[0] = mrt[i].p[1] = mrt[i].p[2] = -1; }
  cfg_load();
  hw_apply();
  print_info();
  last_time = millis();
  last_info = last_time;
}

void loop() {
  rx0.feed(Serial);
#ifdef DUAL_SERIAL
  rx1.feed(PORT2);
#endif

  unsigned long now = millis();
  if (!configured) {          // nothing to drive: tell the dashboard every 2 s
    if (now - last_info >= 2000) { print_info(); last_info = now; }
    return;
  }
  if (now - last_time < (unsigned long)active.sample_ms) return;
  float dt = (now - last_time) / 1000.0f;
  last_time = now;

  float rpm[MAX_MOTORS];
  for (int i = 0; i < active.n_motors; i++) {
    int32_t c = enc_read(i);
    // One count is 60 / (CPR * dt) rpm (1.6 rpm at 748 counts and 50 ms), so the speed moves in steps
    // of that size and Kd mostly amplifies this quantisation noise.
    rpm[i] = ((c - last_count[i]) / active.m[i].cpr) * (60.0f / dt) * active.m[i].dir;
    last_count[i] = c;
    int pwm = pid[i].compute(target[i], rpm[i], dt);
    motor_write(i, pwm * active.m[i].dir);
  }

  // Telemetry: "Target:30.00 FL:29.80 FR:30.10 ..." (the dashboard reads the motor names from it)
  out.print(F("Target:"));
  out.print(target_rpm);
  for (int i = 0; i < active.n_motors; i++) {
    out.print(' ');
    out.print(active.m[i].name);
    out.print(':');
    out.print(rpm[i]);
  }
  out.println();
}
