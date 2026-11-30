"""Simulated past negotiations: six independent conditions, saved with the records, explored by
admins (scenario explorer, Related Negotiations) and read by the Assistant without the opponent's
preferences or value on disagreement (hani2.past_negotiations, hani2.information)."""

import json

import pytest
from conftest import write_settings

from hani2 import information as info
from hani2 import past_negotiations as pn
from hani2 import projects
from hani2.scenarios import registry
from hani2.testing import make_session


def trade():
    return registry.MAKERS["Trade"](0)


def gen(sc, role="Buyer", **choices):
    return pn.generate(sc, pn.settings_for(**{"count": 4, **choices}), self_role=role, seed_text="t")


def session_with(information, scenario="Trade", **kw):
    s = make_session(load=False, **kw)
    s.admin_prefs["information"] = information
    s.load(scenario)
    return s


def tool(s, name):
    return next(t for t in s.tools if t.name == name)


def render(s, name):
    out = s.render_tool(s.tool_state(tool(s, name))["id"])
    return out["view"] if out else None


def shown(s):
    return [t["name"] for t in s.snapshot()["tools"]]


# --------------------------------------------------------------------------- #
# The six conditions                                                           #
# --------------------------------------------------------------------------- #
def test_the_conditions_are_independent():
    sc = trade()
    buyer, seller = (next(u for u in sc.ufuns if u.name == r) for r in ("Buyer", "Seller"))
    rv = buyer.reserved_value
    recs = gen(sc, self_preferences="same", opponent_preferences="any", self_reserved="any", opponent_reserved="same")
    assert len(recs) == 4
    for r in recs:
        assert r["self_role"] == "Buyer"
        assert r["preferences"] == {"Buyer": "same", "Seller": "any"}
        assert r["reserved_modes"] == {"Buyer": "any", "Seller": "same"}
        assert r["similarity"]["Buyer"] == pytest.approx(1.0)
        assert r["reserved_values"]["Seller"] == pytest.approx(float(seller.reserved_value), abs=1e-4)
    assert len({r["reserved_values"]["Buyer"] for r in recs}) > 1  # "any" draws a new value each time
    assert min(r["similarity"]["Seller"] for r in recs) < 0.9  # "any" is unrelated
    # the scenario's own functions are never changed
    assert buyer.reserved_value == rv


def test_agent_choices():
    sc = trade()
    recs = gen(sc, self_agent={"mode": "same", "agent": "ConcederTBNegotiator"},
               opponent_agent={"mode": "variable", "agents": ["BoulwareTBNegotiator", "LinearTBNegotiator"]})
    assert {r["agents"]["Buyer"] for r in recs} == {"ConcederTBNegotiator"}
    assert {r["agents"]["Seller"] for r in recs} <= {"BoulwareTBNegotiator", "LinearTBNegotiator"}
    # same without an agent: one chosen at random, kept for every record
    recs = gen(sc, opponent_agent="same")
    assert len({r["agents"]["Seller"] for r in recs}) == 1
    # runtime with no run-time agent (the generator): varies, and the record says how it was chosen
    recs = gen(sc, opponent_agent="runtime")
    assert all(r["agent_choice"]["Seller"] == "variable" for r in recs)
    recs = pn.generate(sc, pn.settings_for(count=2, opponent_agent="runtime"), self_role="Buyer",
                       runtime={"opponent": "LinearTBNegotiator"})
    assert {r["agents"]["Seller"] for r in recs} == {"LinearTBNegotiator"} and all(r.get("runtime") for r in recs)


def test_keep_full_or_offers():
    sc = trade()
    full = gen(sc, opponent_agent={"mode": "same", "agent": "HybridWithTextNegotiator"}, keep="full")
    assert any(o.get("text") for r in full for o in r["offers"])
    offers = gen(sc, opponent_agent={"mode": "same", "agent": "HybridWithTextNegotiator"}, keep="offers")
    assert all("text" not in o and o["offer"] is not None for r in offers for o in r["offers"])
    assert all(r["keep"] == "offers" for r in offers)


