"""The Assistant's prompt budget: compact state, only the last state snapshots, short tool descriptions."""
import json

from hani2.support_agent.runtime import STATE_HEADER, STATE_OMITTED, STATE_SEPARATOR
from hani2.testing import make_session


def _agent(prompt: dict | None = None, **settings):
    if prompt:
        settings["prompt"] = prompt
    s = make_session(agent_class="", assistant_settings=settings or None)
    return s.support_agent


def test_defaults_keep_the_old_prompt():
    a = _agent()
    snap = a._context_snapshot() or ""
    assert snap.startswith(STATE_HEADER) and "\n  " in snap  # indented JSON
    a.messages += [{"role": "user", "content": snap + STATE_SEPARATOR + "turn 1"},
                   {"role": "user", "content": snap + STATE_SEPARATOR + "turn 2"}]
    assert a._prompt_messages() is a.messages
    tools = a.dispatcher.schemas()
    assert a._prompt_tools(tools) == tools


def test_compact_state_is_one_line_json():
    a = _agent()
    indented = a._context_snapshot() or ""
    a.settings["prompt"] = {"compact_state": True}
    compact = a._context_snapshot() or ""
    body = compact[len(STATE_HEADER):]
    assert "\n" not in body and len(compact) < len(indented)
    assert json.loads(body) == json.loads(indented[len(STATE_HEADER):])


def test_keep_states_replaces_older_snapshots_but_keeps_their_text():
    a = _agent({"keep_states": 1})
    snap = a._context_snapshot() or ""
    a.messages += [{"role": "user", "content": snap + STATE_SEPARATOR + "turn 1"},
                   {"role": "tool", "name": "get_negotiation_state", "tool_call_id": "x", "content": "{...}"},
                   {"role": "assistant", "content": "advice"},
                   {"role": "user", "content": snap + STATE_SEPARATOR + "turn 2"}]
    sent = a._prompt_messages()
    assert sent[1]["content"] == STATE_OMITTED + STATE_SEPARATOR + "turn 1"
    assert sent[2]["content"] == STATE_OMITTED
    assert sent[4]["content"] == a.messages[4]["content"]       # the newest snapshot is kept
    assert a.messages[1]["content"].startswith(STATE_HEADER)   # the stored conversation is unchanged


def test_short_tool_descriptions_are_shorter_and_keep_every_function():
    a = _agent({"short_tool_descriptions": True}, function_schemas="all")  # every schema in full
    full = a.dispatcher.schemas()
    short = a._prompt_tools(full)
    assert [t["function"]["name"] for t in short] == [t["function"]["name"] for t in full]
    assert len(json.dumps(short)) < 0.85 * len(json.dumps(full))
