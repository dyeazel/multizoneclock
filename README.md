# Multi-Zone Clock

CircuitPython based clock that shows multiple time zones. The first line is a fixed time zone. The second rotates between multiple zones.

One code base, two boards:

| Board | Display | CircuitPython | Overlay |
|---|---|---|---|
| Adafruit Matrix Portal M4 | 64x32 RGB LED matrix, UP/DOWN buttons | 8.x | `boards/matrixportal_m4/` |
| Adafruit PyPortal | 320x240 TFT, touch screen | 9.x | `boards/pyportal/` |

# Layout of the repo

```
src/                     shared code, identical on both boards (the CIRCUITPY root)
boards/<board>/          what differs per board, copied over src/ by deploy.sh:
    hardware.py            display + ESP32 setup, and the board interface (see below)
    appconfig.py           fonts, zones, colors for that screen
    settings.toml          CircuitPython settings (stack size)
    font/, lib/            fonts and the libraries for that CircuitPython major version
    board.conf             board id + expected CircuitPython major (read by deploy.sh)
    requirements.txt       libraries expected in the drive's /lib that the repo doesn't ship
    (PyPortal only: layout.py, touch_buttons.py, lib/clock_widgets.py)
secrets.example.py       template for the per-device secrets.py (WiFi login, device-api)
deploy.sh                the one way to put the code on a board
build_mpy.sh             Matrix only: precompile lazily imported modules (CircuitPython 8 mpy-cross)
```

The shared code never branches on the board. It calls the board interface in `hardware.py`:

- `BOARD_ID`, `Portal` (`.display`, `.network`)
- `make_uart()` - log lines are also written to a UART on the Matrix (none on the PyPortal)
- `make_inputs(up, dn)` - `BUTTON_UP/DOWN` on the Matrix; touching the upper/lower half of the screen on the PyPortal
- `set_backlight(nitelite)` - PyPortal turns the TFT backlight off for the night-lite screen; no-op on the Matrix
- `LAYOUT` - `None` uses the built-in 64x32 layout in `big_board_app.py` (Matrix). The PyPortal sets its own
  layout module, which measures the rendered digits and places rows/lines from those sizes (4 px lines, 2x-scale lower digits).

# Deploying

```
./deploy.sh matrixportal_m4          # or: ./deploy.sh pyportal
./deploy.sh pyportal --dry-run       # show what would be copied
./deploy.sh pyportal --volume /Volumes/OTHER
```

`deploy.sh` reads the drive's `boot_out.txt` and **refuses if the board doesn't match**, warns if the CircuitPython
major version is wrong, copies `src/` and then the board overlay (never deletes anything, never overwrites the drive's
`secrets.py`; creates it from `secrets.example.py` if missing), then lists libraries from `requirements.txt` that are
missing in `/lib`. The CircuitPython bundle's `.mpy` files are version specific: use the 8.x bundle for the Matrix,
9.x for the PyPortal.

# Configurations

Per board in `boards/<board>/appconfig.py`. PyPortal layout knobs: `line_px`, `line_color`, `seconds_color`,
`warn_color`, `aux_font_scale`, `colon_squeeze`, `label_reserve_px`.

`secrets.py` (on the drive, not in git): `ssid`, `password`, and optionally `device_api_url` / `device_api_key`
(+ `clock_profile`). Without the `device_api_*` keys the clock uses `locations.py` and the public time APIs.

# References

- shapes: https://learn.adafruit.com/circuitpython-display-support-using-displayio/ui-quickstart
- MatrixPortal Network: https://docs.circuitpython.org/projects/matrixportal/en/latest/api.html#adafruit_matrixportal.network.Network
- Network base:  https://docs.circuitpython.org/projects/portalbase/en/latest/api.html#adafruit_portalbase.network.NetworkBase