def test_old_names_still_work():
    assert pn.mode("different") == "any"
    c = pn.conditions(info.resolve_settings({"past_negotiations": {"preferences": "different"}})["past_negotiations"])
    assert c["self_preferences"] == c["opponent_preferences"] == "any"


def test_ufun_data_round_trip():
    sc = trade()
    u = sc.ufuns[0]
    v = pn.ufun_from_data(json.loads(json.dumps(pn.ufun_data(u))), sc.outcome_space)
    assert all(abs(float(u(o)) - float(v(o))) < 1e-5 for o in sc.outcome_space.enumerate_or_sample())
    assert pn.similarity(u, v) == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# The file keeps the conditions                                                #
# --------------------------------------------------------------------------- #
def test_the_file_keeps_the_conditions(tmp_path):
    from hani2.scenario_store import save_scenario

    sc = trade()
    folder = tmp_path / "Trade" / "0000Trade"
    save_scenario(sc, folder)
    recs, cond = pn.generate_for(sc, pn.settings_for(count=3, opponent_preferences="any", keep="offers"),
                                 roles=["Buyer", "Seller"])
    info.write_past_file(folder, recs, cond)
    assert info.load_past_conditions(folder)["opponent_preferences"] == "any"
    assert info.load_past_conditions(folder)["roles"] == ["Buyer", "Seller"] and len(recs) == 6
    assert [r["id"] for r in recs] == [f"P{k}" for k in range(1, 7)]
    st = info.build_state(sc, human_index=[u.name for u in sc.ufuns].index("Buyer"),
                          settings={"past_negotiations": {"enabled": True, "human_share": 0}}, scenario_dir=str(folder))
    # only the records of the participant's role, with the file's conditions
    assert st.past_source == "scenario" and {r["self_role"] for r in st.past} == {"Buyer"} and len(st.past) == 3
    assert st.past_conditions["keep"] == "offers"


def test_cli_writes_the_conditions(tmp_path):
    from typer.testing import CliRunner

    from hani2.cli import app
    from hani2.scenario_store import save_scenario

    folder = tmp_path / "Trade" / "0000Trade"
    save_scenario(trade(), folder)
    r = CliRunner().invoke(app, ["scenario", "past", str(folder), "--self-preferences", "same", "--opponent-agent",
                                 "variable", "--opponent-agents", "LinearTBNegotiator", "--keep", "offers", "--all-roles"])
    assert r.exit_code == 0, r.output
    c = info.load_past_conditions(folder)
    assert c["self_preferences"] == "same" and c["opponent_agent"]["agents"] == ["LinearTBNegotiator"]
    assert len(info.load_past_file(folder)) == 20  # 10 (the default) for each role


def test_generate_writes_past_negotiations(tmp_path):
    from typer.testing import CliRunner

    from hani2.cli import app

    r = CliRunner().invoke(app, ["generate", "--type", "Trade", "-n", "1", "--base", str(tmp_path), "--no-cache-inverter",
                                 "--past", "2", "--past-options", '{"opponent_preferences": "same"}'])
    assert r.exit_code == 0, r.output
    folder = tmp_path / "Trade" / "0000Trade"
    assert len(info.load_past_file(folder)) == 2 and info.load_past_conditions(folder)["opponent_preferences"] == "same"


# --------------------------------------------------------------------------- #
# The on/off switch                                                            #
# --------------------------------------------------------------------------- #
def test_the_switch():
    s = session_with({"past_negotiations": {"enabled": True}})
    assert len(s.information.past) == pn.DEFAULT_COUNT
    s = session_with({"past_negotiations": {"enabled": False, "count": 5}})
    assert not s.information.past
    s = session_with({"past_negotiations": {"enabled": True, "count": 3}})
    assert len(s.information.past) == 3


def test_switched_on_without_a_share_the_assistant_holds_them():
    s = session_with({"past_negotiations": {"enabled": True, "count": 4}})
    assert s.information.assistant_past == ["P1", "P2", "P3", "P4"] and not s.information.human_past
    s = session_with({"past_negotiations": {"enabled": True, "count": 4, "human_share": 0.5}})
    assert len(s.information.human_past) == 2


