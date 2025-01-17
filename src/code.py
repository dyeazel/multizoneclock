# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Big Board
# Runs on Airlift Metro M4 with 64x32 RGB Matrix display & shield

# general reference: https://learn.adafruit.com/adafruit-matrixportal-m4/matrixportal-library-overview

import json
import time
import board
# import busio
import displayio
import gc
import terminalio
import traceback
from adafruit_display_shapes.rect import Rect
from adafruit_display_text.label import Label
from adafruit_bitmap_font import bitmap_font
# This is used for PyPortal.
# from adafruit_pyportal.network import Network
#from adafruit_pyportal import PyPortal
# This is used for Matrix Portal.
from adafruit_matrixportal.network import Network
from adafruit_matrixportal.matrix import Matrix
from adafruit_matrixportal.matrixportal import MatrixPortal
import adafruit_requests as requests
import util_network
import util
import util_button
import util_time

# Our settings files
from appconfig import appconfig
from locations import locations

# ------------------------------------------------------------------------------------
# --    Classes
# ------------------------------------------------------------------------------------

class ModeChange():
    def __init__(self, mode, seconds) -> None:
        self.mode = mode
        self.utc_seconds = 0
        self.set_seconds(seconds)


    def invalidate(self):
        self.mode = -1


    def isvalid(self):
        return self.mode != -1
    

    def passed(self):
        return time.mktime(time.localtime()) > self.utc_seconds
    
    
    def set_seconds(self, seconds):
        if seconds > 60 * 60:
            # Absolute time
            self.utc_seconds = seconds
        else:
            # Relative to current time
            self.utc_seconds = time.mktime(time.localtime()) + seconds


class ZoneInfo():
    def __init__(self, config):
        self.utc_offset_sec = 0
        if ('utc_offset' in config) and (config["utc_offset"] != -999):
            self.utc_offset_sec = config["utc_offset"] * 60 * 60

        self.is_utc = False
        self.tz_abbr = config["tz_abbr"]
        self.latitude = config["latitude"]
        self.longitude = config["longitude"]
        self.sunrise_utc_s = 0
        self.sunset_utc_s = 0
        self.dst_start = 0
        self.dst_end = 0
        self.next_check = 0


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
        # print("width: {}, {}, {}".format(max_hr_width, width_separator, max_w))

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
        self.pm_marker_color = color[4]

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
DISPLAY_NET = 2
# ------------------------------------------------------------------------------------

# ------------------------------------------------------------------------------------
# --    Module Level Variables
# ------------------------------------------------------------------------------------
display_mode = DISPLAY_CLOCK
display_mode_preferred = DISPLAY_CLOCK
disp_grp_clock = None
disp_grp_net = None
disp_grp_nitelite = None
next_zone_refresh = 0
next_disp_update = 0
next_rtc_update = 0
nite_lite_on = time.localtime()
nite_lite_off = time.localtime()
# Start this at zero. It will be incremented before the first read.
aux_zone_index = 0
next_aux_zone_time = 0
clock_lines = []
seconds_incr = 0
seconds_rect = None
warn_rect = None
zone_info = []
mode_change = None
mode_change_temp = None
last_error = None
last_config_read = 0
# ------------------------------------------------------------------------------------


# Get wifi details and more from a secrets.py file
try:
    from secrets import secrets
except ImportError:
    print("WiFi secrets are kept in secrets.py, please add them there!")
    raise

# --- Display setup ---
# This is used for Matrix Portal.
hardware = MatrixPortal(status_neopixel=board.NEOPIXEL)
# This is used for PyPortal.
# hardware = PyPortal()

display = hardware.graphics.display

# uart = busio.UART(board.TX, board.RX, baudrate=9600)

# --- Network setup ---
# This is used for PyPortal and MagTag.
# network = hardware.network
# This is used for Matrix Portal.
network = hardware.network #Network(status_neopixel=board.NEOPIXEL, debug=False)
# --- Drawing setup ---
color = displayio.Palette(5)  # Create a color palette
color[0] = util.fix_color(0x000000)  # black background
color[1] = util.fix_color(0xFF0000)  # red
color[2] = util.fix_color(0xCC4000)  # amber
color[3] = util.fix_color(0x85FF00)  # greenish
color[4] = util.fix_color(0x0000FF)  # blue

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

