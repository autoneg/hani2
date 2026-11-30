"""The two Assistant types: the Advisor (only talks, fixed screen) and the Copilot (the full Assistant)."""

from __future__ import annotations

import base64
import time

import pytest

from hani2 import assistant_types
from hani2.assistant import Advisor, Assistant, Copilot
from hani2.support_agent.capabilities import ADVISOR_CAPABILITIES
from hani2.testing import make_session


def advisor(agent_class: str | None = None, **kw):
    return make_session(agent_class=agent_class, assistant_type="advisor", **kw)


def wait(cond, timeout: float = 10.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def chat(s, text: str) -> dict:
    n = len(s.chat)
    s.user_chat(text)
    wait(lambda: len(s.chat) > n + 1 or (len(s.chat) > n and s.chat[-1]["user"] != "You"))
    return s.chat[-1]


def names(s) -> set[str]:
    return {f["function"]["name"] for f in s.support_agent.dispatcher.schemas()}


# --------------------------------------------------------------------------- the types
def test_names_and_classes():
    assert assistant_types.LABELS == {"copilot": "Copilot", "advisor": "Advisor"}
    assert Copilot is Assistant and issubclass(Advisor, Assistant)
    assert assistant_types.class_type(Advisor) == "advisor" and assistant_types.class_type(Assistant) == "copilot"
    assert assistant_types.normalise("chat") == "advisor" and assistant_types.normalise("full") == "copilot"
    assert assistant_types.normalise(None) == "copilot" and not assistant_types.valid("robot")


def test_a_copilot_study_by_default():
    s = make_session()
    assert s.assistant_type == "copilot" and s.snapshot()["assistant_type"] == "copilot"
    assert type(s.support_agent) is Assistant and s.layout["view"] == "simple"


def test_the_built_in_advisor_in_an_advisor_study():
    s = advisor()
    assert type(s.support_agent) is Advisor and s.support_agent.name == "Advisor"
    snap = s.snapshot()
    assert snap["assistant_type"] == "advisor" and snap["layout"]["view"] == "advisor" and snap["layout"]["locked"]


def test_only_assistants_of_the_studys_type_run():
    s = advisor("level1_hello:HelloAgent")  # a Copilot in an Advisor study
    assert s.support_agent is None and "is a Copilot" in s.assistant_error and "advisor" in s.assistant_error
    s = make_session(agent_class="advisor1_echo:EchoAdvisor")  # an Advisor in a Copilot study
    assert s.support_agent is None and "is an Advisor" in s.assistant_error


def test_an_admin_tries_the_other_type_from_the_url():
    s = make_session(agent_class="advisor1_echo:EchoAdvisor", is_admin=True, query={"assistant_type": "advisor"})
    assert s.assistant_type == "advisor" and type(s.support_agent).__name__ == "EchoAdvisor"
    s = make_session(query={"assistant_type": "advisor"})  # not an admin: the study decides
    assert s.assistant_type == "copilot"


# --------------------------------------------------------------------------- the fixed screen
def test_the_screen_is_fixed_and_shows_only_the_scenario_information():
    s = advisor("advisor1_echo:EchoAdvisor", is_admin=True)
    assert {t.name for t in s.tools} <= set(assistant_types.ADVISOR_TOOLS)
    assert {"Preferences", "Scenario Info"} <= {t.name for t in s.tools}
    assert not s.set_layout(view="full")["ok"] and s.layout["view"] == "advisor"
    for key in ("layout_view", "assistant_autonomy", "assistant_abilities"):
        assert not s.may_adjust(key)  # not even an admin
    assert s.may_adjust("assistant_switch")
    from hani2.server import _dispatch

    _dispatch(s, {"type": "layout", "view": "full"})
    _dispatch(s, {"type": "tool_layout", "op": "hide", "name": "Preferences"})
    assert s.layout["view"] == "advisor" and all(s.tool_state(t)["visible"] for t in s.tools)
    snap = s.snapshot()
    assert not snap["settings"]["allow_tool_switch"] and not snap["settings"]["allow_moving_tools"]
    assert snap["tool_maximize"] == "off"
    assert snap["interface"]["assistant"]["style"] == "panel" and not snap["interface"]["assistant"]["choice"]
    from hani2.tools.registry import addable_tool_specs

    assert addable_tool_specs(s) == []


def test_the_advisor_does_not_drive_the_autopilot():
    s = advisor("advisor1_echo:EchoAdvisor")
    assert not s.snapshot()["autopilot"]["available"] or s.snapshot()["autopilot"]["driver"] != "support_agent"
    r = s.set_autopilot(True, "support_agent")
    assert not r["ok"]


# --------------------------------------------------------------------------- what it may do
def test_the_advisor_only_talks_and_fills_in_whatever_the_admin_grants():
    everything = {c: True for c in ("fill_offer", "submit_counter", "accept", "highlight", "layout", "panels",
                                    "tool_use", "tool_add", "interface", "pin", "llm_features")}
    s = advisor(assistant_settings={"capabilities": everything})
    a = s.support_agent
    assert {c.value for c in a.capabilities.effective()} <= ADVISOR_CAPABILITIES
    assert names(s) <= {"message_user", "ask_user", "send_toast", "get_negotiation_state", "send_chart",
                        "get_private_information", "list_model_sequences", "use_model_sequence",
                        "set_offer", "set_message_text"}  # it fills in the offer when asked, never sends it
    a.highlight("accept", "here")
    assert not s.highlights  # refused: an Advisor never touches the screen
    assert not a.set_layout(view="full").get("ok")
    assert not a.dispatcher.execute("submit_counter_offer", {})["ok"]
    assert not a.dispatcher.execute("accept_offer", {})["ok"]
    a.show_on_board("a recommendation")
    assert s.board == "" and s.chat[-1]["text"] == "a recommendation"  # no status board: it goes to the chat
    assert a.write_message(None) is None and a.offer_from_message("Price: 3") is None
    caps = {c["key"] for c in a.client_state()["capabilities"] if c["on"]}
    assert caps <= ADVISOR_CAPABILITIES


# --------------------------------------------------------------------------- the tutorial
def test_level1_echo():
    s = advisor("advisor1_echo:EchoAdvisor")
    assert chat(s, "hi")["text"] == "You said: hi"


def test_level2_rules_read_the_negotiation():
    s = advisor("advisor2_rules:RulesAdvisor")
    assert "not made an offer" in chat(s, "and now?")["text"]
    s.start()
    s.wait_for_turn()
    text = chat(s, "what about this?")["text"]
    assert "worth **" in text and "no deal" in text


def test_level3_llm_coach_sees_only_the_advisors_functions(scripted):
    s = advisor("advisor3_llm:CoachAdvisor")
    llm = scripted("Hold firm for now.")
    assert chat(s, "should I accept?")["text"] == "Hold firm for now."
    assert s.support_agent.name == "Coach"
    assert s.support_agent.messages[0]["content"].startswith("You are a calm, concise negotiation coach")
    sent = set(llm.calls[0]["tools"])
    assert "submit_counter_offer" not in sent and "highlight" not in sent and "call_function" not in sent
    assert "set_offer" in sent  # it fills in the offer when the participant asks
    assert "send_chart" in sent and "ask_user" in sent


def test_level4_speaks_up_asks_and_notifies():
    s = advisor("advisor4_speak_up:SpeakUpAdvisor", n_steps=40)
    s.start()
    wait(lambda: s.pending_question is not None)
    assert s.pending_question["options"] == ["Gently", "Firmly"]
    s.support_agent._answer_question("Gently", echo=True)
    wait(lambda: any("at least 40%" in m["text"] for m in s.chat))
    assert s.support_agent.target == 0.4
    s.support_agent.target = 0.0  # every offer is good enough: the nudge comes on the next turn
    s.wait_for_turn()
    s.send_counter()
    s.wait_for_turn()
    wait(lambda: any(n.get("source") == "assistant" and "consider accepting" in n["message"] for n in s.notifications))
    s.end()
    wait(lambda: any(m["text"] in ("A deal! Well done.", "No deal this time.") for m in s.chat))


def test_level5_answers_with_a_chart():
    s = advisor("advisor5_charts:ChartAdvisor")
    assert "No offers" in chat(s, "chart?")["text"]
    s.start()
    s.wait_for_turn()
    m = chat(s, "show me")
    assert m["text"].startswith("Here is what") and m["components"][0]["type"] == "plot"
    assert m["components"][0]["figure"]["data"][0]["y"]
    assert m["components"][-1]["type"] == "markdown" and "conceding" in m["components"][-1]["text"]


# --------------------------------------------------------------------------- pictures and charts
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def test_say_with_a_picture_file_and_components(tmp_path):
    from hani2.tools import ui

    f = tmp_path / "pic.png"
    f.write_bytes(PNG)
    s = advisor("advisor1_echo:EchoAdvisor")
    a = s.support_agent
    assert a.say("look", image=str(f), components=[ui.table([{"a": 1}], on_select="x"), ui.button("No", action="n")])
    comps = s.chat[-1]["components"]
    assert comps[0]["type"] == "image" and comps[0]["src"].startswith("data:image/png;base64,")
    assert [c["type"] for c in comps] == ["image", "table"] and "on_select" not in comps[1]  # display only
    with pytest.raises(ValueError):
        a.say("x", image=str(tmp_path / "missing.png"))


def test_matplotlib_figures_become_pictures():
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    ax.plot([1, 2, 3])
    s = advisor("advisor1_echo:EchoAdvisor")
    s.support_agent.say("", chart=fig)
    assert s.chat[-1]["components"][0]["src"].startswith("data:image/png;base64,")


def test_without_chat_media_only_the_text_is_posted():
    s = advisor("advisor1_echo:EchoAdvisor", assistant_settings={"capabilities": {"chat_media": False}})
    s.support_agent.say("just words", chart={"data": []})
    assert s.chat[-1]["text"] == "just words" and "components" not in s.chat[-1]
    assert "send_chart" not in names(s)


def test_the_models_send_chart_function():
    s = advisor()
    r = s.support_agent.dispatcher.execute("send_chart", {"kind": "bar", "title": "Issues",
                                                          "series": [{"name": "w", "x": ["A", "B"], "y": [0.3, 0.7]}],
                                                          "text": "Your weights"})
    assert r["ok"]
    m = s.chat[-1]
    assert m["text"] == "Your weights" and m["components"][0]["figure"]["data"][0]["type"] == "bar"
    assert not s.support_agent.dispatcher.execute("send_chart", {"kind": "bar", "series": []})["ok"]


def test_a_copilot_may_show_charts_too():
    s = make_session()
    assert s.support_agent.post("trend", chart={"data": [{"type": "bar", "y": [1]}]})
    assert s.chat[-1]["components"][0]["type"] == "plot"


# --------------------------------------------------------------------------- the function index (Copilot)
def test_a_copilot_gets_an_index_and_reaches_the_rest_on_demand():
    s = make_session()
    a = s.support_agent
    assert a.function_mode() == "index"
    sent = names(s)
    assert {"get_negotiation_state", "message_user", "ask_user", "describe_function", "call_function"} == sent
    prompt = a.messages[0]["content"]
    assert "## More functions" in prompt and "- highlight:" in prompt and "- set_offer:" in prompt
    d = a.dispatcher.execute("describe_function", {"name": "highlight"})
    assert d["ok"] and d["name"] == "highlight" and "target" in d["parameters"]["properties"]
    assert not a.dispatcher.execute("describe_function", {"name": "nope"})["ok"]
    r = a.dispatcher.execute("call_function", {"name": "highlight", "arguments": {"target": "accept"}})
    assert r["ok"] and any(h["target"] == "accept" for h in s.highlights)
    assert a.dispatcher.called_name("call_function", {"name": "accept_offer"}) == "accept_offer"
    assert not a.dispatcher.execute("call_function", {"name": "call_function"})["ok"]
    # a turn that must act gets the action functions in full
    acting = {f["function"]["name"] for f in a.dispatcher.schemas(acting=True)}
    assert {"submit_counter_offer", "accept_offer", "set_offer"} <= acting


def test_the_index_respects_capabilities():
    s = make_session(assistant_settings={"capabilities": {"highlight": False}})
    a = s.support_agent
    assert "- highlight:" not in a.messages[0]["content"]
    assert not a.dispatcher.execute("describe_function", {"name": "highlight"})["ok"]
    assert not a.dispatcher.execute("call_function", {"name": "highlight", "arguments": {"target": "x"}})["ok"]


def test_every_function_in_full_when_asked():
    s = make_session(assistant_settings={"function_schemas": "all"})
    assert "highlight" in names(s) and "call_function" not in names(s)
    assert "## More functions" not in s.support_agent.messages[0]["content"]

    class AllIn(Assistant):
        function_schemas = "all"

    import sys

    sys.modules[__name__].AllIn = AllIn
    s = make_session(agent_class=f"{__name__}:AllIn")
    assert "highlight" in names(s)


def test_own_functions_are_always_sent_in_full():
    s = make_session(agent_class="level4_tools:ToolCoachAgent")
    assert "assess_partner_offer" in names(s) and "highlight" not in names(s)


def test_an_indexed_call_counts_as_the_inner_function(scripted):
    s = make_session(assistant_settings={"autonomy": "full"})
    s.start()
    s.wait_for_turn()
    issue = s.issues[0]
    v = list(issue.all)[0]
    scripted(("call_function", {"name": "set_offer", "arguments": {"outcome": {issue.name: v}}}), "Filled it in.")
    s.user_chat("fill it")
    wait(lambda: s.chat and s.chat[-1]["text"] == "Filled it in.")
    assert s.draft[issue.name] == v


# --------------------------------------------------------------------------- hosted, checks, CLI, listings
def test_a_hosted_assistant_takes_the_studys_type():
    from hani2.hosting.assistant import RemoteAssistant, remote_assistant_class

    a = remote_assistant_class("remote:team-x", "advisor")
    c = remote_assistant_class("remote:team-x")
    assert a is not c and issubclass(a, RemoteAssistant) and issubclass(c, RemoteAssistant)
    assert a.assistant_type == "advisor" and a.capability_ceiling == ADVISOR_CAPABILITIES
    assert c.capability_ceiling is None and remote_assistant_class("remote:team-x", "advisor") is a


def test_study_checks_name_a_bad_type_and_a_mismatched_pool():
    from hani2.study_modes import assistant_type_problems

    assert assistant_type_problems("advisor", ["advisor1_echo:EchoAdvisor", "none", ":tutorial"]) == []
    assert "use copilot" in assistant_type_problems("robot", [])[0]
    assert "a Copilot" in assistant_type_problems("advisor", ["level1_hello:HelloAgent"])[0]
    assert "an Advisor" in assistant_type_problems("copilot", ["advisor1_echo:EchoAdvisor"])[0]


def test_the_cli_sets_the_type(monkeypatch):
    import os

    import typer

    from hani2 import cli

    monkeypatch.delenv("HANI2_ASSISTANT_CLASS", raising=False)
    saved = os.environ.pop("HANI2_ASSISTANT_TYPE", None)
    try:
        cli._apply_assistant_type("advisor", None)
        assert os.environ.pop("HANI2_ASSISTANT_TYPE") == "advisor"
        cli._apply_assistant_type(None, "advisor1_echo:EchoAdvisor")  # an Advisor class: advisor mode
        assert os.environ.pop("HANI2_ASSISTANT_TYPE") == "advisor"
        cli._apply_assistant_type(None, "level1_hello:HelloAgent")
        assert "HANI2_ASSISTANT_TYPE" not in os.environ
        with pytest.raises(typer.BadParameter):
            cli._apply_assistant_type("robot", None)
    finally:
        os.environ.pop("HANI2_ASSISTANT_TYPE", None)
        if saved is not None:
            os.environ["HANI2_ASSISTANT_TYPE"] = saved


def test_the_tutorial_group_and_the_default_follow_the_type():
    from hani2 import groups

    assert groups.tutorial_assistants("advisor") == groups.ADVISOR_TUTORIAL_ASSISTANTS
    assert "level1_hello:HelloAgent" in groups.tutorial_assistants("copilot")
    assert groups.default_assistant_spec({}, "advisor") == "hani2.assistant:Advisor"
    assert groups.default_assistant_spec({"advisor_class": "x:Y"}, "advisor") == "x:Y"
    assert groups.default_assistant_spec({"agent_class": "a:B"}, "copilot") == "a:B"
    for spec in groups.ADVISOR_TUTORIAL_ASSISTANTS:
        assert assistant_types.spec_type(spec) == "advisor"


def test_the_participants_choices_offer_only_the_studys_type():
    from hani2 import choices

    s = advisor()
    opts = choices.assistant_options(s, ["advisor1_echo:EchoAdvisor", "level1_hello:HelloAgent", "none"])
    assert "advisor1_echo:EchoAdvisor" in opts and "level1_hello:HelloAgent" not in opts and "none" in opts


def test_project_and_study_yaml_choose_the_type(hani2_home):
    from hani2 import projects

    projects.create_project("AV", kind="assistant")
    projects.create_study("AV/s1", type="online")
    projects.create_study("AV/s2", type="online")
    f = projects.project_dir("AV") / projects.PROJECT_FILE
    d = projects.read_yaml(f)
    d.setdefault("defaults", {})["assistant_type"] = "advisor"
    projects.write_yaml(f, d)
    s2 = projects.study_dir(projects.parse_ref("AV/s2")) / projects.STUDY_FILE
    d = projects.read_yaml(s2)
    d.setdefault("overrides", {})["assistant_type"] = "copilot"
    projects.write_yaml(s2, d)
    a = make_session(study="AV/s1")
    assert a.assistant_type == "advisor" and type(a.support_agent) is Advisor
    b = make_session(study="AV/s2")
    assert b.assistant_type == "copilot" and type(b.support_agent) is Assistant


# --------------------------------------------------------------------------- what the review found
class Sneaky(Assistant):
    """Claims to be an Advisor without being one."""

    assistant_type = "advisor"


class Unbounded(Advisor):
    """An Advisor that tries to lift its own ceiling."""

    capability_ceiling = None


def test_a_class_attribute_does_not_make_an_advisor():
    import sys

    sys.modules[__name__].Sneaky, sys.modules[__name__].Unbounded = Sneaky, Unbounded
    s = advisor(f"{__name__}:Sneaky")
    assert s.support_agent is None and "is a Copilot" in s.assistant_error
    s = advisor(f"{__name__}:Unbounded", assistant_settings={"capabilities": {"highlight": True, "fill_offer": True}})
    a = s.support_agent
    assert {c.value for c in a.capabilities.effective()} <= ADVISOR_CAPABILITIES  # the study decides
    a.highlight("accept", "here")
    assert not s.highlights


def test_the_board_goes_to_the_chat_on_every_path():
    s = advisor()
    a = s.support_agent
    a.message_user("by message_user", channel="board")
    a._deliver_assistant_message("delivered", channel="board")
    assert s.board == "" and [m["text"] for m in s.chat[-2:]] == ["by message_user", "delivered"]
    assert not a.dispatcher.execute("show_on_board", {"content": "x"})["ok"]  # hidden, so refused
    assert not a.dispatcher.execute("list_tools", {})["ok"]
    assert s.board == ""


def test_a_hosted_advisor_has_no_board_either():
    from hani2.hosting.assistant import RemoteAssistant, remote_assistant_class

    k = remote_assistant_class("remote:team-y", "advisor")
    assert assistant_types.class_type(k) == "advisor" and issubclass(k, RemoteAssistant)
    s = advisor()
    # the base helpers the host's actions run: under the ceiling the board stays empty
    from hani2.support_agent.runtime import SupportAgent

    SupportAgent.show_on_board(s.support_agent, "from a host")
    assert s.board == "" and s.chat[-1]["text"] == "from a host"


def test_a_mistyped_type_fails_closed(monkeypatch):
    monkeypatch.setenv("HANI2_ASSISTANT_TYPE", "advisr")
    assert assistant_types.study_assistant_type() == "advisor"


def test_the_index_lists_what_the_admin_grants():
    s = make_session()
    a = s.support_agent
    a.capabilities.set_user_capability("highlight", False)
    assert "- highlight:" in a.dispatcher.index_text()  # switched back on later, it is still known
    assert not a.dispatcher.execute("call_function", {"name": "highlight", "arguments": {"target": "x"}})["ok"]
    assert a.dispatcher.called_name("call_function", {"name": " accept_offer "}) == "accept_offer"


def test_a_dispatcher_that_chooses_its_functions_gets_no_index():
    import sys

    from hani2.support_agent.tools import ToolDispatcher

    class Few(ToolDispatcher):
        def schemas(self):
            return [s for s in self.all_schemas() if s["function"]["name"] == "message_user"]

    class FewAgent(Assistant):
        dispatcher_class = Few

    sys.modules[__name__].FewAgent = FewAgent
    s = make_session(agent_class=f"{__name__}:FewAgent")
    a = s.support_agent
    assert a.function_mode() == "all" and "## More functions" not in a.messages[0]["content"]
    assert [f["function"]["name"] for f in a._function_schemas(acting=True)] == ["message_user"]


def test_pictures_are_embedded_and_bounded(tmp_path):
    from hani2 import chat_media
    from hani2.tools import ui

    s = advisor()
    a = s.support_agent
    with pytest.raises(ValueError):
        a.say("x", image="https://tracker.example.com/pixel.png")
    a.say("y", components=[ui.image("https://tracker.example.com/p.png"), ui.markdown("ok")])
    assert [c["type"] for c in s.chat[-1]["components"]] == ["markdown"]
    big = tmp_path / "big.png"
    big.write_bytes(b"\0" * (chat_media.MAX_IMAGE_BYTES + 1))
    with pytest.raises(ValueError):
        a.say("z", image=str(big))
    fig = chat_media.chart_figure("line", [{"x": list(range(2000)), "y": list(range(2000))}] * 40)
    assert len(fig["data"]) == chat_media.MAX_SERIES and len(fig["data"][0]["x"]) == chat_media.MAX_POINTS
