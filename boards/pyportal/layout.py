# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# The PyPortal's screen layout (320x240 TFT). Hooked in from big_board_app.py through
# hardware.LAYOUT; each function gets the big_board_app module as `app` and reads/sets
# its globals (display, color, clock_lines, ...) as module attributes.
#
# Sizes come from measuring the rendered digits (clock_widgets.ClockLine), not from
# hard-coded font heights, so digits can't run into the separator lines.

import displayio
import terminalio
from adafruit_bitmap_font import bitmap_font
from adafruit_display_shapes.rect import Rect
from adafruit_display_text.label import Label
import util
from appconfig import appconfig


# The clock font, the font for the lower (auxiliary) times (drawn at aux_font_scale),
# the small font for zone labels, and the font for the info screens. A font file that
# several roles share is loaded once.
def load_fonts(app):
    app.fontHeight = 0  # sizes come from measuring the rendered digits (clock_widgets)
    app.font2Height = 0
    app.label_font_height = 0
    fonts_by_path = {}

    def _load(path):
        if path == "terminalio.FONT":
            return terminalio.FONT
        if path not in fonts_by_path:
            fonts_by_path[path] = bitmap_font.load_font(path)
        return fonts_by_path[path]

    app.font = _load(appconfig["clock_font"])
    app.font2 = _load(appconfig["aux_font"])
    app.aux_scale = appconfig["aux_font_scale"]
    app.label_font = _load(appconfig["label_font"])
    app.info_font = _load(appconfig["info_font"])
    app.log("aux scale {}".format(app.aux_scale))