print("font heights: {}, {}".format(fontHeight, font2Height))

# Number of aux zones to show.
print("{} aux zones".format(aux_zones))


def button_dn_short():
    util.log("button_dn short")


def button_up_short():
    global display_mode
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
        util.log("Change mode to {} at {}".format(mode_change_temp.mode, util_time.format_time(time.localtime())))
        

def set_mode(new_mode):
    global display_mode
    global mode_change_temp

    if display_mode > DISPLAY_NET:
        # Handle rollover
        display_mode = DISPLAY_CLOCK

    if new_mode != display_mode:
        # mode has changed.
        display_mode = new_mode
        # Change the display.
        if display_mode == DISPLAY_CLOCK:
            display.root_group = disp_grp_clock
        elif display_mode == DISPLAY_NITELITE:
            display.root_group = disp_grp_nitelite
        elif display_mode == DISPLAY_NET:
            init_disp_net()
            display.root_group = disp_grp_net
        else:
            display_mode = DISPLAY_CLOCK
            display.root_group = disp_grp_clock

        if (mode_change_temp != None) and (mode_change_temp.mode == display_mode):
            # No need for the temporary change.
            mode_change_temp.invalidate()
        elif display_mode == display_mode_preferred:            
            mode_change_temp.invalidate()


def ensure_connected():
    if not network.is_connected:
        # Need a connection to update the information.
        util.log("connecting")
        set_status("net")
        try:
            network.connect(2)
            util.log("Connected. IP Address {}".format(network.ip_address))
        except OSError as e:
            print("OSError in ensure_connected")
            print(e)
        except RuntimeError as e:
            print("RuntimeError in ensure_connected")
            print(e)

    return network.is_connected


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

            # print("zone {} at ({}, {})".format(idx, clock_lines[idx].ClockGroup.x, clock_lines[idx].ClockGroup.y))

            clock_lines[idx].zone_label.color = color[4]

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


ip_label = None
def init_disp_net():
    global disp_grp_net
    global ip_label

    if disp_grp_net == None:
        disp_grp_net = displayio.Group() 

        zone_label = Label(font2)
        zone_label.anchor_point = (0, 0)
        zone_label.anchored_position = (0, 0)
        # self.zone_label.scrolling = True
        disp_grp_net.append(zone_label)
        
        zone_label.color = util.fix_color(0xFF0000)
        zone_label.text = "Addr"

        ip_label = Label(font2)
        ip_label.anchor_point = (0, 0)
        ip_label.anchored_position = (0, 15)
        # self.zone_label.scrolling = True
        disp_grp_net.append(ip_label)

        ip_label.color = util.fix_color(0x0000FF)
        ip_label.text = "0.0.0.0"

    if ensure_connected():
        ip_label.text = network.ip_address


def init_disp_nitelite():
    global disp_grp_nitelite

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
    zones = []
    print("found {} locations:".format(len(loc)))
    for idx in range(len(loc)):
        print(loc[idx])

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
    KEY_ENDPOINT = "config_endpoint"
    KEY_FEED = "config_feed"
    KEY_LOCAL_LABEL = 'local_label'

    feed_valid = False

    global last_config_read

    # Only read the config if it's been a minute since the last read and we're connected.
    if ensure_connected():
        print("getting config")
        set_status("cfg")
        start_time = time.monotonic()

        if KEY_ENDPOINT in secrets:
            print("getting {}".format(secrets[KEY_ENDPOINT]))
            # Call the config endpoint
            response = network.fetch_data(secrets[KEY_ENDPOINT])
            # Parse the JSON response into a dictionary.
            response = json.loads(response)

            feed_valid = True
        else:
            # Get the most recent item from the feed.
            if KEY_FEED in appconfig:
                # Previous versions stored this in appconfig.
                feed = appconfig[KEY_FEED]
                feed_valid = True
            elif KEY_FEED in secrets:
                feed = secrets[KEY_FEED]
                feed_valid = True

            if KEY_LOCAL_LABEL in appconfig:
                local_label = appconfig[KEY_LOCAL_LABEL]
            else:
                local_label = 'LCL'

            if feed_valid:
                # We found a feed.

                print("getting feed {}".format(feed)) 

                # Get the feed.
                response = network.get_io_feed(feed)
                print("response in {sec}".format(sec=time.monotonic() - start_time))

                last_update = util_time.parse_datetime(response["updated_at"])
                now_utc_s = time.mktime(time.localtime())
                age_days = (now_utc_s - last_update) / 60 / 60 / 24
                if (age_days > 5):
                    # The API expires data after seven days.
                    # Re-upload the data to force a new update date.
                    util.log("re-uploading feed {feed}".format(feed=feed))
                    network.push_to_io(feed, response['last_value'])
                else:
                    util.log("feed {feed} is {d} days old".format(feed=feed, d=age_days))

                # The value is a JSON string, so we need to parse it.
                response = json.loads(response['last_value'])

        if feed_valid:
            # Build a list of locations from the feed.
            feed_locations = []
            # First element is the user's location.
            loc = {'descr': 'local', 'latitude': response['latitude'], 'longitude': response['longitude'], 'tz_abbr': local_label}
            feed_locations.append(loc)
            # Append any locations from the value we read.
            for idx in range(len(response['locations'])):
                feed_locations.append(response['locations'][idx])
            # Load for use by the clock.
            load_locations(feed_locations)
        else:
            # Use locations.py
            load_locations(locations)

    last_config_read = time.monotonic()


