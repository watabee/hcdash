import json
import stat
import textwrap

from hcdash.app import AgentTree, HcDash
from hcdash.notify import Notifier

SNAPSHOT = {
    "channel": None,
    "seq": 1,
    "terminals": [
        {"address": "t1", "name": "launcher", "cwd": "/w/proj", "state": "live", "parent": None,
         "status": {"app": "claude-code", "state": "working"}, "created_ms": 1},
        {"address": "t2", "name": "orchestrator", "cwd": "/w/proj", "state": "live", "parent": "t1",
         "status": {"app": "claude-code", "state": "working"}, "created_ms": 2},
    ],
}
EVENT = {"jsonrpc": "2.0", "method": "event", "params": {
    "terminal": "t2", "type": "status", "seq": 2,
    "data": {"status": {"app": "claude-code", "state": "blocked", "kind": "permission", "msg": "approve Write"}},
}}


def fake_hc(tmp_path):
    path = tmp_path / "hc"
    path.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = events ]; then
          echo '{json.dumps(SNAPSHOT)}'
          sleep 0.3
          echo '{json.dumps(EVENT)}'
          exec sleep 30
        fi
        """))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


async def test_app_shows_tree_and_alerts(tmp_path):
    played = []
    app = HcDash(hc=fake_hc(tmp_path), notifier=Notifier(player=played.append))
    async with app.run_test(size=(120, 30)) as pilot:
        for _ in range(40):
            await pilot.pause(0.05)
            if played:
                break
        await pilot.pause(0.2)
        tree = app.query_one(AgentTree)
        group = tree.root.children[0]
        assert "proj" in str(group.label)
        launcher = group.children[0]
        assert "launcher" in str(launcher.label)
        orchestrator = launcher.children[0]
        assert "approve Write" in str(orchestrator.label)
        assert played == ["/System/Library/Sounds/Ping.aiff"]
        assert tree.cursor_node is not None


CREATED = {"jsonrpc": "2.0", "method": "event", "params": {
    "terminal": "t0", "type": "created", "seq": 3,
    "data": {"address": "t0", "name": "early", "cwd": "/w/proj", "state": "live", "parent": None,
             "status": None, "created_ms": 0},
}}


async def wait_for(pilot, cond, timeout=3.0):
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await pilot.pause(0.05)
    raise AssertionError("condition not met")


def scripted_hc(tmp_path, lines, delay=0.5):
    path = tmp_path / "hc"
    body = "\n".join(f"  echo '{json.dumps(l)}'\n  sleep {delay}" for l in lines)
    path.write_text(f"#!/bin/sh\nif [ \"$1\" = events ]; then\n{body}\n  exec sleep 30\nfi\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


async def test_cursor_survives_rebuild(tmp_path):
    app = HcDash(hc=scripted_hc(tmp_path, [SNAPSHOT, CREATED], delay=0.6),
                 notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("down")
        assert tree.cursor_node.data == ("t", "t2")
        await wait_for(pilot, lambda: "t0" in app._term_nodes)  # rebuilt above the cursor
        await pilot.pause(0.1)
        assert tree.cursor_node.data == ("t", "t2")


async def test_enter_attaches_selected_terminal(tmp_path, monkeypatch):
    import contextlib
    import hcdash.app as appmod

    calls = []
    monkeypatch.setattr(appmod.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    app = HcDash(hc=scripted_hc(tmp_path, [SNAPSHOT]), notifier=Notifier(player=lambda _: None))
    monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("down", "enter")
        await pilot.press("o")
        await pilot.pause(0.1)
    hc = app.hc
    assert calls == [[hc, "attach", "t2"], [hc, "attach", "--observe", "t2"]]


async def test_alerts_still_play_while_attached(tmp_path, monkeypatch):
    import contextlib
    import threading
    import hcdash.app as appmod

    played = []
    release = threading.Event()
    attached = threading.Event()

    def blocking_run(cmd, **kw):
        attached.set()
        release.wait(5)

    monkeypatch.setattr(appmod.subprocess, "run", blocking_run)
    # the blocked event arrives 1s after the snapshot, while we are attached
    app = HcDash(hc=scripted_hc(tmp_path, [SNAPSHOT, EVENT], delay=1.0),
                 notifier=Notifier(player=played.append))
    monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("enter")
        await wait_for(pilot, attached.is_set)
        await wait_for(pilot, lambda: played)  # sound played before detaching
        assert attached.is_set() and not release.is_set()
        release.set()
        await pilot.pause(0.2)
        assert "approve Write" in str(app._term_nodes["t2"].label)


def test_working_label_spins_and_others_do_not():
    from hcdash.app import SPINNER, terminal_label

    working = {"address": "t1", "state": "live", "status": {"state": "working"}}
    done = {"address": "t2", "state": "live", "status": {"state": "done"}}
    assert str(terminal_label(working, 0))[0] == SPINNER[0]
    assert str(terminal_label(working, 1))[0] == SPINNER[1]
    assert str(terminal_label(done, 0)) == str(terminal_label(done, 1))


def launching_hc(tmp_path, run_output, run_code=0):
    """events: SNAPSHOT; run: record argv to run.log and print run_output."""
    path = tmp_path / "hc"
    log = tmp_path / "run.log"
    path.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = events ]; then
          echo '{json.dumps(SNAPSHOT)}'
          exec sleep 30
        fi
        if [ "$1" = run ]; then
          printf '%s\\n' "$@" > {log}
          echo '{run_output}'
          exit {run_code}
        fi
        """))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path), log


