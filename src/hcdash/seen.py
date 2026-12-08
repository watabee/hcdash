"""Which agent replies the user has seen, so new ones can be marked unread.

hc has no notion of unread. A terminal is unread when its agent stopped in
done, blocked or error and the user has not opened it from hcdash since:
we remember the turn and status word at the last attach or observe, and a
newer turn or another of those words makes it unread again.

Kept in a small JSON file so unread marks survive a restart. On the first
run (no file yet) everything already there counts as seen.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import model
from .model import Terminal

UNREAD_STATES = {"done", "blocked", "error"}


def default_path() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "hcdash", "seen.json")


def mark(t: Terminal) -> dict[str, Any]:
    """What we remember about a terminal when the user sees it."""
    return {
        "created_ms": t.get("created_ms"),
        "turn": t.get("turn"),
        "state": model.display_state(t),
    }


class Seen:
    def __init__(self, path: str | None = None) -> None:
        """path None: kept in memory only."""
        self.path = path
        self.entries: dict[str, dict[str, Any]] = {}
        self.fresh = True  # no earlier record: treat what is there as seen
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.entries = {k: v for k, v in data.items() if isinstance(v, dict)}
                    self.fresh = False
            except (OSError, ValueError):
                pass

    def is_unread(self, t: Terminal) -> bool:
        if model.display_state(t) not in UNREAD_STATES:
            return False
        entry = self.entries.get(t.get("address") or "")
        if entry is None:
            # Never seen. A terminal hc reused the address for is new too.
            return True
        if entry.get("created_ms") != t.get("created_ms"):
            return True
        return entry != mark(t)

    def see(self, t: Terminal) -> bool:
        """Mark it seen. True when that changed anything."""
        addr = t.get("address")
        if not addr or self.entries.get(addr) == mark(t):
            return False
        self.entries[addr] = mark(t)
        return True

    def baseline(self, terms: dict[str, Terminal]) -> None:
        """First run: everything already there counts as seen."""
        if self.fresh:
            for t in terms.values():
                self.see(t)
            self.fresh = False
            self.save()

    def prune(self, terms: dict[str, Terminal]) -> None:
        """Forget terminals hc no longer has (call with a full snapshot)."""
        gone = [a for a in self.entries if a not in terms]
        for a in gone:
            del self.entries[a]
        if gone:
            self.save()

    def save(self) -> None:
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.entries, f)
            os.replace(tmp, self.path)
        except OSError:
            pass  # unread marks are a convenience; never fail the dashboard