def get_mode_change():
    global mode_change
    global nite_lite_on
    global nite_lite_off

    now_s = time.mktime(time.localtime())
    nite_lite_on_s = time.mktime(nite_lite_on)
    nite_lite_off_s = time.mktime(nite_lite_off)
    
    if nite_lite_on_s < now_s:
        if nite_lite_off_s < now_s:
            s = now_s
            mode = -1
        else:
            s = nite_lite_off_s
            mode = DISPLAY_CLOCK
    else:
        if nite_lite_off_s < nite_lite_on_s:
            s = nite_lite_off_s
            mode = DISPLAY_CLOCK
        else:
            s = nite_lite_on_s 
            mode = DISPLAY_NITELITE

    if (mode_change == None):
        mode_change = ModeChange(mode, s)
    else:
        mode_change.mode = mode
        mode_change.utc_seconds = s

    print("Will change to {} at {}".format(mode, util_time.format_time(time.localtime(s))))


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

    print("parse_time {} -> {}".format(value, result))

    return result


# Shows a short status message in red in the time zone name area.
def set_status(message):
    clock_lines[0].zone_label.color = util.fix_color(0xFF0000)
    clock_lines[0].zone_label.text = message


def gc_collect():
    old_mem = gc.mem_free()
    gc.collect()
    print("memory {} b -> {} b".format(old_mem, gc.mem_free()))
    

