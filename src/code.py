# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Big Board
# Runs on Airlift Metro M4 with 64x32 RGB Matrix display & shield

# general reference: https://learn.adafruit.com/adafruit-matrixportal-m4/matrixportal-library-overview

import json
import time
from zone_info import ZoneInfo
import board
import busio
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
# This is used for PyPortal.
# from adafruit_pyportal.network import Network
#from adafruit_pyportal import PyPortal
# This is used for Matrix Portal.
from adafruit_matrixportal.network import Network
from adafruit_matrixportal.matrixportal import MatrixPortal
from mode_change import ModeChange
import util
import util_button
import util_time


# Our settings files
from appconfig import appconfig
from locations import locations

# ------------------------------------------------------------------------------------
# --    Classes
# ------------------------------------------------------------------------------------

class AuxScreenLine():
    def __init__(self, color, text) -> None:
        self.color = color
        self.text = text


class ClockLine():
    def __init__(self, display_group, clock_font, clock_font_height, label_font, label_font_height):
        self.label_hours = Label(clock_font)
        self.label_separator = Label(clock_font)
        self.label_minutes = Label(clock_font)
        self.clock_height = clock_font_height
        self.show_label = True
        
        # This is a temporary label that we'll use for measuring stuff
        temp_label = Label(clock_font)
        max_hr_width = 0
        max_w = 0
        for i in range(0, 60):
            temp_label.text = "{value:02d}".format(value=i)
            max_w = max(max_w, temp_label.bounding_box[2])

            if (i == 23):
                max_hr_width = max_w

        ht = temp_label.bounding_box[3]
        self.label_height = label_font_height

        temp_label.text = ":"
        width_separator = temp_label.bounding_box[2]

        self.ClockWidth = max_hr_width + width_separator + max_w
        # log("width: {}, {}, {}".format(max_hr_width, width_separator, max_w))

        # Create a group just for our information. 
        self.ClockGroup = displayio.Group()

        self.label_hours.anchor_point = (1.0, 0)
        self.label_hours.anchored_position = (max_hr_width, 0)

        self.label_separator.anchor_point = (0, 1.0)
        self.label_separator.anchored_position = (max_hr_width, ht)

        self.label_minutes.anchor_point = (0, 0)
        self.label_minutes.anchored_position = (max_hr_width + width_separator, 0)

        self.ClockGroup.append(self.label_hours)
        self.ClockGroup.append(self.label_separator)
        self.ClockGroup.append(self.label_minutes)

        self.zone_label = Label(label_font)
        self.zone_label.anchor_point = (0, 1.0)
        self.zone_label.anchored_position = (self.ClockWidth + 1, ht)
        self.zone_label.scrolling = True
        self.ClockGroup.append(self.zone_label)

        # PM marker. Default off.
        self.pm_marker = Rect(max_hr_width, 2, 1, 1, fill=util.fix_color(0x000000))
        self.ClockGroup.append(self.pm_marker)
        # Color for the PM marker if it is visible.
        self.pm_marker_color = color[COLOR_Blue]

        # Add our group to the parent group.
        display_group.append(self.ClockGroup)

    def SetClockColor(self, color):
        self.label_hours.color = color
        self.label_separator.color = color
        self.label_minutes.color = color
        self.pm_marker_color = color

    def SetTime(self, now, show_colon):
        self.pm_marker.fill = util.fix_color(0x000000)

        hours = now[3]
        if appconfig["show_am_pm"]:
            if hours >= 12:
                # Turn on the PM marker before we adjust the hours.
                self.pm_marker.fill = self.pm_marker_color

            if hours > 12:  # Handle times later than 12:59
                hours -= 12
            elif not hours:  # Handle times between 0:00 and 0:59
                hours = 12

        if hours < 10:
            # Pad with a space
            hours = " {hours}".format(hours=hours)
        else:
            hours = "{hours}".format(hours=hours)

        minutes = now[4]

        if BLINK:
            # Colon on for even seconds.
            colon = ":" if show_colon or now[5] % 2 else " "
        else:
            colon = ":"

        self.label_hours.text = "{}".format(hours)
        self.label_separator.text = colon
        self.label_minutes.text = "{minutes:02d}".format(minutes=minutes)

# ------------------------------------------------------------------------------------

# ------------------------------------------------------------------------------------
# --    Constants
# ------------------------------------------------------------------------------------
BLINK = False
DEBUG = False

DISPLAY_CLOCK = 0
DISPLAY_NITELITE = 1
DISPLAY_NITELITE_INFO = 2
DISPLAY_NET_INFO = 3

# Guard against noisy drift estimates from syncs too close together.
MIN_DRIFT_INTERVAL_S = 300
# How often to nudge the RTC toward the drift-corrected estimate between syncs.
RTC_NUDGE_INTERVAL_S = 60

