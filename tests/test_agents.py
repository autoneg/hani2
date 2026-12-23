import json

import pytest
from negmas import ResponseType, SAOResponse
from negmas.outcomes.common import ExtendedOutcome
from negmas.sao import SAONegotiator, SAOState

from hani2.agents import (
    expand_agents,
    get_agent_type,
    make_agent,
    no_accept_none_class,
    no_end_class,
    session_agent_override,
)


def test_groups_expand_and_dedupe():
    pool = expand_agents(":notext,BoulwareTBNegotiator,helpers.AgentK")
    assert pool[0] == "BoulwareTBNegotiator" and pool.count("BoulwareTBNegotiator") == 1
    assert "helpers.AgentK" in pool


def test_query_override_and_group_file(hani2_home):
    assert session_agent_override({"agents": "AspirationNegotiator"}) == ["AspirationNegotiator"]
    g = hani2_home / "db" / "groups"
    g.mkdir(parents=True)
    (g / "finalists.json").write_text(json.dumps(["NaiveTitForTatNegotiator", ":notext"]), encoding="utf-8")
    pool = session_agent_override({"group": "finalists"})
    assert pool[0] == "NaiveTitForTatNegotiator" and "LinearTBNegotiator" in pool


def test_file_spec(tmp_path, monkeypatch):
    (tmp_path / "mine.py").write_text("from negmas.sao import AspirationNegotiator\nclass Mine(AspirationNegotiator):\n    pass\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert get_agent_type("file:mine.Mine").__name__ == "Mine"


def test_make_agent_wraps_and_refuses_none_accept():
    a = make_agent("helpers.AgentK", {"name": "x"}, practice=True)
    assert type(a).__name__.startswith("NoEnd_NoAcceptNone_")


def test_han_groups_when_installed():
    import pytest

    pytest.importorskip("han_agents")
    from hani2 import agents, groups

    years = agents.han_years()
    assert years
    y = years[-1]
    keys = {g["key"] for g in groups.list_groups(groups.OPPONENT)}
    for kind in ("all", "qualified", "finalists", "winners"):
        assert f"han{y}-{kind}" in keys
    every = agents.resolve_agent_group(f"han{y}-all")
    finalists = agents.session_agent_override({"group": f"han{y}-finalists"}) or []
    assert every and set(finalists) <= set(every)
    assert set(agents.expand_agents(f":han{y}-qualified")) <= set(every)
    # an empty group (no winners yet) is still a known group
    assert agents._builtin_known(f":han{y}-winners")


def test_han_groups_without_package(monkeypatch):
    import sys

    from hani2 import agents

    monkeypatch.setitem(sys.modules, "han_agents", None)
    monkeypatch.setitem(sys.modules, "han_agents.registry", None)
    assert agents.han_years() == [] and agents.han_groups() == {}


def test_url_file_specs_need_an_admin(tmp_path, monkeypatch):
    """?opponents=file:... from a browser must not make the server import a .py file for a non-admin."""
    from hani2.agents import session_agent_override

    marker = tmp_path / "ran.txt"
    (tmp_path / "evil.py").write_text(f"open({str(marker)!r}, 'w').write('x')\nclass X: pass\n", encoding="utf-8")
    q = {"opponents": f"file:{tmp_path / 'evil'}.X,BoulwareTBNegotiator"}
    specs = session_agent_override(q, allow_files=False)
    assert specs and not any(str(s).startswith("file:") for s in specs)
    assert not marker.exists()
    assert any(str(s).startswith("file:") for s in session_agent_override(q))  # admins keep the feature


def test_han_group_keys_follow_the_current_year(hani2_home, monkeypatch, tmp_path):
    """The current year (han.current_year) is listed and described from its submissions, even
    without han-agents; a year no source covers is no known group."""
    from conftest import write_settings

    from hani2 import agents, groups

    monkeypatch.setattr(agents, "han_years", lambda: [])
    assert "han2027-all" not in groups.builtin_keys(groups.OPPONENT)
    write_settings(hani2_home, "env.json", {"han": {"current_year": 2027,
                                                    "submissions": {"2027": {"dir": str(tmp_path / "none")}}}})
    keys = groups.builtin_keys(groups.OPPONENT)
    assert {f"han2027-{k}" for k in ("all", "qualified", "finalists", "winners")} <= set(keys)
    assert groups.builtin_description(groups.OPPONENT, "han2027-finalists").endswith("(from the submissions)")
    assert agents.expand_agents(":han2027-all") == []  # no index yet: an empty group, not an error
    assert agents._builtin_known(":han2027-all")
    assert agents.expand_agents(":han2025-all") == []


# --- any agent that runs in a negmas tournament runs as an opponent ----------------------------- #
class _Talker(SAONegotiator):
    """Offers its best outcome with a plain-string message, and records what it was called with."""

    def answer(self, state, *got):
        self.__dict__.setdefault("calls", []).append((state, *got))
        return SAOResponse(ResponseType.REJECT_OFFER, self.ufun.best() if self.ufun else ("x",), "Hello")


class DestAgent(_Talker):
    def __call__(self, state, dest=None):
        return self.answer(state, dest)


class KwargsAgent(_Talker):
    def __call__(self, state, **kwargs):
        return self.answer(state, kwargs["dest"])


class AllKwargsAgent(_Talker):
    def __call__(self, **kwargs):
        return self.answer(kwargs["state"], kwargs["dest"])


class KeywordOnlyAgent(_Talker):
    def __call__(self, state, *, dest):
        return self.answer(state, dest)


class OtherNameAgent(_Talker):
    def __call__(self, state, receiver):
        return self.answer(state, receiver)


class VarArgsAgent(_Talker):
    def __call__(self, *args):
        return self.answer(*args)


class StateOnlyAgent(_Talker):
    def __call__(self, state):
        return self.answer(state)


CALL_FORMS = [DestAgent, KwargsAgent, AllKwargsAgent, KeywordOnlyAgent, OtherNameAgent, VarArgsAgent, StateOnlyAgent]
WRAPPERS = [no_accept_none_class, no_end_class, lambda c: no_end_class(no_accept_none_class(c))]


@pytest.mark.parametrize("wrap", WRAPPERS, ids=["no_accept_none", "no_end", "both"])
@pytest.mark.parametrize("cls", CALL_FORMS, ids=lambda c: c.__name__)
def test_wrappers_call_every_declared_form(cls, wrap):
    agent, state = wrap(cls)(name="a"), SAOState()
    r = agent(state=state, dest="other")  # as negmas calls it
    assert agent.calls == [(state,) if cls is StateOnlyAgent else (state, "other")]  # once, with the destination
    assert (r.response, r.outcome, r.data) == (ResponseType.REJECT_OFFER, ("x",), {"text": "Hello"})


@pytest.mark.parametrize("wrap", WRAPPERS, ids=["no_accept_none", "no_end", "both"])
def test_wrappers_do_not_repeat_a_failing_agent(wrap):
    class Fails(_Talker):
        def __call__(self, state, **kwargs):
            self.answer(state)
            raise TypeError("a bug of the agent")

    agent = wrap(Fails)(name="a")
    with pytest.raises(TypeError, match="a bug of the agent"):
        agent(state=SAOState(), dest="other")
    assert len(agent.calls) == 1


def _returning(response):
    class Fixed(SAONegotiator):
        def __call__(self, state, **kwargs):
            return response

    return Fixed


def test_wrappers_keep_the_text_and_change_only_the_two_refused_responses():
    offer, empty, tabled = ("x",), SAOState(), SAOState(current_offer=("y",))
    accept = no_accept_none_class(_returning(SAOResponse(ResponseType.ACCEPT_OFFER, offer, "deal")))(name="a")
    r = accept(state=empty)
    assert (r.response, r.outcome, r.data) == (ResponseType.REJECT_OFFER, None, {"text": "deal"})
    r = accept(state=tabled)
    assert (r.response, r.outcome, r.data) == (ResponseType.ACCEPT_OFFER, offer, {"text": "deal"})

    leaves = _returning(SAOResponse(ResponseType.END_NEGOTIATION, None, "bye"))
    r = no_end_class(leaves)(name="a")(state=tabled)
    assert (r.response, r.outcome, r.data) == (ResponseType.REJECT_OFFER, None, {"text": "bye"})
    r = no_accept_none_class(leaves)(name="a")(state=tabled)
    assert (r.response, r.data) == (ResponseType.END_NEGOTIATION, {"text": "bye"})


@pytest.mark.parametrize("wrap", WRAPPERS, ids=["no_accept_none", "no_end", "both"])
def test_wrappers_leave_other_data_alone(wrap):
    for data in (None, {"text": "hi", "k": 1}):
        response = SAOResponse(ResponseType.REJECT_OFFER, ("x",), data)
        assert wrap(_returning(response))(name="a")(state=SAOState()) is response
    assert wrap(_returning(SAOResponse(ResponseType.REJECT_OFFER, None, "")))(name="a")(state=SAOState()).data is None
    assert wrap(_returning(None))(name="a")(state=SAOState()) is None  # negmas: timed out
    extended = ExtendedOutcome(("x",), data="hi")
    r = wrap(_returning(SAOResponse(ResponseType.REJECT_OFFER, extended)))(name="a")(state=SAOState())
    assert r.outcome.outcome == ("x",) and r.outcome.data == {"text": "hi"}


@pytest.mark.parametrize("practice", [False, True])
@pytest.mark.parametrize("cls", [KwargsAgent, StateOnlyAgent, OtherNameAgent], ids=lambda c: c.__name__)
def test_a_session_runs_with_a_plain_string_talker(cls, practice, monkeypatch):
    from hani2 import session as session_module
    from hani2.testing import make_session

    monkeypatch.setattr(session_module, "make_agent", lambda spec, *a, **k: make_agent(cls, *a, **{**k, "practice": practice}))
    s = make_session(n_steps=6)
    s.start()
    assert s.wait_for_turn()
    s.play_counters(10, text="my offer")
    assert s.wait_until_done()
    assert not s.mechanism.state.has_error
    assert any(row.text == "Hello" for row in s.mechanism.full_trace)
    said = [h for h in s.history if h.get("by") == "agent" and h.get("text") == "Hello"]
    assert said and all(h["offer"] is not None for h in said)