def test_the_switch_merges_over_the_project(hani2_home):
    projects.create_project("PM", defaults={"information": {"past_negotiations": {
        "count": 3, "opponent_preferences": "any", "tool": "everyone"}}})
    projects.create_study("PM/s", information={"past_negotiations": {"enabled": True}})
    s = make_session(study="PM/s")
    p = s.information.settings["past_negotiations"]
    assert len(s.information.past) == 3 and p["opponent_preferences"] == "any" and p["tool"] == "everyone"


def test_the_switch_in_a_study(hani2_home):
    projects.create_project("PN", defaults={"information": {"past_negotiations": {"enabled": False}}})
    projects.create_study("PN/off")
    projects.create_study("PN/on", information={"past_negotiations": {"enabled": True, "count": 2}})
    assert not make_session(study="PN/off").information.past
    assert len(make_session(study="PN/on").information.past) == 2


# --------------------------------------------------------------------------- #
# Related Negotiations: admins by default                                      #
# --------------------------------------------------------------------------- #
ALL_TO_ASSISTANT = {"past_negotiations": {"enabled": True, "count": 4, "human_share": 0.5, "assignment": "first"}}


def test_the_tool_is_for_admins_by_default():
    s = session_with(ALL_TO_ASSISTANT)
    assert "Related Negotiations" not in shown(s)
    a = session_with(ALL_TO_ASSISTANT, is_admin=True)
    assert "Related Negotiations" in shown(a)
    view = json.dumps(render(a, "Related Negotiations"), default=str)
    assert "Opponent got" in view and "How they were generated" in view and "Like your preferences" in view
    assert view.count('"Id": "P') == 4  # an admin sees every record


def test_the_tool_for_everyone_hides_the_opponent():
    s = session_with({"past_negotiations": {**ALL_TO_ASSISTANT["past_negotiations"], "tool": "everyone"}})
    assert "Related Negotiations" in shown(s)
    t = tool(s, "Related Negotiations")
    view = json.dumps(render(s, "Related Negotiations"), default=str)
    assert "Opponent got" not in view and "no-deal" not in view and "Like your preferences" in view
    assert view.count('"Id": "P') == len(s.information.human_past) == 2  # only the records the participant holds
    t.values["show_as"] = "Plot"
    plot = json.dumps(render(s, "Related Negotiations"), default=str)
    assert "Times offered" in plot and "utility space" not in plot  # values offered, not the 2D plot
    assert s.tool_private_to_human(t)  # it shows records the Assistant does not hold
    # read by the Assistant: only its own records, never the opponent's side
    with s.viewing_as("assistant"):
        view = json.dumps(t.view(), default=str)
    assert "Opponent got" not in view and view.count('"Id": "P') == len(s.information.assistant_past)


def test_the_tool_can_show_the_opponent():
    s = session_with({"past_negotiations": {**ALL_TO_ASSISTANT["past_negotiations"], "tool": "everyone",
                                            "tool_opponent": True}})
    t = tool(s, "Related Negotiations")
    t.values["show_as"] = "Plot"
    view = json.dumps(render(s, "Related Negotiations"), default=str)
    assert "Opponent got" in view and "utility space" in view


# --------------------------------------------------------------------------- #
# The Assistant                                                                #
# --------------------------------------------------------------------------- #
def test_the_assistant_never_sees_the_opponent():
    s = session_with({"past_negotiations": {"enabled": True, "count": 3, "human_share": 0, "utilities": "both",
                                            "opponent_preferences": "same", "opponent_reserved": "same",
                                            "opponent_agent": {"mode": "same", "agent": "HybridWithTextNegotiator"}}})
    sa = s.support_agent
    names = [f["function"]["name"] for f in sa.dispatcher.all_schemas()]
    assert {"get_private_information", "show_past_negotiation", "past_negotiation_preferences"} <= set(names)
    priv = sa.dispatcher.execute("get_private_information", {})
    assert priv["past_negotiations_conditions"]["opponent's preferences"].startswith("the same")
    assert all("opponent_utility" not in r for r in priv["past_negotiations_you_hold"])
    one = sa.dispatcher.execute("show_past_negotiation", {"id": "P1"})["negotiation"]
    assert one["final_utilities"].keys() == {"your_side"}
    assert all(not k.endswith("_opponent") for o in one["offers"] for k in o)
    assert any(o.get("message") for o in one["offers"]) and "your_side_preferences_similarity" in one
    assert any("utility_for_you_now" in o for o in one["offers"])
    prefs = sa.dispatcher.execute("past_negotiation_preferences", {"id": "P1"})
    assert prefs["ok"] and "weights" in prefs["preferences"]
    rec = s.information.past_by_id("P1")
    opp = s.information._other_role(rec)
    dumped = json.dumps([priv, one, prefs, s.context("assistant")], default=str)
    assert json.dumps(rec["ufuns"][opp]) not in dumped and "reserved_values" not in dumped
    assert "how_to_use" in json.dumps(s.context("assistant"), default=str)


