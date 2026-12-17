import csv
import time

from negmas import ResponseType, SAOResponse

from hani2.session import NegotiationSession
from hani2.testing import make_session


def rows(home, user="tester"):
    with open(home / "db" / user / "results.csv") as fh:
        return list(csv.DictReader(fh))


def test_counter_offers_until_the_end(hani2_home):
    s = make_session(n_steps=6)
    assert s.phase == "ready" and s.scenario is not None
    s.start()
    assert s.wait_for_turn()
    assert s.partner_offer() is not None
    s.play_counters(10, text="my offer")
    assert s.wait_until_done()
    assert s.result["status"] in ("timedout", "success", "broken")
    r = rows(hani2_home)
    assert len(r) == 1 and r[0]["agent_type"] == "BoulwareTBNegotiator"
    assert int(r[0]["n_human_actions"]) >= 1
    assert (hani2_home / "db" / "tester" / "logs").is_dir()
    texts = [h.get("text") for h in s.history if h.get("by") == "human"]
    assert "my offer" in texts


def test_accept_reaches_agreement(hani2_home):
    s = make_session()
    s.start()
    s.wait_for_turn()
    assert s.accept()
    assert s.wait_until_done()
    assert s.result["status"] == "success" and s.result["ended_by"] == "human"
    assert rows(hani2_home)[0]["status"] == "success"


def test_end_by_human(hani2_home):
    s = make_session()
    s.start()
    s.wait_for_turn()
    s.end()
    s.wait_until_done()
    assert s.result["status"] == "broken" and s.result["ended_by"] == "human"


def test_draft_validation_and_utility():
    s = make_session()
    s.start()
    s.wait_for_turn()
    issue = s.issues[0]
    good = list(issue.all)[0]
    r = s.set_draft({issue.name.lower(): good})  # case-insensitive issue names
    assert r["ok"] and s.draft[issue.name] == good
    bad = s.set_draft({issue.name: "not-a-value"})
    assert not bad["ok"]
    assert s.set_draft({"nonsense": 1})["unrecognised"] == ["nonsense"]
    assert 0 <= s.utility(s.draft_outcome()) <= 1


def test_draft_rejects_out_of_range_and_partial_numbers():
    from negmas import make_issue, make_os

    from hani2.testing import TestSession

    os_ = make_os([make_issue((1, 10), "Quantity"), make_issue((0.0, 10.0), "Price")])  # a range and a continuous issue

    class Continuous(TestSession):
        issues = property(lambda self: list(os_.issues))

    s = make_session(session_class=Continuous)
    assert s.set_draft({"Quantity": 3, "Price": 2.5})["ok"]
    for name, above in (("Quantity", 11), ("Price", 10.01)):
        for bad in (above, -1, float("nan"), float("inf"), None, "", "-", "1e"):
            for r in (s.set_draft({name: bad}), s.draft_input(name, bad)):
                assert not r["ok"] and not r["applied"], (name, bad)
    assert s.draft == {"Quantity": 3, "Price": 2.5}
    assert s.draft_input("Price", 10.0)["ok"] and s.draft["Price"] == 10.0


def test_text_only_requires_message():
    s = make_session(is_admin=True)
    s.start()
    s.wait_for_turn()
    assert not s.send_counter(text="", text_only=True)["ok"]
    assert s.send_counter(text="just talking", text_only=True)["ok"]
    s.wait_for_turn()
    mine = [h for h in s.history if h.get("by") == "human"]
    assert mine[-1]["text"] == "just talking" and mine[-1]["offer"] is None


def test_text_only_mode_holds_for_participants_whatever_the_client_sends():
    s = make_session(is_admin=False)
    s.admin_prefs["text_only_mode"] = True
    s.start()
    s.wait_for_turn()
    assert s.send_counter(text="just talking", text_only=True)["ok"]  # the browser always sends the flag
    s.wait_for_turn()
    mine = [h for h in s.history if h.get("by") == "human"]
    assert mine[-1]["offer"] is None  # never the hidden, pre-filled draft


