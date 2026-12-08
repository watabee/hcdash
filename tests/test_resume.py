import json
import os
from datetime import datetime, timezone

from hcdash import resume
from hcdash.resume import Session, agent_kind, find_session

CWD = "/w/proj.x"


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def term(addr, created, finished=None, agent="claude", cwd=CWD):
    t = {"address": addr, "cwd": cwd, "argv": [agent], "created_ms": created,
         "state": "finished" if finished else "live"}
    if finished:
        t["finished_ms"] = finished
    return t


def test_agent_kind():
    assert agent_kind({"status": {"app": "claude-code"}}) == "claude"
    assert agent_kind({"argv": ["/opt/bin/codex", "-m", "o3"]}) == "codex"
    assert agent_kind({"agent": "claude"}) == "claude"
    assert agent_kind({"argv": ["zsh"]}) is None


def test_claude_sessions_reads_the_cwd_folder(tmp_path):
    folder = tmp_path / "projects" / "-w-proj-x"
    folder.mkdir(parents=True)
    (folder / "aaa.jsonl").write_text(
        json.dumps({"type": "summary"}) + "\n" + json.dumps({"type": "user", "timestamp": iso(10_000)}) + "\n")
    (folder / "bbb.jsonl").write_text(json.dumps({"type": "summary"}) + "\n")  # no timestamp: skipped
    (folder / "aaa").mkdir()  # subagent transcripts live in a folder: ignored
    assert resume.claude_sessions(CWD, home=str(tmp_path)) == [Session("aaa", CWD, 10_000)]


def test_codex_sessions_skip_other_cwds_and_subagents(tmp_path):
    start = int(datetime(2026, 12, 8, 12, 0).timestamp() * 1000)
    day = tmp_path / "sessions" / "2026" / "12" / "08"
    day.mkdir(parents=True)

    def write(name, cwd, source="cli", sid=None):
        meta = {"type": "session_meta", "timestamp": iso(start),
                "payload": {"id": sid or name, "cwd": cwd, "timestamp": iso(start), "source": source}}
        (day / f"rollout-{name}.jsonl").write_text(json.dumps(meta) + "\n{}\n")

    write("mine", CWD)
    write("elsewhere", "/w/other")
    write("helper", CWD, source={"subagent": {"other": "guardian"}})
    got = resume.codex_sessions(CWD, start - 1000, start + 1000, home=str(tmp_path))
    assert got == [Session("mine", CWD, start)]


def test_find_session_tells_orchestrator_from_worker():
    orch = term("t1", 0, finished=1_000_000)
    worker = term("t2", 100_000, finished=400_000)
    sessions = [
        Session("orch-1", CWD, 2_000),
        Session("worker", CWD, 101_000),
        Session("orch-2", CWD, 500_000),  # after /clear, once the worker had ended
        Session("other-cwd", "/w/other", 3_000),
        Session("too-late", CWD, 2_000_000),
    ]
    terms = [orch, worker]
    assert find_session(orch, terms, sessions).id == "orch-2"
    assert find_session(worker, terms, sessions).id == "worker"


def test_find_session_ignores_other_agent_kinds():
    claude = term("t1", 0, finished=1_000_000)
    codex = term("t2", 100_000, finished=900_000, agent="codex")
    sessions = [Session("c1", CWD, 2_000), Session("c2", CWD, 200_000)]
    assert find_session(claude, [claude, codex], sessions).id == "c2"
    assert find_session(claude, [claude], []) is None


def test_resume_command(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    t = term("t1", 0, finished=1_000_000)
    assert resume.resume_command(t, [t]) == ("claude --resume", False)
    folder = tmp_path / "projects" / "-w-proj-x"
    folder.mkdir(parents=True)
    (folder / "abc.jsonl").write_text(json.dumps({"timestamp": iso(5_000)}) + "\n")
    assert resume.resume_command(t, [t]) == ("claude --resume abc", True)
    assert resume.resume_command(term("t3", 0, finished=1, agent="zsh"), []) is None
    monkeypatch.setenv("CODEX_HOME", os.fspath(tmp_path / "none"))
    assert resume.resume_command(term("t4", 0, finished=1, agent="codex"), []) == ("codex resume", False)
