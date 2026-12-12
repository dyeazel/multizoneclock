# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Big Board - everything needed only after the display is already up. Imported
# (and its run() called) from code.py only once Portal() (portal_lite.py) has succeeded, so
# this module's compile cost doesn't count against that critical allocation.

import json
import math
import time
from zone_info import ZoneInfo
import board
import displayio
import gc
import terminalio
import traceback
import microcontroller
import rtc
import sys
from adafruit_display_shapes.rect import Rect
from adafruit_display_text.label import Label
from adafruit_bitmap_font import bitmap_font
from mode_change import ModeChange
import util
import util_button
import util_time
# The board-specific part (see README.md): copied to the drive as hardware.py by
# deploy.sh. Already imported by code.py, so this costs nothing.
import hardware as board_hw

from appconfig import appconfig

# ------------------------------------------------------------------------------------
# --    Constants
# ------------------------------------------------------------------------------------
# AuxScreenLine/ClockLine moved to clock_widgets.py (lazily imported - see
# init_disp_clock/init_disp_net/init_disp_nitelite) to keep this file's compile
# cost down.
DEBUG = False

DISPLAY_CLOCK = 0
DISPLAY_NITELITE = 1
DISPLAY_NITELITE_INFO = 2
DISPLAY_NET_INFO = 3

# Guard against noisy drift estimates from syncs too close together.
MIN_DRIFT_INTERVAL_S = 300
# How often to move the night light dot, and how many pixels it moves per hour.
NITELITE_DOT_INTERVAL_S = 10
NITELITE_DOT_STEP = 4

# How often to nudge the RTC toward the drift-corrected estimate between syncs.
RTC_NUDGE_INTERVAL_S = 60

# drift_ppm is no longer persisted in NVM (see below) - a hang between two
# normal ~hourly syncs could previously produce a wildly wrong persisted
# value that then silently poisoned every future boot. Instead, take a few
# extra NTP samples in the minutes right after boot to get a rough drift
# estimate quickly. Each check is compared against the FIRST post-boot
# sample (not the immediately-preceding one - see apply_synced_time()'s
# drift_reference param), so the window - and thus the estimate's accuracy -
# only grows as boot proceeds, rather than restarting from a noisy few-minute
# gap each time. At this spacing, MIN_DRIFT_INTERVAL_S's guard naturally means
# only the last two checks (10 and 15 minutes since the first sample) actually
# produce a drift update; the earlier ones just get the RTC itself accurate
# sooner. The normal ~hourly cadence takes over and keeps refining drift_ppm
# once these checks are done.
BOOT_DRIFT_CHECK_OFFSETS_S = (60, 300, 600, 900)  # 1, 5, 10, 15 minutes after boot

# Tried in order; mirrors mini-clock's configTime() multi-server fallback.
NTP_SERVERS = ("0.adafruit.pool.ntp.org", "time.cloudflare.com", "time.google.com")
NTP_SOCKET_TIMEOUT_S = 5

# No successful network op in this long -> something's stuck beyond retrying
# (e.g. a corrupted socket, adafruit_requests#55) -> microcontroller.reset().
NETWORK_STALL_RELOAD_S = 10 * 60

# Minimum time between ESP32 co-processor hardware resets triggered by a
# failed network.connect(). update_rtc()/get_config()/read_zone() each call
# ensure_connected() on their own ~5s failure-retry cadence, so without this
# throttle a persistently-stuck connect could toggle the ESP32 reset line
# several times within a few seconds. This is meant to be a rare recovery
# action, not a per-retry ritual.
ESP_RESET_MIN_INTERVAL_S = 30
# ------------------------------------------------------------------------------------

# ------------------------------------------------------------------------------------
# --    Module Level Variables
# ------------------------------------------------------------------------------------
display_mode = DISPLAY_CLOCK
display_mode_preferred = DISPLAY_CLOCK
disp_grp_clock = None
disp_grp_nitelite = None
nitelite_dot = None
next_nitelite_dot_monotonic = 0
disp_grp_aux = None
aux_labels = []
next_config_read_utc_s = 0
next_disp_update = 0
next_rtc_update_utc_s = 0
nite_lite_on_str = "0:00"
nite_lite_off_str = "0:00"
nite_lite_on_time = time.localtime()
nite_lite_off_time = time.localtime()
# Start this at zero. It will be incremented before the first read.
aux_zone_index = 0
next_aux_zone_time = 0
clock_lines = []
seconds_incr = 0
seconds_rect = None
warn_rect = None
warn_step = 5  # pixels per minute for warn_rect (the layout sets it for bigger displays)
zone_info: list[ZoneInfo] = []
mode_change: ModeChange | None = None
mode_change_temp: ModeChange | None = None
last_error = None
config_read = False
# device-api state (see network_sync.py): the last config reply's ETag, how
# long until the next config read, and when to try device-api again after it
# failed (until then zones come straight from the upstream APIs).
config_etag = None
config_poll_s = 60 * 60
device_api_skip_until_utc_s = 0
last_gc_utc_s = 0
local_label = 'LCL'
aux_screen_lines = []

# Set by run(), from code.py.
uart = None
hardware = None
network = None
display = None
secrets = None

# Clock drift compensation state (see apply_synced_time/nudge_rtc_for_drift).
# drift_ppm always starts at 0 each boot now - see BOOT_DRIFT_CHECK_OFFSETS_S.
drift_ppm = 0.0
drift_baseline_set = False
# Whole seconds and integer nanoseconds, never floats: CircuitPython's floats
# have a 22-bit mantissa, so an epoch time (~1.8e9) as a float is only good to
# about 512 s, and time.monotonic() loses precision the longer the board runs
# (about a second after a month). See nudge_rtc_for_drift().
last_sync_utc_s = 0
last_sync_ns = 0
next_rtc_nudge_monotonic = 0.0
# Last successful network op - see NETWORK_STALL_RELOAD_S.
last_network_success_monotonic = 0.0
# Last time we hardware-reset the ESP32 co-processor to try to clear a stuck
# connect/scan state - see ESP_RESET_MIN_INTERVAL_S/ensure_connected().
last_esp_reset_monotonic = None
# See CONSECUTIVE_MEMORY_ERROR_RELOAD_COUNT/note_network_failure().
consecutive_memory_errors = 0
# Wi-Fi diagnostics - see _wifi_failed()/_wifi_joined() and wifi_diag.py.
wifi_failures = 0           # failed connects since the last good one
wifi_failure_text = None    # the latest failure, with what the scan saw
wifi_first_join = True      # the first join after boot is always reported
no_wifi_screen = False      # the no-network screen is showing

