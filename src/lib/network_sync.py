# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Split out of big_board_app.py to keep that file's compile cost down - imported
# lazily on first use (see get_config/update_rtc/read_zone/get_mode_change call
# sites in big_board_app.py, all deferred to just before run()'s main loop starts).
# References big_board_app's shared state via `app.xxx` rather than duplicating it -
# safe because by the time this module is actually imported, big_board_app is
# already fully loaded and running (not mid-import).

import json
import time
import gc
import sys
from zone_info import ZoneInfo
from mode_change import ModeChange
from appconfig import appconfig
from locations import locations
import util_time

import big_board_app as app


# The HTTP client used in place of network.fetch_data() for the config/zone
# JSON fetches below lives in http_client.py, imported lazily here - see that
# file's top-of-file comment for why (its own growth this session was enough
# on its own to push this module's compile cost over the edge into
# MemoryError at `import network_sync`).
_http_client = None


def _get_http_client():
    global _http_client
    if _http_client is None:
        # Confirmed by testing: if this import itself fails with MemoryError
        # partway through compiling http_client.py, CircuitPython (unlike
        # CPython, which evicts a module that fails during import) leaves a
        # permanently broken, half-initialized module cached in sys.modules -
        # every later call here would then silently get that same broken
        # module back forever (AttributeError: no attribute 'http_get_json'
        # on every use) instead of ever actually retrying the import. Evict
        # it on failure so the next call gets a clean attempt, and collect
        # first to maximize the odds this attempt succeeds at all.
        gc.collect()
        try:
            import http_client
        except MemoryError:
            import sys
            sys.modules.pop("http_client", None)
            raise
        _http_client = http_client
    return _http_client


def load_locations(loc):
    # TODO: Instead of clearing zone_info, compare with loc, then only update almanac data
    #       if a zone has changed.
    app.zone_info = []
    app.log("found {} locations:".format(len(loc)))
    for idx in range(len(loc)):
        app.log(json.dumps(loc[idx]))

        if idx < len(app.zone_info):
            zone = app.zone_info[idx]
            if (zone.latitude != loc[idx].latitude) or (zone.longitude != loc[idx].longitude):
                app.zone_info[idx] = ZoneInfo(loc[idx])
        else:
            app.zone_info.append(ZoneInfo(loc[idx]))

    # Start with either the last clock line or last zone.
    app.aux_zone_index = min(len(app.clock_lines), len(app.zone_info)) - 1


def get_config():
    try:
        success = _get_config_impl()
        if success and app.network.is_connected:
            # _get_config_impl() is a no-op (no exception, nothing fetched) when
            # we're not connected, so only count this as a success if we are.
            app.note_network_success()
    except Exception as ex:
        app.log_exception(ex, "Error in get_config. Will retry")
        app.next_config_read_utc_s = time.mktime(time.localtime()) + 5
        app.note_network_failure(isinstance(ex, MemoryError))


# Sent as X-Fw on device-api calls, so its admin pages show what each board runs.
FW_VERSION = "big-board 2026.11"
# device-api's config reply says when to ask again (poll_s); kept within these.
CONFIG_POLL_MIN_S = 60
CONFIG_POLL_MAX_S = 60 * 60
# How long to leave device-api alone after it fails (unless it sends Retry-After).
DEVICE_API_SKIP_S = 10 * 60


def _now_s():
    return time.mktime(time.localtime())


# True when this board has device-api settings and device-api isn't in the
# skip window after a failure.
def _device_api_usable():
    return ("device_api_url" in app.secrets) and ("device_api_key" in app.secrets) \
        and (_now_s() >= app.device_api_skip_until_utc_s)


