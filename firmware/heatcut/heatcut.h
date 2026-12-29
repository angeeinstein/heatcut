/*
  heatcut.h - build options of the HeatCut plugin and its connection to a current sensor

  Copyright (c) 2026 the HeatCut authors
  GNU General Public License, version 3 or later, see heatcut_job.h
*/

#ifndef HEATCUT_H
#define HEATCUT_H

#include <stdbool.h>

// Memory for one job. A line of a cut takes 24 bytes.
#ifndef HEATCUT_JOB_BYTES
#define HEATCUT_JOB_BYTES (64 * 1024)
#endif

// Where that memory is. It does not have to be cleared at the start.
#ifndef HEATCUT_JOB_MEMORY
#define HEATCUT_JOB_MEMORY
#endif

// 1 for a board with an INA228 current sensor on its I2C bus
#ifndef HEATCUT_INA228
#define HEATCUT_INA228 0
#endif
#ifndef HEATCUT_INA228_ADDRESS
#define HEATCUT_INA228_ADDRESS 0x40
#endif

// Another sensor can be used by defining HEATCUT_SENSOR 1 and writing these two functions.
#ifndef HEATCUT_SENSOR
#define HEATCUT_SENSOR HEATCUT_INA228
#endif
bool heatcut_sensor_init (void);
// Mean supply voltage and mean voltage across the shunt since the last call, in V
bool heatcut_sensor_read (float *supply, float *shunt);

#endif
