/*
  heatcut.c - HeatCut plugin for grblHAL: turns a grblHAL board into a hot-wire foam cutter

  Speaks docs/PROTOCOL.md. In short:
  - every line from the computer goes through this file first. Motion comes only from checked
    jobs and jogs, never from G-code sent directly;
  - the wire's heat has one owner, heat_wanted(). It is off unless there is a reason for it to be on;
  - the computer must send a heartbeat. Without it a job pauses, a jog stops and the wire goes off.

  The wire is driven by the board's normal PWM spindle output. Nothing here depends on the board.

  Copyright (c) 2026 the HeatCut authors

  This file is free software: you can redistribute it and/or modify it under the terms of the
  GNU General Public License as published by the Free Software Foundation, either version 3 of
  the License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
  See <https://www.gnu.org/licenses/>.
*/

#include "driver.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "grbl/hal.h"
#include "grbl/motion_control.h"
#include "grbl/nvs_buffer.h"
#include "grbl/planner.h"
#include "grbl/protocol.h"
#include "grbl/state_machine.h"
#include "grbl/stepper.h"
#include "grbl/task.h"

#include "heatcut.h"
#include "heatcut_job.h"

#if N_AXIS != HC_AXES
#error "HeatCut needs exactly four axes: build with N_AXIS=4"
#endif

#define VERSION "1"
#define PROTOCOL_LINE "[HEATCUT:3]"
#define AXES_LINE "[AXS:4:XYZA]"

#define UPLOAD_TIMEOUT 5000         // ms
#define MAX_JOB_LINES 500000
#define MAX_NAME 64

#define OVERRIDE_MIN 50             // percent
#define OVERRIDE_MAX 150

#define SENSOR_INTERVAL 150         // ms
#define NO_CURRENT_READINGS 4       // in a row before an alarm
#define NO_CURRENT_FRACTION 0.3f    // of what the wire should take
#define STRAY_CURRENT_FRACTION 0.05f // of what the wire takes at full supply voltage
#define SMALLEST_CHECKED_DUTY 0.02f

#define ALARM_NOT_HOMED Alarm_HomingRequired
#define ALARM_NO_CURRENT ((alarm_code_t)100)
#define ALARM_STRAY_CURRENT ((alarm_code_t)101)

#define BUSY_STATES (STATE_ALARM|STATE_ESTOP|STATE_CHECK_MODE|STATE_HOMING|STATE_SAFETY_DOOR|STATE_SLEEP|STATE_TOOL_CHANGE)

// --- Settings, $450 to $459 ---

typedef struct {
    float link_timeout;             // s
    float reheat_time;              // s
    float max_power;                // W
    float max_stationary_hot;       // s
    float pause_power;              // percent of the job's power
    float wire_span;                // mm
    float wire_extension;           // mm
    float wire_resistance;          // ohm
    float supply_voltage;           // V
    float shunt;                    // milliohm, 0 = no sensor
} heatcut_settings_t;

static heatcut_settings_t config;
static nvs_address_t nvs_address;

static struct {
    volatile bool look;             // for the sensor, at the start and when a setting changes
    bool present;
    bool valid;
    float supply, shunt_voltage;
    uint32_t last;
    uint_fast8_t suspicious;
} sensor;

static const setting_detail_t setting_list[] = {
    { Setting_UserDefined_0, Group_UserSettings, "Heartbeat timeout", "s", Format_Decimal, "#0.00", "0.2", "5", Setting_NonCore, &config.link_timeout },
    { Setting_UserDefined_1, Group_UserSettings, "Reheat time after a pause", "s", Format_Decimal, "#0.0", "0", "60", Setting_NonCore, &config.reheat_time },
    { Setting_UserDefined_2, Group_UserSettings, "Highest wire power", "W", Format_Decimal, "##0.0", "0", "500", Setting_NonCore, &config.max_power },
    { Setting_UserDefined_3, Group_UserSettings, "Longest stop with a hot wire", "s", Format_Decimal, "##0.0", "0", "600", Setting_NonCore, &config.max_stationary_hot },
    { Setting_UserDefined_4, Group_UserSettings, "Wire power while paused", "percent", Format_Decimal, "##0", "0", "100", Setting_NonCore, &config.pause_power },
    { Setting_UserDefined_5, Group_UserSettings, "Wire length between the holders", "mm", Format_Decimal, "###0.0", "10", "5000", Setting_NonCore, &config.wire_span },
    { Setting_UserDefined_6, Group_UserSettings, "Most the wire may get longer", "mm", Format_Decimal, "###0.0", "0", "1000", Setting_NonCore, &config.wire_extension },
    { Setting_UserDefined_7, Group_UserSettings, "Wire resistance", "ohm", Format_Decimal, "##0.00", "0.1", "1000", Setting_NonCore, &config.wire_resistance },
    { Setting_UserDefined_8, Group_UserSettings, "Wire supply voltage", "V", Format_Decimal, "##0.0", "1", "60", Setting_NonCore, &config.supply_voltage },
    { Setting_UserDefined_9, Group_UserSettings, "Current sensor shunt, 0 = no sensor", "milliohm", Format_Decimal, "##0.000", "0", "1000", Setting_NonCore, &config.shunt }
};

static void settings_save (void)
{
    hal.nvs.memcpy_to_nvs(nvs_address, (uint8_t *)&config, sizeof(config), true);
}

// The values of src/heatcut/config/machine.toml, but no heat until the board has been set up.
static void settings_restore_defaults (void)
{
    config = (heatcut_settings_t){
        .link_timeout = 1.0f,
        .reheat_time = 3.0f,
        .max_power = 0.0f,
        .max_stationary_hot = 5.0f,
        .pause_power = 0.0f,
        .wire_span = 1080.0f,
        .wire_extension = 40.0f,
        .wire_resistance = 22.7f,
        .supply_voltage = 36.0f,
        .shunt = 0.0f
    };
    settings_save();
}

static void look_for_sensor (settings_t *settings, settings_changed_flags_t changed)
{
    UNUSED(settings);
    UNUSED(changed);

    sensor.look = true;
}

