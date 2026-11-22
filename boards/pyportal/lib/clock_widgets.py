# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Split out of big_board_app.py to keep that file's compile cost down - imported
# lazily (see init_disp_clock/init_disp_net/init_disp_nitelite in big_board_app.py).
#
# PyPortal port: a ClockLine now measures itself (width/height in screen pixels,
# including its scale) so the layout in big_board_app.init_disp_clock can place
# rows from real sizes instead of hard-coded font heights - hard-coded heights
# are what made digits run into the separator lines.

from adafruit_display_text.label import Label
from adafruit_display_shapes.rect import Rect
import displayio
import util
from appconfig import appconfig

BLINK = False  # fixed off; kept as its own constant here rather than importing it


class AuxScreenLine():
    def __init__(self, color, text) -> None:
        self.color = color
        self.text = text


class ClockLine():
    # scale: integer pixel scaling of the digits (a 41 px font at scale 2 gives
    # 2x-size digits from a small font file).
    # colon_squeeze: pixels (before scaling) cut from each side of the colon's
    # advance width. Big fonts have wide side bearings around ":" that waste
    # room the zone label needs.
    def __init__(self, display_group, clock_font, clock_font_height, label_font, label_font_height,
                 color, color_blue, scale=1, colon_squeeze=0):
        self.label_hours = Label(clock_font, scale=scale)
        self.label_separator = Label(clock_font, scale=scale)
        self.label_minutes = Label(clock_font, scale=scale)
        self.show_label = True

        # This is a temporary label that we'll use for measuring stuff. Measured
        # over every possible hour/minute so the size never depends on the text
        # that happens to be showing.
        temp_label = Label(clock_font)
        max_hr_width = 0
        max_w = 0
        ht = 0
        for i in range(0, 60):
            temp_label.text = "{value:02d}".format(value=i)
            max_w = max(max_w, temp_label.bounding_box[2])
            ht = max(ht, temp_label.bounding_box[3])

            if (i == 23):
                max_hr_width = max_w

        temp_label.text = ":"
        width_separator = temp_label.bounding_box[2] - 2 * colon_squeeze
        del temp_label

        # Size on screen, pixels.
        self.width = (max_hr_width + width_separator + max_w) * scale
        self.height = ht * scale
        self.clock_height = self.height
        self.ClockWidth = self.width
        self.label_height = label_font_height

        # Create a group just for our information.
        self.ClockGroup = displayio.Group()

        hours_right = max_hr_width * scale
        self.label_hours.anchor_point = (1.0, 0)
        self.label_hours.anchored_position = (hours_right, 0)

        # Colon bottom sits on the digits' bottom edge.
        self.label_separator.anchor_point = (0, 1.0)
        self.label_separator.anchored_position = (hours_right - colon_squeeze * scale, self.height)

        self.label_minutes.anchor_point = (0, 0)
        self.label_minutes.anchored_position = (hours_right + width_separator * scale, 0)

        self.ClockGroup.append(self.label_hours)
        self.ClockGroup.append(self.label_separator)
        self.ClockGroup.append(self.label_minutes)

        self.zone_label = Label(label_font)
        self.zone_label.anchor_point = (0, 1.0)
        self.zone_label.anchored_position = (self.width + 6, self.height)
        self.ClockGroup.append(self.zone_label)

        # PM marker. Default off.
        self.pm_marker = Rect(hours_right, 2, 1 + 3 * scale, 1 + 3 * scale, fill=util.fix_color(0x000000))
        self.ClockGroup.append(self.pm_marker)
        # Color for the PM marker if it is visible.
        self.pm_marker_color = color[color_blue]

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