# Updates the UTC offset, DST start and end, and sunrise/sunset for a location.
# zone: the ZoneInfo to display.
# idx:  the line number where zone will be displayed.
def update_time_zone(zone, idx):
    KEY_NITELITE_ON = 'nite_lite_on'
    KEY_NITELITE_OFF = 'nite_lite_off'
    KEY_NITELITE_TEST = 'nite_lite_test'

    global mode_change
    global nite_lite_on
    global nite_lite_off

    success = False
    
    if (time.monotonic() >= zone.next_check) and ensure_connected():
        # Time to refresh the zone info and we're connected.       
        
        # ------------------------------------------------------------
        # --    Time zone info from lat/long.
        # ------------------------------------------------------------
        util.log("getting timezone {zone} info".format(zone=zone.tz_abbr))
        # set_status("api")
        # network.push_to_io(appconfig["feed_log"],
        #     "getting timezone {zone} info".format(zone=zone.tz_abbr))
        # Get the time zone data
        set_status("TZ{idx}".format(idx=idx))

        # Wait 10 minutes to check again.
        # This will be overridden below if we read everything OK.
        zone.next_check = time.monotonic() + 60 * 10

        gc_collect()

        addr = ""
        start_time = time.monotonic()
        try:
            addr = "https://www.timeapi.io/api/timezone/coordinate?latitude={lat}&longitude={lng}".format(lat=zone.latitude, lng=zone.longitude)
            response = network.fetch_data(addr)
            print("timeapi response in {sec}".format(sec=time.monotonic() - start_time))
            success = True
        except MemoryError as ex:
            # Wait a few seconds for things to settle?
            zone.next_check = time.monotonic() + 5
            print("zone {} error calling {}".format(idx, addr))
            print(ex)
            gc_collect()
            success = False
        except Exception as ex:
            print("zone {} error updating".format(idx))
            print(ex)
            success = False
        
        if success:
            # Parse the JSON response into a dictionary.
            response = json.loads(response)
            zone.utc_offset_sec = int(response["currentUtcOffset"]["seconds"])
            zone.tz_name = response["timeZone"]
            if response["hasDayLightSaving"]:
                # Get the DST start and end in UTC, in seconds.
                zone.dst_start = util_time.parse_datetime(response["dstInterval"]["dstStart"])
                zone.dst_end = util_time.parse_datetime(response["dstInterval"]["dstEnd"])
            # ------------------------------------------------------------

            # Calls can take a little. Update the display between.
            update_display()

        # ------------------------------------------------------------
        # Get the almanac (sunrise/sunset) info.
        # ------------------------------------------------------------
        util.log("getting almanac {zone} info".format(zone=idx))
        # Get the almanac (sunrise/sunset) data
        set_status("ss{idx}".format(idx=idx))
        
        success = get_almanac2(zone)

        if success:
            # Calls can take a little. Update the display between.
            update_display()

            # Check again a minute after sunset and DST changes to get the
            # sunrise/sunset for the next day and new DST values.
            # NOTES
            #   1) sunrise doesn't appear to update until after sunset has passed.
            #   2) we don't use dst_start and dst_end to change the UTC offset. They're
            #       just used to determine when to call the API again. So if DST ends,
            #       we'll call the API a minute after and it will return the new UTC offset.
            zone.next_check = min(zone.sunset_utc_s, zone.dst_start, zone.dst_end) + 60
            # In case something weird happens, make sure we don't update too soon.
            if zone.next_check < now_s:
                # Update in one hour.
                zone.next_check = now_s + 60 * 60 * 1

            # s = "({sunrise}, {sunset}), ({dst_start}, {dst_end}) => {nextcheck}".format(
            #     sunrise=util_time.format_time(time.localtime(zone.sunrise_utc_s)),
            #     sunset=util_time.format_time(time.localtime(zone.sunset_utc_s)),
            #     dst_start=util_time.format_time(time.localtime(zone.dst_start)),
            #     dst_end=util_time.format_time(time.localtime(zone.dst_end)),
            #     nextcheck=util_time.format_time(time.localtime(zone.next_check)))
            # util.log(s)
                
            # set_status("api")
            # network.push_to_io(appconfig["feed_log"],
            #     "zone {zone} almanac: {almanac}".format(zone=idx, almanac=s))

            update_next_check()

            if idx == 0:
                if KEY_NITELITE_ON in appconfig:
                    nite_lite_on = parse_time(appconfig[KEY_NITELITE_ON], zone)
                else:
                    nite_lite_on = parse_time('', zone)

                if KEY_NITELITE_OFF in appconfig:
                    nite_lite_off = parse_time(appconfig[KEY_NITELITE_OFF], zone)
                else:
                    nite_lite_off = parse_time('', zone)

                if (KEY_NITELITE_OFF in appconfig) and appconfig[KEY_NITELITE_TEST]:
                    # Turn nite lite on in a bit to give time for loading.
                    nite_lite_on = util_time.add_seconds(time.localtime(), 50)
                    # Turn off 10 seconds later.
                    nite_lite_off = util_time.add_seconds(nite_lite_on, 10)

                util.log("nitelite on at {}".format(util_time.format_time(nite_lite_on)))
                util.log("nitelite off at {}".format(util_time.format_time(nite_lite_off)))

                get_mode_change()


def get_almanac(zone):
    success = False

    start_time = time.monotonic()
    try:
        addr = "https://api.sunrise-sunset.org/json?formatted=0&lat={lat}&lng={lng}".format(lat=zone.latitude, lng=zone.longitude)
        print("fetching {}".format(addr))

        response = network.fetch_data(addr)

        success = True
    except Exception as ex:
        success = False

        print(ex)

    print("response in {sec}".format(sec=time.monotonic() - start_time))

    if success:
        # Parse the JSON response into a dictionary.
        zone.almanac = json.loads(response)["results"]
        # Get the sunrise and sunset in UTC, in seconds.
        zone.sunrise_utc_s = util_time.parse_datetime(zone.almanac["sunrise"])
        zone.sunset_utc_s = util_time.parse_datetime(zone.almanac["sunset"])

        print("{} {}".format(zone.sunrise_utc_s, zone.sunset_utc_s))
        # ------------------------------------------------------------

    return success