# GET a device-api text (fmt=t) path, handing each body line to on_line.
# Returns (status, etag) for 200 or 304. Anything else (including the server's
# "go direct" kill switch, see _text_header()) raises, after starting the skip
# window so callers fall back to their own path for a while.
def _device_api_get(path, on_line, etag=None):
    headers = ["X-Device-Key: " + app.secrets["device_api_key"], "X-Fw: " + FW_VERSION]
    if etag:
        headers.append("If-None-Match: " + etag)
    retry_after = None
    try:
        status, _, etag, retry_after = _get_http_client().http_get(
            _get_ntp_socketpool(), app.secrets["device_api_url"] + path, headers,
            app.network._wifi.esp.TLS_MODE, on_line)
        if status not in (200, 304):
            raise OSError("device-api HTTP {}".format(status))
        return status, etag
    except Exception:
        app.device_api_skip_until_utc_s = _now_s() + (retry_after or DEVICE_API_SKIP_S)
        raise


# A text reply's first line, "1 poll_s direct ...", split on spaces.
def _text_header(text):
    fields = text.split(" ")
    if fields[2] != "0":
        raise OSError("device-api says go direct")
    return fields


# One face line of a text reply, "la lo o ds de sr ss vu [label]", split on
# spaces (o is "x" for a face the server couldn't build: no data, only the place).
def _face(fields):
    if fields[2] == "x":
        return None
    return {"o": int(fields[2]), "ds": int(fields[3]), "de": int(fields[4]),
            "sr": int(fields[5]), "ss": int(fields[6]), "vu": int(fields[7])}


# Collects a text config reply a line at a time (see http_client.http_get()'s
# on_line), so neither the whole reply nor a parsed JSON tree is ever held.
class _ConfigReader:
    def __init__(self):
        self.header = None
        self.zones = []

    def line(self, text):
        if self.header is None:
            self.header = _text_header(text)
            return
        fields = text.split(" ", 8)
        zone = ZoneInfo(None)
        zone.latitude = float(fields[0])
        zone.longitude = float(fields[1])
        zone.tz_abbr = fields[8]
        face = _face(fields)
        if face is not None:
            zone.apply_face(face)
        # else valid_until stays 0, so read_zone() fetches it on its own.
        self.zones.append(zone)


# Sends text (an error's traceback) to device-api's device log, which the admin
# site shows under this board. Plain text, not JSON, so the traceback isn't
# copied again. Returns True once it's stored; False if device-api isn't set up
# or is in its skip window, or the post failed - the caller keeps the text and
# tries again later. A failure doesn't start the skip window: a lost log line
# isn't worth suspending config reads for.
def post_log(text, level="error"):
    if not _device_api_usable():
        return False
    status, _, _, _ = _get_http_client().http_get(
        _get_ntp_socketpool(), app.secrets["device_api_url"] + "/api/v1/devices/log?level=" + level,
        ("X-Device-Key: " + app.secrets["device_api_key"], "X-Fw: " + FW_VERSION,
         "Content-Type: text/plain; charset=utf-8"),
        app.network._wifi.esp.TLS_MODE, lambda line: None, "POST", text)
    return 200 <= status < 300


