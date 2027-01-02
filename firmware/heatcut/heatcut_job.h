/*
  heatcut_job.h - reads and checks HeatCut's cutting jobs

  Plain C without grblHAL or hardware, so that it can be tested on a PC against HeatCut's own
  reader (src/heatcut/simulator/gcode.py). The check before a job and the run itself use the
  same reader, so what is run is what was checked.

  Copyright (c) 2026 the HeatCut authors

  This file is free software: you can redistribute it and/or modify it under the terms of the
  GNU General Public License as published by the Free Software Foundation, either version 3 of
  the License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
  See <https://www.gnu.org/licenses/>.
*/

#ifndef HEATCUT_JOB_H
#define HEATCUT_JOB_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define HC_AXES 4        // X = left_x, Y = right_z, Z = left_z, A = right_x
#define HC_MAX_LINE 255  // characters
#define HC_MESSAGE 80    // bytes, for the text of an error

// Codes of docs/PROTOCOL.md
typedef enum {
    HC_OK = 0,
    HC_MALFORMED = 1,
    HC_UNKNOWN_COMMAND = 3,
    HC_WRONG_STATE = 8,
    HC_DIRECT_GCODE = 9,
    HC_OUT_OF_LIMITS = 15,
    HC_UNSUPPORTED = 20,
    HC_FEED_MISSING = 22,
    HC_OUT_OF_RANGE = 39,
    HC_HOMING_REQUIRED = 46,
    HC_EMERGENCY_STOP = 50,
    HC_UPLOAD_FAILED = 61,
    HC_NO_SUCH_JOB = 84
} hc_error_t;

typedef struct {
    float travel[HC_AXES];      // mm, every axis goes from 0 to this
    float span;                 // mm between the wire's holders when they are opposite each other
    float max_extension;        // mm the wire may get longer
    float max_power;            // W
    float max_stationary_hot;   // s
    bool homed;                 // otherwise positions mean nothing, and only some jogs are allowed
} hc_limits_t;

// The words of one line, in the form that is stored.
typedef struct {
    uint16_t codes;             // one bit for each G and M code, or HC_BAD_LINE
    uint16_t words;             // one bit for each letter that has a value
    double value[8];            // X Y Z A F S P N
} hc_line_t;

typedef struct {
    uint8_t *data;
    size_t size;
    size_t used;
    uint32_t lines;
    bool overflow;
} hc_store_t;

typedef enum {
    HC_NOTHING,
    HC_MOVE,
    HC_DWELL,
    HC_END,                     // of the program
    HC_ERROR
} hc_kind_t;

typedef struct {
    hc_kind_t kind;
    uint32_t line;              // from 1
    bool set_heater;            // stop, then change the power, before the move or dwell
    float power;                // W, valid with set_heater and for moves
    double target[HC_AXES];     // mm
    bool rapid;                 // G0, as fast as the axes allow
    bool inverse_time;
    float feed;                 // mm/min, or 1/min with inverse_time
    float duration;             // s
    hc_error_t error;
    char message[HC_MESSAGE];
} hc_item_t;

typedef struct {
    const hc_limits_t *limits;
    const hc_store_t *store;
    size_t at;
    uint32_t line;
    double position[HC_AXES];
    double offset[HC_AXES];
    bool linear, relative, inverse_time, heater_on, has_cut;
    double feed;                // NAN = none yet
    double power_word;
} hc_reader_t;

typedef struct {
    bool moves;
    double target[HC_AXES];
    float feed;                 // mm/min along the four-axis path
} hc_jog_t;

void hc_store_clear (hc_store_t *store);
// Never fails here: a bad line is stored as such and reported by the reader, in line order.
void hc_store_line (hc_store_t *store, const char *text);

void hc_reader_init (hc_reader_t *reader, const hc_limits_t *limits, const hc_store_t *store, const double start[HC_AXES]);
hc_kind_t hc_next (hc_reader_t *reader, hc_item_t *item);
// Read the whole job without running it. Returns HC_END, or HC_ERROR with the details in item.
hc_kind_t hc_check (const hc_limits_t *limits, const hc_store_t *store, const double start[HC_AXES], hc_item_t *item);

// What follows "$J=".
hc_error_t hc_read_jog (const hc_limits_t *limits, const char *text, const double start[HC_AXES], hc_jog_t *jog, char message[HC_MESSAGE]);
// "M3 S<watts>" or "M5", the only G-code taken outside of jobs.
hc_error_t hc_read_heater (const char *text, float *power, char message[HC_MESSAGE]);
hc_error_t hc_check_power (const hc_limits_t *limits, double power, char message[HC_MESSAGE]);
hc_error_t hc_check_target (const hc_limits_t *limits, const double target[HC_AXES], char message[HC_MESSAGE]);

// CRC-32 as in zip files. Start with 0.
uint32_t hc_crc32 (uint32_t crc, const char *data, size_t length);

#endif