# Post-boot drift-priming state - see BOOT_DRIFT_CHECK_OFFSETS_S/
# _run_boot_drift_check().
boot_monotonic = 0.0
boot_drift_check_idx = 0
boot_drift_reference = None  # (utc_s, monotonic) of the first post-boot sync
boot_drift_next_attempt_monotonic = 0.0
# ------------------------------------------------------------------------------------


def log(message: str, send_serial: bool = True):
    global uart
    global zone_info

    # log()/log_exception() are called from nearly every exception handler in
    # this codebase, very often while the heap is already the most starved it
    # gets (that's usually *why* there's an exception to log). This has
    # actually happened: a MemoryError while just formatting a log line
    # escaped log() uncaught, which escaped the caller's except block
    # uncaught, which hit another unguarded log_exception() call further up
    # and threw *again* with nothing left to catch it - crashing the whole
    # program instead of just failing to log one line. So: every allocation
    # in here is wrapped, and there's a no-allocation-required last resort.
    try:
        utc_offset_sec: int = 0

        if isinstance(message, list) or isinstance(message, dict):
            message = json.dumps(message)
        elif not isinstance(message, str):
            message = str(message)

        if len(zone_info) > 0:
            utc_offset_sec = zone_info[0].utc_offset_sec

        msg = "{}: {}".format(util_time.isoformat_utc(time.localtime(), utc_offset_sec),
                               message.replace("\r\n", "\n"))
    except Exception:
        # Fall back to the raw message, no timestamp/zone formatting - needs
        # far less memory to produce.
        try:
            msg = str(message)
        except Exception:
            try:
                print("(log failed - out of memory)")
            except Exception:
                pass
            return

    try:
        print(msg)
    except Exception:
        pass

    if send_serial:
        try:
            uart.write((msg + "\n").encode("utf-8"))
        except Exception as uart_ex:
            # A failing UART write must never itself be fatal.
            try:
                print("log: uart.write failed: {}".format(uart_ex))
            except Exception:
                pass


def log_exception(ex: Exception, message: str = ""):
    # Must be unconditionally safe to call, for the same reason log() must be
    # (see its comment) - this function IS the exception handler for most of
    # the codebase, so it can never be allowed to raise.
    try:
        log("Exception type: {}".format(type(ex)))
        log(str(ex))

        if message != "":
            log(message)

        # Sometimes get a MemoryError during exception handling.  Do a gc first.
        gc.collect()
        try:
            stacktrace = "\n".join(traceback.format_exception(ex, ex, ex.__traceback__))
            log(stacktrace)
        except Exception as format_ex:
            # traceback.format_exception() builds one big joined string (and
            # reads source lines for context) before returning anything,
            # which itself needs memory - on a heap tight enough to be
            # raising MemoryError in the first place, that can fail too,
            # leaving no location info beyond the type/message logged above.
            # (A hand-rolled fallback that walks ex.__traceback__ doesn't
            # work either - CircuitPython's traceback objects don't expose
            # tb_lineno/tb_frame to Python code, and this build's sys module
            # has no print_exception() either - both confirmed by testing.)
            log("log_exception: failed to format traceback: {}".format(format_ex))
    except Exception as outer_ex:
        # Truly last resort.
        try:
            print("log_exception failed:", outer_ex)
        except Exception:
            pass


def button_dn_short():
    global next_config_read_utc_s

    log("button_dn short")
    next_config_read_utc_s = time.mktime(time.localtime()) + 2


def button_up_short():
    global display_mode
    global mode_change
    global mode_change_temp

    if mode_change_temp == None:
        # Timer to return to the preferred mode after the new mode is shown.
        mode_change_temp = ModeChange(display_mode_preferred, 5)
    else:
        # Set the mode and update the time.
        mode_change_temp.mode = display_mode_preferred
        mode_change_temp.set_seconds(5)

    if (mode_change != None) and (mode_change.utc_seconds > time.mktime(time.localtime())) and (mode_change_temp.utc_seconds > mode_change.utc_seconds):
        # The regular change is in the future and the temporary change would
        # be after the regular change.
        # Delete the temporary change to avoid complicated logic.
        mode_change_temp.invalidate()

    # Increment display mode
    set_mode(display_mode + 1)

    if mode_change_temp != None:
        log("Change mode to {} at {}".format(mode_change_temp.mode, util_time.format_time(time.localtime())))


def set_mode(new_mode):
    global display_mode
    global mode_change
    global mode_change_temp
    global aux_screen_lines
    global aux_labels

    if new_mode != display_mode:
        # mode has changed.
        display_mode = new_mode
        if display_mode > DISPLAY_NET_INFO:
            # Handle rollover
            display_mode = DISPLAY_CLOCK

        log("mode {}".format(display_mode))

        # Change the display.
        if display_mode == DISPLAY_CLOCK:
            display.root_group = disp_grp_clock
        elif display_mode == DISPLAY_NITELITE:
            update_nitelite_dot()
            display.root_group = disp_grp_nitelite
        elif display_mode > DISPLAY_NITELITE:
            init_disp_aux()
            display.root_group = disp_grp_aux

            aux_index = display_mode - DISPLAY_NITELITE_INFO
            log("aux screen {}".format(aux_index))
            # Labels for the current mode.
            lines = aux_screen_lines[aux_index]
            log("lines: {}".format(len(lines)))
            # Set the text areas
            for i in range(len(lines)):
                log("{}: {}".format(i, lines[i].text))

                _aux_show(i, lines[i].text, lines[i].color)

            # Clear any ones we don't use
            for i in range(len(lines), len(aux_labels)):
                aux_labels[i].text = ""
        else:
            display_mode = DISPLAY_CLOCK
            display.root_group = disp_grp_clock

        board_hw.set_backlight(display_mode == DISPLAY_NITELITE)

        if mode_change_temp != None:
            if mode_change_temp.mode == display_mode:
                # No need for the temporary change.
                mode_change_temp.invalidate()
            elif display_mode == display_mode_preferred:
                mode_change_temp.invalidate()


