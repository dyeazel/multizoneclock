# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Big Board - bootstrap. Everything not needed to get the display up is deferred
# to big_board_app.py, imported only after Portal() (hardware.py) succeeds - CircuitPython
# compiles a whole module (every function's bytecode, even ones called later)
# before executing any of it, so keeping this file small keeps that compile cost
# off the critical path. See TROUBLESHOOTING.md in the repo root for the full
# investigation.

import time
import board
import gc
import microcontroller
import supervisor
import sys
# hardware.py is the board-specific part, copied to the drive by deploy.sh from
# boards/<board>/ (see README.md): the display, the UART/touch/buttons, the layout.
from hardware import Portal, make_uart, BOARD_ID
import util_time

uart = make_uart()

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
# --    NVM - survives resets/power cycles, unlike RAM. Display-init failure count.
# --    (Clock drift used to be persisted here too - removed. A hang between two
# --    normal ~hourly syncs could occasionally produce a wildly wrong drift value,
# --    which then got written to NVM and silently poisoned every future boot until
# --    someone noticed. Drift now always starts at 0 and is re-estimated quickly
# --    after each boot instead - see BOOT_DRIFT_CHECK_OFFSETS_S in big_board_app.py.)
# ------------------------------------------------------------------------------------
NVM_MAGIC = 0xA5
NVM_OFFSET_MAGIC = 0
NVM_OFFSET_DISPLAY_FAIL_COUNT = 1
NVM_SIZE_NEEDED = 2

# Falls back to behaving as if there's no persisted state if nvm is unavailable/small.
_nvm_ok = (microcontroller.nvm is not None) and (len(microcontroller.nvm) >= NVM_SIZE_NEEDED)


def _nvm_init_if_needed():
    if _nvm_ok and (microcontroller.nvm[NVM_OFFSET_MAGIC] != NVM_MAGIC):
        # First boot ever - nvm contents are otherwise undefined.
        microcontroller.nvm[NVM_OFFSET_MAGIC] = NVM_MAGIC
        microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT] = 0


def get_display_init_failure_count():
    if not _nvm_ok:
        return 0
    _nvm_init_if_needed()
    return microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT]


def set_display_init_failure_count(value):
    if _nvm_ok:
        microcontroller.nvm[NVM_OFFSET_DISPLAY_FAIL_COUNT] = value


# --- Display setup ---
# Collect first so imports above don't fragment the heap for the matrix's large
# contiguous framebuffer allocation, which intermittently throws MemoryError here.
# Failure count is tracked in NVM (not RAM) so retry-then-reset has a real cap -
# a RAM-only counter caused an actual infinite reset loop previously.
if board.board_id != BOARD_ID:
    # deploy.sh refuses this, but a drive can also be copied by hand.
    log("WARNING: hardware.py is for {} but this is a {}".format(BOARD_ID, board.board_id))

gc.collect()
log("free mem before display init: {} bytes".format(gc.mem_free()))

hardware = None
try:
    hardware = Portal()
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

# Got this far, so safemode.py's restarts worked: clear its in-a-row count
# (bytes 224-225), keeping the total for the device log (wifi_diag.py).
if _nvm_ok and len(microcontroller.nvm) > 225 and microcontroller.nvm[224] == 0xB7 and microcontroller.nvm[225]:
    microcontroller.nvm[225] = 0

# Deferred so its (much larger) compile cost lands after the critical allocation above.
# run() normally never returns. If anything escapes it (or the import itself runs
# out of memory), restart instead of leaving a frozen clock. Exception (not
# BaseException) so Ctrl-C still reaches the REPL.
#
# This is a function on purpose: at module level, `except ... as ex` stores ex in
# this module's globals dict, which can need to grow - with the heap exhausted
# that raised a fresh MemoryError right at the except line, and the clock stopped
# at "Code done running". A function's locals live on the stack instead.
def _run_app():
    try:
        import big_board_app
        big_board_app.run(hardware, uart)
    except Exception as ex:
        # The heap is usually exhausted by now, so even the message can fail:
        # nothing here may stop the restart below. Drop the app's modules first
        # so the message (and the reload) have some room.
        big_board_app = None
        try:
            for name in ("big_board_app", "network_sync", "http_client", "zone_upstream"):
                sys.modules.pop(name, None)
            gc.collect()
            log("Fatal error, restarting in 10 s: {}: {}".format(type(ex), ex))
        except Exception:
            pass
    try:
        time.sleep(10)
        supervisor.reload()
    except MemoryError:
        # A soft reload still needs a little heap; a hard reset doesn't.
        microcontroller.reset()


_run_app()