static void settings_load (void)
{
    if(hal.nvs.memcpy_from_nvs((uint8_t *)&config, nvs_address, sizeof(config), true) != NVS_TransferResult_OK)
        settings_restore_defaults();
}

static setting_details_t setting_details = {
    .settings = setting_list,
    .n_settings = sizeof(setting_list) / sizeof(setting_detail_t),
    .save = settings_save,
    .on_changed = look_for_sensor,
    .load = settings_load,
    .restore = settings_restore_defaults
};

// --- State ---

static struct {
    volatile bool active;
    volatile bool drop;             // stop and forget the job
    volatile bool cold;             // STOP or a lost connection: no heat until the job is resumed
    volatile bool reheating;
    volatile bool resume_wanted;
    bool held;                      // was paused since dwell() looked last
    bool starting;                  // reheated, motion is about to continue
    volatile float power;           // W, as written in the job
    volatile int16_t power_override, speed_override;    // percent
    int16_t speed_override_used;
    uint32_t line;
    uint32_t reheat_until;
    char name[MAX_NAME + 1];
} job;

static struct {
    volatile bool seen;
    volatile uint32_t last;
    volatile bool jog_cancelled;
} link;

static struct {
    bool active;
    uint32_t expected, crc, sent_crc;
    volatile uint32_t last;
} upload;

static struct {
    char text[HC_MAX_LINE + 2];
    uint_fast16_t length;
    bool too_long;
    bool after_cr;
} input;

// A line that grblHAL itself shall execute
static struct {
    char text[HC_MAX_LINE + 3];
    const char *next;
} passed;

static volatile float manual_power;         // W, switched on by hand
static volatile float heat_now;             // W, what the output is set to
static volatile bool report_wanted;
static volatile uint_fast16_t latched_alarm; // stays in the reports until the reset
static bool start_job, start_homing;
static bool in_poll, busy;
static bool say_paused, say_heater_off;     // once the computer is back

static uint8_t job_memory[HEATCUT_JOB_BYTES] HEATCUT_JOB_MEMORY;
static hc_store_t store = { .data = job_memory, .size = HEATCUT_JOB_BYTES };
static char stored_name[MAX_NAME + 1];

// The wire as the planner sees it: like a laser, whose power may change from one move to the
// next without stopping.
static spindle_param_t wire_param;
static spindle_ptrs_t wire;

static stream_read_ptr stream_read;
static enqueue_realtime_command_ptr core_realtime;
static on_execute_realtime_ptr on_execute_realtime;
static on_state_change_ptr on_state_change;
static on_stream_changed_ptr on_stream_changed;
static on_settings_changed_ptr on_settings_changed;
static on_report_options_ptr on_report_options;
static driver_reset_ptr driver_reset;
static control_signals_callback_ptr core_control;
static stepper_interrupt_callback_ptr core_step;

// --- Small helpers ---

static void write_line (const char *text)
{
    hal.stream.write(text);
    hal.stream.write(ASCII_EOL);
}

static void write_message (const char *kind, const char *text)
{
    hal.stream.write("[MSG:");
    hal.stream.write(kind);
    hal.stream.write(text);
    write_line("]");
}

static void answer (hc_error_t error, const char *text)
{
    if(error == HC_OK)
        write_line("ok");
    else {
        if(*text)
            write_message("Err: ", text);
        hal.stream.write("error:");
        write_line(uitoa(error));
    }
}

// ms since then. `since` may be set by an interrupt, so it has to be read before the clock.
static uint32_t elapsed (volatile uint32_t *since)
{
    uint32_t before = *since;

    return hal.get_elapsed_ticks() - before;
}

static bool link_ok (void)
{
    return link.seen && elapsed(&link.last) <= (uint32_t)(config.link_timeout * 1000.0f);
}

static bool paused (void)
{
    return state_get() == STATE_HOLD && sys.holding_state == Hold_Complete;
}

static bool homed (void)
{
    return (sys.homed.mask & AXES_BITMASK) == AXES_BITMASK;
}

static bool being_reset (void)
{
    return sys.abort || sys.rt_exec_alarm || (sys.rt_exec_state & EXEC_RESET);
}

static void get_position (double position[HC_AXES])
{
    uint_fast8_t i;

    for(i = 0; i < HC_AXES; i++)
        position[i] = (double)sys.position[i] / (double)settings.axis[i].steps_per_mm;
}

static float power_limit (void)
{
    float possible = config.supply_voltage * config.supply_voltage / config.wire_resistance;

    return min(config.max_power, possible);
}

static void get_limits (hc_limits_t *limits)
{
    uint_fast8_t i;

    for(i = 0; i < HC_AXES; i++)
        limits->travel[i] = -settings.axis[i].max_travel;
    limits->span = config.wire_span;
    limits->max_extension = config.wire_extension;
    limits->max_power = power_limit();
    limits->max_stationary_hot = config.max_stationary_hot;
    limits->homed = homed();
}

// --- Heat ---

// The only place that decides about the heat. Also called from interrupts.
static float heat_wanted (void)
{
    sys_state_t state = state_get();
    float power;

    if((state & BUSY_STATES) || being_reset() || !link_ok())
        return 0.0f;

    if(job.active) {
        if(job.drop || job.cold)
            return 0.0f;
        power = job.power * (float)job.power_override / 100.0f;
        if(paused() && !job.reheating)
            power *= config.pause_power / 100.0f;
    } else
        power = state == STATE_HOLD ? 0.0f : manual_power;

    return power > 0.0f ? min(power, power_limit()) : 0.0f;
}

static float duty_for (float power)
{
    float duty = power * config.wire_resistance / (config.supply_voltage * config.supply_voltage);

    return duty > 1.0f ? 1.0f : duty;
}

static void heat_apply (void)
{
    spindle_ptrs_t *output = spindle_get(0);

    heat_now = heat_wanted();
    if(output && output->set_state) {
        if(heat_now > 0.0f)     // the output is set up in "rpm", of which rpm_max is always on
            output->set_state(output, (spindle_state_t){ .on = On }, duty_for(heat_now) * output->rpm_max);
        else
            output->set_state(output, (spindle_state_t){0}, 0.0f);
    }
}

