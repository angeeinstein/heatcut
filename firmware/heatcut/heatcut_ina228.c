/*
  heatcut_ina228.c - current and voltage of the wire from a Texas Instruments INA228

  The shunt sits in the supply line of the wire heater. The sensor averages over about 140 ms,
  far longer than one period of the PWM. Written from the data sheet (SLYS021), NOT yet tried
  with a real sensor.

  Copyright (c) 2026 the HeatCut authors
  GNU General Public License, version 3 or later, see heatcut_job.h
*/

#include "heatcut.h"

#if HEATCUT_INA228

#include "driver.h"
#include "grbl/hal.h"
#include "grbl/plugins.h"

#define REG_CONFIG 0x00
#define REG_ADC_CONFIG 0x01
#define REG_VSHUNT 0x04
#define REG_VBUS 0x05
#define REG_MANUFACTURER 0x3E
#define MANUFACTURER_TI 0x5449

#define CONFIG_RANGE_163MV 0x0000
// Shunt and supply all the time, 1052 us each, mean of 64
#define ADC_CONFIG_MEAN (0xBu << 12 | 5u << 9 | 5u << 6 | 5u << 3 | 3u)

#define SHUNT_LSB 312.5e-9f     // V
#define BUS_LSB 195.3125e-6f    // V

static bool transfer (uint8_t reg, uint8_t *data, uint_fast16_t count, bool read)
{
    i2c_transfer_t i2c = {0};

    i2c.address = HEATCUT_INA228_ADDRESS;
    i2c.word_addr = reg;
    i2c.word_addr_bytes = 1;
    i2c.count = count;
    i2c.data = data;

    return i2c_transfer(&i2c, read);
}

static bool write_16 (uint8_t reg, uint16_t value)
{
    uint8_t data[2] = { value >> 8, value & 0xFF };

    return transfer(reg, data, 2, false);
}

// The upper 20 of 24 bits, with a sign
static bool read_20 (uint8_t reg, float *value)
{
    uint8_t data[3];
    int32_t raw;

    if(!transfer(reg, data, 3, true))
        return false;
    raw = (int32_t)((uint32_t)data[0] << 24 | (uint32_t)data[1] << 16 | (uint32_t)data[2] << 8);
    *value = (float)(raw / 4096);

    return true;
}

bool heatcut_sensor_init (void)
{
    uint8_t id[2];

    return i2c_start().started && transfer(REG_MANUFACTURER, id, 2, true) &&
            (id[0] << 8 | id[1]) == MANUFACTURER_TI &&
             write_16(REG_CONFIG, CONFIG_RANGE_163MV) && write_16(REG_ADC_CONFIG, ADC_CONFIG_MEAN);
}

bool heatcut_sensor_read (float *supply, float *shunt)
{
    if(!read_20(REG_VBUS, supply) || !read_20(REG_VSHUNT, shunt))
        return false;
    *supply *= BUS_LSB;
    *shunt *= SHUNT_LSB;

    return true;
}

#endif
