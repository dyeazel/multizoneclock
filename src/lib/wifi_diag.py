# SPDX-FileCopyrightText: 2023 Dean A Yeazel
#
# SPDX-License-Identifier: MIT

# Wi-Fi diagnostics: what the board could see when it couldn't connect, and
# which access point it joined when it did. Kept out of big_board_app.py (whose
# compile cost is already ~25 KB) and imported only around a connect attempt.
#
# A board that never gets online (e.g. the attic clock on the third floor)
# resets every NETWORK_STALL_RELOAD_S, losing RAM - so the latest failure is
# also saved in NVM and sent to the device log after the next good connect.

import microcontroller

# NVM bytes 16.. (code.py uses 0-1): magic, reset count, length, text.
_NVM_START = 16
_NVM_MAGIC = 0xD1
_NVM_TEXT_MAX = 200

# The last scan's results for our network, strongest first:
# [(rssi, channel, bssid_tail)], plus how many other networks were seen.
last_seen = []
last_others = 0


# NINA 1.x reports BSSIDs byte-reversed (seen on the kitchen clock, 1.7.7,
# against the same access points the attic clock's 3.3.0 lists).
_reversed = None


def _tail(bssid, esp):
    global _reversed
    if _reversed is None:
        fw = esp.firmware_version  # bytes up to CircuitPython 8, str from 9
        if not isinstance(fw, str):
            fw = bytes(fw).decode("utf-8", "replace")
        _reversed = fw.startswith("1.")
    b = bytes(bssid)
    # The last three bytes of the MAC (CircuitPython has no [::-1] slices).
    tail = (b[2], b[1], b[0]) if _reversed else (b[3], b[4], b[5])
    return ":".join("{:02x}".format(x) for x in tail)


# Scans and keeps what it found of `ssid` in last_seen/last_others. Returns a
# one-line summary, e.g. "seen: -60 ch6 b4:29:00, -65 ch1 0c:c7:88; 12 other".
#
# esp32spi's scan_networks() returned dicts up to CircuitPython 8 and returns
# Network objects (.ssid/.rssi/.channel/.bssid) from 9; _field() reads either.
def _field(net, name, default=None):
    try:
        return net[name]
    except TypeError:
        return getattr(net, name, default)
    except KeyError:
        return default


def scan(esp, ssid):
    global last_seen, last_others
    seen = []
    others = 0
    for net in esp.scan_networks():
        name = _field(net, "ssid")
        if not isinstance(name, str):
            name = bytes(name).decode("utf-8", "replace")
        if name == ssid:
            seen.append((_field(net, "rssi"), _field(net, "channel", 0) or 0, _tail(_field(net, "bssid"), esp)))
        else:
            others += 1
    seen.sort(reverse=True)
    last_seen = seen
    last_others = others
    return summary()


def summary():
    if not last_seen:
        return "network not seen; {} other".format(last_others)
    return "seen: {}; {} other".format(
        ", ".join("{} ch{} {}".format(*ap) for ap in last_seen[:4]), last_others)


# Which access point the board joined, e.g. "joined b4:29:00 ch6 at -60 dBm".
def joined(esp):
    # esp32spi 9.x moved bssid/rssi onto esp.ap_info.
    info = getattr(esp, "ap_info", None)
    if info is None:
        info = esp
    tail = _tail(info.bssid, esp)
    channel = "?"
    for rssi, ch, t in last_seen:
        if t == tail:
            channel = ch
    return "joined {} ch{} at {} dBm".format(tail, channel, info.rssi)


def _nvm():
    nvm = microcontroller.nvm
    if nvm is None or len(nvm) < _NVM_START + 3 + _NVM_TEXT_MAX:
        return None
    return nvm


# Called just before a stall reset: keeps the reset count and the latest failure.
def save_for_reset(text):
    nvm = _nvm()
    if nvm is None:
        return
    resets = nvm[_NVM_START + 1] if nvm[_NVM_START] == _NVM_MAGIC else 0
    data = text.encode("utf-8")[:_NVM_TEXT_MAX]
    nvm[_NVM_START:_NVM_START + 3 + len(data)] = bytes((_NVM_MAGIC, min(resets + 1, 255), len(data))) + data


# Returns (and clears) what save_for_reset() kept, or None.
def take_saved():
    nvm = _nvm()
    if nvm is None or nvm[_NVM_START] != _NVM_MAGIC:
        return None
    resets = nvm[_NVM_START + 1]
    n = nvm[_NVM_START + 2]
    text = bytes(nvm[_NVM_START + 3:_NVM_START + 3 + n]).decode("utf-8", "replace")
    nvm[_NVM_START] = 0
    return "{} reset(s) with no network before this boot; last: {}".format(resets, text)


# What safemode.py recorded (bytes 224..: magic, in a row, total, length,
# reason), as a line for the device log, or None. Clears it.
def take_safe_mode():
    nvm = microcontroller.nvm
    if nvm is None or len(nvm) < 256 or nvm[224] != 0xB7:
        return None
    total = nvm[226]
    reason = bytes(nvm[228:228 + nvm[227]]).decode("utf-8", "replace")
    nvm[224] = 0
    return "restarted from safe mode {} time(s) since the last report; last reason: {}".format(total, reason)