# Shows one line of text on the aux (info) screen. A board with its own layout
# (board_hw.LAYOUT) positions/scales it; otherwise just set the text.
def _aux_show(i, text, color_value):
    if board_hw.LAYOUT is not None:
        board_hw.LAYOUT.aux_show(sys.modules[__name__], i, text, color_value)
    else:
        aux_labels[i].color = color_value
        aux_labels[i].text = text


def _reset_esp_co_processor():
    # Hardware-resets the ESP32 co-processor (NOT the SAMD51 host) to try to
    # clear a stuck NINA WiFi scan state (observed as repeated "No such ssid"
    # connect failures even with the AP in range). microcontroller.reset()
    # elsewhere in this codebase (note_network_failure()'s stall reset,
    # code.py's display-init retry reset) only resets the SAMD51 and does NOT
    # power-cycle the ESP32, so it can't clear this state on its own -
    # historically only a real power-cycle has. network._wifi.esp is the same
    # ESP_SPIcontrol object network_sync.py already reaches to build the NTP
    # SocketPool, so this attribute path is confirmed live.
    #
    # Exploratory: the underlying esp32spi/wifimanager libraries are compiled
    # .mpy with no readable source on this board, so exact post-reset settling
    # behavior isn't fully verifiable ahead of time - watch serial logs
    # closely after deploying this.
    global last_esp_reset_monotonic

    now = time.monotonic()
    if (last_esp_reset_monotonic is not None) and \
       (now - last_esp_reset_monotonic < ESP_RESET_MIN_INTERVAL_S):
        log("ensure_connected: skipping ESP32 reset ({:.0f}s since last, min {}s)".format(
            now - last_esp_reset_monotonic, ESP_RESET_MIN_INTERVAL_S))
        return

    log("ensure_connected: hardware-resetting ESP32 co-processor")
    try:
        network._wifi.esp.reset()
        last_esp_reset_monotonic = now
        time.sleep(0.5)  # give the co-processor a moment before the next connect()
    except Exception as ex:
        # The recovery attempt itself must never take down ensure_connected().
        log("ensure_connected: ESP32 reset attempt failed: {}".format(ex))


def ensure_connected():
    global network

    if not network.is_connected:
        # Need a connection to update the information.
        log("connecting")
        set_status("net")
        if wifi_first_join:
            # Scan once before the first connect, so the first join's report
            # lists the access points in range. Not after joining: on NINA
            # 1.7.7 (the kitchen clock) scanning while connected dropped the
            # connection and left every socket failing ("Expected 01 but got 00").
            try:
                import wifi_diag
                if not wifi_diag.last_seen:
                    wifi_diag.scan(network._wifi.esp, secrets["ssid"])
            except Exception as ex:
                log_exception(ex, "Wi-Fi scan failed")
        try:
            gc.collect()
            network.connect(2)
            log("Connected. IP Address {}".format(network.ip_address))
            _wifi_joined()
        except OSError as e:
            log("OSError in ensure_connected")
            log_exception(e)
            # Reset first: right after a failed connect the ESP32 often can't
            # scan ("Expected EE but got FF", seen on the attic clock).
            _reset_esp_co_processor()
            _wifi_failed(e)
        except RuntimeError as e:
            log("RuntimeError in ensure_connected")
            log_exception(e)
            _wifi_failed(e)
        except ConnectionError as e:
            log("ConnectionError in ensure_connected")
            log_exception(e)
            _wifi_failed(e)

    if network.is_connected:
        update_ip_address(network.ip_address)

    return network.is_connected

# A connect attempt failed: scan to see what's in range (logged, kept for the
# device log and for NVM if the board ends up resetting), and if the clock has
# nothing to show yet, say so on screen rather than leaving it blank.
def _wifi_failed(ex):
    global wifi_failures, wifi_failure_text

    wifi_failures += 1
    seen = None
    for attempt in range(2):
        try:
            import wifi_diag
            seen = wifi_diag.scan(network._wifi.esp, secrets["ssid"])
            break
        except Exception as scan_ex:
            seen = "scan failed: {}".format(scan_ex)
            time.sleep(1)
    wifi_failure_text = "try {}: {}; {}".format(wifi_failures, ex, seen)
    log("Wi-Fi " + wifi_failure_text)
    if len(zone_info) == 0:
        _show_no_wifi()


# Connected: report which access point it joined, how many tries it took, and
# anything saved in NVM by a reset - on the first join after boot, or after
# any failure. Never raises.
def _wifi_joined():
    global wifi_failures, wifi_failure_text, wifi_first_join

    try:
        import wifi_diag
        text = "Wi-Fi {}; {}".format(wifi_diag.joined(network._wifi.esp), wifi_diag.summary())
        level = "info"
        if wifi_failures > 0:
            text += " after {} failed tries; last: {}".format(wifi_failures, wifi_failure_text)
            level = "warn"
        for saved in (wifi_diag.take_saved(), wifi_diag.take_safe_mode()):
            if saved is not None:
                text += "\n" + saved
                level = "warn"
        log(text)
        if wifi_first_join or level != "info":
            import network_sync
            network_sync.post_log(text, level)
    except Exception as ex:
        log_exception(ex, "Wi-Fi report failed")
    wifi_failures = 0
    wifi_failure_text = None
    wifi_first_join = False
    if no_wifi_screen:
        _restore_display()


