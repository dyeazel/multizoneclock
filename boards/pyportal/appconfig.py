# PyPortal (320x240 TFT) settings for big-board.
appconfig = {
    # --- Fonts. Sizes on screen are measured from the rendered digits, so only the
    # --- font files and a scale are chosen here.
    'clock_font': 'font/Helvetica-Bold-100.bdf',   # primary (top) time: digits 76 px tall
    'aux_font': 'font/BebasNeueRegular-41.bdf',    # lower times
    'aux_font_scale': 2,                           # 2x: digits 62 px tall, "HH:MM" 140 px wide, fits a half-screen cell
    'label_font': 'font/Lato-Bold-ltd-25.bdf',     # zone name next to the primary time, e.g. "MSN"
    'info_font': 'font/BebasNeueRegular-41.bdf',   # the night-lite / address info screens
    'colon_squeeze': 6,       # px trimmed from each side of the primary time's colon, to leave room for the label
    'label_reserve_px': 56,   # width kept free right of the primary time for the zone label

    # --- Lines and bars, in pixels / colors
    'line_px': 4,             # thickness of the separator lines
    'line_color': 0x0000A0,
    'seconds_color': 0x00C0C0,
    'warn_color': 0xC00000,

    'device_name': 'PyPortal clock',
    'show_am_pm': False,
    'aux_time_zone_s': 3,
    'aux_zones': 4, # Number of zones to show below the line: 1, 2 or 4
    'warn_minutes': 55,
    'rbg': False,
    'local_label': 'MSN',
    'nite_lite_test': False,
    'nite_lite_on': '23:00:00', # time of day (H:mm:ss), sunrise, sunset
    'nite_lite_off': 'sunrise' # time of day (H:mm:ss), sunrise, sunset
}
