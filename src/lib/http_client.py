# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Split out of network_sync.py to keep ITS compile cost down - network_sync.py
# is itself already split out of big_board_app.py for the same reason (see its
# own top-of-file comment: CircuitPython compiles a whole module's bytecode
# before executing any of it, so a big module costs peak memory just to
# import, even for code that hasn't run yet). This is a sizeable, self-
# contained chunk - a hand-rolled buffered HTTP/1.1 GET client - and its
# growth this session (DNS caching, the buffered-reader rewrite) was enough on
# its own to push `import network_sync` over the edge into MemoryError. Moving
# it here means this file's compile cost is paid only when a fetch is about to
# actually happen (see network_sync.py's lazy `_get_http_client()`), not as
# part of every network_sync import.

import gc

# Every fetch this session hits the same one or two hosts (timeman.yeazel.net
# for config + all zones), but each http_get_json() call used to re-resolve
# it via pool.getaddrinfo() every time - one more round trip into the compiled
# (unreadable, can't fix directly) esp32spi_socketpool library per fetch, and
# a plausible contributor to the heap fragmentation that's been causing
# MemoryError on the last zone or two of a read_zone() pass. Cache it instead;
# http_get_json() drops a stale entry and re-resolves if connect() ever fails.
_dns_cache = {}


def _resolve(pool, host, port):
    key = (host, port)
    if key not in _dns_cache:
        _dns_cache[key] = pool.getaddrinfo(host, port)[0][4]
    return _dns_cache[key]


# Minimal raw-socket HTTP GET, used in place of network.fetch_data() for the
# config/zone JSON fetches in network_sync.py. adafruit_requests' call chain
# (get -> request -> Response.__init__ -> _parse_headers -> _readto ->
# _recv_into -> socket layers) nests deep enough to hit this board's
# fixed-size pystack limit ("pystack exhausted"), and CIRCUITPY_PYSTACK_SIZE
# in settings.toml isn't honored on this CircuitPython 8.0.3 build. This
# bypasses that whole chain with ~3 levels of nesting instead. Opens a fresh
# socket per call (no session/connection reuse), which also sidesteps the
# adafruit_requests#55 socket-desync bug found earlier - that bug was about
# corrupted state carrying over into the NEXT unrelated request on a *reused*
# socket; a fresh socket every time can't carry that over.
#
# pool is the caller's already-built SocketPool (network_sync.py's
# _get_ntp_socketpool(), reusing the existing ESP32 connection) - passed in
# rather than imported, so this module has no dependency on network_sync.py.
#
# https:// URLs need tls_mode (the ESP32's esp.TLS_MODE): the ESP32 co-processor
# then does the whole TLS handshake and certificate check itself, so TLS costs
# no heap or pystack on this side. It resolves the host name itself too, so the
# DNS cache isn't used for those. NINA firmware before 1.7 can't verify Let's
# Encrypt certificates (no ISRG Root X1): update the ESP32 if connect() fails.
#
# headers: extra request header lines, e.g. ("X-Device-Key: ...",).
# on_line: for a 200 reply, called with each line of the body (str, without its
#          "\n") as it's read, and the body comes back empty - the whole reply
#          is never held at once. Used for device-api's text replies.
# method/body: e.g. "POST" and a str body (sent with its Content-Length).
# Returns (status, body, etag, retry_after_s). The caller decides what a
# non-2xx status means; a 304 has an empty body.
def http_get(pool, url, headers=(), tls_mode=None, on_line=None, method="GET", body=None):
    # This board's heap is persistently tight; collect right before the fetch so
    # the read has as much contiguous room as possible.
    gc.collect()

    if url.startswith("https://"):
        if tls_mode is None:
            raise ValueError("https:// needs tls_mode: {}".format(url))
        rest = url[len("https://"):]
        default_port = 443
    elif url.startswith("http://"):
        rest = url[len("http://"):]
        default_port = 80
        tls_mode = None
    else:
        raise ValueError("Only http:// and https:// URLs are supported: {}".format(url))

    slash_idx = rest.find("/")
    host_port, path = (rest, "/") if slash_idx == -1 else (rest[:slash_idx], rest[slash_idx:])
    if ":" in host_port:
        host, port = host_port.split(":", 1)
        port = int(port)
    else:
        host, port = host_port, default_port

    # `with` (not a plain try/finally) matters here: Socket.__exit__ waits for the
    # socket to actually reach SOCKET_CLOSED before returning, not just sending the
    # close command - without that wait, back-to-back calls (read_zone() runs this
    # in a loop over multiple zones) could race the ESP32's limited socket slots.
    with pool.socket(pool.AF_INET, pool.SOCK_STREAM) as sock:
        sock.settimeout(10)
        if tls_mode is not None:
            sock.connect((host, port), tls_mode)
        else:
            sockaddr = _resolve(pool, host, port)
            try:
                sock.connect(sockaddr)
            except OSError:
                # Cached sockaddr might be stale (e.g. the DNS record changed) -
                # drop it so the next call re-resolves instead of retrying the
                # same bad address forever.
                _dns_cache.pop((host, port), None)
                raise
        request = "{} {} HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n".format(method, path, host)
        for line in headers:
            request += line + "\r\n"
        if body is not None:
            body = body.encode("utf-8")
            request += "Content-Length: {}\r\n".format(len(body))
        sock.send((request + "\r\n").encode("utf-8"))
        request = None
        if body is not None:
            sock.send(body)

        reader = _BufferedReader(sock)
        status = int(reader.read_until(b"\r\n").decode("utf-8").split(" ", 2)[1])

        # One header line at a time rather than the whole header block at
        # once: the block is a few hundred bytes, and holding it plus its
        # decoded copy plus the split list was more than this heap could spare.
        content_length = None
        chunked = False
        etag = None
        retry_after = None
        while True:
            line = reader.read_until(b"\r\n")
            if line == b"\r\n":
                break
            line = line[:-2].decode("utf-8")
            colon = line.find(":")
            if colon == -1:
                continue
            name = line[:colon].lower()
            value = line[colon + 1:].strip()
            if name == "content-length":
                content_length = int(value)
            elif name == "transfer-encoding":
                chunked = "chunked" in value.lower()
            elif name == "etag":
                etag = value
            elif name == "retry-after":
                try:
                    retry_after = int(value)
                except ValueError:
                    pass
        line = None

        if status == 304 or status == 204:
            body = b""
        elif on_line is not None and status == 200 and not chunked and content_length is not None:
            remaining = content_length
            while remaining > 0:
                line = reader.read_until(b"\n")
                remaining -= len(line)
                on_line(line[:-1].decode("utf-8"))
                line = None
            body = b""
        elif chunked:
            body = _read_chunked(reader)
        elif content_length is not None:
            body = reader.read_exact(content_length) if content_length > 0 else b""
        else:
            body = reader.read_until_closed()

    return status, body.decode("utf-8"), etag, retry_after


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
        if len(buf) == n:
            # Common case for chunk-body reads: what's buffered is exactly
            # what was asked for. Skip the redundant buf[:n] copy - on a
            # heap this fragmentation-sensitive, two allocations of the same
            # size back-to-back is exactly the kind of avoidable churn that's
            # been causing MemoryError here.
            self._pieces = []
            self._pieces_len = 0
            return buf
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
