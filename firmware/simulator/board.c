/*
  board.c - a pretended hot-wire cutter around grblHAL's PC simulator, for tests

  grblHAL's simulator has motors that count and nothing else. This adds the home switches at the
  low end of each axis, a wire with a current sensor, the emergency stop button and a record of
  what the wire heater output really did.

  Environment: HEATCUT_SIM_START  true position at the start, "X,Y,Z,A" in mm
               HEATCUT_SIM_FAULTS a file with any of the words: estop broken_wire stuck_mosfet
                                  stuck_x stuck_y stuck_z stuck_a   (read every 20 ms)
               HEATCUT_SIM_LOG    a file that gets a line for each change of the heater output:
                                  ms, share of the time it is on, steps X, Y, Z, A

  Copyright (c) 2026 the HeatCut authors
  GNU General Public License, version 3 or later, see ../heatcut/heatcut_job.h
*/

#include "driver.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "grbl/hal.h"
#include "heatcut/heatcut.h"

#define SUPPLY 36.0f    // V
#define WIRE 22.7f      // ohm
#define SHUNT 0.015f    // ohm

static volatile int32_t place[N_AXIS];  // where the axes really are, in steps
static float start[N_AXIS] = { 300.0f, 100.0f, 100.0f, 300.0f };
static volatile float duty;
static char faults[200];
static bool estop, placed;
static FILE *record;

static void (*pulse_start)(stepper_t *stepper);
static control_signals_t (*control_state)(void);
static on_execute_realtime_ptr on_execute_realtime;
static on_spindle_selected_ptr on_spindle_selected;

static void count_steps (stepper_t *stepper)
{
    uint_fast8_t i;

    for(i = 0; i < N_AXIS; i++)
        if(stepper->step_out.mask & bit(i))
            place[i] += stepper->dir_out.mask & bit(i) ? -1 : 1;
    pulse_start(stepper);
}

static limit_signals_t switches (void)
{
    static const char *const stuck[] = { "stuck_x", "stuck_y", "stuck_z", "stuck_a" };
    limit_signals_t signals = {0};
    uint_fast8_t i;

    for(i = 0; i < N_AXIS; i++)
        if((placed && place[i] <= 0) || strstr(faults, stuck[i]))
            signals.min.mask |= bit(i);

    return signals;
}

static home_signals_t home_switches (void)
{
    home_signals_t signals = {0};

    signals.a.mask = switches().min.mask;

    return signals;
}

static control_signals_t buttons (void)
{
    control_signals_t signals = control_state();

    signals.e_stop = estop;

    return signals;
}

static void set_heater (spindle_ptrs_t *spindle, spindle_state_t state, float rpm)
{
    float now = state.on ? rpm / spindle->rpm_max : 0.0f;

    if(now != duty) {
        duty = now;
        if(record)
            fprintf(record, "%u,%.4f,%d,%d,%d,%d\n", (unsigned)hal.get_elapsed_ticks(), now,
                     (int)place[0], (int)place[1], (int)place[2], (int)place[3]);
    }
}

static void spindle_selected (spindle_ptrs_t *spindle)
{
    spindle->set_state = set_heater;
    if(on_spindle_selected)
        on_spindle_selected(spindle);
}

static void look_at_faults (sys_state_t state)
{
    static uint32_t last = 0;
    const char *name = getenv("HEATCUT_SIM_FAULTS");
    uint32_t now = hal.get_elapsed_ticks();
    uint_fast8_t i;
    bool pressed;
    FILE *file;

    if(!placed && settings.axis[0].steps_per_mm > 0.0f) {
        for(i = 0; i < N_AXIS; i++)
            place[i] = (int32_t)(start[i] * settings.axis[i].steps_per_mm);
        placed = true;
    }

    if(name && now - last >= 20) {
        last = now;
        if((file = fopen(name, "r"))) {
            faults[fread(faults, 1, sizeof(faults) - 1, file)] = '\0';
            fclose(file);
        }
        pressed = strstr(faults, "estop");
        if(pressed != estop) {
            estop = pressed;
            if(pressed)
                hal.control.interrupt_callback(hal.control.get_state());
        }
    }

    on_execute_realtime(state);
}

bool heatcut_sensor_init (void)
{
    return true;
}

bool heatcut_sensor_read (float *supply, float *shunt)
{
    float on = strstr(faults, "stuck_mosfet") ? 1.0f : duty;

    *supply = SUPPLY;
    *shunt = strstr(faults, "broken_wire") ? 0.0f : on * SUPPLY / WIRE * SHUNT;

    return true;
}

extern void my_plugin_init (void);

void heatcut_board_init (void)
{
    const char *text;

    if((text = getenv("HEATCUT_SIM_START")))
        sscanf(text, "%f,%f,%f,%f", &start[0], &start[1], &start[2], &start[3]);
    if((text = getenv("HEATCUT_SIM_LOG")) && (record = fopen(text, "w")))
        setvbuf(record, NULL, _IOLBF, 0);

    pulse_start = hal.stepper.pulse_start;
    hal.stepper.pulse_start = count_steps;
    hal.limits.get_state = switches;
    hal.homing.get_state = home_switches;
    hal.signals_cap.e_stop = On;
    control_state = hal.control.get_state;
    hal.control.get_state = buttons;
    on_spindle_selected = grbl.on_spindle_selected;
    grbl.on_spindle_selected = spindle_selected;
    on_execute_realtime = grbl.on_execute_realtime;
    grbl.on_execute_realtime = look_at_faults;

    my_plugin_init();   // drivers for real boards do this, the simulator's does not
}
