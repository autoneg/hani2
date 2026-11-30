"""The Assistant's lifecycle hooks (on_start, on_turn, on_end, with the negotiation state) and the
``starting_offer`` ability: on_turn's offer and message start the participant's action panel."""

from __future__ import annotations

import time

from hani2.assistant import Advisor, Assistant, TurnReply
from hani2.support_agent.capabilities import ADVISOR_CAPABILITIES
from hani2.support_agent.settings import DEFAULT_CAPABILITIES
from hani2.testing import make_session

ON = {"capabilities": {**DEFAULT_CAPABILITIES, "starting_offer": True}}


def _other_offer(s) -> dict:
    """A valid offer that differs from the usual start (the participant's best outcome) on the first issue."""
    best = s.outcome_to_dict(s.human_ufun.best())
    first = s.issues[0]
    other = next(v for v in first.all if str(v) != str(best[first.name]))
    return s.outcome_to_dict(tuple(other if i is first else s._coerce(i, best[i.name]) for i in s.issues))


class Starter(Assistant):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls = []

    def on_start(self, state):
        self.calls.append(("start", state))
        return "Let's begin."

    def on_turn(self, state):
        self.calls.append(("turn", state))
        return TurnReply(say="My pick for you.", offer=_other_offer(self.session), message="How about this?")

    def on_end(self):
        return "Done."


class SlowStarter(Assistant):
    def on_turn(self):
        time.sleep(1.0)
        return {"say": "Late.", "offer": _other_offer(self.session)}


class PartialStarter(Assistant):
    def on_turn(self):
        return {"offer": {self.session.issues[0].name: "not a value"}}


class StartingAdvisor(Advisor):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seen = []

    def on_turn(self, state):
        self.seen.append(state)
        return {"offer": _other_offer(self.session)}


def _first_turn(s):
    s.start()
    assert s.wait_for_turn()
    s.wait_agent_idle()


def test_on_turn_sets_the_starting_offer_and_message():
    s = make_session(agent_class=f"{__file__}:Starter", assistant_settings=ON)
    _first_turn(s)
    assert s.draft == _other_offer(s) and s.draft_text == "How about this?"
    texts = [m["text"] for m in s.chat]
    assert "Let's begin." in texts and texts.count("My pick for you.") == 1  # on_turn ran once for the turn
    calls = s.support_agent.calls
    kinds = [k for k, _ in calls]
    assert kinds[:2] == ["start", "turn"]
    assert all(isinstance(st, dict) and "issues" in st for _, st in calls)  # the state comes along


def test_without_the_ability_the_panel_starts_as_usual():
    s = make_session(agent_class=f"{__file__}:Starter")
    _first_turn(s)
    assert s.draft == s.outcome_to_dict(s.human_ufun.best()) and s.draft_text == ""
    assert [m["text"] for m in s.chat].count("My pick for you.") == 1  # still says it, once
    assert not s.support_agent.answers_starting_offer()


def test_the_participant_can_switch_off_filling_the_offer():
    s = make_session(agent_class=f"{__file__}:Starter", assistant_settings=ON)
    sa = s.support_agent
    sa.capabilities.set_user_capability("fill_offer", False)
    _first_turn(s)
    assert s.draft == s.outcome_to_dict(s.human_ufun.best())  # the offer is theirs
    assert s.draft_text == "How about this?"  # the message is still filled (fill_text is on)


def test_a_late_answer_leaves_the_usual_start():
    s = make_session(agent_class=f"{__file__}:SlowStarter",
                     assistant_settings={**ON, "starting_offer_wait": 0.1})
    _first_turn(s)
    assert s.draft == s.outcome_to_dict(s.human_ufun.best())
    s.wait(lambda: any(m["text"] == "Late." for m in s.chat), 5)  # what it says still arrives
    assert s.draft == s.outcome_to_dict(s.human_ufun.best())