def test_timeout_sends_reject_and_finishes():
    s = make_session(n_steps=None, time_limit=2)
    s.start()
    assert s.wait_until_done(timeout=60), (s.phase, getattr(s, "_finishing", None), s.mechanism and s.mechanism.state)
    assert s.result["status"] in ("timedout", "broken")


def test_time_limit_ends_a_round_whose_first_mover_never_acts(monkeypatch):
    """The participant moves first and does nothing: negmas has not started its clock when the limit passes."""
    monkeypatch.setattr(NegotiationSession, "human_index", property(lambda self: 0))
    s = make_session(n_steps=None, time_limit=1)
    s.start()
    assert s.wait_for_turn() and not s.mechanism.full_trace
    assert s.wait_until_done(timeout=30), (s.phase, s.thinking, s.mechanism.state)
    assert s.result["status"] == "timedout"


def test_time_limit_counts_from_the_countdown_not_the_first_step(monkeypatch):
    """A slow start: the opponent's first step comes after the limit has already passed."""
    reveal = NegotiationSession._reveal_own_preferences

    def slow(self):
        reveal(self)
        assert self.wait(lambda: time.time() > self.deadline, 30)

    monkeypatch.setattr(NegotiationSession, "_reveal_own_preferences", slow)
    s = make_session(n_steps=None, time_limit=1)
    s.start()
    assert s.wait_until_done(timeout=30), (s.phase, s.thinking, s.mechanism.state)
    assert s.result["status"] == "timedout"


def test_the_time_limit_is_checked_again_until_the_round_ends(monkeypatch):
    """One "time's up" action that does not end the round is not the last one."""
    s = make_session(n_steps=None, time_limit=1)
    act, calls = s.act, []

    def lost_once(response, *args):
        calls.append(response)
        return act(response, *args) if len(calls) > 1 else False

    monkeypatch.setattr(s, "act", lost_once)
    s.start()
    assert s.wait_until_done(timeout=30), (s.phase, calls)
    assert len(calls) > 1 and s.result["status"] == "timedout"


def test_an_accepted_action_is_never_dropped():
    """The human's action meets a step that is just finishing: it waits for it."""
    s = make_session()
    s.start()
    assert s.wait_for_turn()
    with s.step_lock:
        assert s.end()
        time.sleep(0.3)  # the action reaches the lock while it is held
    assert s.wait_until_done(timeout=30), (s.phase, s.thinking)
    assert s.result["ended_by"] == "human"


def test_the_turn_opens_only_once_the_step_is_over():
    """While the step lock is held the turn is not shown as open."""
    s = make_session()
    real, seen = s.step_lock, []

    class Lock:
        acquire, locked = real.acquire, real.locked

        def release(self):
            seen.append(s.is_my_turn() and not s.thinking)
            real.release()

        def __enter__(self):
            return real.acquire()

        def __exit__(self, *exc):
            self.release()

    s.step_lock = Lock()
    s.start()
    assert s.wait_for_turn()
    assert s.send_counter()["ok"]
    assert s.wait_for_turn()
    assert len(seen) >= 3 and not any(seen)


def test_a_refused_action_pushes_the_real_state():
    s = make_session()
    s.start()
    assert s.wait_for_turn()
    s.thinking = True
    before = s.hub.state_pushes
    assert not s.end()
    assert s.hub.state_pushes == before + 1


def test_load_is_refused_while_running():
    s = make_session()
    s.start()
    s.wait_for_turn()
    name = s._scenario_name()
    s.load("Island")
    assert s._scenario_name() == name and s.phase == "running"


def test_next_negotiation_after_end():
    s = make_session()
    s.start()
    s.wait_for_turn()
    s.end()
    s.wait_until_done()
    s.load("Grocery")
    assert s.phase == "ready" and s._scenario_name().startswith("Grocery")
    assert s.history == []


