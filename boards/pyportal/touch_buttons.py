# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# The Matrix Portal has UP/DOWN buttons; the PyPortal has a touch screen. This
# gives util_button.Input two "pins" that behave like pulled-up buttons
# (.value is False while pressed): touching the upper half of the screen is UP
# (cycle the display mode) and the lower half is DOWN (re-read the config).
#
# The touch screen is read once per check_buttons() pass, however many zones ask.

import time
import board
import adafruit_touchscreen

_ts = None
_last_read = 0.0
_last_point = None
_READ_INTERVAL_S = 0.02


def _point():
    global _ts, _last_read, _last_point
    if _ts is None:
        _ts = adafruit_touchscreen.Touchscreen(
            board.TOUCH_XL, board.TOUCH_XR, board.TOUCH_YD, board.TOUCH_YU,
            size=(board.DISPLAY.width, board.DISPLAY.height),
            calibration=((5200, 59000), (5800, 57000)))
    now = time.monotonic()
    if now - _last_read >= _READ_INTERVAL_S:
        _last_read = now
        _last_point = _ts.touch_point
    return _last_point


class TouchZone:
    # top=True: the upper half of the screen. top=False: the lower half.
    def __init__(self, top):
        self._top = top

    @property
    def value(self):
        p = _point()
        if p is None:
            return True  # not pressed
        in_top = p[1] < board.DISPLAY.height // 2
        return not (in_top == self._top)