# Initializes the clock display with all of the areas for different times.
def init_disp_clock(app):
    if app.disp_grp_clock is not None:
        return

    from clock_widgets import ClockLine

    display = app.display
    color = app.color
    COLOR_Blue = app.COLOR_Blue
    aux_zones = app.aux_zones
    font = app.font
    font2 = app.font2
    label_font = app.label_font
    aux_scale = app.aux_scale

    disp_grp_clock = displayio.Group()
    app.disp_grp_clock = disp_grp_clock

    bitmap = displayio.Bitmap(display.width, display.height, 2)  # Create a bitmap object,width, height, bit depth

    # Create a TileGrid using the Bitmap and Palette
    tile_grid = displayio.TileGrid(bitmap, pixel_shader=color)
    disp_grp_clock.append(tile_grid)  # Add the TileGrid to the Group
    display.root_group = disp_grp_clock

    squeeze = appconfig["colon_squeeze"]
    clock_lines = [ClockLine(disp_grp_clock, font, app.fontHeight, label_font, app.label_font_height,
                             color, COLOR_Blue, 1, squeeze)]
    for idx in range(aux_zones):
        if aux_zones == 1:
            # Just one extra line, so use the same clock font.
            clock_lines.append(ClockLine(disp_grp_clock, font, app.fontHeight, label_font, app.label_font_height,
                                         color, COLOR_Blue, 1, squeeze))
        else:
            clock_lines.append(ClockLine(disp_grp_clock, font2, app.font2Height, label_font, app.label_font_height,
                                         color, COLOR_Blue, aux_scale, 0))
    app.clock_lines = clock_lines

    # ---- Layout, from the rows' measured sizes (nothing hard-coded to a font) ----
    # Top to bottom: primary time, a separator, then one separator above each
    # row of auxiliary times (4 zones = 2 rows of 2 columns). Whatever height
    # is left over is shared out evenly as gaps around the separators, so the
    # digits are as large as the fonts allow and can't touch a line.
    W = display.width
    H = display.height
    T = appconfig["line_px"]
    cols = 2 if aux_zones == 4 else 1
    n_rows = 2 if aux_zones == 4 else aux_zones
    h0 = clock_lines[0].height
    ha = clock_lines[1].height
    slack = max(0, H - (h0 + n_rows * (ha + T)))
    gap = slack // (2 * n_rows + 1)
    y = (slack - gap * 2 * n_rows) // 2  # top margin

    cell_w = (W - T) // 2
    label_gap = 6
    label_reserve = appconfig["label_reserve_px"]  # room for the zone label to the right of a time

    def _x_for(line, col):
        if aux_zones == 4 and line is not clock_lines[0]:
            # Two columns: center the time in its column.
            return col * (cell_w + T) + max(0, (cell_w - line.width) // 2)
        # Full width: center the time plus its zone label.
        return max(0, (W - line.width - label_gap - label_reserve) // 2)

    clock_lines[0].ClockGroup.x = _x_for(clock_lines[0], 0)
    clock_lines[0].ClockGroup.y = y
    clock_lines[0].zone_label.color = color[COLOR_Blue]
    y += h0 + gap

    line_ys = []
    idx = 1
    for r in range(n_rows):
        line_ys.append(y)
        y += T + gap
        for c in range(cols):
            cl = clock_lines[idx]
            cl.ClockGroup.x = _x_for(cl, c)
            cl.ClockGroup.y = y
            cl.zone_label.color = color[COLOR_Blue]
            if aux_zones == 4:
                # Don't show the label if we have four zones.
                cl.show_label = False
            idx += 1
        y += ha + gap

    app.log("layout {}x{} T={} gap={} h0={} ha={} lines_y={} end_y={}".format(
        W, H, T, gap, h0, ha, line_ys, y - gap))

    separator_color = util.fix_color(appconfig["line_color"])
    for ly in line_ys:
        # Solid horizontal line above each row.
        disp_grp_clock.append(Rect(0, ly, W, T, fill=separator_color))
    if aux_zones == 4:
        # Solid vertical line separating the columns, down to the bottom edge.
        top_y = line_ys[0] + T
        disp_grp_clock.append(Rect((W - T) // 2, top_y, T, H - top_y, fill=separator_color))

    # Cyan bar to show the seconds, drawn along the first line.
    seconds_width = W / 12
    app.seconds_incr = (W - seconds_width) / 60
    app.seconds_rect = Rect(0, line_ys[0], round(seconds_width), T, fill=util.fix_color(appconfig["seconds_color"]))
    disp_grp_clock.append(app.seconds_rect)

    # Red box within 5 minutes of the hour: spans the first line and pokes
    # out a little each side of it (inside the gaps, so it can't reach digits).
    app.warn_step = (W * 5) // 64  # pixels per minute; the box is 5 minutes wide
    pad = max(1, min(4, gap - 1))
    app.warn_rect = Rect(W, line_ys[0] - pad, app.warn_step * 5, T + 2 * pad,
                         fill=util.fix_color(appconfig["warn_color"]))
    disp_grp_clock.append(app.warn_rect)


# Just the three labels - no ensure_connected() via init_disp_net(), so the
# no-WiFi screen can use it from inside a failed connect.
def make_aux_group(app):
    if app.disp_grp_aux is None:
        disp_grp_aux = displayio.Group()
        app.disp_grp_aux = disp_grp_aux

        labels = []
        app.aux_labels = labels
        for i in range(3):
            label = Label(app.info_font)
            labels.append(label)
            disp_grp_aux.append(label)
            label.color = util.fix_color(app.color[app.COLOR_Blue])
            aux_show(app, i, "...", label.color)


# Shows one line on the aux (info) screen: as large as fits across the screen
# (2x, else 1x), centered in its third of the display height.
def aux_show(app, i, text, color_value):
    display = app.display
    label = app.aux_labels[i]
    label.color = color_value
    label.text = text
    if text:
        w = label.bounding_box[2]
        label.scale = 2 if (w * 2) <= (display.width - 8) else 1
        slot = display.height // 3
        h = label.bounding_box[3] * label.scale
        label.anchor_point = (0.5, 0)
        label.anchored_position = (display.width // 2, i * slot + max(0, (slot - h) // 2))