def _get_config_impl():
    # Set False when device-api fails - get_config() uses this so a failure
    # caught (and swallowed - retry scheduling is handled right here) inside
    # this function isn't then also reported as a success by the outer
    # wrapper, which would silently defeat both the stall-reset timer and
    # note_network_failure()'s consecutive-MemoryError tracking.
    success = True

    if app.ensure_connected():
        gc.collect()
        app.log("getting config, free mem {} bytes".format(gc.mem_free()))
        app.set_status("cfg")
        app.local_label = appconfig.get('local_label', 'LCL')

        if _device_api_usable():
            try:
                reader = _ConfigReader()
                status, etag = _device_api_get(
                    "/api/v1/clock/config?fmt=t&id=" + app.secrets.get("clock_profile", ""),
                    reader.line, app.config_etag)
                if status == 304:
                    app.log("config unchanged")
                    app.next_config_read_utc_s = _now_s() + app.config_poll_s
                    return success
                _apply_config(reader, etag)
                return success
            except Exception as ex:
                app.log_exception(ex, "device-api config failed, using last good config")
                success = False
                app.note_network_failure(isinstance(ex, MemoryError))

        if len(app.zone_info) == 0:
            # Cold start without device-api: the built-in locations, with each
            # zone's data from the upstream APIs (see read_zone()).
            app.log("using locations.py")
            load_locations(locations)
            for key, attr in (('nite_lite_on', 'nite_lite_on_str'), ('nite_lite_off', 'nite_lite_off_str')):
                value = appconfig.get(key, '')
                if (':' in value) or (value in ('sunrise', 'sunset')):
                    setattr(app, attr, value)

        # Try device-api again once its skip window is over, or hourly if this
        # board has no device-api settings.
        if "device_api_url" in app.secrets:
            app.next_config_read_utc_s = max(app.device_api_skip_until_utc_s, _now_s() + CONFIG_POLL_MIN_S)
        else:
            app.next_config_read_utc_s = _now_s() + CONFIG_POLL_MAX_S

    return success


# config  A _ConfigReader that has read device-api's text config: its header
#         is ["1", poll_s, direct, nf, nt] (nite lite from/to, local "HH:MM:SS"),
#         its zones one per face, the owner's first.
def _apply_config(config, etag):
    header = config.header
    zones = config.zones
    if header is None or len(zones) == 0:
        raise ValueError("config has no faces")
    zones[0].tz_abbr = app.local_label

    if len(zones) != len(app.zone_info):
        # Start with either the last clock line or last zone.
        app.aux_zone_index = min(len(app.clock_lines), len(zones)) - 1
    app.zone_info = zones

    poll_s = int(header[1])
    app.config_poll_s = min(max(poll_s, CONFIG_POLL_MIN_S), CONFIG_POLL_MAX_S)
    app.next_config_read_utc_s = _now_s() + app.config_poll_s
    app.config_etag = etag
    app.config_read = True
    app.log("config: {} zones, next read in {} s".format(len(zones), app.config_poll_s))

    app.nite_lite_on_str = header[3]
    app.nite_lite_off_str = header[4]
    if zones[0].is_valid():
        set_nitelite(zones[0].utc_offset_sec)


# value  A nite lite setting: local time of day ("H:MM:SS" or "H:MM"),
#        "sunrise" or "sunset".
# Returns seconds since local midnight. sunrise/sunset come from the primary
# zone's next sunrise/sunset; set_nitelite() runs again each time that zone is
# re-read (at each sunrise and sunset), so they follow the seasons.
def _nitelite_s(value: str, utc_offset_s: int) -> int:
    value = value.strip().lower()
    if value in ('sunrise', 'sunset'):
        zone = app.zone_info[0] if len(app.zone_info) > 0 else None
        if (zone is None) or not zone.is_valid():
            app.log("nitelite: no {} time yet, using 0:00".format(value))
            return 0
        utc_s = zone.sunrise_utc_s if value == 'sunrise' else zone.sunset_utc_s
        # Integer math only - see the 22-bit float note in big_board_app.py.
        return (int(utc_s) + int(utc_offset_s)) % (24 * 60 * 60)
    return util_time.parse_time(value)


def set_nitelite(utc_offset_s: int):
    local_time = util_time.add_seconds(time.localtime(), utc_offset_s)
    app.nite_lite_on_time = util_time.merge(local_time, _nitelite_s(app.nite_lite_on_str, utc_offset_s) - utc_offset_s)
    app.nite_lite_off_time = util_time.merge(local_time, _nitelite_s(app.nite_lite_off_str, utc_offset_s) - utc_offset_s)
    on_local = util_time.add_seconds(app.nite_lite_on_time, utc_offset_s)
    off_local = util_time.add_seconds(app.nite_lite_off_time, utc_offset_s)
    app.log("nitelite {}..{}".format(util_time.hh_mm(on_local), util_time.hh_mm(off_local)))

    app.init_disp_nitelite()
    lines = app.aux_screen_lines[0]
    lines[1].text = " {}".format(util_time.hh_mm(on_local, False))
    lines[2].text = " {}".format(util_time.hh_mm(off_local, False))

    get_mode_change()
    if app.mode_change != None:
        app.log("Will change to {} at {}".format(app.mode_change.mode, util_time.isoformat_utc(time.localtime(app.mode_change.utc_seconds), utc_offset_s)))
        if app.mode_change.mode == app.DISPLAY_NITELITE:
            app.set_mode(app.DISPLAY_CLOCK)
        else:
            app.set_mode(app.DISPLAY_NITELITE)