// Not from interrupts.
static void heat_update (void)
{
    hal.irq_disable();
    heat_apply();
    hal.irq_enable();
}

// Called by the stepper interrupt when a move begins whose power differs from the one before.
ISR_CODE static void ISR_FUNC(on_move_power)(spindle_ptrs_t *spindle, float power)
{
    UNUSED(spindle);

    if(job.active) {
        job.power = power;
        heat_apply();
    }
}

// While the motors run, the connection is also watched from here, in case the program itself is
// kept waiting, for example by a USB cable that was pulled out in the middle of a report.
ISR_CODE static void ISR_FUNC(on_step)(void)
{
    if(heat_now > 0.0f && !link_ok())
        heat_apply();
    core_step();
}

static void set_job_power (float power)
{
    job.power = power;
    heat_update();
}

static bool sensor_wanted (void)
{
    return config.shunt > 0.0f && sensor.present;
}

#if HEATCUT_SENSOR

static void raise_alarm (alarm_code_t alarm, const char *text)
{
    latched_alarm = alarm;
    mc_reset();
    system_set_exec_alarm(alarm);
    manual_power = 0.0f;
    heat_update();
    write_message("Err: ", text);
}

#endif

static void measure (void)
{
#if HEATCUT_SENSOR
    float duty, full_current, current;
    uint32_t now = hal.get_elapsed_ticks();

    if(sensor.look) {
        sensor.look = sensor.valid = false;
        if(config.shunt > 0.0f && !(sensor.present = heatcut_sensor_init()))
            write_message("Warning: ", "the current sensor does not answer");
    }
    if(!sensor_wanted() || now - sensor.last < SENSOR_INTERVAL)
        return;
    sensor.last = now;
    if(!(sensor.valid = heatcut_sensor_read(&sensor.supply, &sensor.shunt_voltage)))
        return;

    duty = duty_for(heat_now);
    current = sensor.shunt_voltage / (config.shunt / 1000.0f);
    full_current = sensor.supply / config.wire_resistance;

    if((state_get() & (STATE_ALARM|STATE_ESTOP)) || being_reset())
        sensor.suspicious = 0;
    else if(duty >= SMALLEST_CHECKED_DUTY ? current >= NO_CURRENT_FRACTION * duty * full_current
             : duty > 0.0f || current <= STRAY_CURRENT_FRACTION * config.supply_voltage / config.wire_resistance)
        sensor.suspicious = 0;
    else if(++sensor.suspicious >= NO_CURRENT_READINGS) {
        sensor.suspicious = 0;
        if(duty > 0.0f)
            raise_alarm(ALARM_NO_CURRENT, "no heater current: wire broken");
        else
            raise_alarm(ALARM_STRAY_CURRENT, "current flows although the heater is off: switch off its supply");
    }
#endif
}

// --- Status report ---

static char *add (char *to, const char *text)
{
    while((*to = *text++))
        to++;

    return to;
}

static char *add_float (char *to, float value, uint_fast8_t decimals)
{
    return add(to, ftoa(value, decimals));
}

static char *add_state (char *to)
{
    sys_state_t state = state_get();
    uint_fast16_t alarm = latched_alarm;

    if(state == STATE_ESTOP)
        return add(to, "Alarm:10");
    if(alarm || (state & (STATE_ALARM|STATE_SLEEP|STATE_CHECK_MODE|STATE_SAFETY_DOOR|STATE_TOOL_CHANGE)))
        return add(add(to, "Alarm:"), uitoa(alarm ? alarm : ALARM_NOT_HOMED));
    if(state == STATE_HOMING)
        return add(to, "Home");
    if(state == STATE_JOG)
        return add(to, "Jog");
    if(job.active) {
        if(paused())
            return add(to, "Hold:0");
        return add(to, job.drop || state == STATE_HOLD ? "Hold:1" : "Run");
    }

    return add(to, homed() ? "Idle" : "Alarm:11");
}

static void write_status (void)
{
    static const char letters[] = "XYZA";
    char text[256], *to = text;
    float position[N_AXIS], root;
    uint8_t switches;
    uint_fast8_t i;

    system_convert_array_steps_to_mpos(position, sys.position);

    *to++ = '<';
    to = add(add_state(to), "|MPos:");
    for(i = 0; i < N_AXIS; i++) {
        if(i)
            *to++ = ',';
        to = add_float(to, position[i], 3);
    }
    to = add_float(add(to, "|FS:"), st_get_realtime_rate(), 1);
    to = add_float(add(to, ","), heat_now, 1);
    if((switches = limit_signals_merge(hal.limits.get_state()).mask & AXES_BITMASK)) {
        to = add(to, "|Pn:");
        for(i = 0; i < N_AXIS; i++)
            if(switches & bit(i))
                *to++ = letters[i];
    }
    to = add(add(to, "|H:"), homed() ? "1," : "0,");
    to = add(to, uitoa(sys.homed.mask & AXES_BITMASK));
    to = add_float(add(to, "|HC:"), heat_now, 1);
    *to++ = ',';
    if(sensor_wanted() && sensor.valid) {
        // Effective values, so that voltage times current is the power and voltage by current
        // the resistance, although the PWM switches the full supply voltage.
        root = sqrtf(duty_for(heat_now));
        to = add(add_float(to, sensor.supply * root, 2), ",");
        to = add_float(to, root > 0.0f ? sensor.shunt_voltage / (config.shunt / 1000.0f) / root : 0.0f, 3);
    } else
        *to++ = ',';
    to = add(to, job.active && job.reheating ? ",1" : ",0");
    if(job.active && !(state_get() & (STATE_ALARM|STATE_ESTOP)) && !being_reset()) {
        plan_block_t *block = plan_get_current_block();

        if(block && !block->condition.jog_motion && block->line_number > 0)
            job.line = (uint32_t)block->line_number;
        to = add(add(to, "|Ov:"), uitoa(job.speed_override));
        to = add(add(to, ",100,"), uitoa(job.power_override));
        to = add(add(to, "|HCJ:"), uitoa(job.line));
        to = add(add(to, ","), uitoa(store.lines));
        to = add(add(to, ","), job.name);
    }
    add(to, ">" ASCII_EOL);
    hal.stream.write(text);
}