# Three lines on the aux screen, e.g. "No WiFi 3" / "best -71" / "reset 7m".
def _show_no_wifi():
    global no_wifi_screen

    try:
        import wifi_diag
        _make_aux_group()
        seen = wifi_diag.last_seen
        reset_m = max(0, int(NETWORK_STALL_RELOAD_S - (time.monotonic() - last_network_success_monotonic)) // 60)
        lines = (("No WiFi {}".format(wifi_failures), 0xFF0000),
                 ("best {}".format(seen[0][0]) if seen else "not seen", 0xCC4000),
                 ("reset {}m".format(reset_m), 0x0000FF))
        for i, (text, rgb) in enumerate(lines):
            _aux_show(i, text, util.fix_color(rgb))
        display.root_group = disp_grp_aux
        board_hw.set_backlight(False)  # visible even if the night-lite had the backlight off
        no_wifi_screen = True
    except Exception as ex:
        log_exception(ex, "no-WiFi screen failed")


def _restore_display():
    global display_mode, no_wifi_screen

    no_wifi_screen = False
    mode = display_mode
    display_mode = None
    set_mode(mode)


# Initializes the clock display with all of the areas for different times.
def init_disp_clock():
    global aux_zones
    global clock_lines
    global color
    global display
    global disp_grp_clock
    global seconds_incr
    global seconds_rect
    global warn_rect

    if board_hw.LAYOUT is not None:
        # The board brings its own layout (e.g. the PyPortal's, measured from the fonts).
        board_hw.LAYOUT.init_disp_clock(sys.modules[__name__])
        return

    if disp_grp_clock == None:
        from clock_widgets import ClockLine

        disp_grp_clock = displayio.Group()

        bitmap = displayio.Bitmap(display.width, display.height, 2)  # Create a bitmap object,width, height, bit depth

        # Create a TileGrid using the Bitmap and Palette
        tile_grid = displayio.TileGrid(bitmap, pixel_shader=color)
        disp_grp_clock.append(tile_grid)  # Add the TileGrid to the Group
        display.root_group = disp_grp_clock

        clock_lines = [ ClockLine(disp_grp_clock, font, fontHeight, font2, font2Height, color, COLOR_Blue) ]
        for idx in range(aux_zones):
            if aux_zones == 1:
                # Just one extra line, so use the same clock font.
                clock_lines.append(ClockLine(disp_grp_clock, font, fontHeight, font2, font2Height, color, COLOR_Blue))
            else:
                clock_lines.append(ClockLine(disp_grp_clock, font2, font2Height, font2, font2Height, color, COLOR_Blue))

        top = 0
        for idx in range(len(clock_lines)):
            if aux_zones == 1:
                # For one aux zone, we just use the top and bottom halves of the display.
                top = 8 + ((display.height // 2) + 1) * idx + appconfig["clock_y_offset"]

            clock_lines[idx].ClockGroup.y = top
            if (aux_zones == 4) and (idx > 0):
                # Auxilliary zone
                # Don't show the label if we have four zones.
                clock_lines[idx].show_label = False
                if (idx % 2) == 0:
                    # Even numbered idx that isn't the primary zone.
                    # Move to the second column.
                    clock_lines[idx].ClockGroup.x = display.width // 2 + 2
                    # Odd numbered idx.
                    # Move to the next line.
                    top += clock_lines[idx].clock_height
            else:
                top += clock_lines[idx].clock_height
                if idx == 0:
                    top += 3

            clock_lines[idx].zone_label.color = color[COLOR_Blue]

        line_y = clock_lines[0].clock_height + 2
        # Solid horizontal line separating the two times.
        separator_color = util.fix_color(0x000055)
        rect = Rect(0, line_y, display.width, 1, fill=separator_color)
        disp_grp_clock.append(rect)
        if aux_zones == 4:
            # Solid vertical line separating columns.
            rect = Rect(display.width // 2 - 1, line_y, 1, display.height - line_y, fill=separator_color)
            disp_grp_clock.append(rect)

        # Cyan bar to show the seconds.
        seconds_width = display.width / 12
        seconds_incr = (display.width - seconds_width) / 60
        seconds_rect = Rect(0, line_y + 1, round(seconds_width), 1, fill=util.fix_color(0x005555))
        disp_grp_clock.append(seconds_rect)

        # Red box within 5 minutes of the hour.
        warn_rect = Rect(display.width, line_y - 1, 25, 3, fill=util.fix_color(0x550000))
        disp_grp_clock.append(warn_rect)


def init_disp_aux():
    init_disp_nitelite()
    init_disp_net()
    _make_aux_group()


# Just the three labels - no ensure_connected() via init_disp_net(), so the
# no-WiFi screen can use it from inside a failed connect.
def _make_aux_group():
    global aux_labels
    global disp_grp_aux

    if board_hw.LAYOUT is not None:
        board_hw.LAYOUT.make_aux_group(sys.modules[__name__])
        return

    if disp_grp_aux == None:
        disp_grp_aux = displayio.Group()

        aux_labels = []
        for i in range(3):
            label = Label(font2)
            label.anchor_point = (0, 0)
            label.anchored_position = (0, i * font2Height)

            log("label at ({}, {})".format(0, i * font2Height))

            aux_labels.append(label)
            disp_grp_aux.append(label)

            label.color = util.fix_color(color[COLOR_Blue])
            label.text = "..."


def init_disp_net():
    global aux_screen_lines

    init_disp_nitelite()
    if len(aux_screen_lines) < 2:
        from clock_widgets import AuxScreenLine

        lines = []
        lines.append(AuxScreenLine(color[COLOR_Red], "Address"))
        lines.append(AuxScreenLine(color[COLOR_Green], "-.-"))
        lines.append(AuxScreenLine(color[COLOR_Green], ".-.-"))

        aux_screen_lines.append(lines)

        # This will update the lines from above with the current IP address
        ensure_connected()


def init_disp_nitelite():
    global nite_lite_on_time
    global nite_lite_off_time
    global aux_screen_lines
    global disp_grp_nitelite
    global nitelite_dot

    if len(aux_screen_lines) < 1:
        from clock_widgets import AuxScreenLine

        lines = []
        lines.append(AuxScreenLine(color[COLOR_Amber], "nite lite"))
        lines.append(AuxScreenLine(color[COLOR_Blue], "-:--"))
        lines.append(AuxScreenLine(color[COLOR_Green], "-:--"))

        aux_screen_lines.append(lines)

    if disp_grp_nitelite == None:
        disp_grp_nitelite = displayio.Group()

        nitelite_dot = Rect(display.width - 2, 0, 2, 2, fill=util.fix_color(0x0000FF))
        disp_grp_nitelite.append(nitelite_dot)


# Moves the night light dot to show the time left until the night light ends.
#   An hour or more: top row, one step from the right edge per whole hour left.
#   The last hour: right column, falling from the top row to the bottom one. The
#   row is logarithmic in the minutes left, so it falls faster toward the end.
# Outside the night light period (screen shown with the button) it stays in the
# top right corner.
def update_nitelite_dot():
    global next_nitelite_dot_monotonic
    next_nitelite_dot_monotonic = time.monotonic() + NITELITE_DOT_INTERVAL_S

    x = display.width - 2
    y = 0
    now_utc_s = time.mktime(time.localtime())
    # Subtract as integers - epoch seconds don't fit a 22-bit float.
    left_s = time.mktime(nite_lite_off_time) - now_utc_s
    if now_utc_s >= time.mktime(nite_lite_on_time) and left_s >= 0:
        if left_s >= 60 * 60:
            x = max(0, x - NITELITE_DOT_STEP * (left_s // (60 * 60)))
        else:
            y = round((display.height - 2) * (1 - math.log(left_s / 60 + 1) / math.log(61)))

    # Only touch the display when the dot really moves.
    if nitelite_dot.x != x:
        nitelite_dot.x = x
    if nitelite_dot.y != y:
        nitelite_dot.y = y


# load_locations/get_config/_get_config_impl/set_nitelite/read_faces/read_urls/
# get_mode_change moved to network_sync.py (lazily imported - see run()).

# Shows a short status message in red in the time zone name area.
def set_status(message):
    clock_lines[0].zone_label.color = util.fix_color(0xFF0000)
    clock_lines[0].zone_label.text = message


# Shows a short error code in the time zone name area from an exception handler.
# Changing label text allocates, so this must not raise when memory is exhausted.
def show_error_code(text):
    try:
        clock_lines[0].zone_label.text = text
    except MemoryError:
        gc.collect()
        try:
            clock_lines[0].zone_label.text = text
        except MemoryError:
            pass


def gc_collect():
    global last_gc_utc_s

    old_mem = gc.mem_free()
    gc.collect()
    last_gc_utc_s = time.mktime(time.localtime())
    log(f"memory {old_mem} b -> {gc.mem_free()} b")


def log_last_error():
    global last_error

    if last_error != None:
        # Error occurred previously: send it to device-api's device log. Kept
        # for the next try if that fails. Never raises - this runs just before
        # the NTP sync, which a failed log post mustn't stop.
        set_status("api")
        # Network operations take a bit of memory.
        gc.collect()
        try:
            import network_sync
            if network_sync.post_log("Error on {}\n{}".format(appconfig["device_name"], last_error)):
                last_error = None
            else:
                log("error not sent to device-api, will retry")
        except Exception as ex:
            log_exception(ex, "posting the error to device-api failed, will retry")


# displayio sometimes leaves part of a changed label undrawn, and the panel keeps
# showing it until that area changes again (seen on the kitchen clock: the hour
# went 4 -> 5 and the 5 kept the 4's blank top-left corner for the whole hour).
# Setting root_group marks the whole screen dirty, so swapping to an empty group
# and back makes the next refresh redraw everything. Called once a minute.
_blank_group = None

def full_redraw():
    global _blank_group
    group = display.root_group
    if group is None:
        return
    if _blank_group is None:
        _blank_group = displayio.Group()
    # Keep a background refresh from showing the empty group in between.
    display.auto_refresh = False
    display.root_group = _blank_group
    display.root_group = group
    display.auto_refresh = True


# Updates the display
def update_display():
    global next_disp_update
    global last_gc_utc_s

    if time.mktime(time.localtime()) > last_gc_utc_s + 10:
        # Was occasionally getting a memory error on a network call, even with plenty of
        # memory available. gc periodically to see if more is better.
        gc_collect()

    if next_disp_update < time.monotonic():
        # Only update the display once per second.
        next_disp_update = time.monotonic() + 1

        for idx in range(min(len(clock_lines), len(zone_info))):
            if (aux_zone_index == -1) or (idx < aux_zones):
                update_time(zone=zone_info[idx], clock_lines_index = idx)
            else:
                # Update the last line with the current auxilliary zone.
                update_time(zone=zone_info[aux_zone_index], clock_lines_index = idx)


def update_ip_address(ip_address):
    parts = ip_address.split(".")

    # Make sure the lines are defined
    init_disp_net()
    line = aux_screen_lines[1]
    line[1].text = "{}.{}".format(parts[0], parts[1])
    line[2].text = " .{}.{}".format(parts[2], parts[3])


# Call after any network op succeeds/fails - see NETWORK_STALL_RELOAD_S.
def note_network_success():
    global last_network_success_monotonic
    global consecutive_memory_errors
    last_network_success_monotonic = time.monotonic()
    consecutive_memory_errors = 0


# is_memory_error: pass True when the failure being reported was a
# MemoryError. Other network ops succeeding in between (get_config()/
# update_rtc()/read_zone() are each tracked independently) already resets
# NETWORK_STALL_RELOAD_S's timer, which is right for a general connectivity
# problem - but it means one specific op stuck in a MemoryError loop while
# everything else works fine could in principle retry forever without ever
# tripping that safety net. That's exactly what happened once already: a
# single zone URL failed with MemoryError many times in a row (other zones
# succeeding throughout) until a second MemoryError during the *logging* of
# the first one cascaded into an unhandled crash (see log_exception()'s
# comment). CONSECUTIVE_MEMORY_ERROR_RELOAD_COUNT is a much shorter, tighter
# circuit breaker for that specific pattern - reset to 0 by any success
# anywhere, incremented only by MemoryErrors specifically (a burst of
# ordinary connectivity errors is left to the existing stall timer, since
# that's not the fragmentation problem this guards against).
#
# Set well above what ordinary heap-fragmentation recovery needs, not just
# above zero: the retry-with-gc.collect() loop routinely takes 15-20+
# consecutive attempts to stumble onto a workable memory layout on its own
# (observed repeatedly before this breaker existed) - an 8-count threshold
# was cutting that off well before it had a real chance to self-heal, forcing
# a full reset (WiFi reconnect + resync, ~10-15s) in place of what would
# usually have been a plain successful retry a few seconds later.
CONSECUTIVE_MEMORY_ERROR_RELOAD_COUNT = 25


def note_network_failure(is_memory_error=False):
    global consecutive_memory_errors

    if is_memory_error:
        consecutive_memory_errors += 1
        if consecutive_memory_errors >= CONSECUTIVE_MEMORY_ERROR_RELOAD_COUNT:
            log("{} consecutive MemoryErrors with no successful network op in between "
                "- heap is too fragmented to recover on its own. Resetting.".format(
                    consecutive_memory_errors))
            time.sleep(0.5)
            microcontroller.reset()

    if time.monotonic() - last_network_success_monotonic > NETWORK_STALL_RELOAD_S:
        log("No successful network activity in over {} minutes. Resetting to recover.".format(NETWORK_STALL_RELOAD_S // 60))
        try:
            import wifi_diag
            wifi_diag.save_for_reset(wifi_failure_text or "Wi-Fi up but every request failed")
        except Exception as ex:
            log_exception(ex, "saving Wi-Fi diagnostics failed")
        time.sleep(0.5)
        microcontroller.reset()  # real hardware reset, not supervisor.reload()


# Applies an authoritative UTC time to the RTC and updates the drift estimate
# used by nudge_rtc_for_drift() to stay close between syncs. Returns a one-line
# summary of the check (how far off the clock was, the drift before and after)
# for the device log - see post_time_check().
#
# drift_reference, if given, is an (ref_utc_s, ref_ns) tuple to compare against
# instead of the normal last_sync_utc_s/last_sync_ns chaining - used by
# _run_boot_drift_check() so each post-boot check's drift estimate is computed
# against the very first post-boot sample (a window that only grows, and so
# only gets less noisy) rather than the immediately-preceding sample.
def apply_synced_time(utc_s, drift_reference=None):
    global drift_ppm
    global drift_baseline_set
    global last_sync_utc_s
    global last_sync_ns
    global next_rtc_nudge_monotonic

    utc_s = int(utc_s)
    now_ns = time.monotonic_ns()
    # Positive: the clock was behind. Whole seconds (the RTC's resolution).
    error_s = utc_s - time.mktime(time.localtime())
    old_ppm = drift_ppm
    since_s = None

    if drift_baseline_set:
        if drift_reference is not None:
            ref_utc_s, ref_ns = drift_reference
        else:
            ref_utc_s, ref_ns = last_sync_utc_s, last_sync_ns

        # Differences of ints first, so only small numbers become floats.
        device_elapsed_s = (now_ns - ref_ns) / 1e9
        actual_elapsed_s = utc_s - ref_utc_s
        since_s = (now_ns - last_sync_ns) // 1000000000
        if (actual_elapsed_s > MIN_DRIFT_INTERVAL_S) and (device_elapsed_s > 1.0):
            drift_ppm = (actual_elapsed_s - device_elapsed_s) / device_elapsed_s * 1e6
            log("drift: {ppm:.2f} ppm ({secs:.2f}s over {elapsed:.0f}s)".format(
                ppm=drift_ppm, secs=actual_elapsed_s - device_elapsed_s, elapsed=device_elapsed_s))

    r = rtc.RTC()
    r.datetime = time.localtime(utc_s)

    last_sync_utc_s = utc_s
    last_sync_ns = now_ns
    drift_baseline_set = True
    next_rtc_nudge_monotonic = time.monotonic() + RTC_NUDGE_INTERVAL_S

    return "clock was {} s {}{}; drift {:.2f} -> {:.2f} ppm".format(
        abs(error_s), "behind" if error_s >= 0 else "ahead",
        "" if since_s is None else " after {} s since the last sync".format(since_s),
        old_ppm, drift_ppm)


# Sends a time check's summary (from apply_synced_time()) to device-api's
# device log at level info. Never raises, and a failed post is just dropped:
# the next check sends its own.
def post_time_check(kind, summary, lag_s):
    gc.collect()
    try:
        import network_sync
        network_sync.post_log("Time check ({}): {}; NTP took {:.2f} s; uptime {} min".format(
            kind, summary, lag_s, int(time.monotonic() - boot_monotonic) // 60), "info")
    except Exception as ex:
        log_exception(ex, "posting the time check to device-api failed")


# Runs one of the post-boot drift-priming checks (see BOOT_DRIFT_CHECK_OFFSETS_S).
# Advances boot_drift_check_idx only on success, so a failed attempt (no
# connection, NTP timeout, etc.) just gets retried a few seconds later without
# losing its slot in the schedule.
def _run_boot_drift_check():
    global boot_drift_check_idx
    global boot_drift_reference
    global boot_drift_next_attempt_monotonic

    if not ensure_connected():
        note_network_failure()
        boot_drift_next_attempt_monotonic = time.monotonic() + 5
        return

    import network_sync as ns
    try:
        m0 = time.monotonic()
        utc_s = ns.sync_time_via_ntp()
        lag_s = time.monotonic() - m0
    except Exception as ex:
        log_exception(ex, "boot drift check failed")
        note_network_failure(isinstance(ex, MemoryError))
        boot_drift_next_attempt_monotonic = time.monotonic() + 5
        return

    log("boot drift check {}/{}".format(boot_drift_check_idx + 1, len(BOOT_DRIFT_CHECK_OFFSETS_S)))
    summary = apply_synced_time(utc_s, drift_reference=boot_drift_reference)
    note_network_success()

    if boot_drift_reference is None:
        boot_drift_reference = (last_sync_utc_s, last_sync_ns)

    boot_drift_check_idx += 1
    post_time_check("boot {}/{}".format(boot_drift_check_idx, len(BOOT_DRIFT_CHECK_OFFSETS_S)), summary, lag_s)


# Nudges the RTC using the learned drift rate. Self-throttled, safe every loop iteration.
def nudge_rtc_for_drift():
    global next_rtc_nudge_monotonic

    if not drift_baseline_set or (drift_ppm == 0):
        return

    now_monotonic = time.monotonic()
    if now_monotonic < next_rtc_nudge_monotonic:
        return

    # Integer epoch seconds plus a float only for the small elapsed part:
    # `last_sync_utc_s + elapsed * (1 + ppm/1e6)` as one float expression was
    # rounded to a multiple of 512 s, which set the clock minutes off.
    elapsed_ns = time.monotonic_ns() - last_sync_ns
    elapsed_ns += int(elapsed_ns * drift_ppm / 1e6)
    estimated_utc_s = last_sync_utc_s + (elapsed_ns + 500000000) // 1000000000

    r = rtc.RTC()
    r.datetime = time.localtime(estimated_utc_s)

    next_rtc_nudge_monotonic = now_monotonic + RTC_NUDGE_INTERVAL_S


# Sets the next time the RTC should be checked.
def set_next_rtc():
    global next_rtc_update_utc_s
    global zone_info

    utc_offset_sec: int = 0

    # Check time again in an hour
    next_rtc_update_utc_s = time.mktime(time.localtime()) + 60 * 60

    # Next update time, in time_tuple.
    next_tuple = time.localtime(next_rtc_update_utc_s)
    # Update at about 5 minutes past the hour.
    next_rtc_update_utc_s = next_rtc_update_utc_s - (next_tuple[4] * 60) + 5 * 60

    if len(zone_info) > 0:
        utc_offset_sec = zone_info[0].utc_offset_sec

    log("next RTC update at {}".format(util_time.isoformat_utc(time.localtime(next_rtc_update_utc_s), utc_offset_sec)))


# _get_ntp_socketpool/sync_time_via_ntp/set_rtc/update_rtc moved to
# network_sync.py (lazily imported - see run()).

# Updates the time displayed in a block
def update_time(*, zone=None, clock_lines_index=0, show_colon=False):
    global local_label
    global seconds_rect

    # Current UTC time from our clock, in seconds.
    now_utc_s = time.mktime(time.localtime())

    # Current time in zone, in seconds.
    now_s = now_utc_s + zone.utc_offset_sec

    if now_s < 0:
        now_s = 0

    # Current time in zone, in time_tuple.
    now = time.localtime(now_s)

    if now[0] == 2000:
        # Should only get this before the RTC has been set.
        clock_lines[0].zone_label.text = "???"
    elif int(round(zone.utc_offset_sec, 0)) == 0:
        if clock_lines_index == 0:
            clock_lines[clock_lines_index].zone_label.text = "UTC"
    elif (clock_lines_index == 0) or (aux_zones < 4):
        clock_lines[clock_lines_index].zone_label.color = color[COLOR_Blue]
        if zone.tz_abbr != None:
            clock_lines[clock_lines_index].zone_label.text = zone.tz_abbr
        else:
            clock_lines[clock_lines_index].zone_label.text = local_label

    if not zone.is_valid():
        # No almanac information yet. Show in amber.
        clock_lines[clock_lines_index].SetClockColor(color[COLOR_Amber])
    elif zone.sunrise_utc_s < zone.sunset_utc_s:
        # sunrise/sunset stored in UTC
        # sunrise and sunset are always in the future.
        # If sunrise is before sunset, current time is before sunrise.
        # If sunrise is after sunsent, current time is before sunset.
        # night = red
        clock_lines[clock_lines_index].SetClockColor(color[COLOR_Red])
    else:
        # daylight = green
        clock_lines[clock_lines_index].SetClockColor(color[COLOR_Green])

    clock_lines[clock_lines_index].SetTime(now, show_colon)

    # This is a red rectangle that shows within five minutes of the hour.
    global warn_rect
    if now[4] >= appconfig["warn_minutes"]:
        warn_rect.x = display.width - (60 - now[4]) * warn_step
    else:
        # Shove it off the right of the display.
        warn_rect.x = display.width

    # Move the seconds indicator each time.
    x = round(now[5] * seconds_incr)
    if x != seconds_rect.x:
        seconds_rect.x = x


# update_zone/read_zone moved to network_sync.py (lazily imported - see run()).


def run(hardware_, uart_):
    global hardware, uart, network, display, secrets
    global last_network_success_monotonic, boot_monotonic
    global color, aux_zones, font, fontHeight, font2, font2Height
    global COLOR_Black, COLOR_Red, COLOR_Amber, COLOR_Green, COLOR_Blue
    global display_mode_preferred, aux_zone_index, next_aux_zone_time

    hardware = hardware_
    uart = uart_
    last_network_success_monotonic = time.monotonic()
    boot_monotonic = time.monotonic()

    display = hardware.display
    network = hardware.network

    # Imported here, before font loading/ClockLine creation eat most of the
    # remaining heap - compiling this later (its previous spot, right before the
    # main loop) needed more memory than was left by that point (75712 bytes free
    # right after big_board_app's own import vs. only 28448 bytes by the time font
    # loading and ClockLine/display object creation were done).
    gc.collect()
    log("free mem before importing network_sync: {} bytes".format(gc.mem_free()))
    import network_sync as ns

    # Same reasoning, one level deeper: http_client.py (network_sync's HTTP
    # client, split out into its own file specifically to keep network_sync's
    # own import cheap - see network_sync.py's comment) was still being
    # imported lazily on first actual fetch - which happens deep in the main
    # loop, well after font loading/ClockLine creation, by which point only a
    # few KB were left free. That's not occasional bad luck - it failed on
    # every single boot, needing a few hundred more bytes each time. Trigger
    # it here instead, via network_sync's own _get_http_client() (so its
    # sys.modules cleanup-on-failure logic applies here too, not just later) -
    # at the same generous checkpoint as network_sync itself. Not fatal if
    # this doesn't pan out for some reason: _get_http_client() gets called
    # the same way from get_config()/read_zone() later regardless, so this is
    # just trying to get the (much likelier to succeed) early attempt in
    # first.
    gc.collect()
    log("free mem before importing http_client: {} bytes".format(gc.mem_free()))
    try:
        ns._get_http_client()
    except Exception as ex:
        log_exception(ex, "Could not eagerly import http_client - will retry on first use")

    try:
        from secrets import secrets
    except ImportError:
        log("WiFi secrets are kept in secrets.py, please add them there!")
        raise

    # --- Drawing setup ---
    COLOR_Black = 0
    COLOR_Red = 1
    COLOR_Amber = 2
    COLOR_Green = 3
    COLOR_Blue = 4
    color = displayio.Palette(5)  # Create a color palette
    color[COLOR_Black] = util.fix_color(0x000000)  # black background
    color[COLOR_Red] = util.fix_color(0xFF0000)  # red
    color[COLOR_Amber] = util.fix_color(0xCC4000)  # amber
    color[COLOR_Green] = util.fix_color(0x85FF00)  # greenish
    color[COLOR_Blue] = util.fix_color(0x0000FF)  # blue

    aux_zones = appconfig["aux_zones"]

    # Fonts: https://learn.adafruit.com/custom-fonts-for-pyportal-circuitpython-display
    if board_hw.LAYOUT is not None:
        # The board's layout module loads its own fonts (as module attributes of this one).
        board_hw.LAYOUT.load_fonts(sys.modules[__name__])
    else:
        if not DEBUG:
            font = bitmap_font.load_font(appconfig["clock_font"])
            fontHeight = appconfig["clock_font_height"]
            if fontHeight == 0:
                # Default to half of the display height.
                fontHeight = display.height // 2 - 3
        else:
            font = terminalio.FONT
            fontHeight = 8

        if appconfig["label_font"] == "terminalio.FONT":
            font2 = terminalio.FONT
        else:
            font2 = bitmap_font.load_font(appconfig["label_font"])

        font2Height = appconfig["label_font_height"]

        log("font heights: {}, {}".format(fontHeight, font2Height))
    log("{} aux zones".format(aux_zones))

    # up = next display mode, dn = re-read the config: buttons on the Matrix Portal,
    # touch zones on the PyPortal.
    inputs = board_hw.make_inputs(button_up_short, button_dn_short)

    log(f"version '{sys.version}'")
    init_disp_clock()
    init_disp_nitelite()

    last_full_redraw_minute = -1

    while True:
        # Self-throttled to RTC_NUDGE_INTERVAL_S internally.
        nudge_rtc_for_drift()

        if boot_drift_check_idx < len(BOOT_DRIFT_CHECK_OFFSETS_S):
            now_monotonic = time.monotonic()
            if (now_monotonic - boot_monotonic >= BOOT_DRIFT_CHECK_OFFSETS_S[boot_drift_check_idx]) and \
               (now_monotonic >= boot_drift_next_attempt_monotonic):
                _run_boot_drift_check()

        utc_now_s = time.mktime(time.localtime())
        if utc_now_s >= next_rtc_update_utc_s:
            # Time to re-read settings has passed, and we're connected.
            success = ns.update_rtc()
            if success:
                # We already have this from startup, but get it every time so that location updates
                # can be captured at least once per hour.
                ns.get_config()

        utc_now_s = time.mktime(time.localtime())
        if (len(zone_info) == 0) and (utc_now_s >= next_config_read_utc_s):
            # Get the locations
            ns.get_config()

        if (mode_change_temp != None) and mode_change_temp.isvalid() and mode_change_temp.passed():
            # Change the mode.
            set_mode(mode_change_temp.mode)
            # Remove the temporary mode.
            mode_change_temp.invalidate()
        elif (mode_change != None) and mode_change.isvalid() and mode_change.passed():
            # Change the mode.
            set_mode(mode_change.mode)
            # Preferred mode after any buttons are pressed.
            display_mode_preferred = mode_change.mode
            # Get the next mode change.
            ns.get_mode_change()

        util_button.check_buttons(inputs)

        if (display_mode == DISPLAY_NITELITE) and (time.monotonic() >= next_nitelite_dot_monotonic):
            update_nitelite_dot()

        if len(zone_info) > 0:
            utc_now_s = time.mktime(time.localtime())
            try:
                if utc_now_s >= next_config_read_utc_s:
                    # We already have this from startup, but get it every time so that location updates
                    # can be captured at least once per hour.
                    ns.get_config()

                for idx in range(len(zone_info)):
                    zone = zone_info[idx]
                    if zone.valid_until_utc_s < utc_now_s:
                        ns.read_zone(zone, idx == 0)
                        # Update the display after each read. This is fast, and it will update
                        update_display()

                if utc_now_s >= next_disp_update:
                    # Update the displayed time.
                    update_time(zone=zone_info[0],
                        show_colon=True
                    )  # Make sure a colon is displayed while updating

                if utc_now_s >= next_aux_zone_time:
                    # Time to switch to the next zone
                    if len(zone_info) <= len(clock_lines):
                        # Enough clock lines to hold all of the specified timezones without rotating through.
                        # Set to -1 so everyone knows this.
                        aux_zone_index = -1
                    else:
                        aux_zone_index += 1
                        if aux_zone_index >= len(zone_info):
                            # Rollover
                            aux_zone_index = min(aux_zones, len(zone_info)) - 1

                    # Set this after we update the timezone info, because the update is expensive
                    next_aux_zone_time = time.mktime(time.localtime()) + appconfig["aux_time_zone_s"]


            except BrokenPipeError as e:
                log_exception(e)
                show_error_code("bpe")

            except ConnectionError as e:
                log_exception(e)
                show_error_code("c.e")

            except MemoryError as e:
                # Free memory before logging, which itself needs some.
                gc.collect()
                log_exception(e)
                note_network_failure(is_memory_error=True)
                show_error_code("mem")

            except Exception as ex:
                log("Exception")

                # Save the error so it is written the next time we're connected.
                # Unguarded, this format_exception() call was another crash
                # risk of the same kind fixed in log_exception() - it could
                # throw MemoryError with nothing here to catch it.
                try:
                    last_error_local = "\n".join(traceback.format_exception(ex, ex, ex.__traceback__))
                except Exception:
                    last_error_local = "{}: {}".format(type(ex), ex)
                log_exception(ex)
                set_last_error(last_error_local)
                # Clean things up, which will also log the memory state.
                try:
                    gc_collect()
                except MemoryError:
                    gc.collect()
                log("An error occured, will retry")
                show_error_code("err")

            clock_lines[1].zone_label.color = color[COLOR_Blue]

            update_display()

        minute = time.localtime()[4]
        if minute != last_full_redraw_minute:
            last_full_redraw_minute = minute
            full_redraw()

        # Short nap to save power
        time.sleep(0.1)


def set_last_error(value):
    global last_error
    last_error = value