# If no network operation (RTC sync, config read, or zone read) has succeeded in this
# long, something is stuck in a way retrying alone won't fix (e.g. a corrupted socket
# left over from a malformed/interrupted HTTP response - see adafruit_requests issue
# https://github.com/adafruit/Adafruit_CircuitPython_Requests/issues/55, where a
# reload is the only thing that clears it). Do a microcontroller.reset() to recover -
# a real hardware reset, not supervisor.reload() (soft reset). See the note by the
# gc.mem_free() log below for why a real reset is used here.
NETWORK_STALL_RELOAD_S = 10 * 60
# ------------------------------------------------------------------------------------

# ------------------------------------------------------------------------------------
# --    Module Level Variables
# ------------------------------------------------------------------------------------
display_mode = DISPLAY_CLOCK
display_mode_preferred = DISPLAY_CLOCK
disp_grp_clock = None
disp_grp_nitelite = None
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
zone_info: list[ZoneInfo] = []
mode_change: ModeChange | None = None
mode_change_temp: ModeChange | None = None
last_error = None
config_read = False
last_gc_utc_s = 0
local_label = 'LCL'
aux_screen_lines = []
uart = busio.UART(board.TX, board.RX, baudrate=115200)
# Clock drift compensation state (see apply_synced_time/nudge_rtc_for_drift).
drift_ppm = 0.0
drift_baseline_set = False
last_sync_utc_s = 0.0
last_sync_monotonic = 0.0
next_rtc_nudge_monotonic = 0.0
# Tracks the last time any network operation succeeded, so a permanently stuck
# connection (see NETWORK_STALL_RELOAD_S above) can be detected and recovered from.
last_network_success_monotonic = time.monotonic()
# ------------------------------------------------------------------------------------

# Source - https://stackoverflow.com/a
# Posted by jayvynl
# Retrieved 2026-01-10, License - CC BY-SA 4.0

def fullname(o):
    try:
        # if o is a class or function, get module directly
        module = o.__module__
    except AttributeError:
        # then get module from o's class
        module = o.__class__.__module__
    try:
        # if o is a class or function, get name directly
        name = o.__qualname__
    except AttributeError:
        # then get o's class name
        name = o.__class__.__qualname__
    # if o is a method of builtin class, then module will be None
    if module == 'builtins' or module is None:
        return name
    return module + '.' + name


def log_exception(ex: Exception, message: str = ""):
    log(f"Exception type: {type(ex)}")
    log(str(ex))

    if message != "":
        log(message)

    # Sometimes get a MemoryError during exception handling.  Do a gc first.
    gc.collect()
    try:
        stacktrace = "\n".join(traceback.format_exception(ex, ex, ex.__traceback__))
        log(stacktrace)
    except Exception as format_ex:
        # Formatting/logging the traceback must never itself be fatal.
        log("log_exception: failed to format traceback: {}".format(format_ex))


def log(message: str, send_serial: bool = True):
    global uart
    global zone_info

    utc_offset_sec: int = 0
    msg: str
    
    # If message is not a string, convert it to a string
    if isinstance(message, list) or isinstance(message, dict):
        message = json.dumps(message)        
    elif not isinstance(message, str):
        message = str(message)
        
    if len(zone_info) > 0:        
        utc_offset_sec = zone_info[0].utc_offset_sec

    msg = f"{util_time.isoformat_utc(time.localtime(), utc_offset_sec)}"
        
    msg = f"{msg}: {message.replace("\\r\\n", "\n")}"
        
    print(msg)
    if send_serial:
        msg = f"{msg}\n"
        # Convert msg to a byte array
        data = msg.encode('utf-8')
        try:
            uart.write(data)
        except Exception as uart_ex:
            # A failing UART write must never itself be fatal.
            print("log: uart.write failed: {}".format(uart_ex))


# Get wifi details and more from a secrets.py file
try:
    from secrets import secrets
except ImportError:
    log("WiFi secrets are kept in secrets.py, please add them there!")
    raise

# --- Display setup ---
# The matrix framebuffer needs a large contiguous allocation; collect first so
# nothing left over from the imports above is fragmenting the heap for it.
#
# NOTE (2026-08): this line has thrown MemoryError ("Failed to allocate RGBMatrix
# buffer" / "memory allocation failed, allocating 4096 bytes") a couple of times.
# Initial theory was that it's specific to a *soft* reset (Ctrl-D / supervisor.reload()
# / USB auto-reload) - rgbmatrix is documented to not fully release RAM across those
# (circuitpython issue #3499), unlike a real microcontroller.reset(), which is why the
# automated stall-recovery below uses the latter. But a soft reset has also come up
# clean with 55840 bytes free right here, so that theory doesn't fully hold up - this
# still needs to be pinned down. The gc.mem_free() log below is there to catch the
# actual free-memory number next time it happens, hard or soft reset.
gc.collect()
log("free mem before display init: {} bytes".format(gc.mem_free()))
# This is used for Matrix Portal.
hardware = MatrixPortal(status_neopixel=board.NEOPIXEL)
# This is used for PyPortal.
# hardware = PyPortal()

