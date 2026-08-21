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
from zone_info import ZoneInfo
from mode_change import ModeChange
from appconfig import appconfig
from locations import locations
import util_time

import big_board_app as app


# Minimal raw-socket HTTP GET, used in place of network.fetch_data() for the
# config/zone JSON fetches below. adafruit_requests' call chain (get -> request ->
# Response.__init__ -> _parse_headers -> _readto -> _recv_into -> socket layers)
# nests deep enough to hit this board's fixed-size pystack limit ("pystack
# exhausted"), and CIRCUITPY_PYSTACK_SIZE in settings.toml isn't honored on this
# CircuitPython 8.0.3 build. This bypasses that whole chain with ~3 levels of
# nesting instead. Opens a fresh socket per call (no session/connection reuse),
# which also sidesteps the adafruit_requests#55 socket-desync bug found earlier -
# that bug was about corrupted state carrying over into the NEXT unrelated
# request on a *reused* socket; a fresh socket every time can't carry that over.
def _http_get_json(url):
    # This board's heap is persistently tight; collect right before the fetch so
    # the read has as much contiguous room as possible.
    gc.collect()

    if not url.startswith("http://"):
        raise ValueError("Only http:// URLs are supported (no TLS): {}".format(url))

    rest = url[len("http://"):]
    slash_idx = rest.find("/")
    host_port, path = (rest, "/") if slash_idx == -1 else (rest[:slash_idx], rest[slash_idx:])
    if ":" in host_port:
        host, port = host_port.split(":", 1)
        port = int(port)
    else:
        host, port = host_port, 80

    pool = _get_ntp_socketpool()  # generic pool, already wraps the esp32 interface
    sockaddr = pool.getaddrinfo(host, port)[0][4]

    # `with` (not a plain try/finally) matters here: Socket.__exit__ waits for the
    # socket to actually reach SOCKET_CLOSED before returning, not just sending the
    # close command - without that wait, back-to-back calls (read_zone() runs this
    # in a loop over multiple zones) could race the ESP32's limited socket slots.
    with pool.socket(pool.AF_INET, pool.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(sockaddr)
        request = "GET {} HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n".format(path, host)
        sock.send(request.encode("utf-8"))

        reader = _BufferedReader(sock)
        headers_lower = reader.read_until(b"\r\n\r\n").decode("utf-8").lower()

        content_length = None
        chunked = "transfer-encoding: chunked" in headers_lower
        for line in headers_lower.split("\r\n"):
            if line.startswith("content-length:"):
                content_length = int(line.split(":", 1)[1].strip())

        if chunked:
            body = _read_chunked(reader)
        elif content_length is not None:
            body = reader.read_exact(content_length)
        else:
            body = reader.read_until_closed()

    return body.decode("utf-8")


class _BufferedReader:
    # Reads in chunks and scans the accumulated buffer for delimiters, rather than
    # one recv_into() call per byte - byte-at-a-time meant hundreds of individual
    # SPI command round-trips to the ESP32 co-processor for one response, which
    # was both slow and appeared to cause spurious ETIMEDOUT on this hardware.
    #
    # Buffers as a list of small pieces, coalescing only when read_until()/
    # read_exact() actually need to inspect the data, rather than doing
    # `self._buf += new_data` on every single _fill() - that reallocates and
    # copies the *entire* buffer accumulated so far on every fill (CircuitPython
    # bytearrays don't over-allocate spare capacity like CPython's do), which on
    # a several-fill response was generating enough small growing-copy garbage
    # to fragment the heap - by the 4th/5th zone fetch in one pass, MemoryError
    # started hitting even 300-byte allocations despite several KB reported
    # free by gc.mem_free() (fragmentation, not exhaustion - CircuitPython's
    # gc.collect() reclaims garbage but never compacts/moves memory).
    def __init__(self, sock, chunk_size=128):
        self._sock = sock
        self._recv_buf = bytearray(chunk_size)  # reused scratch, not reallocated per fill
        self._pieces = []
        self._pieces_len = 0

    def _fill(self):
        n = self._sock.recv_into(self._recv_buf)
        if n > 0:
            self._pieces.append(bytes(self._recv_buf[:n]))
            self._pieces_len += n
        return n

    def _coalesce(self):
        if len(self._pieces) > 1:
            self._pieces = [b"".join(self._pieces)]
        return self._pieces[0] if self._pieces else b""

    def _consume(self, buf, n):
        remainder = buf[n:]
        self._pieces = [remainder] if remainder else []
        self._pieces_len = len(remainder)

    def read_until(self, delimiter):
        while True:
            buf = self._coalesce()
            idx = buf.find(delimiter)
            if idx != -1:
                end = idx + len(delimiter)
                result = buf[:end]
                self._consume(buf, end)
                return result
            self._fill()

    def read_exact(self, n):
        while self._pieces_len < n:
            self._fill()
        buf = self._coalesce()
        result = buf[:n]
        self._consume(buf, n)
        return result

    def read_until_closed(self):
        try:
            while self._fill() > 0:
                pass
        except OSError:
            pass
        result = self._coalesce()
        self._pieces = []
        self._pieces_len = 0
        return result


def _read_chunked(reader):
    # Collected as a list and joined once at the end, rather than `result +=
    # chunk` in the loop - on this heap, repeatedly reallocating/copying a
    # growing buffer for every chunk is exactly the kind of compounding cost
    # that was tipping a already-tight memory budget over the edge.
    chunks = []
    while True:
        # read_until includes the trailing delimiter itself - drop it, then do any
        # string work in decoded str land (str methods are fully supported, unlike
        # some bytearray/bytes methods on CircuitPython).
        raw_line = reader.read_until(b"\r\n")[:-2]
        size_str = raw_line.decode("utf-8").split(";")[0]
        size = int(size_str, 16)
        if size == 0:
            # The last-chunk line just consumed above ("0\r\n") already accounts for
            # one CRLF of the spec's "last-chunk CRLF, trailer-part, CRLF" tail. With
            # no trailer headers (this server sends none), only one more bare CRLF
            # remains on the wire - waiting for "\r\n\r\n" here blocked forever (the
            # server closes the socket after sending just the "\r\n"), which is what
            # was causing the ETIMEDOUT on nearly every fetch.
            reader.read_until(b"\r\n")
            break
        chunks.append(reader.read_exact(size))
        reader.read_until(b"\r\n")  # chunk's trailing CRLF
        gc.collect()
    return b"".join(chunks)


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
        _get_config_impl()
        if app.network.is_connected:
            # _get_config_impl() is a no-op (no exception, nothing fetched) when
            # we're not connected, so only count this as a success if we are.
            app.note_network_success()
    except Exception as ex:
        app.log_exception(ex, "Error in get_config. Will retry")
        app.next_config_read_utc_s = time.mktime(time.localtime()) + 5
        app.note_network_failure()


def _get_config_impl():
    KEY_ENDPOINT = "config_endpoint"
    KEY_FEED = "config_feed"
    KEY_LOCAL_LABEL = 'local_label'
    KEY_NITELITE = 'niteliteFrom'
    KEY_RTC = 'dateTimeUtc'

    feed_valid: bool = False
    feed: str = ""
    response = None
    response_str: str

    if app.ensure_connected():
        app.log("getting config")
        app.set_status("cfg")
        start_time = time.monotonic()

        if KEY_LOCAL_LABEL in appconfig:
            app.local_label = appconfig[KEY_LOCAL_LABEL]
        else:
            app.local_label = 'LCL'

        if KEY_ENDPOINT in app.secrets:
            app.log("getting {}".format(app.secrets[KEY_ENDPOINT]))

            try:
                response_str = _http_get_json(app.secrets[KEY_ENDPOINT])
                gc.collect()

                app.log("got response")
                app.log("JSON response {} bytes".format(len(response_str)))

                response = json.loads(response_str)

                # NOTE: This will be zero if the service returns URLs for clock faces.
                app.next_config_read_utc_s = util_time.parse_datetime(response['validUntilUtc'])
                if app.next_config_read_utc_s == 0:
                    app.log("WARNING: Next config read == 0")

                app.config_read = True
                feed_valid = True
            except ValueError as ex:
                app.log_exception(ex, "ValueError in get_config. Will retry")

                if app.config_read:
                    app.next_config_read_utc_s = time.mktime(time.localtime()) + 30
                else:
                    app.next_config_read_utc_s = time.mktime(time.localtime()) + 5
            except Exception as ex:
                app.log_exception(ex, "An error occured in get_config. Will retry")

                if app.config_read:
                    app.next_config_read_utc_s = time.mktime(time.localtime()) + 30
                else:
                    app.next_config_read_utc_s = time.mktime(time.localtime()) + 5
        else:
            # Get the most recent item from the feed.
            if KEY_FEED in appconfig:
                feed = appconfig[KEY_FEED]
                feed_valid = True
            elif KEY_FEED in app.secrets:
                feed = app.secrets[KEY_FEED]
                feed_valid = True

            if feed_valid:
                app.log("getting feed {}".format(feed))

                response_str = app.network.get_io_feed(feed)
                app.log("response in {sec}".format(sec=time.monotonic() - start_time))

                last_update = util_time.parse_datetime(response_str["updated_at"])
                now_utc_s = time.mktime(time.localtime())
                age_days = (now_utc_s - last_update) / 60 / 60 / 24
                if (age_days > 5):
                    # The API expires data after seven days.
                    app.log("re-uploading feed {feed}".format(feed=feed))
                else:
                    app.log("feed {feed} is {d} days old".format(feed=feed, d=age_days))

                response = json.loads(response_str['last_value'])

        if feed_valid and (response != None):
            if KEY_RTC in response:
                utc_s = util_time.parse_datetime(response[KEY_RTC])
                app.log("setting RTC from config {} -> {}".format(response[KEY_RTC], utc_s))
                set_rtc(time.localtime(utc_s))

            if app.next_config_read_utc_s == 0:
                app.next_config_read_utc_s = app.next_rtc_update_utc_s

            if KEY_NITELITE in response:
                app.nite_lite_on_str = response[KEY_NITELITE]
                app.nite_lite_off_str = response['niteliteTo']

            if (response['faces'] != None) and (len(response['faces']) > 0):
                read_faces(response['faces'])

                zone = app.zone_info[0]
                zone.tz_abbr = app.local_label

                if KEY_NITELITE in response:
                    set_nitelite(zone.utc_offset_sec)

            elif (response['faceUrls'] != None) and (len(response['faceUrls']) > 0):
                read_urls(response['faceUrls'])

                if len(app.zone_info) > 0:
                    zone = app.zone_info[0]
                    if zone.is_valid():
                        set_nitelite(zone.utc_offset_sec)

        elif len(app.zone_info) == 0:
            load_locations(locations)


def set_nitelite(utc_offset_s: int):
    local_time = util_time.add_seconds(time.localtime(), utc_offset_s)
    app.nite_lite_on_time = util_time.merge(local_time, util_time.parse_time(app.nite_lite_on_str) - utc_offset_s)
    app.nite_lite_off_time = util_time.merge(local_time, util_time.parse_time(app.nite_lite_off_str) - utc_offset_s)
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


def read_faces(faces):
    KEY_ID = 'id'

    for idx in range(len(faces)):
        face = faces[idx]

        if idx < len(app.zone_info):
            zone = app.zone_info[idx]
            if zone.id != face[KEY_ID]:
                app.log("Replacing zone {} with {}".format(zone.id, face[KEY_ID]))
                zone = ZoneInfo(None)
                app.zone_info[idx] = zone
            else:
                app.log("Zone OK {}".format(face[KEY_ID]))
        else:
            app.log("Adding zone {}".format(face[KEY_ID]))
            zone = ZoneInfo(None)
            app.zone_info.append(zone)

        update_zone(zone, face)


def read_urls(urls):
    for idx in range(len(urls)):
        url = urls[idx]

        if idx < len(app.zone_info):
            zone = app.zone_info[idx]
            if (zone.url != url) or (zone.valid_until_utc_s == 0):
                app.log("Replacing zone {} with {}".format(zone.url, url))
                zone = ZoneInfo(None)
                app.zone_info[idx] = zone
            else:
                app.log("Zone OK {}".format(url))
                utc_offset_sec = app.zone_info[0].utc_offset_sec
                app.log("...will update at {} + {} -> {}".format(zone.valid_until_utc_s, utc_offset_sec, zone.valid_until_utc_s + utc_offset_sec))
                app.log("...will update at {}".format(util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), utc_offset_sec)))
        else:
            app.log("Adding zone {}".format(url))
            zone = ZoneInfo(None)
            app.zone_info.append(zone)

        zone.url = url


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
        from adafruit_esp32spi_socketpool import SocketPool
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

            app.apply_synced_time(utc_s)
            app.set_next_rtc()

            if len(app.zone_info) > 0:
                utc_offset_sec = app.zone_info[0].utc_offset_sec

            app.log("lag: {lag}, drift: {drift} ppm, next clock update at {nextcheck}".format(lag=lag, drift=app.drift_ppm, nextcheck=util_time.isoformat_utc(time.localtime(app.next_rtc_update_utc_s), utc_offset_sec)))

            result = True
            app.note_network_success()

        except ValueError as ex:
            app.log_exception(ex, "ValueError occurred updating RTC")
            app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            app.note_network_failure()
        except Exception as ex:
            app.log_exception(ex, "Error occurred updating RTC")
            app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
            app.note_network_failure()
    else:
        app.next_rtc_update_utc_s = time.mktime(time.localtime()) + 5
        app.note_network_failure()

    return result


