#!/bin/sh
# Builds grblHAL with the HeatCut plugin for a BTT Octopus Pro V1.1 with the H723 chip and TMC5160 drivers.
#   firmware/octopus-pro/build.sh <new or earlier build folder> [sensor]
# With "sensor" the firmware reads an INA228 current sensor on the board's I2C connector.
# Needs git, uv and the internet. The firmware is <folder>/heatcut-octopus-pro.bin.
set -eu

REPOSITORY=https://github.com/dresco/STM32H7xx
COMMIT=a6077e2ee1d4ec9dd138216bb42e7010a30895d7
BASE=btt_octopus_pro_h723_tmc5160

here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"
cd "$1"

if [ ! -d source ]; then
    git clone -q "$REPOSITORY" source.new
    git -C source.new checkout -q "$COMMIT"
    git -C source.new submodule -q update --init
    # CONTROL_HALT: only the emergency stop. Pause and start buttons would have to be connected,
    # because an open input counts as pressed.
    for name in heatcut heatcut_sensor; do
        cat >> source.new/platformio.ini <<END

[env:$name]
extends = env:$BASE
build_flags = \${env:$BASE.build_flags}
  -D N_AXIS=4
  -D ADD_MY_PLUGIN
  -D ESTOP_ENABLE=1
  -D CONTROL_ENABLE=CONTROL_HALT
END
        [ $name = heatcut ] || printf '  -D HEATCUT_INA228=1\n  -D I2C_ENABLE=1\n' >> source.new/platformio.ini
        printf 'lib_deps = ${env:%s.lib_deps}\n           heatcut\n' $BASE >> source.new/platformio.ini
    done
    mv source.new source
fi

mkdir -p source/heatcut
cp "$here"/../heatcut/*.c "$here"/../heatcut/*.h source/heatcut/
name=heatcut
[ "${2:-}" != sensor ] || name=heatcut_sensor
cd source
uvx --from platformio==6.2.0 pio run -e $name > ../build.log 2>&1 || { tail -40 ../build.log; exit 1; }
grep '^RAM\|^Flash' ../build.log
cp .pio/build/$name/firmware.bin ../heatcut-octopus-pro.bin