async def test_n_starts_a_session_and_attaches(tmp_path, monkeypatch):
    import contextlib
    import hcdash.app as appmod
    from textual.widgets import Input

    calls = []
    monkeypatch.setattr(appmod.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    hc, log = launching_hc(tmp_path, json.dumps({"address": "t9", "name": "fresh", "cwd": "/w/proj", "state": "live"}))
    app = HcDash(hc=hc, labels=["team=a"], notifier=Notifier(player=lambda _: None))
    monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("down", "n")  # on the child: the default cwd is still the root's
        await pilot.pause(0.1)
        assert app.screen.query_one("#new-cwd", Input).value == "/w/proj"
        app.screen.query_one("#new-command", Input).value = "claude --model opus"
        app.screen.query_one("#new-name", Input).value = "fresh"
        await pilot.press("enter")
        await wait_for(pilot, lambda: calls)
    assert log.read_text().split("\n")[:-1] == [
        "run", "--bg", "--json", "--no-parent", "--cwd", "/w/proj", "--name", "fresh",
        "--label", "team=a", "--", "claude", "--model", "opus",
    ]
    assert calls == [[hc, "attach", "t9"]]


async def test_new_session_escape_and_errors(tmp_path, monkeypatch):
    import hcdash.app as appmod

    calls = []
    monkeypatch.setattr(appmod.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    err = json.dumps({"error": {"kind": "usage", "message": "name taken"}})
    hc, log = launching_hc(tmp_path, err, run_code=2)
    app = HcDash(hc=hc, notifier=Notifier(player=lambda _: None))
    notes = []
    monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None)
        await pilot.press("n", "escape")
        await pilot.pause(0.1)
        assert not log.exists() and not isinstance(app.screen, appmod.NewSessionScreen)
        await pilot.press("n", "enter")
        await wait_for(pilot, lambda: notes)
    assert "name taken" in notes[0]
    assert calls == []



def managing_hc(tmp_path, rm_code=0):
    """events: SNAPSHOT; kill / get / rm: log each call to calls.log.
    get reports the terminal finished; rm exits with rm_code."""
    path = tmp_path / "hc"
    log = tmp_path / "calls.log"
    err = json.dumps({"error": {"kind": "state", "message": "still running"}})
    path.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = events ]; then
          echo '{json.dumps(SNAPSHOT)}'
          exec sleep 30
        fi
        if [ "$1" = read ]; then
          echo '{{"complete":true,"how":"screen","text":"screen of '$2'"}}'
          exit 0
        fi
        if [ "$1" = attach ]; then  # the preview's observing attach
          exec sleep 30
        fi
        echo "$*" >> {log}
        case "$1" in
          get) echo '{{"address":"'$2'","state":"finished"}}' ;;
          rm) [ {rm_code} = 0 ] || {{ echo '{err}'; exit {rm_code}; }} ;;
        esac
        exit 0
        """))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path), log


def calls_in(log):
    return log.read_text().splitlines() if log.exists() else []


async def test_x_asks_then_ends_the_selected_session(tmp_path):
    from hcdash.app import ConfirmScreen

    hc, log = managing_hc(tmp_path)
    app = HcDash(hc=hc, notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("down", "x")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("enter", "n")  # enter does not confirm; n cancels
        await pilot.pause(0.2)
        assert not isinstance(app.screen, ConfirmScreen) and calls_in(log) == []
        await pilot.press("x", "y")
        await wait_for(pilot, lambda: calls_in(log))
    assert calls_in(log) == ["kill t2 --json"]


async def test_d_ends_and_removes_a_live_session(tmp_path):
    from hcdash.app import ConfirmScreen
    from textual.widgets import Label

    hc, log = managing_hc(tmp_path)
    app = HcDash(hc=hc, notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("d")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ConfirmScreen)
        text = " ".join(str(l.render()) for l in app.screen.query(Label))
        assert "終了して削除" in text and "子のターミナル 1 個" in text and "orchestrator" in text
        await pilot.press("y")
        await wait_for(pilot, lambda: "t1" not in app.terms)
    assert calls_in(log) == ["kill t1 --json", "get t1 --json", "rm t1 --json"]


async def test_remove_failure_is_reported(tmp_path, monkeypatch):
    hc, log = managing_hc(tmp_path, rm_code=2)
    app = HcDash(hc=hc, notifier=Notifier(player=lambda _: None))
    notes = []
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        app.terms["t2"]["state"] = "finished"  # finished: rm only, no kill
        monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
        await pilot.press("down", "d", "y")
        await wait_for(pilot, lambda: notes)
    assert calls_in(log) == ["rm t2 --json"]
    assert "still running" in notes[0] and "t2" in app.terms


def test_live_descendants_skip_those_that_outlive_their_parent():
    app = HcDash(hc="hc", notifier=Notifier(player=lambda _: None))
    app.terms = {
        "t1": {"address": "t1", "state": "live"},
        "t2": {"address": "t2", "parent": "t1", "state": "live", "die_with_parent": True},
        "t3": {"address": "t3", "parent": "t2", "state": "live"},
        "t4": {"address": "t4", "parent": "t1", "state": "live", "die_with_parent": False},
        "t5": {"address": "t5", "parent": "t4", "state": "live"},
        "t6": {"address": "t6", "parent": "t1", "state": "finished"},
    }
    assert [t["address"] for t in app._live_descendants("t1")] == ["t2", "t3"]

def test_returns_to_dashboard_after_detach_in_a_real_terminal(tmp_path):
    """Regression: repaints while suspended filled the stopped writer's queue,
    blocked the event loop, and the app never came back after `hc attach`.
    Headless runs never write to the driver, so this needs a pty."""
    import os
    import pty
    import select
    import signal
    import sys
    import time

    hc = tmp_path / "hc"
    hc.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = events ]; then
          echo '{json.dumps(SNAPSHOT)}'
          exec sleep 60
        fi
        if [ "$1" = attach ]; then
          sleep 4
          exit 0
        fi
        """))
    hc.chmod(hc.stat().st_mode | stat.S_IEXEC)
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - child
        os.environ["TERM"] = "xterm-256color"
        os.execv(sys.executable, [sys.executable, "-m", "hcdash", "--no-sound", "--hc", str(hc)])
    out = bytearray()

    def pump(secs):
        end = time.time() + secs
        while time.time() < end:
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    out.extend(os.read(fd, 65536))
                except OSError:
                    return

    try:
        pump(3)  # started; the working spinner is repainting
        entered = out.count(b"\x1b[?1049h")
        assert entered >= 1
        os.write(fd, b"\r")  # attach for 4s
        pump(6)
        assert out.count(b"\x1b[?1049h") > entered, "did not come back to the dashboard"
        os.write(fd, b"q")
        pump(2)
        assert os.waitpid(pid, os.WNOHANG)[0] == pid
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        os.close(fd)


