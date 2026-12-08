from hcdash.seen import Seen


def term(addr="t1", state="done", turn=1, created=100):
    return {"address": addr, "state": "live", "created_ms": created, "turn": turn,
            "status": {"state": state} if state else None}


def test_unread_after_a_new_turn_and_read_after_seeing():
    seen = Seen()
    seen.baseline({"t1": term()})
    t = term()
    assert not seen.is_unread(t)
    t.update(term(state="working", turn=2))
    assert not seen.is_unread(t)  # working is never unread
    t.update(term(state="done", turn=2))
    assert seen.is_unread(t)
    assert seen.see(t) and not seen.see(t)
    assert not seen.is_unread(t)
    t.update(term(state="blocked", turn=2))  # same turn, now needs a person
    assert seen.is_unread(t)


def test_idle_finished_and_new_terminals():
    seen = Seen()
    seen.baseline({})
    assert not seen.is_unread(term(state="idle"))
    assert not seen.is_unread({**term(), "state": "finished"})
    assert seen.is_unread(term(addr="t9"))  # never seen
    seen.see(term(addr="t9"))
    assert seen.is_unread(term(addr="t9", created=999))  # address reused by a new terminal


def test_saved_between_runs_and_pruned(tmp_path):
    path = str(tmp_path / "state" / "seen.json")
    first = Seen(path)
    assert first.fresh
    first.baseline({"t1": term(), "t2": term(addr="t2")})
    again = Seen(path)
    assert not again.fresh
    again.baseline({"t1": term(turn=5)})  # not the first run: no baseline
    assert again.is_unread(term(turn=5))
    again.prune({"t1": term()})
    assert list(Seen(path).entries) == ["t1"]


def test_unreadable_file_starts_fresh(tmp_path):
    path = tmp_path / "seen.json"
    path.write_text("{broken")
    assert Seen(str(path)).fresh