// --- Real-time bytes, mostly from the interrupt that receives them ---

static void pause_job (void)
{
    if(!job.active || job.drop)
        return;
    if(state_get() == STATE_HOLD) {
        if(job.reheating) {
            job.reheating = false;
            system_clear_exec_state_flag(EXEC_CYCLE_START);
        }
    } else
        system_set_exec_state_flag(EXEC_FEED_HOLD);
}

static void stop_all (void)
{
    manual_power = 0.0f;
    if(job.active)
        job.drop = true;
    else if(state_get() == STATE_JOG)
        system_set_exec_state_flag(EXEC_MOTION_CANCEL);
    heat_apply();
}

// STOP: no heat and no motion, but a job can be resumed
static void hold_all (void)
{
    manual_power = 0.0f;
    if(job.active) {
        job.cold = true;
        job.resume_wanted = false;
        pause_job();
    } else if(state_get() == STATE_JOG)
        system_set_exec_state_flag(EXEC_MOTION_CANCEL);
    heat_apply();
}

static void change (volatile int16_t *value, int16_t by)
{
    if(job.active)
        *value = by ? constrain(*value + by, OVERRIDE_MIN, OVERRIDE_MAX) : 100;
}

// Returns true for bytes that are not part of a line.
ISR_CODE static bool ISR_FUNC(on_byte)(uint8_t c)
{
    switch(c) {

        case 0xC0:
            link.last = hal.get_elapsed_ticks();
            link.seen = true;
            return true;

        case 0xC1:
            hold_all();
            return true;

        case CMD_STATUS_REPORT_LEGACY:
        case CMD_STATUS_REPORT:
        case CMD_STATUS_REPORT_ALL:
            report_wanted = true;
            return true;

        case CMD_FEED_HOLD_LEGACY:
        case CMD_FEED_HOLD:
            pause_job();
            return true;

        case CMD_CYCLE_START_LEGACY:
        case CMD_CYCLE_START:
            job.resume_wanted = job.active;
            return true;

        case CMD_STOP:
            stop_all();
            return true;

        case CMD_JOG_CANCEL:
            if(state_get() == STATE_JOG)
                system_set_exec_state_flag(EXEC_MOTION_CANCEL);
            return true;

        case CMD_RESET:
            if(!hal.control.get_state().e_stop)
                latched_alarm = 0;
            // fall through
        case CMD_SOFT_ESTOP:
            manual_power = 0.0f;
            core_realtime(c);
            heat_apply();
            return true;

        case CMD_OVERRIDE_FEED_RESET: change(&job.speed_override, 0); return true;
        case CMD_OVERRIDE_FEED_COARSE_PLUS: change(&job.speed_override, 10); return true;
        case CMD_OVERRIDE_FEED_COARSE_MINUS: change(&job.speed_override, -10); return true;
        case CMD_OVERRIDE_FEED_FINE_PLUS: change(&job.speed_override, 1); return true;
        case CMD_OVERRIDE_FEED_FINE_MINUS: change(&job.speed_override, -1); return true;
        case CMD_OVERRIDE_SPINDLE_RESET: change(&job.power_override, 0); return true;
        case CMD_OVERRIDE_SPINDLE_COARSE_PLUS: change(&job.power_override, 10); return true;
        case CMD_OVERRIDE_SPINDLE_COARSE_MINUS: change(&job.power_override, -10); return true;
        case CMD_OVERRIDE_SPINDLE_FINE_PLUS: change(&job.power_override, 1); return true;
        case CMD_OVERRIDE_SPINDLE_FINE_MINUS: change(&job.power_override, -1); return true;

        default:
            // Everything else that grblHAL would act on, such as opening a safety door, has no
            // meaning here. Other control characters and bytes are left to the lines.
            return c >= 0x80 && c < 0xC0;
    }
}

// Buttons wired to the board
ISR_CODE static void ISR_FUNC(on_control_signals)(control_signals_t signals)
{
    if(!signals.deasserted) {
        if(signals.feed_hold)
            pause_job();
        if(signals.cycle_start)
            job.resume_wanted = job.active;
        if(signals.e_stop || signals.reset || signals.motor_fault)
            manual_power = 0.0f;
    }
    signals.feed_hold = signals.cycle_start = signals.safety_door_ajar = Off;
    core_control(signals);
    heat_apply();
}

// --- Things to look after all the time ---

static void forget_motion (void)
{
    plan_reset();
    st_reset();
    sync_position();
}

static void watch_link (void)
{
    if(link_ok())
        return;

    // Nothing is written here: with the cable pulled out, writing can block.
    if(job.active) {
        if(!job.cold && !job.drop) {
            job.cold = say_paused = true;
            heat_update();
            pause_job();
        }
    } else {
        if(state_get() == STATE_JOG && !link.jog_cancelled) {
            link.jog_cancelled = true;
            system_set_exec_state_flag(EXEC_MOTION_CANCEL);
        }
        if(manual_power > 0.0f) {
            manual_power = 0.0f;
            say_heater_off = true;
            heat_update();
        }
    }
}

static void look_after_job (void)
{
    if(job.speed_override_used != job.speed_override) {
        job.speed_override_used = job.speed_override;
        plan_feed_override(job.speed_override, DEFAULT_RAPID_OVERRIDE);
    }

    if(job.drop) {
        if(paused()) {
            forget_motion();
            state_set(STATE_IDLE);
        } else if(state_get() == STATE_CYCLE)
            system_set_exec_state_flag(EXEC_MOTION_CANCEL);
        return;
    }

    if(!paused()) {
        job.resume_wanted = false;
        return;
    }
    job.held = true;
    if(job.resume_wanted) {
        job.resume_wanted = false;
        if(!job.reheating) {
            job.cold = job.starting = false;
            job.reheat_until = hal.get_elapsed_ticks() + (job.power > 0.0f ? (uint32_t)(config.reheat_time * 1000.0f) : 0);
            job.reheating = true;
            heat_update();
        }
    }
    if(job.reheating && !job.starting && (int32_t)(hal.get_elapsed_ticks() - job.reheat_until) >= 0) {
        job.starting = true;
        system_set_exec_state_flag(EXEC_CYCLE_START);
    }
}