def test_invalid_values_keep_the_usual_start():
    s = make_session(agent_class=f"{__file__}:PartialStarter", assistant_settings=ON)
    _first_turn(s)
    assert s.draft == s.outcome_to_dict(s.human_ufun.best())


def test_an_advisor_sets_the_starting_offer_and_fills_the_offer_when_asked():
    s = make_session(agent_class=f"{__file__}:StartingAdvisor", assistant_type="advisor", assistant_settings=ON)
    assert {"fill_offer", "fill_text", "starting_offer"} <= ADVISOR_CAPABILITIES
    assert "submit_counter" not in ADVISOR_CAPABILITIES and "accept" not in ADVISOR_CAPABILITIES
    _first_turn(s)
    assert s.draft == _other_offer(s) and s.support_agent.seen and "issues" in s.support_agent.seen[0]
    sa = s.support_agent
    best = s.outcome_to_dict(s.human_ufun.best())
    assert sa.set_offer(best)["ok"] and s.draft == best
    assert sa.set_message("Deal?")["ok"] and s.draft_text == "Deal?"
    assert not sa.dispatcher.execute("submit_counter_offer", {})["ok"]  # it never sends


def test_turn_reply_coerce():
    assert TurnReply.coerce(None) is None and TurnReply.coerce("  ") is None
    assert TurnReply.coerce("hi") == TurnReply(say="hi")
    assert TurnReply.coerce({"offer": {"a": 1}, "message": ""}) == TurnReply(offer={"a": 1}, message="")


class Counting(Assistant):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.turns = 0

    def on_turn(self):
        self.turns += 1
        return {"offer": _other_offer(self.session)}


def test_every_later_turn_starts_with_the_assistants_offer():
    s = make_session(agent_class=f"{__file__}:Counting", assistant_settings=ON, n_steps=10)
    _first_turn(s)
    sa = s.support_agent
    best = s.outcome_to_dict(s.human_ufun.best())
    s.set_draft(best)
    assert s.draft == best
    turns = sa.turns
    assert s.send_counter()["ok"]
    s.wait(lambda: sa.turns > turns or s.phase != "running", 10)
    assert s.wait_for_turn() and s.phase == "running"
    s.wait_agent_idle()
    assert sa.turns == turns + 1  # once for the turn
    assert s.draft == _other_offer(s) and not s.thinking  # not the offer just sent


def test_the_participants_own_edits_are_kept():
    s = make_session(agent_class=f"{__file__}:Counting", assistant_settings=ON, n_steps=10)
    _first_turn(s)
    best = s.outcome_to_dict(s.human_ufun.best())
    s.set_draft(best)
    s._draft_edited = True  # they edited it (again) after sending, while the opponent thought
    s._apply_starting_offer(TurnReply(offer=_other_offer(s), message="x"))
    assert s.draft == best and s.draft_text == ""


# --------------------------------------------------------------------------- the built-in Advisor's word
def _advisor_turn(**settings):
    s = make_session(assistant_type="advisor", assistant_settings=settings)
    assert type(s.support_agent) is Advisor
    _first_turn(s)
    return s, [m["text"] for m in s.chat if m["user"] != "You"]


def test_the_built_in_advisor_comments_on_each_offer():
    s, said = _advisor_turn()
    assert said and said[-1].startswith("Their offer is worth") and "I started" not in said[-1]
    assert s.draft == s.outcome_to_dict(s.human_ufun.best())  # without the ability the panel starts as usual


def test_with_the_ability_the_built_in_advisor_starts_the_counter_offer():
    s, said = _advisor_turn(**ON)
    assert "I started your counter-offer" in said[-1]
    assert s.draft and s.utility(s.draft_outcome()) is not None


def test_the_built_in_advisors_comments_can_be_switched_off():
    s, said = _advisor_turn(advisor_turn_notes=False)
    assert not any(t.startswith("Their offer is worth") for t in said)
    assert not s.support_agent.answers_starting_offer()