def test_snapshot_is_json_safe():
    import json

    from hani2.hub import _dumps

    s = make_session()
    s.start()
    s.wait_for_turn()
    json.loads(_dumps({"type": "state", "state": s.snapshot()}))


def test_human_placeholder_runs_tool_hooks():
    s = make_session()
    seen = []
    s.start()
    s.wait_for_turn()
    s.tools[0].action_to_execute = lambda ss, nmi, a: seen.append(a.response)
    s.send_counter()
    s.wait_for_turn()
    assert seen and seen[0] == ResponseType.REJECT_OFFER


def test_new_scenario_resets_the_last_offer():
    s = make_session(scenario_type="Island")
    s.start()
    s.wait_for_turn()
    s.send_counter()
    s.wait_for_turn()
    s.end()
    s.wait_until_done()
    s.load("Grocery")
    s.start()
    s.wait_for_turn()
    assert s.scenario.outcome_space.is_valid(s.draft_outcome())
    assert s.send_counter()["ok"]
    s.wait_for_turn()
    assert s.phase == "running"


def test_invalid_offer_is_refused():
    s = make_session()
    s.start()
    s.wait_for_turn()
    s.draft[s.issues[0].name] = "nonsense"
    r = s.send_counter()
    assert not r["ok"] and s.is_my_turn()


def test_webmcp_policy(hani2_home):
    from conftest import write_settings

    assert make_session().snapshot()["webmcp"] == {"enabled": True, "actions": True}
    p = make_session(user="prolific_W1", mode="guest", partner=None, query={"noautostart": "1"})
    assert p.snapshot()["webmcp"]["enabled"] is False  # studies are protected by default
    write_settings(hani2_home, "env.json", {"webmcp": {"actions": False, "studies": True}})
    assert make_session().snapshot()["webmcp"] == {"enabled": True, "actions": False}
    p2 = make_session(user="prolific_W2", mode="guest", partner=None, query={"noautostart": "1"})
    assert p2.snapshot()["webmcp"]["enabled"] is True


def test_no_support_agent_experiment(hani2_home, monkeypatch):
    from typer.testing import CliRunner

    from hani2.cli import app

    r = CliRunner().invoke(app, ["experiment", "create", "han", "--no-support-agent", "--no-webmcp"])
    assert r.exit_code == 0, r.output
    monkeypatch.setenv("HANI2_EXPERIMENT", "han")
    from hani2.session import NegotiationSession

    s = NegotiationSession("x", "alice", query={"agents": "BoulwareTBNegotiator"})
    s.load()
    snap = s.snapshot()
    assert s.support_agent is None and snap["support"] is None
    assert snap["autopilot"]["available"] is False and snap["webmcp"]["enabled"] is False
    s.start()


def test_refused_actions_leave_no_trace():
    """End / send / accept refused (not the human's turn) change nothing and log nothing."""
    from hani2 import events as ev_mod

    s = make_session()
    s.start()
    s.wait_for_turn()
    s.set_draft_text("my typed message")
    last = s.human_last_offer
    n_events = len(ev_mod.query_events(session_id=s.sid))
    with s.lock:
        s.thinking = True  # the opponent is still thinking: every human action is refused
    assert s.end() is False
    assert not s.ss.get("human_ended_negotiation")
    assert s.send_counter()["ok"] is False
    assert s.draft_text == "my typed message" and s.human_last_offer == last
    assert s.accept() is False
    assert len(ev_mod.query_events(session_id=s.sid)) == n_events


def test_a_bad_collapsed_layout_is_refused_and_start_still_works():
    s = make_session()
    assert s.set_layout(collapsed=5)["ok"] is False
    assert s.set_layout(collapsed=["side"])["ok"]
    s.start()
    s.wait_for_turn()
    assert s.phase == "running"
