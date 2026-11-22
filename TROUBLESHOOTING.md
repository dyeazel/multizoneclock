# Troubleshooting notes (2026-08)

Debugging log for a round of reliability work on the MatrixPortal M4 clock. Kept
here instead of inline code comments so `code.py` stays lean - this board's RAM is
tight enough that source file size plausibly affects compile-time memory (see
"Display-init MemoryError" below), and dense inline comment blocks were themselves
part of what we were trying to rule out.

## Original symptoms (before this round)

Reported: intermittent blank screen after running fine for a while, an occasional
crash with a traceback around `log_exception`, and the display sometimes hanging -
all more frequent on weak WiFi.

Root causes found and fixed:

- **`log_exception()` could itself throw, uncaught.** It's only ever called from an
  `except` block, and its own `traceback.format_exception()` call could raise
  (documented in the code as an occasional MemoryError) - that second exception
  propagated straight out of the exception handler, uncaught, since Python doesn't
  wrap an `except` body in its own `try`. Fixed by wrapping the traceback
  formatting (and the UART write in `log()`) in their own `try/except`.
- **`get_config()` had large unprotected code paths.** The `get_io_feed` branch and
  the response-processing block (raw `response['faces']`/`['faceUrls']` lookups)
  had no exception handling, and two of the three call sites in the main loop had
  no `try/except` around them at all. A malformed/truncated response - more likely
  on weak WiFi - crashed the whole program with no log line. Fixed by wrapping the
  whole function body (moved to `_get_config_impl()`, called through a `get_config()`
  wrapper that catches everything).
- **`ensure_connected()` didn't catch `ConnectionError`.** The vendored
  `adafruit_esp32spi_wifimanager` raises `ConnectionError` (not `OSError`) when
  `connect()` exhausts its retries, which wasn't in the `except` list. This also
  explains the "hung" symptom: retry-then-raise cycles blocked the single-threaded
  main loop for several seconds each pass on weak WiFi.

## Network stall self-heal