display = hardware.graphics.display

# --- Network setup ---
# This is used for PyPortal and MagTag.
# network = hardware.network
# This is used for Matrix Portal.
network: Network = hardware.network #Network(status_neopixel=board.NEOPIXEL, debug=False)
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

# Number of aux zones to show.
log("{} aux zones".format(aux_zones))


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

                aux_labels[i].color = lines[i].color
                aux_labels[i].text = lines[i].text
            
            # Clear any ones we don't use
            for i in range(len(lines), len(aux_labels)):
                aux_labels[i].text = ""
        else:
            display_mode = DISPLAY_CLOCK
            display.root_group = disp_grp_clock

        if mode_change_temp != None:
            if mode_change_temp.mode == display_mode:
                # No need for the temporary change.
                mode_change_temp.invalidate()
            elif display_mode == display_mode_preferred:            
                mode_change_temp.invalidate()


def ensure_connected():
    global network

    if not network.is_connected:
        # Need a connection to update the information.
        log("connecting")
        set_status("net")
        try:
            gc.collect()
            network.connect(2)
            log("Connected. IP Address {}".format(network.ip_address))
        except OSError as e:
            log("OSError in ensure_connected")
            log_exception(e)
        except RuntimeError as e:
            log("RuntimeError in ensure_connected")
            log_exception(e)
        except ConnectionError as e:
            log("ConnectionError in ensure_connected")
            log_exception(e)

    if network.is_connected:
        update_ip_address(network.ip_address)

    return network.is_connected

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

    if disp_grp_clock == None:
        disp_grp_clock = displayio.Group() 

        bitmap = displayio.Bitmap(display.width, display.height, 2)  # Create a bitmap object,width, height, bit depth
        
        # Create a TileGrid using the Bitmap and Palette
        tile_grid = displayio.TileGrid(bitmap, pixel_shader=color)
        disp_grp_clock.append(tile_grid)  # Add the TileGrid to the Group
        display.root_group = disp_grp_clock

        clock_lines = [ ClockLine(disp_grp_clock, font, fontHeight, font2, font2Height) ]
        for idx in range(aux_zones):
            if aux_zones == 1:
                # Just one extra line, so use the same clock font.
                clock_lines.append(ClockLine(disp_grp_clock, font, fontHeight, font2, font2Height))
            else:
                clock_lines.append(ClockLine(disp_grp_clock, font2, font2Height, font2, font2Height))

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
    global aux_labels
    global disp_grp_aux

    init_disp_nitelite()
    init_disp_net()
    if disp_grp_aux == None:
        disp_grp_aux = displayio.Group() 

        aux_labels = []
        for i in range(3):
            label = Label(font2)
            label.anchor_point = (0, 0)
            label.anchored_position = (0, i * font2Height)

            log("label at ({}, {})".format(0, i * font2Height))

            aux_labels.append(label)
            # self.zone_label.scrolling = True
            disp_grp_aux.append(label)

            label.color = util.fix_color(color[COLOR_Blue])
            label.text = "..."


def init_disp_net():
    global aux_screen_lines

    init_disp_nitelite()
    if len(aux_screen_lines) < 2:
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

    if len(aux_screen_lines) < 1:
        lines = []
        lines.append(AuxScreenLine(color[COLOR_Amber], "nite lite"))
        lines.append(AuxScreenLine(color[COLOR_Blue], "-:--"))
        lines.append(AuxScreenLine(color[COLOR_Green], "-:--"))

        aux_screen_lines.append(lines)

    if disp_grp_nitelite == None:
        disp_grp_nitelite = displayio.Group() 

        rect = Rect(display.width - 2, 0, 2, 2, fill=util.fix_color(0x0000FF))
        disp_grp_nitelite.append(rect)


def load_locations(loc):
    global zone_info
    global aux_zone_index

    # TODO: Instead of clearing zone_info, compare with loc, then only update almanac data
    #       if a zone has changed.
    zone_info = []
    log("found {} locations:".format(len(loc)))
    for idx in range(len(loc)):
        log(json.dumps(loc[idx]))

        if idx < len(zone_info):
            zone = zone_info[idx]
            # See if it's the same zone.
            # We don't want to do anything if it's the same zone so we don't overwrite
            # the last checked.
            if (zone.latitude != loc[idx].latitude) or (zone.longitude != loc[idx].longitude):
                # Lat or long is different, so set to a new zone.
                zone_info[idx] = ZoneInfo(loc[idx])
        else:
            # New zone.
            zone_info.append(ZoneInfo(loc[idx]))

    # Start with either the last clock line or last zone.   
    aux_zone_index = min(len(clock_lines), len(zone_info)) - 1


