"""A read-only view of one hc terminal, drawn with pyte.

`hc attach --observe` (which never types or resizes) runs in a pty we own;
its output is fed to a pyte screen of the terminal's own size and drawn with
its colors. We show the bottom-left part that fits.

pyte does not know some sequences that Claude Code and Codex send (the kitty
keyboard protocol, DECRQM queries) and would print their tails as text, so
they are removed before feeding.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import signal
import struct
import termios
from typing import Any

import pyte
from rich.style import Style
from rich.text import Text
from textual.widget import Widget

# CSI = / < / > / ? ... u (kitty keyboard protocol) and CSI ? ... $ p (DECRQM).
_UNKNOWN = re.compile(rb"\x1b\[[=<>?][0-9;]*u|\x1b\[\??[0-9;]*\$p")
# An escape sequence cut off at the end of a read, kept for the next one.
_PARTIAL = re.compile(rb"\x1b(\[[0-9;=<>?$]*)?$")
PAINT_INTERVAL = 1 / 30

_NAMED = {"brown": "yellow"}


def _color(value: str) -> str | None:
    if value == "default":
        return None
    if re.fullmatch(r"[0-9a-fA-F]{6}", value):
        return f"#{value}"
    if value.startswith("bright"):
        base = value[len("bright"):]
        return f"bright_{_NAMED.get(base, base)}"
    return _NAMED.get(value, value)


_style_cache: dict[tuple, Style] = {}


def char_style(ch: Any) -> Style:
    key = (ch.fg, ch.bg, ch.bold, ch.italics, ch.underscore, ch.strikethrough, ch.reverse)
    style = _style_cache.get(key)
    if style is None:
        style = Style(
            color=_color(ch.fg), bgcolor=_color(ch.bg), bold=ch.bold or None,
            italic=ch.italics or None, underline=ch.underscore or None,
            strike=ch.strikethrough or None, reverse=ch.reverse or None,
        )
        _style_cache[key] = style
    return style


def screen_text(screen: pyte.Screen, top: int, height: int, width: int) -> Text:
    """Rows top..top+height, columns 0..width, with their styles."""
    out = Text(no_wrap=True, overflow="crop", end="")
    for y in range(top, min(top + height, screen.lines)):
        if y > top:
            out.append("\n")
        row = screen.buffer[y]
        run, run_style = [], None
        for x in range(min(width, screen.columns)):
            ch = row[x]
            if ch.data == "":
                continue  # the second cell of a wide character
            style = char_style(ch)
            if style is not run_style and run:
                out.append("".join(run), run_style)
                run = []
            run_style = style
            run.append(ch.data)
        if run:
            out.append("".join(run), run_style)
    return out


def _signal(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Signal the attach and anything it started. macOS refuses killpg with
    EPERM while the group is being torn down; then signal it alone."""
    try:
        os.killpg(proc.pid, sig)
        return
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.send_signal(sig)
    except ProcessLookupError:
        pass


class TermView(Widget):
    """Watches an hc terminal through `hc attach --observe`, or shows a text."""

    def __init__(self, hc: str = "hc", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.hc = hc
        self.address: str | None = None
        self.mode: str | None = None  # observe | None (a fixed text)
        self.screen_: pyte.Screen | None = None
        self._stream: pyte.ByteStream | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._master: int | None = None
        self._carry = b""
        self._text: Text = Text()
        self._paint_pending = False
        # One switch at a time: a start cut short could leave an attach behind.
        self._lock = asyncio.Lock()

    # ---- process ---------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def observe(self, address: str, cols: int, rows: int) -> None:
        async with self._lock:
            await self._observe(address, cols, rows)

    async def _observe(self, address: str, cols: int, rows: int) -> None:
        await self._stop()
        self.address, self.mode = address, "observe"
        self.screen_ = pyte.Screen(cols, rows)
        self._stream = pyte.ByteStream(self.screen_)
        self._carry = b""
        master, slave = os.openpty()
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self.hc, "attach", "--observe", address,
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            )
        except OSError as e:
            os.close(master)
            os.close(slave)
            self.show_text(Text(f"接続できませんでした: {e}", style="grey50"))
            return
        os.close(slave)
        self._master = master
        os.set_blocking(master, False)
        asyncio.get_running_loop().add_reader(master, self._on_readable)
        self.run_worker(self._watch(self._proc), group="termview")
        self.refresh()

    async def _watch(self, proc: asyncio.subprocess.Process) -> None:
        await proc.wait()
        if proc is self._proc:
            self._close_master()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        proc, self._proc = self._proc, None
        self._close_master()
        if proc is not None and proc.returncode is None:
            _signal(proc, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()

    def _close_master(self) -> None:
        if self._master is not None:
            try:
                asyncio.get_running_loop().remove_reader(self._master)
            except RuntimeError:
                pass
            os.close(self._master)
            self._master = None

    def _on_readable(self) -> None:
        try:
            data = os.read(self._master, 65536) if self._master is not None else b""
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            self._close_master()
            return
        data = self._carry + data
        tail = data[-32:]
        partial = _PARTIAL.search(tail)
        cut = len(data) - len(tail) + partial.start() if partial else len(data)
        data, self._carry = data[:cut], data[cut:]
        if self._stream is not None:
            self._stream.feed(_UNKNOWN.sub(b"", data))
        if not self._paint_pending:
            self._paint_pending = True
            self.set_timer(PAINT_INTERVAL, self._paint)

    def _paint(self) -> None:
        self._paint_pending = False
        self.refresh()

    # ---- display ---------------------------------------------------------

    def show_text(self, text: Text) -> None:
        """Show a fixed text (and stop showing a terminal)."""
        self.mode = None
        self.screen_ = None
        self._text = text
        self.refresh()

    def visible_top(self, height: int) -> int:
        """The bottom that fits, ending at the last line written."""
        screen = self.screen_
        if screen is None or screen.lines <= height:
            return 0
        last = screen.cursor.y
        for y in range(screen.lines - 1, -1, -1):
            if any(ch.data.strip() for ch in screen.buffer[y].values()):
                last = max(last, y)
                break
        return max(0, min(last - height + 1, screen.lines - height))

    def render(self) -> Text:
        screen = self.screen_
        if screen is None:
            return self._text
        size = self.content_size
        return screen_text(screen, self.visible_top(size.height), size.height, size.width)

    async def on_unmount(self) -> None:
        await self.stop()