static void read_lines (void);

// grblHAL calls this from all of its loops, also while it waits for a motion or in an alarm.
static void on_realtime (sys_state_t state)
{
    static uint32_t last = 0;
    uint32_t now = hal.get_elapsed_ticks();

    watch_link();
    if(now != last) {       // grblHAL switches the output off on its own at times, so set it again
        last = now;
        heat_update();
    }

    if(!in_poll) {          // writing calls this again if the computer reads slowly
        in_poll = true;
        measure();
        if(job.active)
            look_after_job();
        if(busy || state == STATE_ESTOP)
            read_lines();   // the main loop does not get to it
        if(upload.active && elapsed(&upload.last) > UPLOAD_TIMEOUT) {
            upload.active = false;
            if(link_ok())
                answer(HC_UPLOAD_FAILED, "upload timed out");
        }
        if(link_ok()) {
            if(say_paused)
                write_message("Warning: ", "connection lost, job paused");
            if(say_heater_off)
                write_message("Warning: ", "connection lost, heater off");
            say_paused = say_heater_off = false;
        }
        if(report_wanted) {
            report_wanted = false;
            write_status();
        }
        in_poll = false;
    }

    on_execute_realtime(state);
}

static void on_state (sys_state_t state)
{
    if(state & (STATE_ALARM|STATE_ESTOP)) {
        sys.homed.mask = 0;
        manual_power = 0.0f;
        switch(sys.alarm) {
            case Alarm_None:
            case Alarm_AbortCycle:
            case Alarm_HomingFailReset:
            case Alarm_HomingRequired:
            case Alarm_EStop:
                break;
            default:
                if(!latched_alarm)
                    latched_alarm = sys.alarm;
                break;
        }
    }
    if(state != STATE_HOLD)
        job.reheating = job.starting = false;
    if(state != STATE_JOG)
        link.jog_cancelled = false;
    if(state == STATE_IDLE && job.active && job.drop)
        forget_motion();
    heat_update();

    if(on_state_change)
        on_state_change(state);
}

static void on_reset (void)
{
    if(sys.reset_pending) {
        sys.homed.mask = 0;
        manual_power = 0.0f;
        upload.active = false;
        input.length = 0;
        input.too_long = false;
        passed.next = NULL;
        start_job = start_homing = false;
        heat_update();
    }
    driver_reset();
}

// --- Running a job ---

static bool wait_for_standstill (void)
{
    return protocol_buffer_synchronize() && !job.drop;
}

static bool dwell (float duration)
{
    uint32_t last = hal.get_elapsed_ticks(), left = (uint32_t)(duration * 1000.0f + 0.5f);

    job.held = false;
    while(left && protocol_execute_realtime() && !job.drop) {   // stays in there during a pause
        uint32_t now = hal.get_elapsed_ticks();

        if(job.held)    // the wire was cold, so that time does not count
            job.held = false;
        else
            left -= min(left, now - last);
        last = now;
    }

    return !ABORTED && !job.drop;
}

static bool move_to (const hc_item_t *item, int32_t steps[N_AXIS])
{
    plan_line_data_t plan;
    float target[N_AXIS];
    int32_t step;
    bool moves = false;
    uint_fast8_t i;

    for(i = 0; i < N_AXIS; i++) {
        target[i] = (float)item->target[i];
        step = lroundf(target[i] * settings.axis[i].steps_per_mm);
        moves |= step != steps[i];
        steps[i] = step;
    }
    if(!moves)      // less than one step
        return true;

    plan_data_init(&plan);
    plan.condition.target_valid = plan.condition.target_validated = On;
    plan.condition.no_feed_override = Off;
    plan.condition.rapid_motion = item->rapid;
    plan.condition.inverse_time = item->inverse_time;
    plan.feed_rate = item->rapid ? 0.0f : item->feed;
    plan.line_number = item->line;
    plan.spindle.hal = &wire;
    plan.spindle.state = (spindle_state_t){ .on = On };
    plan.spindle.rpm = item->power;
    mc_line(target, &plan);

    return !ABORTED && !job.drop;
}

static void run_job (void)
{
    hc_limits_t limits;
    hc_reader_t reader;
    hc_item_t item;
    double position[HC_AXES];
    int32_t steps[N_AXIS];
    bool ok = true;

    get_limits(&limits);
    get_position(position);
    memcpy(steps, sys.position, sizeof(steps));
    hc_reader_init(&reader, &limits, &store, position);
    busy = true;

    while(ok && hc_next(&reader, &item) != HC_END) {
        if(item.kind == HC_ERROR) {     // cannot happen: the same was checked before the start
            job.drop = true;
            break;
        }
        if(item.set_heater && (ok = wait_for_standstill())) {
            job.line = item.line;
            set_job_power(item.power);
        }
        if(ok && item.kind == HC_DWELL && (ok = wait_for_standstill())) {
            job.line = item.line;
            ok = dwell(item.duration);
        } else if(ok && item.kind == HC_MOVE)
            ok = move_to(&item, steps);
    }
    ok = ok && wait_for_standstill();

    while(state_get() != STATE_IDLE && protocol_execute_realtime());
    if(!ABORTED)
        forget_motion();
    system_clear_exec_state_flag(EXEC_FEED_HOLD|EXEC_CYCLE_START|EXEC_MOTION_CANCEL);

    busy = false;
    job.active = job.drop = job.cold = job.reheating = false;
    job.power = 0.0f;
    manual_power = 0.0f;
    heat_update();
    plan_feed_override(DEFAULT_FEED_OVERRIDE, DEFAULT_RAPID_OVERRIDE);
    if(ok && !ABORTED)
        write_message("Job finished: ", job.name);
}

// --- Homing ---

