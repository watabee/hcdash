"""hcdash: a TUI dashboard for herdr-core (hc) terminals."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, Label, Static, Tree
from textual.widgets.tree import TreeNode

from . import model, resume
from .seen import Seen, default_path
from .model import Group, Node, Terminal
from .notify import Notifier

STYLES: dict[str, tuple[str, str]] = {
    # state: (icon, style)
    "working": ("●", "bold orange1"),
    "blocked": ("◆", "bold light_coral"),
    "error": ("✖", "bold red"),
    "done": ("✔", "spring_green2"),
    "idle": ("○", "grey62"),
    "finished": ("■", "grey50"),
    "unknown": ("·", "grey50"),
}
SUMMARY_ORDER = ["blocked", "error", "working", "done", "idle", "finished", "unknown"]
# Shown as hc's own status words. A live terminal whose program reports no
# status (a plain shell, for example) shows hc's terminal state instead.
LABELS = {"unknown": "live"}
# Frames for the working spinner, advanced every SPINNER_INTERVAL seconds.
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPINNER_INTERVAL = 0.1
# Not blue: the tree's cursor row is blue.
UNREAD_STYLE = "bold white on magenta3"
# Seconds to wait for a killed terminal to finish before removing it.
KILL_WAIT = 10.0


def ago(ms: int | None, now: float | None = None) -> str:
    if not ms:
        return ""
    secs = max(0, int((now if now is not None else time.time()) - ms / 1000))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h{secs % 3600 // 60:02d}m"
    return f"{secs // 86400}d"


def unread_badge(n: int | None = None) -> Text:
    return Text(" 未読 " if n is None else f" 未読 {n} ", style=UNREAD_STYLE)


def terminal_label(t: Terminal, frame: int = 0, unread: bool = False) -> Text:
    state = model.display_state(t)
    icon, style = STYLES.get(state, STYLES["unknown"])
    if state == "working":
        icon = SPINNER[frame % len(SPINNER)]
    label = Text()
    label.append(f"{icon} ", style=style)
    word = LABELS.get(state, state)
    label.append(word + " " * max(0, 8 - cell_len(word)), style=style)
    label.append("  ")
    label.append(t.get("name") or t.get("address") or "?", style="bold" if state != "finished" else "grey50")
    if unread:
        label.append(" ")
        label.append_text(unread_badge())
    label.append(f"  {model.agent_name(t)}", style="grey62")
    msg = model.status_msg(t)
    if msg:
        label.append(f"  {msg}", style="italic light_coral" if state == "blocked" else "italic grey70")
    since = ago(t.get("status_ms") or t.get("finished_ms") or t.get("created_ms"))
    if since:
        label.append(f"  {since}", style="grey50")
    label.append(f"  {t.get('address', '')}", style="grey42")
    return label


def counts_text(terms: list[Terminal]) -> Text:
    counts: dict[str, int] = {}
    for t in terms:
        s = model.display_state(t)
        counts[s] = counts.get(s, 0) + 1
    out = Text()
    for s in SUMMARY_ORDER:
        if counts.get(s):
            icon, style = STYLES[s]
            out.append(f" {icon}{counts[s]}", style=style)
    return out


def group_label(g: Group, unread: int = 0) -> Text:
    terms = g.all_terminals()
    label = Text()
    label.append(f"{g.name}", style="bold underline")
    label.append(f"  ({len(terms)})", style="grey50")
    label.append_text(counts_text(terms))
    if unread:
        label.append("  ")
        label.append_text(unread_badge(unread))
    return label


class AgentTree(Tree):
    BINDINGS = [
        Binding("enter", "app.attach", "attach"),
        Binding("o", "app.observe", "observe"),
        Binding("space", "toggle_node", "expand"),
        Binding("j", "cursor_down", "down", show=False),
        Binding("k", "cursor_up", "up", show=False),
    ]


class NewSessionScreen(ModalScreen[dict[str, str] | None]):
    """Ask what to start, and where. Dismisses with the answers, or None."""

    DEFAULT_CSS = """
    NewSessionScreen { align: center middle; }
    #new-session { width: 80; height: auto; padding: 1 2; border: round $accent; background: $surface; }
    #new-session Label { margin-top: 1; color: $text-muted; }
    #new-session #new-title { margin-top: 0; color: $text; text-style: bold; }
    #new-session #new-note { margin-top: 0; color: $text-muted; }
    #new-session #new-hint { margin-top: 1; color: $text-muted; }
    """
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, command: str, cwd: str, name: str = "", title: str = "新しいセッション", note: str = "") -> None:
        super().__init__()
        self._command = command
        self._cwd = cwd
        self._name = name
        self._title = title
        self._note = note

    def compose(self) -> ComposeResult:
        with Vertical(id="new-session"):
            yield Label(self._title, id="new-title")
            if self._note:
                yield Label(self._note, id="new-note")
            yield Label("コマンド")
            yield Input(self._command, id="new-command")
            yield Label("作業ディレクトリ")
            yield Input(self._cwd, id="new-cwd")
            yield Label("名前（空なら hc が付けます）")
            yield Input(self._name, placeholder="a-z 0-9 - _", id="new-name")
            yield Label("enter: 起動して接続 / tab: 次の欄 / esc: やめる", id="new-hint")

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        values = {
            key: self.query_one(f"#new-{key}", Input).value.strip()
            for key in ("command", "cwd", "name")
        }
        if not values["command"]:
            self.notify("コマンドを入力してください", severity="warning")
            return
        self.dismiss(values)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    """Ask before something that cannot be undone. Only y confirms."""

    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; }
    #confirm { width: 72; height: auto; padding: 1 2; border: round $error; background: $surface; }
    #confirm-title { text-style: bold; }
    #confirm-hint { margin-top: 1; color: $text-muted; }
    """
    BINDINGS = [
        Binding("y", "answer(True)", "yes"),
        Binding("n", "answer(False)", "no"),
        Binding("escape", "answer(False)", "no"),
    ]

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self._title = title
        self._body = body

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Label(self._title, id="confirm-title")
            if self._body:
                yield Label(self._body)
            yield Label("y: 実行 / n・esc: やめる", id="confirm-hint")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class HcDash(App):
    TITLE = "hcdash"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { layout: vertical; }
    #summary { height: 1; padding: 0 1; background: $panel; }
    AgentTree { height: 1fr; }
    #detail { height: auto; max-height: 8; padding: 0 1; border-top: solid $panel-lighten-2; }
    """
    BINDINGS = [
        Binding("n", "new_session", "new"),
        Binding("c", "resume", "resume"),
        Binding("u", "next_unread", "unread"),
        Binding("x", "kill", "end"),
        Binding("d", "remove", "delete"),
        Binding("f", "toggle_finished", "finished"),
        Binding("m", "toggle_mute", "mute"),
        Binding("r", "reconnect", "reload"),
        Binding("q", "quit", "quit"),
    ]

    def __init__(
        self,
        hc: str = "hc",
        labels: list[str] | None = None,
        show_finished: bool = False,
        notifier: Notifier | None = None,
        new_command: str = "claude",
        seen: Seen | None = None,
    ) -> None:
        super().__init__()
        self.seen = seen or Seen()
        self.hc = hc
        self.new_command = new_command
        self.labels = labels or []
        self.show_finished = show_finished
        self.notifier = notifier or Notifier()
        self.terms: dict[str, Terminal] = {}
        self.connected = False
        self._structure: tuple | None = None
        self._term_nodes: dict[str, TreeNode] = {}
        self._group_nodes: dict[str, TreeNode] = {}
        self._render_pending = False
        self._fetching: set[str] = set()
        self._frame = 0
        self._events_proc: asyncio.subprocess.Process | None = None
        self._reconnect_requested = False

    def compose(self) -> ComposeResult:
        yield Static(id="summary")
        tree = AgentTree("hc", id="tree")
        tree.show_root = False
        tree.auto_expand = False
        tree.guide_depth = 3
        yield tree
        yield Static(id="detail")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(AgentTree).focus()
        self._render_summary()
        self.run_worker(self._follow_events(), exclusive=True, group="events")
        self.set_interval(5, self._render_now)
        self.set_interval(SPINNER_INTERVAL, self._spin)

    async def on_unmount(self) -> None:
        proc = self._events_proc
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()

    # ---- data feed -------------------------------------------------------

    async def _follow_events(self) -> None:
        cmd = [self.hc, "events", "--json"]
        for label in self.labels:
            cmd += ["--label", label]
        while True:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=64 * 1024 * 1024,  # snapshot lines are large
                )
            except OSError as e:
                self.connected = False
                self._render_summary(f"hc を起動できません: {e}")
                await asyncio.sleep(5)
                continue
            self._events_proc = proc
            assert proc.stdout is not None
            async for raw in proc.stdout:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._handle(msg)
            await proc.wait()
            self.connected = False
            if self._reconnect_requested:
                self._reconnect_requested = False
                continue
            self._render_summary("hc events が終了しました。再接続します…")
            await asyncio.sleep(2)

    def _handle(self, msg: dict[str, Any]) -> None:
        res = model.apply_line(self.terms, msg)
        if res.snapshot:
            self.connected = True
            self.seen.baseline(self.terms)
            if not self.labels:  # a filtered snapshot is not the whole list
                self.seen.prune(self.terms)
        if res.alert:
            t = self.terms.get(res.address or "")
            self.notifier.alert(res.alert)
            if t is not None and res.alert in ("blocked", "error"):
                self.notify(
                    f"{t.get('name') or res.address}: {res.alert} {model.status_msg(t)}",
                    severity="warning" if res.alert == "blocked" else "error",
                )
        if res.fetch and res.fetch not in self._fetching:
            self._fetching.add(res.fetch)
            self.run_worker(self._fetch(res.fetch), group="fetch")
        if res.changed or res.snapshot:
            self._schedule_render()

    async def _fetch(self, addr: str) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                self.hc, "get", addr, "--json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await proc.communicate()
            if proc.returncode == 0:
                t = json.loads(out)
                if isinstance(t, dict) and t.get("address"):
                    self.terms[t["address"]] = t
                    self._schedule_render()
        except (OSError, ValueError):
            pass
        finally:
            self._fetching.discard(addr)

    # ---- rendering -------------------------------------------------------

    def _schedule_render(self) -> None:
        if not self._render_pending:
            self._render_pending = True
            self.set_timer(0.05, self._render_now)

    def _render_now(self) -> None:
        self._render_pending = False
        groups = model.build_groups(self.terms, self.show_finished)
        key = model.structure_key(groups)
        if key != self._structure:
            self._rebuild(groups)
            self._structure = key
        else:
            for g in groups:
                if g.name in self._group_nodes:
                    self._group_nodes[g.name].set_label(self._group_label(g))
            for addr, node in self._term_nodes.items():
                if addr in self.terms:
                    node.set_label(self._label(self.terms[addr]))
        self._render_summary()
        self._render_detail()

    def _label(self, t: Terminal) -> Text:
        return terminal_label(t, self._frame, self.seen.is_unread(t))

    def _group_label(self, g: Group) -> Text:
        return group_label(g, sum(1 for t in g.all_terminals() if self.seen.is_unread(t)))

    def _spin(self) -> None:
        """Advance the spinner on working terminals only."""
        self._frame += 1
        for addr, node in self._term_nodes.items():
            t = self.terms.get(addr)
            if t is not None and model.display_state(t) == "working":
                node.set_label(self._label(t))

    def _rebuild(self, groups: list[Group]) -> None:
        tree = self.query_one(AgentTree)
        cursor = tree.cursor_node
        keep = cursor.data if cursor is not None else None
        collapsed = {
            n.data for n in [*self._group_nodes.values(), *self._term_nodes.values()]
            if n.allow_expand and not n.is_expanded
        }
        tree.clear()
        self._term_nodes.clear()
        self._group_nodes.clear()

        def add(parent: TreeNode, n: Node) -> None:
            addr = n.term["address"]
            data = ("t", addr)
            if n.children:
                child = parent.add(self._label(n.term), data=data, expand=data not in collapsed)
            else:
                child = parent.add_leaf(self._label(n.term), data=data)
            self._term_nodes[addr] = child  # before children: keeps display order
            for c in n.children:
                add(child, c)

        for g in groups:
            data = ("g", g.name)
            gnode = tree.root.add(self._group_label(g), data=data, expand=data not in collapsed)
            self._group_nodes[g.name] = gnode
            for r in g.roots:
                add(gnode, r)

        target = None
        if keep is not None:
            kind, value = keep
            target = (self._term_nodes if kind == "t" else self._group_nodes).get(value)
        if target is None:
            target = self._first_attention_node()
        if target is not None:
            self.call_after_refresh(self._move_cursor, target)

    def _move_cursor(self, node: TreeNode, tries: int = 20) -> None:
        tree = self.query_one(AgentTree)
        if node.tree is not tree or node not in self._term_nodes.values() and node not in self._group_nodes.values():
            return  # rebuilt again since; that rebuild places the cursor
        if node.line < 0:
            # Lines are laid out lazily after a rebuild; wait for them.
            if tries > 0:
                self.set_timer(0.02, lambda: self._move_cursor(node, tries - 1))
            return
        tree.move_cursor(node)
        self._render_detail()

    def _first_attention_node(self) -> TreeNode | None:
        for state in ("blocked", "error"):
            for addr, node in self._term_nodes.items():
                if model.display_state(self.terms.get(addr, {})) == state:
                    return node
        return next(iter(self._term_nodes.values()), None)

    def _render_summary(self, note: str | None = None) -> None:
        live = [t for t in self.terms.values() if self.show_finished or t.get("state") != "finished"]
        text = Text()
        text.append("hcdash", style="bold")
        text.append(f"  {len(live)} terminals", style="grey62")
        text.append_text(counts_text(live))
        unread = sum(1 for t in live if self.seen.is_unread(t))
        if unread:
            text.append("  ")
            text.append_text(unread_badge(unread))
        flags = []
        if not self.connected:
            flags.append("接続中…" if note is None else note)
        if self.notifier.muted:
            flags.append("🔇 消音")
        if self.show_finished:
            flags.append("終了分を表示")
        if self.labels:
            flags.append("label: " + ", ".join(self.labels))
        if flags:
            text.append("   " + " · ".join(flags), style="yellow")
        self.query_one("#summary", Static).update(text)

    def _render_detail(self) -> None:
        detail = self.query_one("#detail", Static)
        t = self._selected_terminal()
        if t is None:
            detail.update(Text("enter: attach / o: observe / u: next unread / n: new / c: resume / x: end / d: delete / space: expand / f: finished / m: mute", style="grey50"))
            return
        state = model.display_state(t)
        icon, style = STYLES.get(state, STYLES["unknown"])
        text = Text()
        text.append(f"{t.get('name') or ''} ", style="bold")
        text.append(f"({t.get('address')})  ", style="grey50")
        text.append(f"{icon} {LABELS.get(state, state)}", style=style)
        text.append(f"  {model.agent_name(t)}  turn {t.get('turn', '-')}\n", style="grey62")
        msg = model.status_msg(t)
        if msg:
            text.append(f"{msg}\n", style="italic")
        if t.get("title"):
            text.append(f"{t['title']}\n")
        text.append(f"{t.get('cwd', '')}\n", style="grey62")
        labels = t.get("labels") or {}
        extra = []
        if labels.get("multi-agent.run"):
            extra.append(f"run {labels['multi-agent.run']}")
        if labels.get("multi-agent.role"):
            extra.append(f"role {labels['multi-agent.role']}")
        if t.get("parent"):
            parent = self.terms.get(t["parent"], {})
            extra.append(f"parent {parent.get('name') or t['parent']}")
        if t.get("state") == "finished":
            extra.append(f"exit {t.get('exit_code')}")
        if extra:
            text.append("  ".join(extra), style="grey50")
        detail.update(text)

    def on_tree_node_highlighted(self, _event: Tree.NodeHighlighted) -> None:
        self._render_detail()

    # ---- actions ---------------------------------------------------------

    def _selected_terminal(self) -> Terminal | None:
        node = self.query_one(AgentTree).cursor_node
        if node is None or not node.data or node.data[0] != "t":
            return None
        return self.terms.get(node.data[1])

    async def action_attach(self) -> None:
        await self._attach(observe=False)

    async def action_observe(self) -> None:
        await self._attach(observe=True)

    async def _attach(self, observe: bool) -> None:
        tree = self.query_one(AgentTree)
        node = tree.cursor_node
        if node is not None and node.data and node.data[0] == "g":
            node.toggle()
            return
        t = self._selected_terminal()
        if t is None:
            return
        if t.get("state") == "finished":
            self.notify("終了したターミナルには接続できません", severity="warning")
            return
        await self._attach_address(t["address"], t.get("name") or t["address"], observe)

    def _see(self, address: str) -> None:
        t = self.terms.get(address)
        if t is not None and self.seen.see(t):
            self.seen.save()

    async def _attach_address(self, address: str, name: str, observe: bool = False) -> None:
        self._see(address)
        cmd = [self.hc, "attach"] + (["--observe"] if observe else []) + [address]
        mode = "見るだけで接続" if observe else "接続"
        try:
            # batch_update: draw nothing while suspended. suspend() stops the
            # driver's writer thread, but its queue stays and holds only 30
            # writes; the spinner and incoming events keep repainting, so
            # the queue fills, the next write blocks the event loop forever,
            # and the app never resumes after `hc attach` returns.
            with self.batch_update(), self.suspend():
                sys.stdout.write(f"\x1b[2J\x1b[H{name} に{mode}します（Ctrl+\\ でダッシュボードに戻ります）\n")
                sys.stdout.flush()
                # Run off the event loop so `hc events` keeps being read and
                # alert sounds still play while the user is attached.
                await asyncio.to_thread(subprocess.run, cmd)
        except Exception as e:  # SuspendNotSupported and friends
            self.notify(f"接続できませんでした: {e}", severity="error")
        self._see(address)  # what it did while attached was seen too
        self._render_now()
        self.refresh(repaint=True, layout=True)

    def _default_cwd(self) -> str:
        """The project of the selected row: its root terminal's cwd."""
        node = self.query_one(AgentTree).cursor_node
        if node is not None and node.data and node.data[0] == "g":
            node = node.children[0] if node.children else None
        # Climb to the top-level terminal under the group.
        while node is not None and node.parent is not None and node.parent.data and node.parent.data[0] == "t":
            node = node.parent
        if node is not None and node.data and node.data[0] == "t":
            cwd = self.terms.get(node.data[1], {}).get("cwd")
            if cwd:
                return cwd
        return os.getcwd()

    def action_new_session(self) -> None:
        self.push_screen(NewSessionScreen(self.new_command, self._default_cwd()), self._on_new_session)

    async def action_resume(self) -> None:
        t = self._selected_for("再開")
        if t is None:
            return
        if t.get("state") != "finished":
            self.notify("このセッションは実行中です（enter で接続できます）", severity="warning")
            return
        others = list(self.terms.values())
        found = await asyncio.to_thread(resume.resume_command, t, others)
        if found is None:
            self.notify("再開できるのは Claude Code と Codex のセッションだけです", severity="warning")
            return
        command, exact = found
        name = t.get("name") or t["address"]
        note = (
            "このセッションの会話を見つけました" if exact
            else "会話を特定できませんでした。起動後に一覧から選んでください"
        )
        self.push_screen(
            NewSessionScreen(command, t.get("cwd") or os.getcwd(), t.get("name") or "",
                             title=f"{name}（{t['address']}）を再開", note=note),
            self._on_new_session,
        )

    async def _on_new_session(self, values: dict[str, str] | None) -> None:
        if values is None:
            return
        try:
            argv = shlex.split(values["command"])
        except ValueError as e:
            self.notify(f"コマンドを読み取れません: {e}", severity="error")
            return
        if not argv:
            return
        # --no-parent: started from hcdash, the session must not end with it
        # (by default, a terminal started inside an hc terminal is its child).
        cmd = [self.hc, "run", "--bg", "--json", "--no-parent"]
        cwd = os.path.expanduser(values.get("cwd") or "")
        if cwd:
            cmd += ["--cwd", cwd]
        if values.get("name"):
            cmd += ["--name", values["name"]]
        for label in self.labels:  # keep it visible under --label filters
            cmd += ["--label", label]
        cmd += ["--", *argv]
        ok, t, error = await self._run_hc(cmd[1:])
        if not ok or not isinstance(t, dict) or not t.get("address"):
            self.notify(f"起動できませんでした: {error or '不明な応答'}", severity="error")
            return
        address = t["address"]
        self.terms.setdefault(address, t)  # until hc events reports it
        self._schedule_render()
        await self._attach_address(address, t.get("name") or address)

    async def _run_hc(self, args: list[str]) -> tuple[bool, Any, str]:
        """Run `hc ARGS`: (succeeded, its JSON output or None, error message)."""
        try:
            proc = await asyncio.create_subprocess_exec(
                self.hc, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
        except OSError as e:
            return False, None, str(e)
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if proc.returncode != 0:
            return False, data, _hc_error(out, err)
        return True, data, ""

    def _live_descendants(self, address: str) -> list[Terminal]:
        """Live terminals that end with this one: its children, theirs, and
        so on, except those started with --outlive-parent (die_with_parent
        false), which keep running along with their own children."""
        out: list[Terminal] = []
        seen = {address}
        stack = [address]
        while stack:
            parent = stack.pop()
            for t in self.terms.values():
                a = t.get("address")
                if t.get("parent") != parent or a is None or a in seen:
                    continue
                if t.get("die_with_parent") is False or t.get("state") == "finished":
                    continue
                seen.add(a)
                stack.append(a)
                out.append(t)
        return out

    def _selected_for(self, verb: str) -> Terminal | None:
        t = self._selected_terminal()
        if t is None:
            self.notify(f"{verb}するセッションを選んでください", severity="warning")
        return t

    def _confirm_body(self, t: Terminal) -> str:
        lines = [f"{model.agent_name(t)}  {t.get('cwd', '')}"]
        kids = self._live_descendants(t["address"])
        if kids and t.get("state") != "finished":
            names = ", ".join(k.get("name") or k["address"] for k in kids[:5])
            more = f" ほか {len(kids) - 5} 個" if len(kids) > 5 else ""
            lines.append(f"子のターミナル {len(kids)} 個も一緒に終了します: {names}{more}")
        return "\n".join(lines)

    def action_kill(self) -> None:
        t = self._selected_for("終了")
        if t is None:
            return
        if t.get("state") == "finished":
            self.notify("このセッションはもう終了しています（d で削除できます）", severity="warning")
            return
        address, name = t["address"], t.get("name") or t["address"]

        def answered(yes: bool | None) -> None:
            if yes:
                self.run_worker(self._kill(address, name), group="kill")

        self.push_screen(ConfirmScreen(f"{name}（{address}）を終了しますか？", self._confirm_body(t)), answered)

    def action_remove(self) -> None:
        t = self._selected_for("削除")
        if t is None:
            return
        address, name = t["address"], t.get("name") or t["address"]
        live = t.get("state") != "finished"
        title = f"{name}（{address}）を{'終了して' if live else ''}削除しますか？"

        def answered(yes: bool | None) -> None:
            if yes:
                self.run_worker(self._remove(address, name, live), group="remove")

        self.push_screen(ConfirmScreen(title, self._confirm_body(t)), answered)

    async def _kill(self, address: str, name: str) -> None:
        ok, _, error = await self._run_hc(["kill", address, "--json"])
        if not ok:
            self.notify(f"{name} を終了できませんでした: {error}", severity="error")
            return
        self.notify(f"{name} を終了しました")

    async def _remove(self, address: str, name: str, live: bool) -> None:
        if live:
            ok, _, error = await self._run_hc(["kill", address, "--json"])
            if not ok:
                self.notify(f"{name} を終了できませんでした: {error}", severity="error")
                return
            # hc rm takes only finished terminals; kill hangs up first and
            # escalates, so wait for hc to report it finished.
            deadline = time.monotonic() + KILL_WAIT
            while True:
                ok, t, _ = await self._run_hc(["get", address, "--json"])
                if not ok or not isinstance(t, dict) or t.get("state") == "finished":
                    break
                if time.monotonic() > deadline:
                    self.notify(f"{name} が終了しないため削除できませんでした", severity="error")
                    return
                await asyncio.sleep(0.2)
        ok, _, error = await self._run_hc(["rm", address, "--json"])
        if not ok:
            self.notify(f"{name} を削除できませんでした: {error}", severity="error")
            return
        if self.terms.pop(address, None) is not None:  # until hc events reports it
            self._schedule_render()
        self.notify(f"{name} を削除しました")

    def action_next_unread(self) -> None:
        """Move to the next unread terminal after the cursor, wrapping."""
        nodes = list(self._term_nodes.items())
        if not nodes:
            return
        tree = self.query_one(AgentTree)
        cursor = tree.cursor_node
        start = next((i for i, (_, n) in enumerate(nodes) if n is cursor), -1)
        for i in range(1, len(nodes) + 1):
            addr, node = nodes[(start + i) % len(nodes)]
            t = self.terms.get(addr)
            if t is not None and self.seen.is_unread(t):
                parent = node.parent
                while parent is not None:  # open collapsed ancestors
                    parent.expand()
                    parent = parent.parent
                self.call_after_refresh(self._move_cursor, node)
                return
        self.notify("未読のセッションはありません")

    def action_toggle_finished(self) -> None:
        self.show_finished = not self.show_finished
        self._render_now()

    def action_toggle_mute(self) -> None:
        self.notifier.muted = not self.notifier.muted
        self._render_summary()

    def action_reconnect(self) -> None:
        if self._events_proc is not None and self._events_proc.returncode is None:
            self._reconnect_requested = True
            self._events_proc.terminate()


def _hc_error(out: bytes, err: bytes) -> str:
    """hc's error message from its JSON error, or its raw output."""
    for raw in (out, err):
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if isinstance(msg, dict) and isinstance(msg.get("error"), dict):
            return str(msg["error"].get("message") or msg["error"])
    text = (err or out).decode(errors="replace").strip()
    return text or "不明なエラー"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="hcdash", description="herdr-core (hc) のターミナルを一覧するダッシュボード")
    p.add_argument("--all", action="store_true", help="終了したターミナルも表示する")
    p.add_argument("--label", action="append", default=[], metavar="K=V", help="このラベルを持つターミナルだけ表示する（複数可）")
    p.add_argument("--no-sound", action="store_true", help="通知音を鳴らさない")
    p.add_argument("--sound-done", default=None, metavar="FILE", help="working から done / idle に変わったときの音")
    p.add_argument("--sound-blocked", default=None, metavar="FILE", help="blocked になったときの音")
    p.add_argument("--sound-error", default=None, metavar="FILE", help="error になったときの音")
    p.add_argument("--new-command", default=os.environ.get("HCDASH_NEW_COMMAND", "claude"), metavar="CMD",
                   help="n で新しいセッションを起動するときの既定のコマンド（既定: claude）")
    p.add_argument("--hc", default=os.environ.get("HCDASH_HC", "hc"), help="hc コマンドのパス")
    args = p.parse_args(argv)

    if shutil.which(args.hc) is None:
        p.error(f"{args.hc} が見つかりません")
    notifier = Notifier(muted=args.no_sound)
    for kind, path in (("done", args.sound_done), ("blocked", args.sound_blocked), ("error", args.sound_error)):
        if path:
            notifier.sounds[kind] = path
    HcDash(hc=args.hc, labels=args.label, show_finished=args.all, notifier=notifier,
           new_command=args.new_command, seen=Seen(default_path())).run()


if __name__ == "__main__":
    main()