def get_almanac2(zone):
    success = False
    almanac = ""
    addr = ""

    if ensure_connected():
        start_time = time.monotonic()
        try:
            addr = "https://api.sunrisesunset.io/json?lat={lat}&lng={lng}".format(lat=zone.latitude, lng=zone.longitude)
            response = network.fetch_data(addr)
            # Parse the JSON response into a dictionary.
            almanac = json.loads(response)["results"]

            success = True
        except Exception as ex:
            print("error fetching {}".format(addr))
            print(ex)

            success = False

        print("get_almanac2 response in {sec}".format(sec=time.monotonic() - start_time))

        if success:
            if zone.utc_offset_sec == 0:
                zone.utc_offset_sec = int(almanac["utc_offset"]) * 60

            # Get the sunrise and sunset, in seconds. Convert to UTC
            zone.sunrise_utc_s = util_time.parse_datetime2(almanac["date"], almanac["sunrise"]) - zone.utc_offset_sec
            zone.sunset_utc_s = util_time.parse_datetime2(almanac["date"], almanac["sunset"]) - zone.utc_offset_sec

            print(response)
            print("{} {} {} {}".format(almanac["sunrise"], almanac["sunset"], util_time.format_time(time.localtime(zone.sunrise_utc_s)), util_time.format_time(time.localtime(zone.sunset_utc_s))))
            # ------------------------------------------------------------

    return success


# Updates the display
def update_display():
    global next_disp_update

    if next_disp_update < time.monotonic():
        # Only update the display once per second.
        next_disp_update = time.monotonic() + 1

        for idx in range(min(len(clock_lines), len(zone_info))):
            if (aux_zone_index == -1) or (idx < aux_zones):
                update_time(zone=zone_info[idx], clock_lines_index = idx)
            else:
                # Update the last line with the current auxilliary zone.
                update_time(zone=zone_info[aux_zone_index], clock_lines_index = idx)


def update_next_check():
    global next_zone_refresh
    global next_rtc_update
    global zone_info

    # Get the earliest next check.
    next_zone_refresh = next_rtc_update
    for idx in range(len(zone_info)):
        if next_zone_refresh == 0:
            next_zone_refresh = zone_info[idx].next_check
        else:
            next_zone_refresh = min(next_zone_refresh, zone_info[idx].next_check)

    util.log("Next check at {}".format(next_zone_refresh))
    if next_zone_refresh > 0:
        util.log("Next check at {}".format(util_time.format_time(time.localtime(next_zone_refresh))))


def update_rtc():
    global next_rtc_update

    if ensure_connected():
        msg = "Updating clock from {time}".format(time=util_time.format_time(time.localtime()))

        global last_error

        if last_error != None:
            # Error occurred previously.
            # Write it to the log.
            set_status("api")
            # Network operations take a bit of memory.
            gc_collect()

            network.push_to_io(appconfig["feed_log"], "Error on {}\n{}".format(appconfig["device_name"], last_error))
            # Clear so we don't write it again.
            last_error = None

        util.log(msg)
        set_status("RTC")

        # Values before sync
        t0 = time.mktime(time.localtime())
        m0 = time.monotonic()

        network.get_local_time("Etc/UTC")

        # Values after sync
        t1 = time.mktime(time.localtime())
        m1 = time.monotonic()
        
        # Time required to set the clock, in seconds.
        lag = m1 - m0
        # Clock drift, in seconds.
        drift = (t1 - t0) - lag

        # Check time again in an hour
        next_rtc_update = time.mktime(time.localtime()) + 60 * 60

        # Next update time, in time_tuple.
        next_tuple = time.localtime(next_rtc_update)
        # Update at about 5 minutes past the hour.
        next_rtc_update = next_rtc_update - (next_tuple[4] * 60) + 5 * 60

        # network.push_to_io(appconfig["feed_log"], "{name} drift: {drift}, lag: {lag} next clock update at {nextcheck}".format(name=appconfig["device_name"], drift=drift, lag=lag, nextcheck=util_time.format_time(time.localtime(next_rtc_update))))
        util.log("drift: {drift}, lag: {lag} next clock update at {nextcheck}".format(drift=drift, lag=lag, nextcheck=util_time.format_time(time.localtime(next_rtc_update))))