// A switch that is already pressed must release first. If it is stuck, seeking would leave its
// tower behind while the other one drives away, and tear the wire.
static bool release_switches (void)
{
    axes_signals_t pressed = { .mask = limit_signals_merge(hal.limits.get_state()).mask & AXES_BITMASK };
    plan_line_data_t plan;
    float target[N_AXIS];
    uint_fast8_t i;

    if(!pressed.mask)
        return true;

    plan_data_init(&plan);
    plan.condition.system_motion = plan.condition.no_feed_override = On;
    plan.feed_rate = settings.axis[Z_AXIS].homing_seek_rate;
    system_convert_array_steps_to_mpos(target, sys.position);
    for(i = 0; i < N_AXIS; i++)
        if(pressed.mask & bit(i))
            target[i] += settings.homing.pulloff;

    if(plan_buffer_line(target, &plan)) {
        sys.step_control.flags = 0;
        sys.step_control.execute_sys_motion = On;
        sys.homing_axis_lock.mask = pressed.mask;
        st_prep_buffer();
        st_wake_up();
        while(!(sys.rt_exec_state & (EXEC_RESET|EXEC_CYCLE_COMPLETE))) {
            st_prep_buffer();
            task_execute(false);
        }
        hal.delay_ms(settings.homing.debounce_delay, NULL);
    }

    if(sys.rt_exec_state & EXEC_RESET)
        system_set_exec_alarm(Alarm_HomingFailReset);
    else if(limit_signals_merge(hal.limits.get_state()).mask & pressed.mask)
        system_set_exec_alarm(Alarm_FailPulloff);
    if(sys.rt_exec_alarm) {
        mc_reset();
        protocol_execute_realtime();
        return false;
    }
    system_clear_exec_state_flag(EXEC_CYCLE_COMPLETE);
    st_reset();
    sys.step_control.flags = 0;

    return true;
}

static void home (void)
{
    uint_fast8_t i;
    status_code_t status;

    busy = true;
    if(release_switches()) {
        status = mc_homing_cycle((axes_signals_t){0});
        if(!sys.abort && status == Status_OK) {
            // The switches are at 0, and the axes have backed off from them.
            for(i = 0; i < N_AXIS; i++)
                sys.position[i] = lroundf(settings.homing.pulloff * settings.axis[i].steps_per_mm);
            sync_position();
#if GRBL_BUILD > 20261117   // before, grblHAL worked this out from the homed axes each time
            sys.flags.homing_required = Off;
#endif
            state_set(STATE_IDLE);
            st_go_idle();
        } else if(!sys.abort && !sys.rt_exec_alarm && !(state_get() & (STATE_ALARM|STATE_ESTOP))) {
            state_set(STATE_IDLE);
            system_raise_alarm(Alarm_HomingRequired);
        }
    }
    busy = false;
}

// --- Lines ---

static hc_error_t require_ready (char *message)
{
    if(state_get() == STATE_ESTOP) {
        strcpy(message, "emergency stop is active");
        return HC_EMERGENCY_STOP;
    }
    if(!job.active && state_get() != STATE_HOMING && (latched_alarm || (state_get() & STATE_ALARM) || !homed())) {
        strcpy(message, "home the machine first");
        return HC_HOMING_REQUIRED;
    }
    if(job.active || start_job || start_homing || state_get() != STATE_IDLE) {
        strcpy(message, "the machine is busy");
        return HC_WRONG_STATE;
    }

    return HC_OK;
}

// For a jog or heat by hand, which must also free a wire from the foam before homing: homing lowers it.
static hc_error_t require_unlocked (char *message)
{
    if(!homed() && !job.active && !start_job && !start_homing && !latched_alarm && !being_reset()
        && !hal.control.get_state().e_stop && state_get() == STATE_ALARM)
        state_set(STATE_IDLE);      // still reported as not homed
    if(!homed() && !job.active && !start_job && !start_homing && !latched_alarm && state_get() == STATE_IDLE)
        return HC_OK;

    return require_ready(message);
}

static hc_error_t command_home (char *message)
{
    if(state_get() == STATE_ESTOP || hal.control.get_state().e_stop) {
        strcpy(message, "emergency stop is active");
        return HC_EMERGENCY_STOP;
    }
    if(latched_alarm) {
        strcpy(message, "reset the alarm first");
        return HC_WRONG_STATE;
    }
    if(job.active || start_job || start_homing || !(state_get() == STATE_IDLE || state_get() == STATE_ALARM)) {
        strcpy(message, "the machine is busy");
        return HC_WRONG_STATE;
    }
    manual_power = 0.0f;
    heat_update();
    start_homing = true;
    sys.homed.mask = 0;
    state_set(STATE_HOMING);

    return HC_OK;
}

static hc_error_t command_jog (const char *text, char *message)
{
    hc_limits_t limits;
    hc_jog_t jog;
    double start[HC_AXES];
    float target[N_AXIS];
    plan_line_data_t plan;
    hc_error_t error;
    uint_fast8_t i;

    if((error = require_unlocked(message)))
        return error;
    get_limits(&limits);
    get_position(start);
    if((error = hc_read_jog(&limits, text, start, &jog, message)) || !jog.moves)
        return error;

    for(i = 0; i < N_AXIS; i++)
        target[i] = (float)jog.target[i];
    plan_data_init(&plan);
    plan.condition.jog_motion = plan.condition.no_feed_override = On;
    plan.condition.target_valid = plan.condition.target_validated = On;
    plan.feed_rate = jog.feed;
    sync_position();
    sys.flags.allow_pending_jog = On;
    mc_line(target, &plan);
    if(state_get() == STATE_IDLE && plan_get_current_block()) {
        state_set(STATE_JOG);
        st_prep_buffer();
        st_wake_up();
    }

    return HC_OK;
}

static hc_error_t command_heater (const char *line, char *message)
{
    hc_limits_t limits;
    float power;
    hc_error_t error;

    if((error = hc_read_heater(line, &power, message)))
        return error;
    if(!(power == 0.0f && state_get() == STATE_JOG)) {
        if((error = require_unlocked(message)))
            return error;
        get_limits(&limits);
        if((error = hc_check_power(&limits, power, message)))
            return error;
    }
    manual_power = power;
    heat_update();

    return HC_OK;
}

