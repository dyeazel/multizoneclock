# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# PyPortal port of the Matrix Portal's portal_lite.py. Keeps only what the clock
# uses: the display and the ESP32 WiFi co-processor, with no adafruit_pyportal /
# adafruit_portalbase import (that pulls in a lot of heap the clock never uses).
#
# The attribute names match what big_board_app.py/network_sync.py read:
# portal.display, portal.network.is_connected, .ip_address, .connect(max_attempts)
# and ._wifi.esp. The display is the PyPortal's built-in 320x240 TFT, which
# CircuitPython sets up as board.DISPLAY before code.py starts.

import board
import busio
import time
from digitalio import DigitalInOut
from adafruit_esp32spi import adafruit_esp32spi
import neopixel


class _Wifi:
    def __init__(self, esp):
        self.esp = esp


class Network:
    def __init__(self, esp, status_pixel):
        self._wifi = _Wifi(esp)
        self._pixel = status_pixel

    def _status(self, color):
        if self._pixel is not None:
            self._pixel.fill(color)

    @property
    def is_connected(self):
        try:
            return self._wifi.esp.is_connected
        except (RuntimeError, OSError):
            # The co-processor didn't answer: treat it as offline, so the
            # caller reconnects (and resets the ESP32 if that keeps failing).
            return False

    @property
    def ip_address(self):
        esp = self._wifi.esp
        return esp.pretty_ip(esp.ip_address)

    # Same contract as adafruit_portalbase's connect(): retries until
    # connected, raising OSError once max_attempts have failed.
    def connect(self, max_attempts=None):
        from secrets import secrets
        attempt = 1
        while not self.is_connected:
            print("Connecting to AP", secrets["ssid"])
            self._status((0, 0, 100))
            try:
                self._wifi.esp.connect_AP(secrets["ssid"], secrets["password"])
            except (RuntimeError, ConnectionError) as error:
                if (max_attempts is not None) and (attempt >= max_attempts):
                    self._status((100, 0, 0))
                    raise OSError("WiFi failed after {} tries: {}".format(attempt, error))
                print("Could not connect to internet", error)
                attempt += 1
                time.sleep(3)
        self._status((0, 0, 0))


class Portal:
    def __init__(self):
        self.display = board.DISPLAY
        # The status pixel is dim: it sits right behind the screen's bezel.
        status_pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.2)
        spi = busio.SPI(board.SCK, board.MOSI, board.MISO)
        esp = adafruit_esp32spi.ESP_SPIcontrol(
            spi, DigitalInOut(board.ESP_CS), DigitalInOut(board.ESP_BUSY), DigitalInOut(board.ESP_RESET))
        self.network = Network(esp, status_pixel)


# ---- The board interface the shared code (code.py, big_board_app.py) uses. ----
# boards/matrixportal_m4/hardware.py provides the same names for the Matrix Portal.

BOARD_ID = "pyportal"

# The PyPortal's own layout, measured from the fonts (see layout.py): 320x240 instead of 64x32.
import layout as LAYOUT


# The PyPortal has no TX/RX pins, so log lines go to the USB serial console only.
class _NoUART:
    def write(self, data):
        return len(data)


def make_uart():
    return _NoUART()


# No UP/DOWN buttons: touch the upper half of the screen = up (next display mode),
# the lower half = dn (re-read the config). See touch_buttons.py.
def make_inputs(up_short, dn_short):
    import util_button
    import touch_buttons
    return {
        "up": util_button.Input("up", touch_buttons.TouchZone(True), up_short, None),
        "dn": util_button.Input("dn", touch_buttons.TouchZone(False), dn_short, None)
    }


# The night-lite screen is "dark". On an LED matrix that's just unlit LEDs; a TFT's
# black pixels still glow, so turn the backlight off too (touch to wake it).
BACKLIGHT_ON = 1.0
BACKLIGHT_NITELITE = 0.0


def set_backlight(nitelite):
    try:
        board.DISPLAY.brightness = BACKLIGHT_NITELITE if nitelite else BACKLIGHT_ON
    except Exception as ex:
        print("backlight: {}".format(ex))