async def test_c_fills_the_form_to_resume_a_finished_session(tmp_path, monkeypatch):
    from hcdash.app import NewSessionScreen
    from textual.widgets import Input

    home = tmp_path / "claude"
    folder = home / "projects" / "-w-proj"
    folder.mkdir(parents=True)
    (folder / "sess-1.jsonl").write_text(json.dumps({"timestamp": "1970-01-01T00:00:00.002Z"}) + "\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    hc, log = launching_hc(tmp_path, "{}")
    app = HcDash(hc=hc, show_finished=True, notifier=Notifier(player=lambda _: None))
    notes = []
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
        await pilot.press("down", "c")  # live: nothing to resume
        await pilot.pause(0.1)
        assert notes and not isinstance(app.screen, NewSessionScreen)
        # t1 (also Claude Code, same cwd) started first: the conversation,
        # begun after t2 started, is t2's.
        app.terms["t2"].update(state="finished", finished_ms=10_000)
        await pilot.press("c")
        await wait_for(pilot, lambda: isinstance(app.screen, NewSessionScreen))
        assert app.screen.query_one("#new-command", Input).value == "claude --resume sess-1"
        assert app.screen.query_one("#new-cwd", Input).value == "/w/proj"
        assert app.screen.query_one("#new-name", Input).value == "orchestrator"


async def test_brackets_jump_to_the_first_session_of_a_group(tmp_path):
    other = {"address": "t5", "name": "solo", "cwd": "/w/zeta", "state": "live", "parent": None,
             "status": {"app": "codex", "state": "idle"}, "created_ms": 5}
    child = {"address": "t6", "name": "helper", "cwd": "/w/zeta", "state": "live", "parent": "t5",
             "status": None, "created_ms": 6}
    snap = {**SNAPSHOT, "terminals": [*SNAPSHOT["terminals"], other, child]}
    app = HcDash(hc=scripted_hc(tmp_path, [snap]), notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        await pilot.press("down")  # t2, inside proj
        app._group_nodes["zeta"].collapse()
        await pilot.press("right_square_bracket")
        await wait_for(pilot, lambda: tree.cursor_node.data == ("t", "t5"))
        assert app._group_nodes["zeta"].is_expanded
        await pilot.press("down", "right_square_bracket")  # on t6; zeta is the last group
        await pilot.pause(0.1)
        assert tree.cursor_node.data == ("t", "t6")
        await pilot.press("left_square_bracket")
        await wait_for(pilot, lambda: tree.cursor_node.data == ("t", "t1"))
        await pilot.press("left_square_bracket")  # proj is the first group
        await pilot.pause(0.1)
        assert tree.cursor_node.data == ("t", "t1")


def reading_hc(tmp_path):
    """events: SNAPSHOT; read: numbered lines; attach: colored lines."""
    path = tmp_path / "hc"
    reads = tmp_path / "reads"
    path.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        if [ "$1" = events ]; then
          echo '{json.dumps(SNAPSHOT)}'
          exec sleep 30
        fi
        if [ "$1" = read ]; then
          echo "$2" >> {reads}
          python3 -c 'import json,sys; print(json.dumps({{"text": "\\n".join(f"{{sys.argv[1]}} line {{i}}" for i in range(1, 101))}}))' "$2"
          exit 0
        fi
        if [ "$1" = attach ]; then
          for last; do :; done
          printf 'plain \\033[31mred-%s\\033[0m \\033[=5;1u\\r\\n' "$last"
          printf 'mode=%s\\r\\n' "$2"
          exec sleep 30
        fi
        """))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path), reads


async def test_preview_watches_live_sessions_in_color(tmp_path):
    hc, reads = reading_hc(tmp_path)
    app = HcDash(hc=hc, notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(140, 30)) as pilot:
        preview = app.query_one("#preview")
        await wait_for(pilot, lambda: "red-t1" in str(preview.render()))
        text = preview.render()
        assert "5;1u" not in str(text)  # kitty keyboard sequences are dropped
        red = [span for span in text.spans if "red" in str(span.style)]
        assert red and str(text)[red[0].start:red[0].end] == "red-t1"
        assert "mode=--observe" in str(text)
        assert preview.border_title.startswith("launcher")
        await pilot.press("down")
        await wait_for(pilot, lambda: "red-t2" in str(preview.render()))
        assert not reads.exists()  # live sessions are not polled with hc read
        await pilot.press("p")  # hide: the tree takes the width, nothing runs
        await wait_for(pilot, lambda: not preview.running)
        assert not preview.display


async def test_preview_reads_finished_sessions(tmp_path):
    hc, reads = reading_hc(tmp_path)
    app = HcDash(hc=hc, show_finished=True, notifier=Notifier(player=lambda _: None))
    async with app.run_test(size=(140, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        app.terms["t2"]["state"] = "finished"
        await pilot.press("down")
        preview = app.query_one("#preview")
        await wait_for(pilot, lambda: "t2 line 100" in str(preview.render()))
        assert "t2 line 1\n" not in str(preview.render())  # only the bottom that fits



async def test_t_opens_a_ghostty_tab_and_brings_it_back(tmp_path, monkeypatch):
    import hcdash.app as appmod
    from hcdash import ghostty

    calls = []

    async def fake_open_tab(command, tab_id=""):
        calls.append((command, tab_id))
        return ("tab-1", bool(tab_id))

    monkeypatch.setattr(appmod.ghostty, "open_tab", fake_open_tab)
    app = HcDash(hc=scripted_hc(tmp_path, [SNAPSHOT]), notifier=Notifier(player=lambda _: None))
    notes = []
    async with app.run_test(size=(120, 30)) as pilot:
        tree = app.query_one(AgentTree)
        await wait_for(pilot, lambda: tree.cursor_node is not None and tree.cursor_node.data == ("t", "t1"))
        monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
        await pilot.press("down", "t")
        await wait_for(pilot, lambda: len(calls) == 1)
        await pilot.press("t")  # again: bring back the same tab
        await wait_for(pilot, lambda: len(calls) == 2)

        async def refused(command, tab_id=""):
            raise ghostty.GhosttyError("Ghostty を操作する許可がありません")

        monkeypatch.setattr(appmod.ghostty, "open_tab", refused)
        await pilot.press("up", "t")
        await wait_for(pilot, lambda: any("許可" in n for n in notes))
    assert calls[0] == (f"{app.hc} attach t2", "")
    assert calls[1] == (f"{app.hc} attach t2", "tab-1")
    assert len([n for n in notes if "新しいタブ" in n]) == 1


async def test_ghostty_open_tab_passes_arguments_not_script_text(monkeypatch):
    import sys
    from hcdash import ghostty

    seen = {}

    class Proc:
        returncode = 0

        async def communicate(self, data):
            seen["script"] = data.decode()
            return b"new:ABC\n", b""

    async def fake_exec(*args, **kwargs):
        seen["args"] = args
        return Proc()

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ghostty.asyncio, "create_subprocess_exec", fake_exec)
    tab, existing = await ghostty.open_tab("hc attach 'x\"; do shell script \"rm\"'", "")
    assert (tab, existing) == ("ABC", False)
    assert seen["args"][:2] == ("osascript", "-")
    assert seen["args"][2] == "hc attach 'x\"; do shell script \"rm\"'"
    assert "do shell script" not in seen["script"]

    class Refused(Proc):
        returncode = 1

        async def communicate(self, data):
            return b"", b"execution error: Not authorized to send Apple events to Ghostty. (-1743)"

    async def refused_exec(*args, **kwargs):
        return Refused()

    monkeypatch.setattr(ghostty.asyncio, "create_subprocess_exec", refused_exec)
    try:
        await ghostty.open_tab("hc attach t1")
    except ghostty.GhosttyError as e:
        assert "オートメーション" in str(e)
    else:
        raise AssertionError("expected GhosttyError")
