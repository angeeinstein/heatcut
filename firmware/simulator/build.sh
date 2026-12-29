#!/bin/sh
# Builds grblHAL's PC simulator with the HeatCut plugin and a pretended cutter around it.
#   firmware/simulator/build.sh <new or earlier build folder>
# Needs git, cmake, a C compiler and the internet. The program is <folder>/heatcut-grblhal.
set -eu

REPOSITORY=https://github.com/grblHAL/Simulator
COMMIT=ba62d07

here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"
cd "$1"

if [ ! -d source ]; then
    git clone -q "$REPOSITORY" source.new
    git -C source.new checkout -q "$COMMIT"
    git -C source.new submodule -q update --init
    # Hook the pretended cutter in, and let CMake build it
    sed -i 's/^void board_init (void)$/extern void heatcut_board_init (void);\n\n&/;
            s/^\tif(fsdir) {$/\theatcut_board_init();\n&/' source.new/src/main.c
    grep -q '^.heatcut_board_init();' source.new/src/main.c
    sed -i 's|^    src/main.c *$|&\n    src/board.c src/heatcut/heatcut.c src/heatcut/heatcut_job.c|' source.new/CMakeLists.txt
    # An interrupt that comes while interrupts are off waits, as in a real chip. The simulator loses it
    # instead, which makes moves slower than they are.
    sed -i 's/^\( *\)if(\(systick_timer\|timer\[i\]\)\.irq_enable && isr_enter()) {$/\1if(\2.irq_enable) {\n\1    if(!isr_enter()) {\n\1        \2.value = 1;\n\1        NEXT_\2;\n\1    }/;
            s/NEXT_systick_timer;/return;/; s/NEXT_timer\[i\];/continue;/' source.new/src/mcu.c
    [ "$(grep -c '^ *if(!isr_enter()) {$' source.new/src/mcu.c)" = 2 ]
    # Its serial port forgets the last characters when one is added at the wrong moment, because the
    # interrupt runs beside the program instead of between its steps
    sed -i 's/^\( *\)if(bptr == txbuffer.head) .*$/\1uart.tx_irq_enable = 0;\n\1atomic_thread_fence(memory_order_seq_cst);\n\1if(bptr != txbuffer.head)/;
            s/^\( *\)uart.tx_irq_enable = 0;  .*$/\1    uart.tx_irq_enable = 1;/' source.new/src/serial.c
    [ "$(grep -c '^ *uart.tx_irq_enable = 1;' source.new/src/serial.c)" = 2 ]
    # With nothing moving, it runs through its time so fast that the program hardly gets to read a character
    sed -i 's/^    if(sim.grbl_pulse != pulse_seen && uart.rx_irq_enable .*$/    for(int i = 0; i < 100 \&\& pulse_seen \&\& sim.grbl_pulse == pulse_seen; i++)\n        sim_yield();\n&/' \
        source.new/src/mcu.c
    grep -q '^    for(int i = 0; i < 100 ' source.new/src/mcu.c
    mv source.new source
fi

mkdir -p source/src/heatcut
cp "$here"/../heatcut/*.c "$here"/../heatcut/*.h source/src/heatcut/
cp "$here"/board.c source/src/
cmake -S source -B build -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_FLAGS="-DN_AXIS=4 -DADD_MY_PLUGIN -DHEATCUT_SENSOR=1 -DHEATCUT_JOB_BYTES=1048576 -Wno-builtin-declaration-mismatch" \
    > cmake.log
cmake --build build --target grblHAL_sim -j "$(nproc)" > build.log 2>&1 || { tail -40 build.log; exit 1; }
cp build/grblHAL_sim heatcut-grblhal
