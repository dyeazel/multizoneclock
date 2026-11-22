# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Split out of big_board_app.py to keep that file's compile cost down - imported
# lazily (see init_disp_clock/init_disp_net/init_disp_nitelite in big_board_app.py).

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
    def __init__(self, display_group, clock_font, clock_font_height, label_font, label_font_height, color, color_blue):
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