static hc_error_t command_run (const char *name, char *message)
{
    hc_limits_t limits;
    hc_item_t item;
    double position[HC_AXES];
    hc_error_t error;

    if((error = require_ready(message)))
        return error;
    if(!*stored_name || strcmp(name, stored_name)) {
        strcpy(message, "no job of that name");
        return HC_NO_SUCH_JOB;
    }
    get_limits(&limits);
    get_position(position);
    if(hc_check(&limits, &store, position, &item) == HC_ERROR) {
        strcat(strcat(strcpy(message, "line "), uitoa(item.line)), ": ");
        strncat(message, item.message, HC_MESSAGE - 1);
        return item.error;
    }

    strcpy(job.name, stored_name);
    manual_power = 0.0f;
    job.power = 0.0f;
    job.power_override = job.speed_override = job.speed_override_used = 100;
    job.line = 1;
    job.drop = job.cold = job.reheating = job.starting = job.resume_wanted = false;
    job.active = start_job = true;
    heat_update();

    return HC_OK;
}

static hc_error_t command_upload (const char *text, char *message)
{
    const char *c = text;
    char *end;
    uint_fast8_t length = 0, digits = 0;
    unsigned long lines;

    while((*c >= 'A' && *c <= 'Z') || (*c >= 'a' && *c <= 'z') || (*c >= '0' && *c <= '9') || *c == '_' || *c == '.' || *c == '-') {
        c++;
        length++;
        if(length > MAX_NAME)
            goto malformed;
    }
    if(length == 0 || *c++ != ',' || *c < '0' || *c > '9')
        goto malformed;
    lines = strtoul(c, &end, 10);
    if(end - c > 7 || lines < 1 || lines > MAX_JOB_LINES || *end++ != ',')
        goto malformed;
    for(c = end; (*c >= '0' && *c <= '9') || (*c >= 'a' && *c <= 'f'); c++)
        digits++;
    if(digits != 8 || *c)
        goto malformed;

    if(job.active || start_job || start_homing || latched_alarm || !(state_get() == STATE_IDLE || (state_get() == STATE_ALARM))) {
        strcpy(message, "the machine is busy or in alarm");
        return HC_WRONG_STATE;
    }

    hc_store_clear(&store);
    memcpy(stored_name, text, length);
    stored_name[length] = '\0';
    upload.expected = lines;
    upload.sent_crc = strtoul(end, NULL, 16);
    upload.crc = 0;
    upload.last = hal.get_elapsed_ticks();
    upload.active = true;

    return HC_OK;

malformed:
    strcpy(message, "expected $HCU=<name>,<lines>,<crc>");
    return HC_MALFORMED;
}

static hc_error_t upload_line (const char *line, char *message)
{
    hc_limits_t limits;
    hc_item_t item;
    double position[HC_AXES];

    upload.last = hal.get_elapsed_ticks();
    upload.crc = hc_crc32(hc_crc32(upload.crc, line, strlen(line)), "\n", 1);
    hc_store_line(&store, line);
    if(store.lines < upload.expected)
        return HC_OK;

    upload.active = false;
    if(upload.crc != upload.sent_crc) {
        *stored_name = '\0';
        strcpy(message, "the job arrived damaged");
        return HC_UPLOAD_FAILED;
    }
    if(store.overflow) {
        *stored_name = '\0';
        strcpy(message, "the job is too large for the memory of the board");
        return HC_UPLOAD_FAILED;
    }
    get_limits(&limits);
    get_position(position);
    if(hc_check(&limits, &store, position, &item) == HC_ERROR) {
        *stored_name = '\0';
        strcat(strcat(strcpy(message, "line "), uitoa(item.line)), ": ");
        strncat(message, item.message, HC_MESSAGE - 1);
        return item.error;
    }

    return HC_OK;
}

// What grblHAL may execute itself: information, settings and entering the boot loader. Its own
// homing, unlocking, file and start-up commands would get around the rules of this plugin.
static bool core_may_have (const char *line)
{
    static const char *const allowed[] = {
        "$", "$$", "$+", "$#", "$I+", "$HELP", "$N", "$E", "$EA", "$EE", "$EG", "$ES", "$PINS", "$PINSTATE",
        "$SPINDLES", "$DFU", "$REBOOT", "M122", "M122I"
    };
    uint_fast8_t i;

    if(line[0] == '$' && line[1] >= '0' && line[1] <= '9')
        return true;
    if(!strncmp(line, "$HELP ", 6) || !strncmp(line, "$ES=", 4) || !strncmp(line, "$RST=", 5))
        return true;
    for(i = 0; i < sizeof(allowed) / sizeof(allowed[0]); i++)
        if(!strcmp(line, allowed[i]))
            return true;

    return false;
}

static void pass_to_core (const char *line)
{
    strcat(strcpy(passed.text, line), "\n");
    passed.next = passed.text;
}

// Returns false if grblHAL shall execute the line and answer it.
static bool command (char *line)
{
    char upper[HC_MAX_LINE + 1], message[HC_MESSAGE + 24] = "", *c;
    hc_error_t error = HC_OK;
    bool idle = !job.active && !start_job && !start_homing && (state_get() == STATE_IDLE || state_get() == STATE_ALARM);

    while(*line == ' ' || *line == '\t')
        line++;
    for(c = line + strlen(line); c > line && (c[-1] == ' ' || c[-1] == '\t'); *--c = '\0');
    for(c = upper; (*c = CAPS(*line)); c++, line++);
    line -= c - upper;

    if(!*line)
        ;
    else if(!strcmp(upper, "$I")) {
        write_line(AXES_LINE);
        write_line(PROTOCOL_LINE);
        if(idle) {
            pass_to_core("$I");
            return false;
        }
    } else if(!strcmp(upper, "$H"))
        error = command_home(message);
    else if(!strcmp(upper, "$X")) {
        strcpy(message, "reset and home the machine instead");
        error = HC_HOMING_REQUIRED;
    } else if(!strncmp(upper, "$J=", 3))
        error = command_jog(line + 3, message);
    else if(!strncmp(upper, "$HCU=", 5))
        error = command_upload(line + 5, message);
    else if(!strncmp(upper, "$F=", 3))
        error = command_run(line + 3, message);
    else if(core_may_have(upper)) {
        if(idle) {
            pass_to_core(line);
            return false;
        }
        if(strcmp(upper, "$")) {    // a single $ is what HeatCut sends when it connects
            strcpy(message, "the machine is busy");
            error = HC_WRONG_STATE;
        }
    } else if(*line == '$') {
        strcpy(message, "unknown command");
        error = HC_UNKNOWN_COMMAND;
    } else
        error = command_heater(line, message);

    answer(error, message);

    return true;
}

