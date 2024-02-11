import time
import util_time

from appconfig import appconfig


def CtoF(value):
    return round((value * 9 / 5) + 32, 1)


def fix_color(color):
    KEY_RBG = 'rbg'

    result = color

    if (KEY_RBG in appconfig) and appconfig["rbg"]:
        # Get the color components.
        r = color & 0xFF0000
        g = color & 0x00FF00
        b = color & 0x0000FF
        # Reconstitute with g and b swapped.
        result = r + (g >> 8) + (b << 8)
         
    return result


def log(message):
    print("{time}: {msg}".format(time=util_time.format_time(time.localtime()), msg=message))


def HexArrayToString(address):
    s = ""
    for i in address:
        if len(s) > 0:
            s += ":"
        s += "{:02X}".format(i)

    return s