def get_config():
    global next_config_read_utc_s 

    try:
        _get_config_impl()
        if network.is_connected:
            # _get_config_impl() is a no-op (no exception, nothing fetched) when
            # we're not connected, so only count this as a success if we are -
            # otherwise a persistently-down connection would keep resetting the
            # stall timer below without any network activity ever happening.
            note_network_success()
    except Exception as ex:
        # Nothing in _get_config_impl's body outside the endpoint-fetch branch is
        # protected (e.g. the feed branch, and the response['faces']/['faceUrls']
        # lookups), so a malformed/truncated response - more likely on weak WiFi -
        # would otherwise crash the whole program here uncaught.
        log_exception(ex, "Error in get_config. Will retry")
        next_config_read_utc_s = time.mktime(time.localtime()) + 5
        note_network_failure()


def _get_config_impl():
    KEY_ENDPOINT = "config_endpoint"
    KEY_FEED = "config_feed"
    KEY_LOCAL_LABEL = 'local_label'
    KEY_NITELITE = 'niteliteFrom'
    KEY_RTC = 'dateTimeUtc'

    global next_config_read_utc_s
    global zone_info
    global config_read
    global nite_lite_on_time
    global nite_lite_off_time
    global nite_lite_on_str
    global nite_lite_off_str
    global nite_lite_label
    global nite_lite_off_label
    global local_label
    global network

    feed_valid: bool = False
    feed: str = ""
    response = None
    response_str: str

    # Only read the config if it's been a minute since the last read and we're connected.
    if ensure_connected():
        log("getting config")
        set_status("cfg")
        start_time = time.monotonic()

        if KEY_LOCAL_LABEL in appconfig:
            local_label = appconfig[KEY_LOCAL_LABEL]
        else:
            local_label = 'LCL'

        if KEY_ENDPOINT in secrets:
            log("getting {}".format(secrets[KEY_ENDPOINT]))

            try:
                # Call the config endpoint
                response_str = network.fetch_data(secrets[KEY_ENDPOINT])
                gc.collect()

                log("got response")
                # log(response)
                log("JSON response {} bytes".format(len(response_str)))

                # Parse the JSON response into a dictionary.
                response = json.loads(response_str)

                # We don't *need* to read the config until validUntil to get updated 
                # almanac info.
                # Note that we also read it when the RTC has been read.
                # NOTE: This will be zero if the service returns URLs for clock faces.
                next_config_read_utc_s = util_time.parse_datetime(response['validUntilUtc'])
                if next_config_read_utc_s == 0:
                    log("WARNING: Next config read == 0")
                    
                config_read = True
                feed_valid = True   
            except ValueError as ex:
                log_exception(ex, "ValueError in get_config. Will retry")

                if config_read:
                    # Config read at least once, so we can wait longer.
                    next_config_read_utc_s = time.mktime(time.localtime()) + 30
                else:
                    # Never read the config, so check sooner
                    next_config_read_utc_s = time.mktime(time.localtime()) + 5             
            except Exception as ex:
                log_exception(ex, "An error occured in get_config. Will retry")

                if config_read:
                    # Config read at least once, so we can wait longer.
                    next_config_read_utc_s = time.mktime(time.localtime()) + 30
                else:
                    # Never read the config, so check sooner
                    next_config_read_utc_s = time.mktime(time.localtime()) + 5

            # log("next update at {}".format(util_time.format_time(time.localtime(next_config_read_utc_s))))
            # log("next update at {}".format(next_config_read_utc_s))
        else:
            # Get the most recent item from the feed.
            if KEY_FEED in appconfig:
                # Previous versions stored this in appconfig.
                feed = appconfig[KEY_FEED]
                feed_valid = True
            elif KEY_FEED in secrets:
                feed = secrets[KEY_FEED]
                feed_valid = True

            if feed_valid:
                # We found a feed.

                log("getting feed {}".format(feed)) 

                # Get the feed.
                response_str = network.get_io_feed(feed)
                log("response in {sec}".format(sec=time.monotonic() - start_time))

                last_update = util_time.parse_datetime(response_str["updated_at"])
                now_utc_s = time.mktime(time.localtime())
                age_days = (now_utc_s - last_update) / 60 / 60 / 24
                if (age_days > 5):
                    # The API expires data after seven days.
                    # Re-upload the data to force a new update date.
                    log("re-uploading feed {feed}".format(feed=feed))
                    # gc_collect()
                    # network.push_to_io(feed, response['last_value'])
                else:
                    log("feed {feed} is {d} days old".format(feed=feed, d=age_days))

                # The value is a JSON string, so we need to parse it.
                response = json.loads(response_str['last_value'])

        if feed_valid and (response != None):
            if KEY_RTC in response:
                utc_s = util_time.parse_datetime(response[KEY_RTC])
                log("setting RTC from config {} -> {}".format(response[KEY_RTC], utc_s))
                set_rtc(time.localtime(utc_s))

            if next_config_read_utc_s == 0:
                next_config_read_utc_s = next_rtc_update_utc_s

            if KEY_NITELITE in response:
                # Read the nite lite range, which is time of day in local time. 
                nite_lite_on_str = response[KEY_NITELITE]
                nite_lite_off_str = response['niteliteTo']

            # Get a list of faces from the feed.
            if (response['faces'] != None) and (len(response['faces']) > 0):
                read_faces(response['faces'])

                zone = zone_info[0]
                zone.tz_abbr = local_label

                if KEY_NITELITE in response:
                    set_nitelite(zone.utc_offset_sec)

            elif (response['faceUrls'] != None) and (len(response['faceUrls']) > 0):
                read_urls(response['faceUrls'])

                if len(zone_info) > 0:
                    zone = zone_info[0]
                    if zone.is_valid():
                        # We've already read the zone info from the provide URL. 
                        # Assume that the UTC offset is correct and set the nitelite.
                        set_nitelite(zone.utc_offset_sec)

        elif len(zone_info) == 0:
            # Use locations.py
            load_locations(locations)


