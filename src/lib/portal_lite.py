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
# .ip_address, .connect(max_attempts), ._wifi.esp and .push_to_io().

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
                    raise OSError("Maximum number of attempts reached when trying to connect to WiFi: {}".format(error))
                print("Could not connect to internet", error)
                attempt += 1
                time.sleep(3)
        self._status((0, 0, 0))

    # Adds a value to an Adafruit IO feed (used for the error log). Done by
    # network_sync.py with the same HTTP client as the clock's other fetches.
    def push_to_io(self, feed_key, data):
        import network_sync
        network_sync.push_to_io(feed_key, data)


class Portal:
    # Matches MatrixPortal's defaults: a 64x32 panel at bit depth 2.
    def __init__(self, width=64, height=32, bit_depth=2):
        self.display = Matrix(width=width, height=height, bit_depth=bit_depth).display

        status_pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.2)
        spi = busio.SPI(board.SCK, board.MOSI, board.MISO)
        esp = adafruit_esp32spi.ESP_SPIcontrol(
            spi, DigitalInOut(board.ESP_CS), DigitalInOut(board.ESP_BUSY), DigitalInOut(board.ESP_RESET))
        self.network = Network(esp, status_pixel)