# zone      The zone to update
# face      The dictionary from the API call
def update_zone(zone: ZoneInfo, face):
    zone.id = face['id']

    zone.utc_offset_sec = face['utcOffsetS']
    zone.tz_abbr = face['loc_name']

    if face['sunriseUtc'] == '0001-01-01T00:00:00':
        app.log("BAD DATA: ".format(json.dumps(face)))

        zone.next_check_utc_s = time.mktime(time.localtime()) + 5
        zone.valid_until_utc_s = zone.next_check_utc_s
    else:
        zone.sunrise_utc_s = util_time.parse_datetime(face['sunriseUtc'])
        zone.sunset_utc_s = util_time.parse_datetime(face['sunsetUtc'])
        zone.dst_start_utc_s = face['dstStart']
        zone.dst_end_utc_s = face['dstEnd']
        zone.next_check_utc_s = util_time.parse_datetime(face['validUntilUtc'])
        zone.valid_until_utc_s = util_time.parse_datetime(face['validUntilUtc'])

    app.log("Zone {} will update at {} ({})".format(zone.id,
                                                util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), zone.utc_offset_sec),
                                                util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), app.zone_info[0].utc_offset_sec)))


# zone  The zone to update. Should have a valid url.
def read_zone(zone: ZoneInfo, is_primary):
    response_str: str

    if (zone.url != None) and (zone.url != ""):
        if app.ensure_connected():
            try:
                app.log(f"Reading {zone.url}")
                response_str = _http_get_json(zone.url)
                gc.collect()

                app.log("got response")
                app.log(f"JSON response {len(response_str)} bytes")

                face = json.loads(response_str)
                update_zone(zone, face)

                if is_primary:
                    set_nitelite(zone.utc_offset_sec)

                app.note_network_success()

            except Exception as ex:
                app.log_exception(ex, "Error occurred updating from {}".format(zone.url))

                zone.next_check_utc_s = time.mktime(time.localtime()) + 5
                zone.valid_until_utc_s = zone.next_check_utc_s
                app.note_network_failure()
        else:
            zone.next_check_utc_s = time.mktime(time.localtime()) + 5
            zone.valid_until_utc_s = zone.next_check_utc_s

            utc_offset_sec = app.zone_info[0].utc_offset_sec
            app.log("Zone {} will update at {}".format(zone.id, util_time.isoformat_utc(time.localtime(zone.valid_until_utc_s), utc_offset_sec)))
            app.note_network_failure()