def set_nitelite(utc_offset_s: int):
    global aux_screen_lines
    global nite_lite_on_time
    global nite_lite_off_time

    # Get the local time so we have the correct date to use below. 
    local_time = util_time.add_seconds(time.localtime(), utc_offset_s)
    # Subtract the UTC offset to convert from local time to UTC.
    nite_lite_on_time = util_time.merge(local_time, util_time.parse_time(nite_lite_on_str) - utc_offset_s)
    nite_lite_off_time = util_time.merge(local_time, util_time.parse_time(nite_lite_off_str) - utc_offset_s)
    on_local = util_time.add_seconds(nite_lite_on_time, utc_offset_s)
    off_local = util_time.add_seconds(nite_lite_off_time, utc_offset_s)
    log("nitelite {}..{}".format(util_time.hh_mm(on_local), util_time.hh_mm(off_local)))

    # Need to init the nitelite so we can access lines.
    init_disp_nitelite()
    lines = aux_screen_lines[0]
    lines[1].text = " {}".format(util_time.hh_mm(on_local, False))
    lines[2].text = " {}".format(util_time.hh_mm(off_local, False))

    # Refresh the mode change
    get_mode_change()
    if mode_change != None:
        log("Will change to {} at {}".format(mode_change.mode, util_time.isoformat_utc(time.localtime(mode_change.utc_seconds), utc_offset_s)))
        if mode_change.mode == DISPLAY_NITELITE:                            
            set_mode(DISPLAY_CLOCK)
        else:
            set_mode(DISPLAY_NITELITE)


def read_faces(faces):
    KEY_ID = 'id'

    global zone_info

    for idx in range(len(faces)):
        face = faces[idx]
        
        if idx < len(zone_info):
            zone = zone_info[idx]
            if zone.id != face[KEY_ID]:
                log("Replacing zone {} with {}".format(zone.id, face[KEY_ID]))

                # ID changed for this zone. 
                # Create a new one and replace
                zone = ZoneInfo(None)
                zone_info[idx] = zone
            else:
                log("Zone OK {}".format(face[KEY_ID]))
        else:
            log("Adding zone {}".format(face[KEY_ID]))
            
            zone = ZoneInfo(None)
            zone_info.append(zone)

        update_zone(zone, face)


def read_urls(urls):
    global zone_info

    for idx in range(len(urls)):
        url = urls[idx]

        if idx < len(zone_info):
            # Existing zone
            zone = zone_info[idx]
            if (zone.url != url) or (zone.valid_until_utc_s == 0):
                log("Replacing zone {} with {}".format(zone.url, url))

                # URL for this index has changed
                # Create a new one and replace
                zone = ZoneInfo(None)
                zone_info[idx] = zone
            else:
                log("Zone OK {}".format(url))
                utc_offset_sec = zone_info[0].utc_offset_sec
                log("...will update at {} + {} -> {}".format(zone.valid_until_utc_s, utc_offset_sec, zone.valid_until_utc_s + utc_offset_sec))
                log("...will update at {}".format(util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), utc_offset_sec)))
        else:
            log("Adding zone {}".format(url))
            # New zone
            zone = ZoneInfo(None)
            zone_info.append(zone)

        zone.url = url