def test_the_advisor_reads_them_too():
    s = session_with({"past_negotiations": {"enabled": True, "count": 2, "human_share": 0}}, assistant_type="advisor")
    names = [f["function"]["name"] for f in s.support_agent.dispatcher.all_schemas()]
    assert {"get_private_information", "show_past_negotiation", "past_negotiation_preferences"} <= set(names)


# --------------------------------------------------------------------------- #
# Run-time agents                                                              #
# --------------------------------------------------------------------------- #
def test_the_runtime_opponent_plays_them():
    s = session_with({"past_negotiations": {"enabled": True, "count": 2, "human_share": 0, "opponent_agent": "runtime"}},
                     opponent="LinearTBNegotiator")
    assert s.information.past_pending and not s.information.past
    assert "past_negotiations_pending" in s.support_agent.dispatcher.execute("get_private_information", {})
    s.start()
    assert s.wait(lambda: not s.information.past_pending, 30)
    assert len(s.information.past) == 2
    assert {r["agents"][s.information.opponent_role] for r in s.information.past} == {"LinearTBNegotiator"}


def test_the_autopilot_negotiator_plays_your_side(hani2_home):
    write_settings(hani2_home, "autopilot_settings.json", {"allowed": True, "driver": "ConcederTBNegotiator", "step_delay": 0})
    s = session_with({"past_negotiations": {"enabled": True, "count": 2, "self_agent": "runtime"}})
    s.start()
    assert s.wait(lambda: not s.information.past_pending, 30)
    assert {r["agents"][s.information.human_role] for r in s.information.past} == {"ConcederTBNegotiator"}


def test_the_assistant_on_autopilot_plays_your_side(hani2_home, scripted):
    from hani2 import results

    write_settings(hani2_home, "autopilot_settings.json", {"allowed": True, "driver": "Assistant", "step_delay": 0})
    scripted(*([("submit_counter_offer", {"message": "auto"})] * 200))
    s = session_with({"past_negotiations": {"enabled": True, "count": 1, "human_share": 0, "self_agent": "runtime",
                                            "n_steps": 4}}, n_steps=4)
    s.start()
    assert s.wait(lambda: not s.information.past_pending, 60)
    st = s.information
    assert st.past, st.warnings
    rec = st.past[0]
    assert rec["agents"][st.human_role] == "Assistant" and any(o["by"] == st.human_role for o in rec["offers"])
    # the past negotiation wrote no result row, under any user
    assert results.read_all_results().empty


# --------------------------------------------------------------------------- #
# The scenario explorer                                                        #
# --------------------------------------------------------------------------- #
def test_the_explorer_generates_saves_and_shows(hani2_home):
    import time

    from hani2 import admin_scenarios as a
    from hani2.layers import parse_layer
    from hani2.make_scenarios import write_past  # noqa: F401 - the module the CLI uses
    from hani2.scenario_store import base_dir, save_scenario

    folder = base_dir() / "Trade" / "0000Trade"
    save_scenario(trade(), folder)
    d = a.describe_scenario("Trade", parse_layer("settings"), "0000Trade", None)
    tok = d["plot_token"]
    st = a._past_state(tok)
    assert st["can_save"] and st["source"] == "none"
    a.generate_past(tok, {"count": 3, "opponent_preferences": "any", "self_agent": {"mode": "same", "agent": "BoulwareTBNegotiator"}})
    for _ in range(200):
        st = a._past_state(tok)
        if st["status"] != "pending":
            break
        time.sleep(0.05)
    assert st["status"] == "ok" and len(st["negotiations"]) == 3 and st["file"]
    assert st["conditions"]["opponent_preferences"] == "any"
    assert st["conditions_text"]["who negotiated for your side"] == "always BoulwareTBNegotiator"
    n = st["negotiations"][0]
    assert {"self_similarity", "opponent_similarity", "self_reserved", "opponent_reserved", "opponent_utility"} <= set(n)
    det = a.past_detail(tok, n["id"])
    assert det["messages"] and det["figure"]["data"]
    assert len(info.load_past_file(folder)) == 3  # saved with the scenario


