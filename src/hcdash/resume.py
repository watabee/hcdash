"""Find the conversation a finished Claude Code or Codex terminal was having.

hc does not record an agent's session id, so we look in the agents' own
session stores for conversations started in the terminal's cwd while it ran:

- Claude Code: $CLAUDE_CONFIG_DIR (default ~/.claude)/projects/<cwd with
  every non-alphanumeric character as "-">/<session id>.jsonl
- Codex: $CODEX_HOME (default ~/.codex)/sessions/YYYY/MM/DD/rollout-*.jsonl,
  whose first line (session_meta) carries the id, cwd and start time.

Several terminals may run the same agent in the same cwd (an orchestrator
and its workers). A conversation belongs to the terminal of that kind and
cwd started most recently before it and still running when it began; among
the selected terminal's own, the latest wins (after /clear the conversation
continues in a new session). While two such terminals both run, a new
conversation goes to the later one: start times cannot tell them apart.
"""

from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .model import Terminal

# A conversation can start a little before hc records the terminal created.
SLACK_MS = 5_000
# Lines to read looking for a Claude transcript's first timestamp.
HEAD_LINES = 50


@dataclass
class Session:
    id: str
    cwd: str
    start_ms: int


def agent_kind(t: Terminal) -> str | None:
    """claude, codex, or None for anything else."""
    status = t.get("status")
    names = [
        status.get("app") if isinstance(status, dict) else None,
        t.get("agent"),
        os.path.basename((t.get("argv") or [""])[0]),
    ]
    for name in names:
        name = (name or "").lower()
        if "claude" in name:
            return "claude"
        if "codex" in name:
            return "codex"
    return None


def _ms(ts: str) -> int | None:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def claude_home() -> str:
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def codex_home() -> str:
    return os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")


def claude_sessions(cwd: str, home: str | None = None) -> list[Session]:
    folder = os.path.join(home or claude_home(), "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
    out = []
    for path in glob.glob(os.path.join(folder, "*.jsonl")):
        start = None
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for _, line in zip(range(HEAD_LINES), f):
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(o, dict) and o.get("timestamp"):
                        start = _ms(o["timestamp"])
                        break
        except OSError:
            continue
        if start is not None:
            sid = os.path.splitext(os.path.basename(path))[0]
            out.append(Session(sid, cwd, start))
    return out


def codex_sessions(cwd: str, since_ms: int, until_ms: int, home: str | None = None) -> list[Session]:
    root = os.path.join(home or codex_home(), "sessions")
    # Folders are named by local date; look one day either side.
    day = datetime.fromtimestamp(since_ms / 1000) - timedelta(days=1)
    last = datetime.fromtimestamp(until_ms / 1000) + timedelta(days=1)
    out = []
    while day.date() <= last.date():
        for path in glob.glob(os.path.join(root, f"{day:%Y}", f"{day:%m}", f"{day:%d}", "rollout-*.jsonl")):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    meta = json.loads(f.readline())
            except (OSError, ValueError):
                continue
            p = meta.get("payload") if isinstance(meta, dict) else None
            if not isinstance(p, dict) or meta.get("type") != "session_meta":
                continue
            source = p.get("source")
            if isinstance(source, dict) and "subagent" in source:
                continue  # Codex's own helpers, not the terminal's conversation
            start = _ms(p.get("timestamp") or meta.get("timestamp") or "")
            if p.get("id") and p.get("cwd") == cwd and start is not None:
                out.append(Session(p["id"], cwd, start))
        day += timedelta(days=1)
    return out


def find_session(t: Terminal, others: Iterable[Terminal], sessions: list[Session]) -> Session | None:
    """The latest of `sessions` that belongs to `t` (see the module doc)."""
    kind, cwd = agent_kind(t), t.get("cwd")
    created = t.get("created_ms") or 0
    end = t.get("finished_ms") or 2**62
    rivals = [
        (o.get("created_ms") or 0, o.get("finished_ms") or 2**62)
        for o in others
        if o.get("address") != t.get("address") and o.get("cwd") == cwd and agent_kind(o) == kind
    ]
    mine = []
    for s in sessions:
        if s.cwd != cwd or not created - SLACK_MS <= s.start_ms <= end:
            continue
        # Another terminal started after ours, before this conversation, and
        # still running when it began: the conversation is that one's.
        if any(created < r_start <= s.start_ms + SLACK_MS and s.start_ms <= r_end for r_start, r_end in rivals):
            continue
        mine.append(s)
    return max(mine, key=lambda s: s.start_ms, default=None)


def resume_command(t: Terminal, others: Iterable[Terminal]) -> tuple[str, bool] | None:
    """(command line to resume `t`, whether a session was found), or None
    when `t` is not a Claude Code or Codex terminal. Without a session the
    command opens the agent's own picker."""
    kind, cwd = agent_kind(t), t.get("cwd") or ""
    if kind is None:
        return None
    if kind == "claude":
        found = find_session(t, others, claude_sessions(cwd))
        return (f"claude --resume {found.id}", True) if found else ("claude --resume", False)
    since = t.get("created_ms") or 0
    until = t.get("finished_ms") or int(datetime.now().timestamp() * 1000)
    found = find_session(t, others, codex_sessions(cwd, since, until))
    return (f"codex resume {found.id}", True) if found else ("codex resume", False)