def get_mode_change():
    global mode_change
    global nite_lite_on_time
    global nite_lite_off_time
    global zone_info

    utc_offset_sec: int = 0
    next_change_s: float = 0
    next_mode = DISPLAY_CLOCK
    now_utc_s = time.mktime(time.localtime())
    nite_lite_on_s = time.mktime(nite_lite_on_time)
    nite_lite_off_s = time.mktime(nite_lite_off_time)
    
    if nite_lite_off_s < nite_lite_on_s:
        # Make sure the off time is after the on time.
        nite_lite_off_time = util_time.add_seconds(nite_lite_off_time, 24 * 60 * 60)
        nite_lite_off_s = time.mktime(nite_lite_off_time)
    
    if len(zone_info) > 0:
        utc_offset_sec = zone_info[0].utc_offset_sec

    log("get_mode_change {} : {}..{}".format(util_time.isoformat_utc(time.localtime(now_utc_s), utc_offset_sec), util_time.isoformat_utc(nite_lite_on_time, utc_offset_sec), util_time.isoformat_utc(nite_lite_off_time, utc_offset_sec)))

    #     on    0:00    off     current     next
    #  1                        clock       nitelite
    #         2                 nitelite    clock
    #                 3         clock       nitelite
    if now_utc_s < nite_lite_on_s:
        # Case 1
        # Before the nitelite turns on.
        next_change_s = nite_lite_on_s
        next_mode = DISPLAY_NITELITE
        log("case 1")
    else:
        if now_utc_s < nite_lite_off_s:
            # Case 2
            next_change_s = nite_lite_off_s
            next_mode = DISPLAY_CLOCK
            log("case 2")
        else:
            # Case 3
            # Out of the nitelite zone. Advance start and end by 24 hours.
            nite_lite_on_time = util_time.add_seconds(nite_lite_on_time, 24 * 60 * 60)
            nite_lite_off_time = util_time.add_seconds(nite_lite_off_time, 24 * 60 * 60)
            nite_lite_on_s = time.mktime(nite_lite_on_time)

            # Next mode change is when the nitelite goes on.
            next_change_s = nite_lite_on_s 
            # No nitelite, so show the clock.
            next_mode = DISPLAY_NITELITE
            log("case 3")

    if (mode_change == None):
        mode_change = ModeChange(next_mode, next_change_s)
    elif (next_mode != mode_change.mode) or (next_change_s != mode_change.utc_seconds):
        mode_change.mode = next_mode
        mode_change.set_seconds(next_change_s)


def parse_time(value, zone):
    result = util_time.add_seconds(time.localtime(), -60)
    time_s = (-1, 0, 0)

    if value == None:
        time_s = util_time.parse_time('')
    elif value == 'sunrise':
        # zone.sunrise_utc_s is in UTC
        result = time.localtime(zone.sunrise_utc_s)
    elif value == 'sunset':
        # zone.sunset_utc_s is in UTC 
        result = time.localtime(zone.sunset_utc_s)
    else:
        time_s = util_time.parse_time(value)
        
    if time_s[0] >= 0:
        # Should only come from an absolute time value that is local time.
        now = time.localtime()
        # Target time is today's date with the time specified.
        tgt = (now[0], now[1], now[2], 
               time_s[0], time_s[1], time_s[2], 
               -1, -1, -1)
        # Adjust to UTC.
        result = util_time.add_seconds(tgt, -zone.utc_offset_sec)

    if (time.mktime(time.localtime()) > time.mktime(result)):
        # result has passed, so add a day
        # sunrise/sunset are grabbed for the current calendar day, so they
        # can be before localtime. Adding a day isn't exactly correct, but
        # that will be corrected the first time we get almanac data after midnight.
        result = util_time.add_seconds(result, 60 * 60 * 24)

    log("parse_time {} -> {}".format(value, result))

    return result


# Shows a short status message in red in the time zone name area.
def set_status(message):
    clock_lines[0].zone_label.color = util.fix_color(0xFF0000)
    clock_lines[0].zone_label.text = message


def gc_collect():
    global last_gc_utc_s

    # if not gc.isenabled():
    #     gc.enable()
        
    old_mem = gc.mem_free()
    gc.collect()
    last_gc_utc_s = time.mktime(time.localtime())
    log(f"memory {old_mem} b -> {gc.mem_free()} b")
    

def log_last_error():
    global last_error
    global network

    if last_error != None:
        # Error occurred previously.
        # Write it to the log.
        set_status("api")
        # Network operations take a bit of memory.
        gc.collect()

        network.push_to_io(appconfig["feed_log"], "Error on {}\n{}".format(appconfig["device_name"], last_error))
        # Clear so we don't write it again.
        last_error = None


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


# Call whenever a network operation (RTC sync, config read, or zone read) succeeds
# or fails, so a permanently stuck connection can be detected and recovered from.
# See NETWORK_STALL_RELOAD_S and the reload check in the main loop.
def note_network_success():
    global last_network_success_monotonic
    last_network_success_monotonic = time.monotonic()


