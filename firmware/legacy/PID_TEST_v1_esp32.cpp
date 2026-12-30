// =====================================================================
//  PID_TEST.cpp: speed-loop test firmware for the PID Tuner dashboard
//  ESP32 (Arduino framework) + ESP32Encoder library, H-bridge drivers (IN1 = PWM, IN2 = direction)
// =====================================================================
#include <Arduino.h>
#include <ESP32Encoder.h>
#include "pins.h"

// ===== Robot configuration: edit to match your wiring ================
// One entry per motor channel, in channel order: the first entry is channel 1 (commands T1, P1, ...),
// the second is channel 2, and so on. 1 to 8 motors (plain ESP32: 8 encoder units; ESP32-S2/S3: 4).
// The names are printed in the telemetry and appear in the dashboard; use the same names and order
// as in the dashboard's Robot Setup. Names: letters, digits, '_', up to 8 characters.
// dir = +1 or -1: choose it so that a positive target makes the wheel turn forwards AND the
// measured rpm is positive. A wrong sign makes the loop run away at full power.
struct MotorConfig {
  const char* name;
  int in1, in2;      // H-bridge inputs
  int enc_a, enc_b;  // encoder channels
  int dir;           // +1 / -1
};

const MotorConfig MOTORS[] = {
  {"FL", FL_IN1, FL_IN2, ENC_FL_A, ENC_FL_B, MOTOR_DIR_FL},
  {"FR", FR_IN1, FR_IN2, ENC_FR_A, ENC_FR_B, MOTOR_DIR_FR},
  {"RL", RL_IN1, RL_IN2, ENC_RL_A, ENC_RL_B, MOTOR_DIR_RL},
  {"RR", RR_IN1, RR_IN2, ENC_RR_A, ENC_RR_B, MOTOR_DIR_RR},
};

// Encoder counts per wheel revolution, as counted below (half-quadrature: both edges of channel A).
// Measure it with the dashboard: Run > Encoder CPR (turn each wheel by hand N times).
const float TICKS_PER_REV = 748.0f;
const int SAMPLE_TIME_MS = 50;      // control and telemetry period; dashboard setting "Sample period"
const float RPM_LIMIT = 120.0f;     // targets are clamped to +-RPM_LIMIT; dashboard setting "Target limit"
const int PWM_MAX = 255;            // 8-bit PWM
// =====================================================================

constexpr int N_MOTORS = sizeof(MOTORS) / sizeof(MOTORS[0]);
static_assert(N_MOTORS >= 1 && N_MOTORS <= 8, "PID_TEST supports 1 to 8 motors");

ESP32Encoder enc[N_MOTORS];
unsigned long last_time = 0;
int32_t last_count[N_MOTORS] = {0};
float target[N_MOTORS] = {0};
float target_rpm = 0.0f;  // last commanded target, only for the dashboard line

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

private:
  bool last_rev = false;
  float integral = 0.0f;
  float prev_error = 0.0f;

  void reset() {
    integral = 0.0f;
    prev_error = 0.0f;
  }
};

SimplePID pid[N_MOTORS];

void set_raw_motor(int in1, int in2, int pwm) {
  if (pwm == 0) {
    digitalWrite(in2, LOW); analogWrite(in1, 0);
  } else if (pwm > 0) {
    digitalWrite(in2, LOW); analogWrite(in1, pwm);
  } else {
    digitalWrite(in2, HIGH); analogWrite(in1, PWM_MAX + pwm);
  }
}

// Commands, one per line: <cmd><sel><value>     sel = A (all motors) or 1..N_MOTORS
//   T  target rpm (closed loop)          M  open-loop PWM (autotune; negative = reverse), T returns to closed loop
//   P I D F B  forward Kp, Ki, Kd, feed-forward (PWM per rpm), offset (PWM)
//   p i d f b  the same five for the reverse set (target < 0)
// Examples: TA30   T2-15   P1 2.0   b3 24.5   M4 150
void handle_serial() {
  if (!Serial.available()) return;
  String input = Serial.readStringUntil('\n');  // bounded by Serial.setTimeout() in setup()
  input.trim();
  if (input.length() <= 2) return;

  char cmd = input.charAt(0);
  char sel = input.charAt(1);
  float val = input.substring(2).toFloat();

  for (int i = 0; i < N_MOTORS; i++) {
    if (sel != 'A' && sel != ('1' + i)) continue;
    switch (cmd) {
      case 'T':
        target[i] = constrain(val, -RPM_LIMIT, RPM_LIMIT);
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

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(20);  // the default 1000 ms would stall the control loop on a partial line
  analogWriteFrequency(20000);

  ESP32Encoder::useInternalWeakPullResistors = puType::up;
  for (int i = 0; i < N_MOTORS; i++) {
    pinMode(MOTORS[i].in1, OUTPUT);
    pinMode(MOTORS[i].in2, OUTPUT);
    set_raw_motor(MOTORS[i].in1, MOTORS[i].in2, 0);
    enc[i].attachHalfQuad(MOTORS[i].enc_a, MOTORS[i].enc_b);
    enc[i].clearCount();
  }

  Serial.print("PID_TEST ready, ");
  Serial.print(N_MOTORS);
  Serial.print(" motors. Cmds: T/P/I/D/F/B/M + sel(A,1-");
  Serial.print(N_MOTORS);
  Serial.println(") + value, e.g. TA30");
  last_time = millis();
}

void loop() {
  handle_serial();

  unsigned long now = millis();
  if (now - last_time < (unsigned long)SAMPLE_TIME_MS) return;
  float dt = (now - last_time) / 1000.0f;
  last_time = now;

  float rpm[N_MOTORS];
  for (int i = 0; i < N_MOTORS; i++) {
    int32_t c = (int32_t)enc[i].getCount();
    // One count is 60 / (TICKS_PER_REV * dt) rpm (1.6 rpm at 748 counts and 50 ms), so the speed moves in
    // steps of that size and Kd mostly amplifies this quantisation noise.
    rpm[i] = ((c - last_count[i]) / TICKS_PER_REV) * (60.0f / dt) * MOTORS[i].dir;
    last_count[i] = c;

    int pwm = pid[i].compute(target[i], rpm[i], dt);
    set_raw_motor(MOTORS[i].in1, MOTORS[i].in2, pwm * MOTORS[i].dir);
  }

  // Telemetry: "Target:30.00 FL:29.80 FR:30.10 ..." (the dashboard reads the motor names from it)
  Serial.print("Target:");
  Serial.print(target_rpm);
  for (int i = 0; i < N_MOTORS; i++) {
    Serial.print(' ');
    Serial.print(MOTORS[i].name);
    Serial.print(':');
    Serial.print(rpm[i]);
  }
  Serial.println();
}
