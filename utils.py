
"""Shared utilities for the marker app."""

from __future__ import annotations


def format_time(t: float) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:06.3f}"
    return f"{m:02d}:{s:06.3f}"


def safe_addstr(stdscr, y: int, x: int, text: str) -> None:
    """Write to curses screen safely.

    Avoids _curses.error when:
    - writing past screen width/height
    - terminal can't render certain unicode

    Strategy:
    - clamp y
    - replace fancy unicode with ASCII fallbacks
    - truncate to available width
    - ignore any remaining curses.error
    """
    import curses

    if y < 0 or y >= curses.LINES:
        return

    text = text.replace("→", "->")

    try:
        width = curses.COLS
    except Exception:
        width = 80

    if width <= 1:
        return

    avail = max(0, width - x - 1)
    if avail <= 0:
        return

    text = text[:avail]

    try:
        stdscr.addnstr(y, x, text, avail)
    except Exception:
        try:
            stdscr.addstr(y, x, text)
        except Exception:
            pass
