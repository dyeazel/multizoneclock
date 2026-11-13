# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Runs instead of code.py when CircuitPython starts in safe mode (8.1 and
# later). Without it the clock just stays dark until someone unplugs it: on a
# weak USB power supply the attic clock browned out right after starting the
# panel and the ESP32, and sat in safe mode (status LED blinking yellow).
#
# Records why in NVM (bytes 224.., see wifi_diag.take_safe_mode(), which
# reports it to the device log after the next good Wi-Fi join), waits a
# moment for the supply to recover, and restarts normally. Gives up after
# MAX_IN_A_ROW restarts without code.py getting going in between (code.py
# clears that count), so a crash on every boot can't loop forever. Safe mode
# entered with the button (USER) is left alone.

import microcontroller
import supervisor
import time

NVM_START = 224
NVM_MAGIC = 0xB7
TEXT_MAX = 24
MAX_IN_A_ROW = 5

reason = str(supervisor.runtime.safe_mode_reason).split(".")[-1]
print("safemode.py:", reason)

if reason != "USER":
    nvm = microcontroller.nvm
    if nvm[NVM_START] == NVM_MAGIC:
        in_a_row, total = nvm[NVM_START + 1], nvm[NVM_START + 2]
    else:
        in_a_row, total = 0, 0
    if in_a_row < MAX_IN_A_ROW:
        text = reason.encode("utf-8")[:TEXT_MAX]
        nvm[NVM_START:NVM_START + 4 + len(text)] = \
            bytes((NVM_MAGIC, in_a_row + 1, min(total + 1, 255), len(text))) + text
        time.sleep(5)
        microcontroller.reset()
    print("safemode.py: {} restarts in a row, staying in safe mode".format(in_a_row))