def note_network_failure():
    if time.monotonic() - last_network_success_monotonic > NETWORK_STALL_RELOAD_S:
        log("No successful network activity in over {} minutes. Resetting to recover.".format(NETWORK_STALL_RELOAD_S // 60))
        # Give the UART write above a moment to actually go out before we reset.
        time.sleep(0.5)
        # A real hardware reset (not supervisor.reload()) - see the comment on
        # NETWORK_STALL_RELOAD_S above for why.
        microcontroller.reset()


# Applies an authoritative UTC time from a network sync (update_rtc()'s
# get_local_time(), or get_config()'s dateTimeUtc) to the hardware RTC, and updates
# the drift-compensation estimate (in ppm) used by nudge_rtc_for_drift() to keep the
# RTC close to correct between syncs, which can be an hour or more apart - or much
# longer if the network is having trouble.
def apply_synced_time(utc_s):
    global drift_ppm
    global drift_baseline_set
    global last_sync_utc_s
    global last_sync_monotonic
    global next_rtc_nudge_monotonic

    now_monotonic = time.monotonic()

    if drift_baseline_set:
        device_elapsed_s = now_monotonic - last_sync_monotonic
        actual_elapsed_s = utc_s - last_sync_utc_s
        if (actual_elapsed_s > MIN_DRIFT_INTERVAL_S) and (device_elapsed_s > 1.0):
            drift_ppm = (actual_elapsed_s - device_elapsed_s) / device_elapsed_s * 1e6
            log("drift: {ppm:.2f} ppm ({secs:.2f}s over {elapsed:.0f}s)".format(
                ppm=drift_ppm, secs=actual_elapsed_s - device_elapsed_s, elapsed=device_elapsed_s))

    r = rtc.RTC()
    r.datetime = time.localtime(utc_s)

    last_sync_utc_s = utc_s
    last_sync_monotonic = now_monotonic
    drift_baseline_set = True
    next_rtc_nudge_monotonic = now_monotonic + RTC_NUDGE_INTERVAL_S


# Nudges the RTC toward the drift-compensated estimate of the current time, using
# the ppm rate learned in apply_synced_time(). Self-throttles to RTC_NUDGE_INTERVAL_S,
# so it's safe to call every iteration of the main loop.
def nudge_rtc_for_drift():
    global next_rtc_nudge_monotonic

    if not drift_baseline_set or (drift_ppm == 0):
        return

    now_monotonic = time.monotonic()
    if now_monotonic < next_rtc_nudge_monotonic:
        return

    device_elapsed_s = now_monotonic - last_sync_monotonic
    estimated_utc_s = last_sync_utc_s + device_elapsed_s * (1.0 + drift_ppm / 1e6)

    r = rtc.RTC()
    r.datetime = time.localtime(round(estimated_utc_s))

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


# Sets the RTC
def set_rtc(time_struct):
    apply_synced_time(time.mktime(time_struct))
    set_next_rtc()


def update_rtc():
    global next_rtc_update_utc_s
    global zone_info
    global network

    result = False
    utc_offset_sec: int = 0

    if ensure_connected():
        try:
            msg = "Updating clock from {time}".format(time=util_time.format_time(time.localtime()))
            
            log_last_error()

            log(msg)
            set_status("RTC")

            m0 = time.monotonic()

            # Local time is always UTC. This sets the RTC directly (inside the
            # library), so read it back below to get the synced value.
            network.get_local_time("Etc/UTC")

            m1 = time.monotonic()
            # Time required to set the clock, in seconds. Kept as a latency
            # diagnostic; not used in the drift estimate, which compares
            # against monotonic() timestamps taken at each sync instead.
            lag = m1 - m0

            t1 = time.mktime(time.localtime())
            apply_synced_time(t1)

            set_next_rtc()

            if len(zone_info) > 0:
                utc_offset_sec = zone_info[0].utc_offset_sec

            log("lag: {lag}, drift: {drift} ppm, next clock update at {nextcheck}".format(lag=lag, drift=drift_ppm, nextcheck=util_time.isoformat_utc(time.localtime(next_rtc_update_utc_s), utc_offset_sec)))

            result = True
            note_network_success()

        except ValueError as ex:
            log_exception(ex, "ValueError occurred updating RTC")

            next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            note_network_failure()
        except Exception as ex:
            log_exception(ex, "Error occurred updating RTC")

            next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            note_network_failure()
    else:
        next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
        note_network_failure()

    return result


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

    # log(util_time.format_time(now))

    if now[0] == 2000:
        # Should only get this before the RTC has been set.
        clock_lines[0].zone_label.text = "???"
    elif int(round(zone.utc_offset_sec, 0)) == 0:
        # log("zone {} has no offset".format(clock_lines_index))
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
        warn_rect.x = display.width - (60 - now[4]) * 5
    else:
        # Shove it off the right of the display.
        warn_rect.x = display.width

    # Move the seconds indicator each time.
    x = round(now[5] * seconds_incr)
    if x != seconds_rect.x:
        seconds_rect.x = x


# Updates the values in a zone with data read from an API call.
# zone      The zone to update
# face      The dictionary from the API call
def update_zone(zone: ZoneInfo, face):
    global zone_info

    zone.id = face['id']
    
    zone.utc_offset_sec = face['utcOffsetS']
    zone.tz_abbr = face['loc_name']

    if face['sunriseUtc'] == '0001-01-01T00:00:00':
        log("BAD DATA: ".format(json.dumps(face)))

        zone.next_check_utc_s = time.mktime(time.localtime()) + 5
        zone.valid_until_utc_s = zone.next_check_utc_s
    else:
        zone.sunrise_utc_s = util_time.parse_datetime(face['sunriseUtc'])
        zone.sunset_utc_s = util_time.parse_datetime(face['sunsetUtc'])
        zone.dst_start_utc_s = face['dstStart']
        zone.dst_end_utc_s = face['dstEnd']
        # zone.latitude = face['latitude']
        # zone.longitude = face['longitude']
        zone.next_check_utc_s = util_time.parse_datetime(face['validUntilUtc'])
        zone.valid_until_utc_s = util_time.parse_datetime(face['validUntilUtc'])
        # zone.is_daytime = face['isDaytime']

    log("Zone {} will update at {} ({})".format(zone.id, 
                                                util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), zone.utc_offset_sec), 
                                                util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), zone_info[0].utc_offset_sec)))


