#!/bin/bash
# Precompile the modules that are imported lazily, mid-run, to .mpy. Compiling
# a .py needs far more heap than loading the resulting bytecode, and by the time
# these are imported the Matrix Portal M4 has only a few KB left. (Modules
# imported at boot gain nothing from this: loaded bytecode costs the same RAM.)
#
# Usage: MPY_CROSS=/path/to/mpy-cross ./build_mpy.sh
# Any CircuitPython 8.x mpy-cross works for 8.0.3 and 8.2.7 boards; Adafruit
# builds are under https://adafruit-circuit-python.s3.amazonaws.com/bin/mpy-cross/
#
# Output goes to build/lib/. On the device, copy the .mpy files into /lib and
# delete the matching .py files there (CircuitPython prefers .py over .mpy).
set -euo pipefail

cd "$(dirname "$0")"
MPY_CROSS="${MPY_CROSS:-mpy-cross}"
MODULES="zone_upstream"

"$MPY_CROSS" --version
mkdir -p build/lib
for m in $MODULES; do
  "$MPY_CROSS" -O0 -s "$m.py" -o "build/lib/$m.mpy" "src/lib/$m.py"
  echo "built build/lib/$m.mpy ($(wc -c < "build/lib/$m.mpy" | tr -d ' ') bytes)"
done
