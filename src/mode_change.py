import util_time
# from code import log, zone_info


import time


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
        global zone_info

        if seconds > 60 * 60:
            # More than an hour -> absolute time
            self.utc_seconds = seconds
        else:
            # Relative to current time
            self.utc_seconds = time.mktime(time.localtime()) + seconds

        # log("Will change to {} at {}".format(self.mode, util_time.isoformat(time.localtime(self.utc_seconds))))