def get_mode_change():
    utc_offset_sec: int = 0
    next_change_s: float = 0
    next_mode = app.DISPLAY_CLOCK
    now_utc_s = time.mktime(time.localtime())
    nite_lite_on_s = time.mktime(app.nite_lite_on_time)
    nite_lite_off_s = time.mktime(app.nite_lite_off_time)

    if nite_lite_off_s < nite_lite_on_s:
        app.nite_lite_off_time = util_time.add_seconds(app.nite_lite_off_time, 24 * 60 * 60)
        nite_lite_off_s = time.mktime(app.nite_lite_off_time)

    if now_utc_s < nite_lite_off_s - 24 * 60 * 60:
        # The period crosses midnight and set_nitelite() built it from today's
        # date after midnight (a reboot, or a zone/config re-read): we're still
        # in the period that started yesterday, so use that one. Without this
        # the clock lit up at e.g. 02:00 and stayed lit until "on" that night.
        app.nite_lite_on_time = util_time.add_seconds(app.nite_lite_on_time, -24 * 60 * 60)
        app.nite_lite_off_time = util_time.add_seconds(app.nite_lite_off_time, -24 * 60 * 60)
        nite_lite_on_s = time.mktime(app.nite_lite_on_time)
        nite_lite_off_s = time.mktime(app.nite_lite_off_time)

    if len(app.zone_info) > 0:
        utc_offset_sec = app.zone_info[0].utc_offset_sec

    app.log("get_mode_change {} : {}..{}".format(util_time.isoformat_utc(time.localtime(now_utc_s), utc_offset_sec), util_time.isoformat_utc(app.nite_lite_on_time, utc_offset_sec), util_time.isoformat_utc(app.nite_lite_off_time, utc_offset_sec)))

    #     on    0:00    off     current     next
    #  1                        clock       nitelite
    #         2                 nitelite    clock
    #                 3         clock       nitelite
    if now_utc_s < nite_lite_on_s:
        # Case 1
        next_change_s = nite_lite_on_s
        next_mode = app.DISPLAY_NITELITE
        app.log("case 1")
    else:
        if now_utc_s < nite_lite_off_s:
            # Case 2
            next_change_s = nite_lite_off_s
            next_mode = app.DISPLAY_CLOCK
            app.log("case 2")
        else:
            # Case 3 - out of the nitelite zone. Advance start and end by 24 hours.
            app.nite_lite_on_time = util_time.add_seconds(app.nite_lite_on_time, 24 * 60 * 60)
            app.nite_lite_off_time = util_time.add_seconds(app.nite_lite_off_time, 24 * 60 * 60)
            nite_lite_on_s = time.mktime(app.nite_lite_on_time)

            next_change_s = nite_lite_on_s
            next_mode = app.DISPLAY_NITELITE
            app.log("case 3")

    if (app.mode_change == None):
        app.mode_change = ModeChange(next_mode, next_change_s)
    elif (next_mode != app.mode_change.mode) or (next_change_s != app.mode_change.utc_seconds):
        app.mode_change.mode = next_mode
        app.mode_change.set_seconds(next_change_s)


_ntp_socketpool = None  # lazily built; wraps network's existing esp32spi interface


