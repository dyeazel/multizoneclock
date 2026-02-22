class ZoneInfo():
    def __init__(self, config):
        self.id = ""
        self.next_check_utc_s = 0.0
        self.valid_until_utc_s = 0.0
        self.sunrise_utc_s = 0.0
        self.sunset_utc_s = 0.0
        self.utc_offset_sec = 0
        self.is_utc = False
        self.sunrise_utc_s = 0
        self.sunset_utc_s = 0
        self.valid_until_utc_s = 0
        self.dst_start_utc_s = 0
        self.dst_end_utc_s = 0
        self.next_check_utc_s = 0
        self.url = ""
        self.latitude = 0.0
        self.longitude = 0.0
        # self.is_daytime = False

        if config != None:
            if ('utc_offset' in config) and (config["utc_offset"] != -999):
                self.utc_offset_sec = config["utc_offset"] * 60 * 60

            self.tz_abbr = config["tz_abbr"]
            # self.latitude = config["latitude"]
            # self.longitude = config["longitude"]

    def is_valid(self):
        return self.sunrise_utc_s != self.sunset_utc_s