# Reads zone info from an API endpoint
# zone  The zone to update. Should have a valid url.
def read_zone(zone: ZoneInfo, is_primary):
    global network
    
    response_str: str
    
    if (zone.url != None) and (zone.url != ""):
        if ensure_connected():
            try:
                log(f"Reading {zone.url}")
                # Call the config endpoint
                response_str = network.fetch_data(zone.url)
                gc.collect()

                log("got response")
                # log(response)
                log(f"JSON response {len(response_str)} bytes")

                # Parse the JSON response into a dictionary.
                face = json.loads(response_str)
                # Update the zone values
                update_zone(zone, face)

                if is_primary:
                    set_nitelite(zone.utc_offset_sec)

                note_network_success()

            except Exception as ex:
                log_exception(ex, "Error occurred updating from {}".format(zone.url))

                zone.next_check_utc_s = time.mktime(time.localtime()) + 5
                zone.valid_until_utc_s = zone.next_check_utc_s
                note_network_failure()
        else:
            # Wait a little for the next check.
            zone.next_check_utc_s = time.mktime(time.localtime()) + 5
            zone.valid_until_utc_s = zone.next_check_utc_s

            utc_offset_sec = zone_info[0].utc_offset_sec
            log("Zone {} will update at {}".format(zone.id, util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), utc_offset_sec)))
            note_network_failure()


inputs = {
    "up": util_button.Input("up", board.BUTTON_UP, button_up_short, None),
    "dn": util_button.Input("dn", board.BUTTON_DOWN, button_dn_short, None)
}

log(f"version '{sys.version}'") 
init_disp_clock()
init_disp_nitelite()

while True:
    # Self-throttled to RTC_NUDGE_INTERVAL_S internally.
    nudge_rtc_for_drift()

    utc_now_s = time.mktime(time.localtime())
    if utc_now_s >= next_rtc_update_utc_s:
        # Time to re-read settings has passed, and we're connected.
        success = update_rtc()
        if success:
            # We already have this from startup, but get it every time so that location updates
            # can be captured at least once per hour.
            get_config()

    utc_now_s = time.mktime(time.localtime())
    if (len(zone_info) == 0) and (utc_now_s >= next_config_read_utc_s):
        # Get the locations
        get_config()

    #     # log("{} zone_info".format(len(zone_info)))

    #     if len(zone_info) > 0:
    #         update_time(zone=zone_info[0], show_colon=True)  # Display whatever time is on the board

    #     # for idx in range(len(clock_lines)):
    #     #     log("zone {} at ({}, {})".format(idx, clock_lines[idx].ClockGroup.x, clock_lines[idx].ClockGroup.y))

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
        get_mode_change()

    util_button.check_buttons(inputs)

    if len(zone_info) > 0:
        utc_now_s = time.mktime(time.localtime())
        try:
            if utc_now_s >= next_config_read_utc_s:
                # We already have this from startup, but get it every time so that location updates
                # can be captured at least once per hour.
                get_config()

            for idx in range(len(zone_info)):
                zone = zone_info[idx]
                if zone.valid_until_utc_s < utc_now_s:
                    read_zone(zone, idx == 0)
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

                hardware.scroll_text(0.05)

        except BrokenPipeError as e:
            log_exception(e)
            clock_lines[0].zone_label.text = "bpe"

        except ConnectionError as e:
            log_exception(e)
            clock_lines[0].zone_label.text = "c.e"

        except MemoryError as e:
            log_exception(e)
            clock_lines[0].zone_label.text = "mem"
            
        except Exception as ex:
            log("Exception")

            # Save the error so it is written the next time we're connected.
            
            # Format as a string. Lots of redundant parameters or you'll get an error.
            last_error = traceback.format_exception(ex, ex, ex.__traceback__)
            log_exception(ex)
            log(f"Stack trace type: {type(last_error)}")
            last_error = "\n".join(last_error)
            # Clean things up, which will also log the memory state.
            gc_collect()
            # Generic message
            log("An error occured, will retry")
            # Try again in 10 s.
            next_check = time.monotonic() + 10 * 60
            clock_lines[0].zone_label.text = "err"

        clock_lines[1].zone_label.color = color[COLOR_Blue]

        update_display()

    # Short nap to save power
    time.sleep(0.1)
