# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Big Board - bootstrap. Everything not needed to get the display up is deferred
# to big_board_app.py, imported only after MatrixPortal() succeeds - CircuitPython
# compiles a whole module (every function's bytecode, even ones called later)
# before executing any of it, so keeping this file small keeps that compile cost
# off the critical path. See TROUBLESHOOTING.md in the repo root for the full
# investigation.

import time
import board
import busio
import gc
import microcontroller
import struct
from adafruit_matrixportal.matrixportal import MatrixPortal
import util_time

uart = busio.UART(board.TX, board.RX, baudrate=115200)

MAX_DISPLAY_INIT_FAILURES = 3


def log(message, send_serial=True):
    # No zone_info yet at this stage, so always UTC. big_board_app.py has the
    # zone-aware version used everywhere else.
    if isinstance(message, (list, dict)):
        import json
        message = json.dumps(message)
    elif not isinstance(message, str):
        message = str(message)

    msg = "{}: {}".format(util_time.isoformat_utc(time.localtime(), 0), message.replace("\r\n", "\n"))
    print(msg)
    if send_serial:
        try:
            uart.write((msg + "\n").encode("utf-8"))
        except Exception as uart_ex:
            print("log: uart.write failed: {}".format(uart_ex))


# ------------------------------------------------------------------------------------
# --    NVM - survives resets/power cycles, unlike RAM. Display-init failure count
# --    and learned clock drift rate.
# ------------------------------------------------------------------------------------
NVM_MAGIC = 0xA5
NVM_OFFSET_MAGIC = 0
NVM_OFFSET_DISPLAY_FAIL_COUNT = 1
NVM_OFFSET_DRIFT_PPM = 2  # 4 bytes, struct format '<f'
NVM_SIZE_NEEDED = 6

# Falls back to behaving as if there's no persisted state if nvm is unavailable/small.
_nvm_ok = (microcontroller.nvm is not None) and (len(microcontroller.nvm) >= NVM_SIZE_NEEDED)


def _nvm_init_if_needed():
    if _nvm_ok and (microcontroller.nvm[NVM_OFFSET_MAGIC] != NVM_MAGIC):
        # First boot ever - nvm contents are otherwise undefined.
        microcontroller.nvm[NVM_OFFSET_MAGIC] = NVM_MAGIC
        microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT] = 0
        microcontroller.nvm[NVM_OFFSET_DRIFT_PPM:NVM_OFFSET_DRIFT_PPM + 4] = struct.pack("<f", 0.0)


def get_display_init_failure_count():
    if not _nvm_ok:
        return 0
    _nvm_init_if_needed()
    return microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT]


def set_display_init_failure_count(value):
    if _nvm_ok:
        microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT] = value


def get_saved_drift_ppm():
    if not _nvm_ok:
        return 0.0
    _nvm_init_if_needed()
    raw = bytes(microcontroller.nvm[NVM_OFFSET_DRIFT_PPM:NVM_OFFSET_DRIFT_PPM + 4])
    return struct.unpack("<f", raw)[0]


def set_saved_drift_ppm(value):
    if _nvm_ok:
        microcontroller.nvm[NVM_OFFSET_DRIFT_PPM:NVM_OFFSET_DRIFT_PPM + 4] = struct.pack("<f", value)


# Start from the last learned drift rate instead of 0 so corrections can apply
# immediately after boot.
drift_ppm = get_saved_drift_ppm()
log("loaded saved drift: {:.2f} ppm".format(drift_ppm))

# --- Display setup ---
# Collect first so imports above don't fragment the heap for the matrix's large
# contiguous framebuffer allocation, which intermittently throws MemoryError here.
# Failure count is tracked in NVM (not RAM) so retry-then-reset has a real cap -
# a RAM-only counter caused an actual infinite reset loop previously.
gc.collect()
log("free mem before display init: {} bytes".format(gc.mem_free()))

hardware = None
try:
    hardware = MatrixPortal(status_neopixel=board.NEOPIXEL)
    set_display_init_failure_count(0)  # success - clear the count for next time
except MemoryError as ex:
    failure_count = get_display_init_failure_count() + 1
    set_display_init_failure_count(failure_count)
    log("MemoryError initializing display ({}/{} consecutive failures, NVM-tracked): {}".format(
        failure_count, MAX_DISPLAY_INIT_FAILURES, ex))
    if failure_count < MAX_DISPLAY_INIT_FAILURES:
        log("Resetting to retry.")
        time.sleep(0.5)
        microcontroller.reset()
    else:
        log("Reached {} consecutive display-init failures. Halting instead of resetting "
            "again - power-cycle manually once the underlying issue is addressed.".format(
                MAX_DISPLAY_INIT_FAILURES))
        raise

gc.collect()
log("display init OK, free mem: {} bytes".format(gc.mem_free()))

# Deferred so its (much larger) compile cost lands after the critical allocation above.
import big_board_app
big_board_app.run(hardware, uart, drift_ppm, set_saved_drift_ppm)
