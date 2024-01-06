import time
import util_time


def CtoF(value):
    return round((value * 9 / 5) + 32, 1)


def log(message):
    print("{time}: {msg}".format(time=util_time.format_time(time.localtime()), msg=message))


def HexArrayToString(address):
    s = ""
    for i in address:
        if len(s) > 0:
            s += ":"
        s += "{:02X}".format(i)

    return s

