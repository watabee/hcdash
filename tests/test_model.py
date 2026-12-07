from hcdash import model
from hcdash.notify import Notifier


def term(addr, parent=None, cwd="/w/proj", state="live", status="working", created=0, **kw):
    t = {
        "address": addr,
        "name": f"n-{addr}",
        "parent": parent,
        "cwd": cwd,
        "state": state,
        "status": {"app": "claude-code", "state": status} if status else None,
        "created_ms": created,
    }
    t.update(kw)
    return t


def event(addr, etype, data):
    return {"jsonrpc": "2.0", "method": "event", "params": {"terminal": addr, "type": etype, "data": data, "seq": 1}}


def test_snapshot_replaces_terminals():
    terms = {"old": term("old")}
    res = model.apply_line(terms, {"channel": None, "seq": 1, "terminals": [term("t1"), term("t2")]})
    assert res.snapshot and set(terms) == {"t1", "t2"}


def test_status_event_merges_and_alerts_on_done():
    terms = {"t1": term("t1", status="working")}
    res = model.apply_line(terms, event("t1", "status", {"status": {"app": "claude-code", "state": "done"}, "status_ms": 5}))
    assert res.alert == "done"
    assert model.status_state(terms["t1"]) == "done"
    assert terms["t1"]["status_ms"] == 5


def test_blocked_alert_and_message():
    terms = {"t1": term("t1", status="working")}
    res = model.apply_line(
        terms,
        event("t1", "status", {"status": {"state": "blocked", "kind": "permission", "msg": "approve Write"}}),
    )
    assert res.alert == "blocked"
    assert model.status_msg(terms["t1"]) == "permission: approve Write"


def test_alert_rules():
    assert model.alert_for(None, "idle") is None  # startup
    assert model.alert_for("working", "idle") == "done"
    assert model.alert_for("done", "done") is None
    assert model.alert_for("idle", "working") is None
    assert model.alert_for("idle", "error") == "error"


def test_created_finished_removed():
    terms = {}
    model.apply_line(terms, event("t9", "created", term("t9", status=None)))
    assert "t9" in terms
    model.apply_line(terms, event("t9", "finished", {"exit_code": 0, "reason": "exited"}))
    assert model.display_state(terms["t9"]) == "finished"
    model.apply_line(terms, event("t9", "removed", {}))
    assert "t9" not in terms


def test_unknown_event_or_terminal_requests_fetch():
    terms = {"t1": term("t1")}
    assert model.apply_line(terms, event("t1", "labels", {"x": 1})).fetch == "t1"
    assert model.apply_line(terms, event("zz", "status", {})).fetch == "zz"
    assert model.apply_line(terms, {"method": "heartbeat"}).fetch is None


def test_tree_and_grouping():
    terms = {
        "t1": term("t1", cwd="/w/b", created=1),
        "t2": term("t2", parent="t1", cwd="/w/b/sub", created=2),
        "t3": term("t3", parent="t2", cwd="/w/b", created=3),
        "t4": term("t4", cwd="/w/a", created=4),
        "t5": term("t5", parent="gone", cwd="/w/a", created=5),
    }
    groups = model.build_groups(terms)
    assert [g.name for g in groups] == ["a", "b"]
    a, b = groups
    assert [r.term["address"] for r in a.roots] == ["t4", "t5"]
    (root,) = b.roots
    assert root.children[0].term["address"] == "t2"  # child follows root's project
    assert root.children[0].children[0].term["address"] == "t3"


def test_finished_hidden_unless_requested():
    terms = {
        "t1": term("t1", state="finished", created=1),
        "t2": term("t2", parent="t1", created=2),
    }
    hidden = model.build_groups(terms)
    assert [r.term["address"] for r in hidden[0].roots] == ["t2"]
    shown = model.build_groups(terms, show_finished=True)
    assert shown[0].roots[0].children[0].term["address"] == "t2"


def test_structure_key_ignores_status():
    terms = {"t1": term("t1"), "t2": term("t2", parent="t1")}
    k1 = model.structure_key(model.build_groups(terms))
    terms["t2"]["status"] = {"state": "done"}
    assert model.structure_key(model.build_groups(terms)) == k1


def test_notifier_throttles_by_priority():
    played = []
    now = [0.0]
    n = Notifier(player=played.append, clock=lambda: now[0])
    assert n.alert("done")
    assert not n.alert("done")  # within window
    assert n.alert("blocked")  # more urgent
    now[0] = 10
    assert n.alert("done")
    n.muted = True
    now[0] = 20
    assert not n.alert("error")
    assert len(played) == 3
