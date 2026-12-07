"""Pure data handling for hc terminals: event merging, grouping, and alerts.

Terminals are kept as the plain dicts hc sends (the shape of `hc get --json`
and of `hc events` snapshots), keyed by address.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

Terminal = dict[str, Any]

# Event types whose payload we know how to merge. Anything else (lost,
# restarted, keep, title, labels, size, turn, ...) triggers a refetch of the
# terminal, so we never guess at a payload shape.
_IGNORED_EVENT_TYPES = {"doc"}


def status_state(t: Terminal) -> str | None:
    """The agent status word: idle, working, done, blocked, error, or None."""
    s = t.get("status")
    if isinstance(s, dict):
        return s.get("state")
    if isinstance(s, str):
        return s
    return None


def display_state(t: Terminal) -> str:
    """What the dashboard shows: the status word, or finished/unknown."""
    if t.get("state") == "finished":
        return "finished"
    return status_state(t) or "unknown"


def status_msg(t: Terminal) -> str:
    s = t.get("status")
    if isinstance(s, dict):
        parts = [p for p in (s.get("kind"), s.get("msg")) if p]
        return ": ".join(parts)
    return ""


def agent_name(t: Terminal) -> str:
    s = t.get("status")
    if isinstance(s, dict) and s.get("app"):
        return s["app"]
    if t.get("agent"):
        return t["agent"]
    argv = t.get("argv") or []
    return os.path.basename(argv[0]) if argv else "?"


def project_of(t: Terminal) -> str:
    cwd = (t.get("cwd") or "").rstrip("/")
    return os.path.basename(cwd) or cwd or "?"


@dataclass
class EventResult:
    changed: bool = False
    fetch: str | None = None  # address to refetch with `hc get`
    alert: str | None = None  # done | blocked | error
    address: str | None = None
    snapshot: bool = False


def alert_for(prev: str | None, new: str | None) -> str | None:
    """Which notification a status change deserves, if any.

    - working -> done/idle: the agent finished its turn and waits for input.
    - anything -> blocked: a permission or question is pending.
    - anything -> error.
    Startup (None -> idle) and repeats are silent.
    """
    if new == prev:
        return None
    if new == "blocked":
        return "blocked"
    if new == "error":
        return "error"
    if prev == "working" and new in ("done", "idle"):
        return "done"
    return None


def apply_line(terms: dict[str, Terminal], msg: dict[str, Any]) -> EventResult:
    """Apply one JSON line from `hc events --json` to `terms` in place."""
    # A snapshot: first line, and again after a `missed` notice.
    if isinstance(msg.get("terminals"), list):
        terms.clear()
        for t in msg["terminals"]:
            if isinstance(t, dict) and t.get("address"):
                terms[t["address"]] = t
        return EventResult(changed=True, snapshot=True)

    params = msg.get("params")
    if not isinstance(params, dict):
        return EventResult()
    if isinstance(params.get("terminals"), list):
        return apply_line(terms, params)
    addr = params.get("terminal")
    etype = params.get("type")
    data = params.get("data")
    if not addr or not etype or etype in _IGNORED_EVENT_TYPES:
        return EventResult()
    if not isinstance(data, dict):
        data = {}

    if etype == "created":
        terms[addr] = {**data, "address": addr}
        return EventResult(changed=True, address=addr)
    if etype == "removed":
        existed = terms.pop(addr, None) is not None
        return EventResult(changed=existed, address=addr)

    t = terms.get(addr)
    if t is None:
        return EventResult(fetch=addr, address=addr)

    if etype == "status":
        prev = status_state(t)
        t.update(data)
        return EventResult(changed=True, alert=alert_for(prev, status_state(t)), address=addr)
    if etype == "finished":
        t.update(data)
        t["state"] = "finished"
        return EventResult(changed=True, address=addr)
    if etype == "foreground":
        t["foreground"] = data
        return EventResult(changed=True, address=addr)
    return EventResult(fetch=addr, address=addr)


@dataclass
class Node:
    term: Terminal
    children: list[Node] = field(default_factory=list)


@dataclass
class Group:
    name: str
    roots: list[Node]

    def all_terminals(self) -> list[Terminal]:
        out: list[Terminal] = []
        stack = list(self.roots)
        while stack:
            n = stack.pop()
            out.append(n.term)
            stack.extend(n.children)
        return out


def build_groups(
    terms: dict[str, Terminal], show_finished: bool = False
) -> list[Group]:
    """Arrange terminals as parent/child trees, grouped by the root's project.

    A terminal whose parent is not visible (unknown, or a hidden finished
    terminal) becomes a root. Children follow their root's project even when
    their own cwd differs.
    """
    visible = {
        a: t
        for a, t in terms.items()
        if show_finished or t.get("state") != "finished"
    }

    def created(t: Terminal) -> tuple[int, str]:
        return (t.get("created_ms") or 0, t.get("address") or "")

    nodes = {a: Node(t) for a, t in visible.items()}
    roots: list[Node] = []
    for a in sorted(visible, key=lambda a: created(visible[a])):
        node = nodes[a]
        parent = visible[a].get("parent")
        if parent and parent in nodes and parent != a:
            nodes[parent].children.append(node)
        else:
            roots.append(node)

    groups: dict[str, list[Node]] = {}
    for r in roots:
        groups.setdefault(project_of(r.term), []).append(r)
    return [Group(name, groups[name]) for name in sorted(groups)]


def structure_key(groups: list[Group]) -> tuple:
    """Changes only when the tree's shape changes (not when statuses do)."""

    def walk(n: Node) -> tuple:
        return (n.term.get("address"), tuple(walk(c) for c in n.children))

    return tuple((g.name, tuple(walk(r) for r in g.roots)) for g in groups)
