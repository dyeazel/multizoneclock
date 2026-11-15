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
def add_seconds(value: time.struct_time, seconds: float) -> time.struct_time:
    result = time.localtime(time.mktime(value) + seconds)

    return result


def isoformat_utc(utc_time: time.struct_time, utc_offset_s: int = 0) -> str:
    time_tuple_local = add_seconds(utc_time, utc_offset_s)

    return isoformat(time_tuple_local, utc_offset_s)


def isoformat(local_time: time.struct_time, utc_offset_s: int = 0) -> str:
    result = "{year}-{month:02d}-{day:02d}T{hours:02d}:{minutes:02d}:{seconds:02d}".format(year=local_time.tm_year, month=local_time.tm_mon, day=local_time.tm_mday, hours=local_time.tm_hour, minutes=local_time.tm_min, seconds=local_time.tm_sec)   
    if utc_offset_s == 0:
        result += "Z"        
    else:
        if utc_offset_s >= 0:
            result += "+"
        else:
            result += "-"

        hours = abs(utc_offset_s) // 3600
        minutes = (abs(utc_offset_s) % 3600) // 60
        result += "{hours:02d}:{minutes:02d}".format(hours=hours, minutes=minutes)
        
    return result


# Formats a time_tuple as a string.
def format_time(time_tuple: time.struct_time) -> str:
    return "{year}-{month:02d}-{day:02d} {hours}:{minutes:02d}:{seconds:02d}".format(year=time_tuple.tm_year, month=time_tuple.tm_mon, day=time_tuple.tm_mday, hours=time_tuple.tm_hour, minutes=time_tuple.tm_min, seconds=time_tuple.tm_sec)


# Converts a time.struct_time to 12/24 hour time string.
def hh_mm(value: time.struct_time, twelve_hour: bool =True) -> str:
    postfix = ""
    if twelve_hour:
        if value.tm_hour > 12:
            hour_string = str(value.tm_hour - 12)  # 13-23 -> 1-11 (pm)
            postfix = "p"
        elif value.tm_hour > 0:
            hour_string = str(value.tm_hour)  # 1-12
            postfix = "a"
            if value.tm_hour == 12:
                postfix = "p"  # 12 -> 12 (pm)
        else:
            hour_string = "12"  # 0 -> 12 (am)
            postfix = "a"
    else:
        hour_string = "{hh:02d}".format(hh=value.tm_hour)

    return hour_string + ":{mm:02d}".format(mm=value.tm_min) + postfix


def merge(datepart: time.struct_time, seconds: float) -> time.struct_time:
    # Convert seconds to h, m, s
    h = math.floor(seconds / 60 / 60)
    m = math.floor((seconds - h * 3600) / 60)
    s = seconds - h * 3600 - m * 60
    # Current date without the time part.
    today = time.struct_time((datepart.tm_year, datepart.tm_mon, datepart.tm_mday, 0, 0, 0, 0, -1, -1))
    result = add_seconds(today, seconds)

    return result

# Converts a time of day like 14:35:27 or 14:35 to seconds since midnight.
# Returns 0 (midnight) for anything else.
def parse_time(value: str) -> int:
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        return 0
    try:
        result = 0
        for p in parts:
            result = 60 * result + int(p)
    except ValueError:
        return 0
    if len(parts) == 2:
        result *= 60  # H:MM -> no seconds given

    return result


# Converts an ISO formatted date/time string like 2023-02-17T14:35:27 to a time in seconds.
def parse_datetime(value: str) -> float:
    result: float = 0

    # it would be nice to return decimal seconds, but that isn't allowed.
    # m = re.search("(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+.?\d*)", value)
    m = re.search("(\\d+)-(\\d+)-(\\d+)T(\\d+):(\\d+):(\\d+)", value)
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
def parse_datetime2(date: str, value: str) -> float:
    result = 0

    m1 = re.search("(\\d*)-(\\d*)-(\\d*)", date)
    m2 = re.search("(\\d+):(\\d+):(\\d+)\\s(\\S+)", value)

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