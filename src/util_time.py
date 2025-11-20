import math
import re
import time

# quick reference
# time_tuple: array of time elements [year, month, day, hour, min, second]
# time.localtime(t): converts a time in seconds to a time.struct_time
# time.monotonic(): high resolution time that can be used for calculating time intervals.
#                   Cannot be converted to time_tuple or struct_time

# Adds a specified number of seconds to a time_tuple
# Returns a struct_time
def add_seconds(time_tuple, seconds):
    result = time.localtime(time.mktime(time_tuple) + seconds)

    return result


# Formats a time_tuple as a string.
def format_time(time_tuple):
    return "{year}-{month:02d}-{day:02d} {hours}:{minutes:02d}:{seconds:02d}".format(year=time_tuple[0], month=time_tuple[1], day=time_tuple[2], hours=time_tuple[3], minutes=time_tuple[4], seconds=time_tuple[5])


# Converts a time.struct_time to 12/24 hour time string.
def hh_mm(time_struct, twelve_hour=True):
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


def merge(datepart, seconds):
    # Convert seconds to h, m, s
    h = math.floor(seconds / 60 / 60)
    m = math.floor((seconds - h * 3600) / 60)
    s = seconds - h * 3600 - m * 60
    # Current date without the time part.
    today = time.struct_time((datepart.tm_year, datepart.tm_mon, datepart.tm_mday, 0, 0, 0, 0, -1, -1))
    result = add_seconds(today, seconds)

    return result

# Converts a formatted time string like 14:35:27 to a time in seconds.
def parse_time(value):
    result = 0  

    m = re.search("(\d*):(\d*):(\d*)", value)
    if m:
        result = 60 * (60 * int(m.group(1)) + int(m.group(2))) + int(m.group(3))
    else:
        result = 0

    return result

# Converts an ISO formatted date/time string like 2023-02-17T14:35:27 to a time in seconds.
def parse_datetime(value):
    result = 0

    # it would be nice to return decimal seconds, but that isn't allowed.
    # m = re.search("(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+.?\d*)", value)
    m = re.search("(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)", value)
    if m:
        year = int(m.group(1))
        if (year == 0) or (year == 9999):
            print("WARNING: invalid date in {}".format(value))
        else:
            t = (
                int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4)), int(m.group(5)), int(m.group(6)),
                -1, -1, -1,
            )

            result = time.mktime(t)
    else:
        print("WARNING: parse_datetime no match in {}".format(value))

    return result


# Converts a formatted date/time string like 2023-02-17 2:35:27 PM to a time in seconds.
def parse_datetime2(date, value):
    result = 0

    m1 = re.search("(\d*)-(\d*)-(\d*)", date)
    m2 = re.search("(\d+):(\d+):(\d+)\s(\S+)", value)

    if m1 and m2:
        hour = int(m2.group(1))
        if m2.group(4) == "PM":
            hour += 12

        t = (
            int(m1.group(1)), int(m1.group(2)), int(m1.group(3)),
            hour, int(m2.group(2)), int(m2.group(3)),
            -1, -1, -1,
        )

        result = time.mktime(t)

    return result    