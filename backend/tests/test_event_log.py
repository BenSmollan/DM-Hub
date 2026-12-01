from datetime import datetime, timedelta, timezone

from app.db import session_scope
from app.events.log import EventLog, NewEvent
from app.models import Campaign


def make_log():
    with session_scope() as s:
        c = Campaign(name="t")
        s.add(c)
        s.flush()
        cid = c.id
    return EventLog(cid)


def add(log, term):
    return log.append([NewEvent("vocab_add", {"term": term}, f"+{term}")], actor="dm", tool="add_vocab", session_id=None)


def terms(log):
    return sorted(v["term"] for v in log.state["vocab"].values())


def test_append_and_fold(db_url):
    log = make_log()
    add(log, "Strahd")
    add(log, "Barovia")
    assert terms(log) == ["Barovia", "Strahd"]
    # a fresh log replaying from the database derives the same state
    assert EventLog(log.campaign_id).state == log.state


def test_undo_redo_chain(db_url):
    log = make_log()
    add(log, "A")
    add(log, "B")
    log.undo()
    assert terms(log) == ["A"]
    log.undo()
    assert terms(log) == []
    assert log.undo() is None  # nothing left
    log.redo()
    assert terms(log) == ["A"]
    log.redo()
    assert terms(log) == ["A", "B"]
    assert log.redo() is None
    log.undo()
    assert terms(log) == ["A"]
    # state survives a restart
    assert terms(EventLog(log.campaign_id)) == ["A"]


def test_new_action_clears_redo(db_url):
    log = make_log()
    add(log, "A")
    log.undo()
    add(log, "C")
    assert log.redo() is None
    assert terms(log) == ["C"]


def test_undo_specific_group_and_non_undoable(db_url):
    log = make_log()
    g1 = add(log, "A")
    log.append([NewEvent("vocab_add", {"term": "Seed"})], actor="system", tool="seed", session_id=None, undoable=False)
    add(log, "B")
    log.undo(g1)
    assert terms(log) == ["B", "Seed"]
    log.undo()
    log.undo()  # seed group is skipped, so nothing more to undo
    assert terms(log) == ["Seed"]


def test_rewind_is_one_undo_step(db_url):
    log = make_log()
    add(log, "Old")
    # backdate the first event so it falls outside the rewind window
    log.events[0]["ts"] = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    add(log, "New1")
    add(log, "New2")
    log.rewind(datetime.now(timezone.utc) - timedelta(minutes=5))
    assert terms(log) == ["Old"]
    log.redo()  # undoing the rewind restores everything
    assert terms(log) == ["New1", "New2", "Old"]


def test_state_at(db_url):
    log = make_log()
    add(log, "A")
    mid = datetime.now(timezone.utc)
    add(log, "B")
    assert sorted(v["term"] for v in log.state_at(mid)["vocab"].values()) == ["A"]