# Updates the time displayed
def update_time(*, zone=None, clock_lines_index=0, show_colon=False):
    # Current UTC time from our clock, in seconds.
    now_utc_s = time.mktime(time.localtime())
    # Current time in zone, in seconds.
    now_s = now_utc_s + zone.utc_offset_sec
    # Current time in zone, in time_tuple.
    now = time.localtime(now_s)

    if now[0] == 2000:
        # Should only get this before the RTC has been set.
        clock_lines[0].zone_label.text = "???"
    elif int(round(zone.utc_offset_sec, 0)) == 0:
        print("zone {} has no offset".format(clock_lines_index))
        clock_lines[0].zone_label.text = "UTC"
    elif (clock_lines_index == 0) or (aux_zones < 4):
        clock_lines[clock_lines_index].zone_label.color = color[4]
        clock_lines[clock_lines_index].zone_label.text = zone.tz_abbr

    if zone.sunrise_utc_s == zone.sunset_utc_s:
        # No almanac informat yet. Show in red.
        clock_lines[clock_lines_index].SetClockColor(color[2])
    elif (zone.sunrise_utc_s < now_utc_s) and (now_utc_s < zone.sunset_utc_s):
        # sunrise/sunset stored in UTC
        # daylight = green
        clock_lines[clock_lines_index].SetClockColor(color[3])
    else:
        # night = red
        clock_lines[clock_lines_index].SetClockColor(color[1])

    clock_lines[clock_lines_index].SetTime(now, show_colon)

    # This is a red rectangle that shows within five minutes of the hour.
    global warn_rect
    if now[4] >= appconfig["warn_minutes"]:
        warn_rect.x = display.width - (60 - now[4]) * 5
    else:
        # Shove it off the right of the display.
        warn_rect.x = display.width

    # Move the seconds indicator each time.
    global seconds_rect
    x = round(now[5] * seconds_incr)
    if x != seconds_rect.x:
        seconds_rect.x = x


inputs = {
    "up": util_button.Input("up", board.BUTTON_UP, button_up_short, None),
    "dn": util_button.Input("dn", board.BUTTON_DOWN, button_dn_short, None)
}

init_disp_clock()
init_disp_nitelite()

while True:
    if len(zone_info) == 0:
        # Get the locations
        get_config()

        # util.log("{} zone_info".format(len(zone_info)))

        if len(zone_info) > 0:
            update_time(zone=zone_info[0], show_colon=True)  # Display whatever time is on the board

        # for idx in range(len(clock_lines)):
        #     print("zone {} at ({}, {})".format(idx, clock_lines[idx].ClockGroup.x, clock_lines[idx].ClockGroup.y))

    if (mode_change_temp != None) and mode_change_temp.isvalid() and mode_change_temp.passed():
        # Change the mode.
        set_mode(mode_change_temp.mode)
        # Remote the temporary mode.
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
        now_s = time.mktime(time.localtime())
        try:
            if now_s >= next_disp_update:
                # Update the displayed time.
                update_time(zone=zone_info[0],
                    show_colon=True
                )  # Make sure a colon is displayed while updating

            if now_s >= next_rtc_update:
                # Time to re-read settings has passed, and we're connected.
                update_rtc()
                # We already have this from startup, but get it every time so that location updates
                # can be captured at least once per hour.
                get_config()
                
            for idx in range(len(zone_info)):
                # We can always call this. It will only do the update if needed.
                update_time_zone(zone_info[idx], idx)

            if now_s >= next_aux_zone_time:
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
            print("BrokenPipeError")
            print(e)
            clock_lines[0].zone_label.text = "bpe"

        except ConnectionError as e:
            print("ConnectionError")
            print(e)
            clock_lines[0].zone_label.text = "c.e"

        except Exception as ex:
            # Save the error so it is written the next time we're connected.
            last_error = "{} b available\n{}".format(gc.mem_free(), traceback.format_exception(ex))

            print(last_error)
            print("An error occured, will retry")
            next_check = time.monotonic() + 10 * 60
            clock_lines[0].zone_label.text = "err"

        clock_lines[1].zone_label.color = color[4]

        update_display()

    # Short nap to save power
    time.sleep(0.1)
