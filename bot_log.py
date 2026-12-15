from datetime import datetime
import os
import shutil
import sys
import threading

GREEN = "\033[92m"
RED = "\033[91m"
PURPLE = "\033[95m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
RESET = "\033[0m"

_LOCK = threading.RLock()
_FOOTER = "── ⋆ Sadekul Islam ⋆ ──"


def stamp():
    return datetime.now().strftime("%H:%M:%S")


def _footer():
    if not sys.stdout.isatty():
        return
    size = shutil.get_terminal_size((80, 24))
    width = size.columns
    text = _FOOTER
    pad = max(0, (width - len(text)) // 2)
    left = text[:len(text)//2]
    right = text[len(text)//2:]
    colored = (
        GREEN + left + RED + right + RESET
    )
    sys.stdout.write(
        "\033[s"
        f"\033[{size.lines};1H"
        "\033[2K"
        + (" " * pad) + colored +
        "\033[u"
    )
    sys.stdout.flush()


def _print(color, message):
    with _LOCK:
        print(f"{color}{message}{RESET}", flush=True)
        _footer()


def order(symbol, side, price, qty=None):
    side = str(side).upper()
    color = GREEN if side == "BUY" else RED
    _print(
        color,
        f"◻️ {stamp()} ➖➖ {symbol} (Open) ➖➖ {side} ➖➖ {price}"
    )


def position(symbol, side, price):
    _print(
        YELLOW,
        f"◻️ {stamp()} ➖➖ {symbol} (Position) ➖➖ {side} ➖➖ {price}"
    )


def close(symbol, side, price, qty=None):
    _print(
        BLUE,
        f"◻️ {stamp()} ➖➖ {symbol} (Close) ➖➖ {str(side).upper()} ➖➖ {price}"
    )


def error(symbol, message):
    message = " ".join(str(message).replace("\n", " ").split())
    if len(message) > 180:
        message = message[:177] + "..."
    _print(
        PURPLE,
        f"◻️ {stamp()} ➖➖ {symbol} ➖➖ {message}"
    )


def status(*args, **kwargs):
    _footer()
