# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Fallback for when device-api can't be reached: builds a zone's face (same keys
# as device-api's: o, ds, de, sr, ss, vu) straight from the upstream APIs.
# Imported lazily by network_sync.read_zone() and dropped from sys.modules again
# afterwards, so its compile cost is only paid while device-api is down.
#
# The upstream replies are 1-1.5 KB of JSON with far more than we need. Rather
# than json.loads() them (a dict per nested object, on a heap that's often down
# to a few KB), the few fields needed are pulled straight out of the text.

import time

TIME_API = "https://timeapi.io/api/timezone/coordinate?latitude={}&longitude={}"
SUN_API = "https://api.sunrisesunset.io/json?lat={}&lng={}"
DAY_S = 24 * 60 * 60


# Position just past `key`, searching from the first `anchor`.
def _after(body, anchor, key):
    i = body.find(anchor)
    if i == -1:
        raise ValueError("no {} in reply".format(anchor))
    j = body.find(key, i)
    if j == -1:
        raise ValueError("no {} in reply".format(key))
    return j + len(key)


def _num(body, anchor, key):
    start = _after(body, anchor, key)
    end = start
    while body[end] not in ",}":
        end += 1
    return int(float(body[start:end]))


def _str(body, anchor, key):
    start = body.index('"', _after(body, anchor, key)) + 1
    return body[start:body.index('"', start)]


# date "2026-11-08", clock "6:38:11 AM" (local) -> local epoch seconds.
def _local_s(date, clock):
    y, m, d = date.split("-")
    hms, ampm = clock.split(" ")
    hh, mm, ss = hms.split(":")
    hour = int(hh) % 12
    if ampm == "PM":
        hour += 12
    return time.mktime((int(y), int(m), int(d), hour, int(mm), int(ss), -1, -1, -1))


# "2026-03-08T08:00:00Z" (timeapi.io's DST dates, UTC; any fraction or zone
# suffix ignored) -> epoch seconds. Sliced rather than util_time.parse_datetime():
# that uses re, whose matcher recurses, and this deep in the app's call stack it
# ran out of pystack ("pystack exhausted") on CircuitPython 8.2.7.
def _iso_s(value):
    return time.mktime((int(value[0:4]), int(value[5:7]), int(value[8:10]),
                        int(value[11:13]), int(value[14:16]), int(value[17:19]), -1, -1, -1))


# get(url) returns the reply body, or raises. now_s is the current UTC epoch.
def get_face(get, latitude, longitude, now_s):
    # Sunrise/sunset, plus the UTC offset on that date.
    body = get(SUN_API.format(latitude, longitude))
    date = _str(body, '"results"', '"date":')
    offset_s = _num(body, '"results"', '"utc_offset":') * 60
    sunrise = _local_s(date, _str(body, '"results"', '"sunrise":')) - offset_s
    sunset = _local_s(date, _str(body, '"results"', '"sunset":')) - offset_s
    body = None

    # DST dates only decide when to refresh (the new offset comes with that
    # refresh), so carry on without them if timeapi.io fails.
    dst_start = 0
    dst_end = 0
    try:
        body = get(TIME_API.format(latitude, longitude))
        offset_s = _num(body, '"currentUtcOffset"', '"seconds":')
        if '"dstInterval":null' not in body:
            dst_start = _iso_s(_str(body, '"dstInterval"', '"dstStart":'))
            dst_end = _iso_s(_str(body, '"dstInterval"', '"dstEnd":'))
    except Exception as ex:
        print("timeapi.io failed, no DST dates: {}".format(ex))
    body = None

    # Today's sunrise/sunset may have passed; tomorrow's is within a minute or
    # two of the same time, which is close enough until the next refresh.
    while sunrise <= now_s:
        sunrise += DAY_S
    while sunset <= now_s:
        sunset += DAY_S

    valid_until = min(sunrise, sunset)
    for t in (dst_start, dst_end):
        if t > now_s:
            valid_until = min(valid_until, t)
    if valid_until <= now_s:
        valid_until = now_s + 60 * 60

    return {"o": offset_s, "ds": dst_start, "de": dst_end,
            "sr": sunrise, "ss": sunset, "vu": valid_until}