def _get_ntp_socketpool():
    global _ntp_socketpool
    if _ntp_socketpool is None:
        # A MemoryError partway through this import leaves a half-built module
        # in sys.modules, and every later try then fails with "cannot import
        # name SocketPool" (seen on the attic clock: NTP never recovered).
        # Evict it so the next try is a clean import - see _get_http_client().
        try:
            try:
                # CircuitPython 8.x: a top-level module in /lib.
                from adafruit_esp32spi_socketpool import SocketPool
            except ImportError:
                # CircuitPython 9.x (PyPortal): part of the adafruit_esp32spi package.
                from adafruit_esp32spi.adafruit_esp32spi_socketpool import SocketPool
        except (MemoryError, ImportError):
            sys.modules.pop("adafruit_esp32spi_socketpool", None)
            sys.modules.pop("adafruit_esp32spi.adafruit_esp32spi_socketpool", None)
            raise
        # Reuses network's already-connected ESP32 interface (one SPI bus only).
        _ntp_socketpool = SocketPool(app.network._wifi.esp)
    return _ntp_socketpool


# Returns a UTC epoch (time.mktime-compatible) from the first NTP server that
# answers, trying NTP_SERVERS in order. Raises the last exception if all fail.
def sync_time_via_ntp():
    import adafruit_ntp

    pool = _get_ntp_socketpool()
    last_ex = None
    for server in app.NTP_SERVERS:
        try:
            ntp = adafruit_ntp.NTP(pool, server=server, tz_offset=0,
                                    socket_timeout=app.NTP_SOCKET_TIMEOUT_S)
            return time.mktime(ntp.datetime)  # .datetime does the actual UDP round trip
        except (OSError, ValueError) as ex:
            app.log("NTP server {} failed: {}".format(server, ex))
            last_ex = ex
    raise last_ex


def set_rtc(time_struct):
    app.apply_synced_time(time.mktime(time_struct))
    app.set_next_rtc()


def update_rtc():
    result = False
    utc_offset_sec: int = 0

    if app.ensure_connected():
        try:
            msg = "Updating clock from {time}".format(time=util_time.format_time(time.localtime()))

            app.log_last_error()

            app.log(msg)
            app.set_status("RTC")

            m0 = time.monotonic()

            # Local time is always UTC.
            utc_s = sync_time_via_ntp()

            m1 = time.monotonic()
            # Latency diagnostic only; not used in the drift estimate.
            lag = m1 - m0

            summary = app.apply_synced_time(utc_s)
            app.set_next_rtc()

            if len(app.zone_info) > 0:
                utc_offset_sec = app.zone_info[0].utc_offset_sec

            app.log("lag: {lag}, drift: {drift} ppm, next clock update at {nextcheck}".format(lag=lag, drift=app.drift_ppm, nextcheck=util_time.isoformat_utc(time.localtime(app.next_rtc_update_utc_s), utc_offset_sec)))

            result = True
            app.note_network_success()
            app.post_time_check("hourly", summary, lag)

        except ValueError as ex:
            app.log_exception(ex, "ValueError occurred updating RTC")
            app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            app.note_network_failure(isinstance(ex, MemoryError))
        except Exception as ex:
            app.log_exception(ex, "Error occurred updating RTC")
            app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            app.note_network_failure(isinstance(ex, MemoryError))
    else:
        app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
        app.note_network_failure()

    return result


