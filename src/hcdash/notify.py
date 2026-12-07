"""Notification sounds for status changes."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from collections.abc import Callable

DEFAULT_SOUNDS = {
    "done": "/System/Library/Sounds/Glass.aiff",
    "blocked": "/System/Library/Sounds/Ping.aiff",
    "error": "/System/Library/Sounds/Basso.aiff",
}
PRIORITY = {"done": 0, "blocked": 1, "error": 2}


class Notifier:
    """Plays one sound per burst of alerts: within `window` seconds only a
    more urgent alert (error > blocked > done) plays again."""

    def __init__(
        self,
        muted: bool = False,
        window: float = 1.5,
        player: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.muted = muted
        self.window = window
        self.sounds = dict(DEFAULT_SOUNDS)
        self._player = player or _default_player()
        self._clock = clock
        self._last_at = float("-inf")
        self._last_priority = -1

    def alert(self, kind: str) -> bool:
        """Play the sound for `kind`; return whether it played."""
        if self.muted or kind not in self.sounds:
            return False
        now = self._clock()
        prio = PRIORITY.get(kind, 0)
        if now - self._last_at < self.window and prio <= self._last_priority:
            return False
        self._last_at = now
        self._last_priority = prio
        self._player(self.sounds[kind])
        return True


def _default_player() -> Callable[[str], None]:
    afplay = shutil.which("afplay")
    if afplay:
        def play(path: str) -> None:
            subprocess.Popen(
                [afplay, path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        return play

    def bell(_path: str) -> None:
        sys.__stdout__.write("\a")
        sys.__stdout__.flush()

    return bell
