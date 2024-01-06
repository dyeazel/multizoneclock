import re
import time


# Adds a specified number of seconds to a time_tuple
def add_seconds(value, seconds):
    return time.localtime(time.mktime(value) + seconds)


# Formats a time_tuple as a string.
def format_time(value):
    return "{year}-{month:02d}-{day:02d} {hours}:{minutes:02d}:{seconds:02d}".format(year=value[0], month=value[1], day=value[2], hours=value[3], minutes=value[4], seconds=value[5])


def hh_mm(time_struct, twelve_hour=True):
    """Given a time.struct_time, return a string as H:MM or HH:MM, either
    12- or 24-hour style depending on twelve_hour flag.
    """
    postfix = ""
    if twelve_hour:
        if time_struct.tm_hour > 12:
            hour_string = str(time_struct.tm_hour - 12)  # 13-23 -> 1-11 (pm)
            postfix = "p"
        elif time_struct.tm_hour > 0:
            hour_string = str(time_struct.tm_hour)  # 1-12
            postfix = "a"
            if time_struct.tm_hour == 12:
                postfix = "p"  # 12 -> 12 (pm)
        else:
            hour_string = "12"  # 0 -> 12 (am)
            postfix = "a"
    else:
        hour_string = "{hh:02d}".format(hh=time_struct.tm_hour)
    return hour_string + ":{mm:02d}".format(mm=time_struct.tm_min) + postfix


# Converts an ISO formatted date/time string like 2023-02-17T14:35:27 to a time in seconds.
def parse_time(value):
    result = 0

    m = re.search("(\d*)-(\d*)-(\d*)T(\d*):(\d*):(\d*)", value)
    if m:
        t = (
            int(m.group(1)), int(m.group(2)), int(m.group(3)),
            int(m.group(4)), int(m.group(5)), int(m.group(6)),
            -1, -1, -1,
        )

        result = time.mktime(t)

    return result