# --------------------------------------------------------------------------- #
# What is shown is what was played; nothing leaks or is left behind            #
# --------------------------------------------------------------------------- #
def test_the_old_tool_read_by_the_assistant_hides_the_opponent():
    s = session_with({"past_negotiations": {"enabled": True, "count": 2, "shared": True, "utilities": "both"}})
    t = tool(s, "Past Negotiations")
    assert not s.tool_private_to_human(t)  # every record is the Assistant's too: it may read the tool
    human = json.dumps(render(s, "Past Negotiations"), default=str)
    assert "Opponent got" in human
    read = s.support_agent.dispatcher.execute("read_tool", {"name": "Past Negotiations"})
    assert read["ok"] and "Opponent got" not in json.dumps(read, default=str) and "Worth to opponent" not in json.dumps(read, default=str)


def test_conditions_say_what_was_played():
    # an Advisor does not negotiate: your side's agents varied, and the conditions say so
    s = session_with({"past_negotiations": {"enabled": True, "count": 1, "self_agent": "runtime"}},
                     assistant_type="advisor")
    s.start()
    assert s.wait(lambda: not s.information.past_pending, 30)
    a = s.information.past_conditions["self_agent"]
    assert a["mode"] == "variable" and a["requested"] == "runtime"
    assert "could not play" in pn.conditions_text(s.information.past_conditions)["who negotiated for your side"]
    # files written outside a session say the same
    _, c = pn.generate_for(trade(), pn.settings_for(count=1, opponent_agent="runtime"))
    assert c["opponent_agent"]["mode"] == "variable" and c["opponent_agent"]["requested"] == "runtime"


def test_a_runtime_study_does_not_take_a_file_played_without_runtime_agents(tmp_path):
    from hani2.scenario_store import save_scenario

    sc = trade()
    folder = tmp_path / "Trade" / "0000Trade"
    save_scenario(sc, folder)
    recs, cond = pn.generate_for(sc, pn.settings_for(count=2), roles=["Buyer"])
    info.write_past_file(folder, recs, cond)
    st = info.build_state(sc, human_index=[u.name for u in sc.ufuns].index("Buyer"), scenario_dir=str(folder),
                          settings={"past_negotiations": {"enabled": True, "opponent_agent": "runtime"}})
    assert st.past_pending and not st.past and any("run-time" in w for w in st.warnings)


def test_the_hidden_assistant_session_leaves_nothing_in_a_study(hani2_home, scripted):
    from hani2 import events, results
    from hani2.config import results_root

    write_settings(hani2_home, "autopilot_settings.json", {"allowed": True, "driver": "Assistant", "step_delay": 0})
    scripted(*([("submit_counter_offer", {"message": "auto"})] * 200))
    projects.create_project("PAST", defaults={"information": {"past_negotiations": {
        "enabled": True, "count": 1, "human_share": 0, "self_agent": "runtime", "n_steps": 4}}})
    projects.create_study("PAST/s1")
    s = make_session(study="PAST/s1", n_steps=4)
    s.start()
    assert s.wait(lambda: not s.information.past_pending, 60)
    assert s.information.past and s.information.past[0]["agents"][s.information.human_role] == "Assistant"
    with projects.use_study(s.study_ref):
        assert not any(str(r.get("id", "")).startswith("past:") for r in events.query_sessions())
        assert not any(e.get("session_id", "").startswith("past:") for e in events.query_events(limit=10_000))
        assert not [p.name for p in results_root().iterdir() if p.name.startswith("_past_")]
        assert results.read_all_results().empty