Even with the above fixed, `adafruit_requests` on this board has a real bug
(adafruit/Adafruit_CircuitPython_Requests#55): a corrupted/interrupted chunked-HTTP
response permanently desyncs the socket, so every subsequent request fails
identically until a hardware reset - confirmed directly in a device log (LOG00578,
LOG00577), same `ValueError: invalid syntax for integer with base 16` on ~100% of
requests for over an hour straight.

Added `note_network_success()`/`note_network_failure()`, called after every
network op. If 10 minutes pass with zero successes, `microcontroller.reset()` (a
real hardware reset - not `supervisor.reload()`, see below).

## Clock drift compensation

Ported the approach from the `mini-clock` reference project (ESP32/Arduino): learn
a ppm drift rate by comparing successive sync intervals (`apply_synced_time()`),
then nudge the RTC toward the drift-corrected estimate every 60s between syncs
(`nudge_rtc_for_drift()`). The learned rate now persists across reboots in NVM (see
below), so it doesn't need to be relearned from scratch every time.

## Switched clock sync to real NTP

`update_rtc()` used to call `network.get_local_time("Etc/UTC")`, an HTTP call to
Adafruit IO's time service - same `adafruit_requests` exposure as above, plus
needing rate-limited Adafruit IO credentials. Replaced with `sync_time_via_ntp()`,
a real UDP NTP query (tries `NTP_SERVERS` in order). Needed two vendored libraries
not in the original `lib/`: `adafruit_ntp` and `adafruit_esp32spi_socketpool` (the
latter provides the socket-pool interface `adafruit_ntp` needs; the board's
existing `adafruit_esp32spi_socket` module doesn't work with it - confirmed via
adafruit/Adafruit_CircuitPython_NTP#27). Reuses the existing ESP32 connection via
`network._wifi.esp` rather than opening a second one.

Both libraries had to go in `lib/` as **top-level files**, not nested inside
`lib/adafruit_esp32spi/` - nesting a `.py` source file there caused
`ImportError: no module named ...` even though sibling `.mpy` files in the same
directory import fine. Root cause not fully understood; moving to top-level fixed
it immediately (matching where `adafruit_ntp.py` already worked).

Also had to swap from `.py` source to precompiled `.mpy` (pulled from the archived
CircuitPython 8.x bundle, release `20250213` - the last one built for CP 8.x,
matching this board's 8.0.3) once the MemoryError investigation below started -
see that section.

## Display-init MemoryError (ongoing, not fully resolved)

`MatrixPortal(status_neopixel=board.NEOPIXEL)` intermittently throws MemoryError
("Failed to allocate RGBMatrix buffer" / "memory allocation failed, allocating
4096 bytes"). This predates the NTP/drift work; it was already implied by an
existing comment in the original code ("Sometimes get a MemoryError during
exception handling"). Extensive testing this round:

- **Not tied to soft vs. hard reset.** Both have failed and succeeded at different
  times. `rgbmatrix` is documented to not fully release RAM across soft resets
  (circuitpython#3499), which was the original theory, but a genuine hard power
  cycle (terminal attached throughout, nothing missed) also failed.
- **Not caused by this session's own code/imports.** Deferring the NTP imports to
  first-use (out of the critical path entirely) didn't change the free-mem number
  at the checkpoint, and it still failed.
- **`bit_depth=1` didn't help.** The failing allocation was identically sized
  ("4096 bytes") with `bit_depth=1` and the default `bit_depth=2` - that specific
  buffer isn't the framebuffer and isn't sized by bit depth. Reverted.
- **Not inherent to the hardware/library combination in isolation.** A minimal
  test script (nothing but `board`, `gc`, and the one `MatrixPortal()` call, no
  network/secrets/app logic) succeeded reliably, with far more free memory
  (~80KB+) than the real app ever had at the same call (~50-56KB).
- **A truncated copy of the real app's exact code, stopping right before display
  init, also succeeded** - with ~60KB free, more than the real (full, ~1600-line)
  app's ~53KB at the identical logical checkpoint, running the exact same
  statements. This points at total file size/compile cost, not anything
  behavioral: CircuitPython (like CPython) compiles a whole module - every
  function's bytecode, including code textually after the display-init line -
  before executing any top-level statement, so a longer file costs more at that
  checkpoint even though most of it hasn't "run" yet. Comments are stripped before
  bytecode and shouldn't matter directly, but the raw source text still has to be
  parsed in one pass; trimming ~3KB of verbose inline comments (moved to this doc
  instead) is an active experiment to see whether that alone moves the number, or
  whether the real lever is code volume rather than comment volume.
- **Auto-recovery must use NVM, not RAM, for its failure count.** A first attempt
  (retry a few times, `microcontroller.reset()` if still failing) caused a genuine
  infinite reset loop - the in-RAM counter reset to zero on every reset, so a
  deterministic failure meant infinite resets, with the board's USB mount/unmount
  flapping too fast to even get back in over serial to fix it. Rewritten to track
  the failure count in `microcontroller.nvm` (survives the resets themselves),
  capped at `MAX_DISPLAY_INIT_FAILURES` (3) before halting for good instead of
  resetting again.

**Status as of this writing: unresolved.** The board has gone from "intermittent"
to "reliably failing on every reset, hard or soft" during testing, currently
capped by the NVM-backed retry logic rather than looping. Next things worth
trying if it recurs: split large non-critical chunks of `code.py` into separately
imported modules so their compilation is deferred past the display-init
checkpoint (the way the NTP libraries already are), or precompile `code.py` itself
to `.mpy` if CircuitPython 8.0.3 supports a compiled top-level entry point.

## PyPortal port (2026-11)

The same code runs on the Adafruit PyPortal (CircuitPython 9.2.8) through `boards/pyportal/`. Things that bit:

- **`'PyPortal' object has no attribute 'root_group'`** (stock `adafruit_pyportal` demos): the library in `/lib` was newer
  than the `adafruit_portalbase` frozen into the firmware, and `.frozen` comes before `/lib` on `sys.path`. A newer
  `adafruit_portalbase` has to go in the drive *root* to override it. The clock itself doesn't import either library.
- **`pystack exhausted`** in the upstream time-zone fallback: the esp32spi -> socketpool -> http_client call chain is deep.
  `CIRCUITPY_PYSTACK_SIZE = 8192` fixes it on the PyPortal (it stopped the Matrix booting on 8.2.7, so it is only in
  the PyPortal's `settings.toml`).
- **esp32spi 9.x API**: `scan_networks()` returns objects, not dicts; `bssid`/`rssi` moved to `esp.ap_info`;
  `firmware_version` is a `str`; the NTP socket pool is `adafruit_esp32spi.adafruit_esp32spi_socketpool`.
  `wifi_diag.py` and `network_sync.py` handle both generations.
- **Digits touching the separator lines**: layout used hard-coded font heights from the 64x32 design. The PyPortal layout
  (`boards/pyportal/layout.py`) measures the rendered digits (`ClockLine.width/height`) and shares leftover height as gaps.
- **A TFT is never dark**: the night-lite screen turns the backlight off (`hardware.set_backlight`); touch to wake it.