// Returns false if grblHAL shall execute the line.
static bool end_of_line (void)
{
    char message[HC_MESSAGE + 24] = "";
    hc_error_t error;
    bool too_long = input.too_long, done = true;
    const char *c;

    input.text[input.length] = '\0';
    if(upload.active) {     // a line that is too long is stored as such, and refused in the end
        error = upload_line(input.text, message);
        answer(error, message);
    } else {
        for(c = input.text; *c && (uint8_t)*c < 127; c++);
        if(too_long || *c)
            answer(HC_MALFORMED, "line too long or not ASCII");
        else
            done = command(input.text);
    }
    input.length = 0;
    input.too_long = false;

    return done;
}

// Take what has arrived. Stops after a line that has work to do or belongs to grblHAL.
static void read_lines (void)
{
    int32_t c;

    while(!start_job && !start_homing && !passed.next && (c = stream_read()) != SERIAL_NO_DATA) {
        if(c == ASCII_CAN) {
            input.length = 0;
            input.too_long = false;
        } else if(c == ASCII_LF) {
            if(!end_of_line())
                return;
        } else if(c != ASCII_CR) {
            if(input.length <= HC_MAX_LINE)
                input.text[input.length++] = (char)c;
            else
                input.too_long = true;
        }
    }
}

// grblHAL's main loop asks for the next character here. Jobs and homing run from here, because
// this is the one place where nothing else is going on.
static int32_t read_filtered (void)
{
    if(passed.next == NULL && !busy) {
        read_lines();
        if(start_job) {
            start_job = false;
            run_job();
        } else if(start_homing) {
            start_homing = false;
            home();
        }
    }
    if(passed.next) {
        char c = *passed.next++;

        if(*passed.next == '\0')
            passed.next = NULL;
        return c;
    }

    return SERIAL_NO_DATA;
}

// --- Setting up ---

static void take_stream (void)
{
    if(hal.stream.read != read_filtered) {
        stream_read = hal.stream.read;
        hal.stream.read = read_filtered;
    }
    if(hal.stream.set_enqueue_rt_handler) {
        enqueue_realtime_command_ptr previous = hal.stream.set_enqueue_rt_handler(on_byte);

        if(previous != on_byte)
            core_realtime = previous;
    }
}

static void stream_changed (void)
{
    take_stream();
    if(on_stream_changed)
        on_stream_changed();
}

// What this machine needs from grblHAL, whatever is stored on the board
static void settings_changed (settings_t *settings, settings_changed_flags_t changed)
{
    uint_fast8_t i;

    settings->mode = Mode_Standard;
    settings->flags.restore_after_feed_hold = Off;
    settings->flags.set_rpm_0_during_hold = Off;
    settings->flags.sleep_enable = Off;
    settings->report_interval = 0;              // status reports only when HeatCut asks,
    settings->status_report.when_homing = On;   // also during homing
    settings->parking.flags.enabled = Off;
    settings->steppers.is_rotary.mask = 0;
    settings->steppers.idle_lock_time = 255;    // the motors hold, so that a stopped cut can go on
    settings->limits.soft_enabled.mask = 0;     // checked here instead, together with the wire
    settings->homing.flags.enabled = settings->homing.flags.init_lock = On;
    settings->homing.flags.force_set_origin = settings->homing.flags.per_axis_feedrates = On;
    settings->homing.flags.manual = settings->homing.flags.override_locks = Off;
    settings->homing.flags.keep_on_reset = settings->homing.flags.single_axis_commands = Off;
    settings->homing.dir_mask.mask = AXES_BITMASK;
    // Both towers always move together: first up and down (Z, Y), then along (X, A).
    settings->homing.cycle[0].mask = bit(Z_AXIS)|bit(Y_AXIS);
    settings->homing.cycle[1].mask = bit(X_AXIS)|bit(A_AXIS);
    for(i = 2; i < N_AXIS; i++)
        settings->homing.cycle[i].mask = 0;

    on_settings_changed(settings, changed);
}

static void report_options (bool newopt)
{
    on_report_options(newopt);
    if(!newopt)
        report_plugin("HeatCut", VERSION);
}

void my_plugin_init (void)
{
    if(!(nvs_address = nvs_alloc(sizeof(heatcut_settings_t)))) {
        task_run_on_startup(report_warning, "HeatCut plugin failed to start: no memory for its settings");
        return;
    }
    settings_register(&setting_details);

    wire = (spindle_ptrs_t){
        .param = &wire_param,
        .cap = { .variable = On, .laser = On },
        .rpm_max = 1000000.0f,      // limited in heat_wanted()
        .update_rpm = on_move_power
    };
    wire_param.override_pct = 100;
    wire_param.hal = &wire;

    on_execute_realtime = grbl.on_execute_realtime;
    grbl.on_execute_realtime = on_realtime;
    on_state_change = grbl.on_state_change;
    grbl.on_state_change = on_state;
    on_stream_changed = grbl.on_stream_changed;
    grbl.on_stream_changed = stream_changed;
    on_settings_changed = grbl.on_settings_changed;
    grbl.on_settings_changed = settings_changed;
    on_report_options = grbl.on_report_options;
    grbl.on_report_options = report_options;
    driver_reset = hal.driver_reset;
    hal.driver_reset = on_reset;
    core_control = hal.control.interrupt_callback;
    hal.control.interrupt_callback = on_control_signals;
    core_step = hal.stepper.interrupt_callback;
    hal.stepper.interrupt_callback = on_step;

    take_stream();
    sensor.look = true;
}
