class ZoneInfo():
    def __init__(self, config):
        self.tz_abbr = None
        self.utc_offset_sec = 0
        self.is_utc = False
        self.sunrise_utc_s = 0
        self.sunset_utc_s = 0
        self.dst_start_utc_s = 0
        self.dst_end_utc_s = 0
        # Refresh the zone's data once this has passed. 0 = no data yet.
        self.valid_until_utc_s = 0
        self.next_check_utc_s = 0
        # Consecutive failed refreshes, for backing off the retry interval.
        self.failures = 0
        self.latitude = 0.0
        self.longitude = 0.0

        if config != None:
            if ('utc_offset' in config) and (config["utc_offset"] != -999):
                self.utc_offset_sec = config["utc_offset"] * 60 * 60

            self.tz_abbr = config["tz_abbr"]
            self.latitude = config["latitude"]
            self.longitude = config["longitude"]

    # face  A face from device-api, or the same keys from the upstream fallback:
    #       o (UTC offset s), ds/de (DST start/end), sr/ss (next sunrise/sunset)
    #       and vu (valid until), all UTC epoch seconds.
    def apply_face(self, face):
        self.utc_offset_sec = face["o"]
        self.dst_start_utc_s = face["ds"]
        self.dst_end_utc_s = face["de"]
        self.sunrise_utc_s = face["sr"]
        self.sunset_utc_s = face["ss"]
        self.valid_until_utc_s = face["vu"]
        self.next_check_utc_s = face["vu"]
        self.failures = 0

    def is_valid(self):
        return self.sunrise_utc_s != self.sunset_utc_s