# zone      The zone to refresh: from device-api if it's usable. Otherwise the
#           zone's last data is rolled forward on the board (see _extrapolate());
#           only a zone with no data at all goes to the upstream APIs, which
#           often doesn't fit in this board's heap.
def read_zone(zone: ZoneInfo, is_primary):
    if not app.ensure_connected():
        _zone_failed(zone)
        app.note_network_failure()
        return

    face = None
    source = "device-api"
    try:
        if _device_api_usable():
            try:
                got = []

                def on_line(text):
                    if got:
                        got.append(_face(text.split(" ")))
                    else:
                        got.append(_text_header(text))

                _device_api_get("/api/v1/clock/face?fmt=t&lat={}&lon={}".format(zone.latitude, zone.longitude), on_line)
                if len(got) == 2:
                    face = got[1]
                got = None
            except Exception as ex:
                app.log_exception(ex, "device-api face failed for {}".format(zone.tz_abbr))
        if face is None:
            if zone.is_valid():
                source = "last data"
                face = _extrapolate(zone)
            else:
                source = "upstream"
                face = _upstream_face(zone)

        zone.apply_face(face)
        face = None
        app.log("Zone {} from {}, will update at {}".format(zone.tz_abbr, source,
            util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), zone.utc_offset_sec)))

        if is_primary:
            set_nitelite(zone.utc_offset_sec)

        if source != "last data":
            app.note_network_success()

    except Exception as ex:
        app.log_exception(ex, "Error updating zone {}".format(zone.tz_abbr))
        _zone_failed(zone)
        app.note_network_failure(isinstance(ex, MemoryError))


# Retry soon, backing off after a few failures so a dead upstream isn't hammered.
def _zone_failed(zone: ZoneInfo):
    zone.failures += 1
    zone.next_check_utc_s = _now_s() + (5 if zone.failures < 3 else 60)
    zone.valid_until_utc_s = zone.next_check_utc_s


# The zone's face rolled forward from its last data, for when device-api can't
# be reached: sunrise/sunset move a day at a time (tomorrow's are within a
# couple of minutes of today's), and a DST change that happened since the last
# refresh is applied here (ds/de are the DST period's start/end; savings are
# assumed to be the usual hour). Valid until the next of those, but no later
# than when device-api is tried again.
def _extrapolate(zone: ZoneInfo):
    DAY_S = 24 * 60 * 60
    now_s = _now_s()
    last_vu = zone.valid_until_utc_s
    offset_s = zone.utc_offset_sec
    if last_vu <= zone.dst_start_utc_s <= now_s:
        offset_s += 60 * 60
    if last_vu <= zone.dst_end_utc_s <= now_s:
        offset_s -= 60 * 60

    sunrise = zone.sunrise_utc_s
    while sunrise <= now_s:
        sunrise += DAY_S
    sunset = zone.sunset_utc_s
    while sunset <= now_s:
        sunset += DAY_S

    valid_until = min(sunrise, sunset)
    if "device_api_url" in app.secrets:
        valid_until = min(valid_until, max(app.device_api_skip_until_utc_s, now_s + 60))
    for t in (zone.dst_start_utc_s, zone.dst_end_utc_s):
        if t > now_s:
            valid_until = min(valid_until, t)

    return {"o": offset_s, "ds": zone.dst_start_utc_s, "de": zone.dst_end_utc_s,
            "sr": sunrise, "ss": sunset, "vu": valid_until}


# The zone's face from timeapi.io/sunrisesunset.io (see zone_upstream.py), which
# is only imported for the call so its compile cost isn't paid otherwise.
def _upstream_face(zone: ZoneInfo):
    http = _get_http_client()
    pool = _get_ntp_socketpool()
    tls_mode = app.network._wifi.esp.TLS_MODE

    def get(url):
        status, body, _, _ = http.http_get(pool, url, (), tls_mode)
        if status != 200:
            raise OSError("HTTP {} from {}".format(status, url))
        return body

    gc.collect()
    app.log("upstream fallback for {}, free mem {} bytes".format(zone.tz_abbr, gc.mem_free()))
    try:
        import zone_upstream
        return zone_upstream.get_face(get, zone.latitude, zone.longitude, _now_s())
    finally:
        # Also evicts a half-imported module after a MemoryError (see
        # _get_http_client()), so the next attempt gets a clean import.
        sys.modules.pop("zone_upstream", None)
        zone_upstream = None
        gc.collect()
