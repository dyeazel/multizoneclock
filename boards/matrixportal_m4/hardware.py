# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Stands in for adafruit_matrixportal's MatrixPortal, keeping only what the
# clock uses: the LED matrix display and the ESP32 WiFi co-processor.
#
# Measured on the attic clock (CircuitPython 8.0.3): importing MatrixPortal
# alone took 61 KB of heap, because it pulls in adafruit_portalbase,
# adafruit_io, adafruit_minimqtt, adafruit_requests and the WiFi manager,
# none of which the clock uses. Building the display and the ESP32 connection
# directly takes about 12 KB. That difference is what left the app only ~3 KB
# to fetch its config with.
#
# The attribute names match what big_board_app.py/network_sync.py already
# read from MatrixPortal: portal.display, portal.network.is_connected,
# .ip_address, .connect(max_attempts) and ._wifi.esp. Errors go to device-api's
# device log (network_sync.post_log()) instead of MatrixPortal's push_to_io().

import board
import busio
import time
from digitalio import DigitalInOut
from adafruit_matrixportal.matrix import Matrix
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
    # Matches MatrixPortal's defaults: a 64x32 panel at bit depth 2.
    def __init__(self, width=64, height=32, bit_depth=2):
        self.display = Matrix(width=width, height=height, bit_depth=bit_depth).display

        status_pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.2)
        spi = busio.SPI(board.SCK, board.MOSI, board.MISO)
        esp = adafruit_esp32spi.ESP_SPIcontrol(
            spi, DigitalInOut(board.ESP_CS), DigitalInOut(board.ESP_BUSY), DigitalInOut(board.ESP_RESET))
        self.network = Network(esp, status_pixel)


# ---- The board interface the shared code (code.py, big_board_app.py) uses. ----
# boards/pyportal/hardware.py provides the same names for the PyPortal.

BOARD_ID = "matrixportal_m4"

# None = use big_board_app.py's built-in 64x32 layout. The PyPortal sets this to
# its own layout module.
LAYOUT = None


# Log lines are also copied to a UART on the TX/RX pins.
def make_uart():
    return busio.UART(board.TX, board.RX, baudrate=115200)


# The UP/DOWN buttons: up = next display mode, dn = re-read the config.
def make_inputs(up_short, dn_short):
    import util_button
    return {
        "up": util_button.Input("up", board.BUTTON_UP, up_short, None),
        "dn": util_button.Input("dn", board.BUTTON_DOWN, dn_short, None)
    }


# An LED matrix that shows nothing is dark: nothing to do for the night-lite.
def set_backlight(nitelite):
    pass
