"""The Assistant runtime.

:class:`Assistant` is the class of the Assistant; :class:`SupportAgent` is its
old name (the same class). One :class:`SupportAgent` lives in each session (``session_state["support_agent"]``).
It owns the conversation with its language model, the capability state, and the
multi-turn tool-calling loop, and it can reach the participant at any moment
(chat, notifications, the status board, highlights, notes, layout changes and
custom panels).

All agent code runs in worker threads, so it may block (LLM calls, ``ask_user``)
without freezing the interface. Use :meth:`SupportAgent.run_on_doc` to read or
change interface-owned state atomically.

Build your own agent by subclassing :class:`SupportAgent` and pointing
``assistant_settings.json`` → ``agent_class`` at it
(``"my_module:MyAgent"``).
"""

from __future__ import annotations

import contextlib

import importlib
import sys
import json
import re
import threading
import traceback
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

STATE_HEADER = "[Current negotiation state]\n"
STATE_SEPARATOR = "\n\n---\n"
STATE_OMITTED = "[Earlier negotiation state omitted; a newer one follows]"


def _first_sentence(text: str, limit: int = 200) -> str:
    m = re.match(r"(.+?[.!?])(\s|$)", (text or "").strip(), re.S)
    return (m.group(1) if m else (text or "").strip())[:limit]


def _short_schema(tool: dict) -> dict:
    t = json.loads(json.dumps(tool))
    f = t.get("function") or {}
    if f.get("description"):
        f["description"] = _first_sentence(f["description"])
    for p in ((f.get("parameters") or {}).get("properties") or {}).values():
        if isinstance(p, dict) and p.get("description"):
            p["description"] = _first_sentence(p["description"], 100)
    return t


from hani2.support_agent.capabilities import (ADMIN_ONLY_CAPABILITIES, ADVISOR_CAPABILITIES, CAPABILITY_INFO, Autonomy,
                                              Capability, CapabilityState)
from hani2.support_agent.settings import load_support_agent_settings, support_agent_enabled
from hani2 import events as ev
from hani2.recording import recorder as rec
from hani2.support_agent.tools import ToolDispatcher, _log_agent_action

if TYPE_CHECKING:  # pragma: no cover
    from hani2.session import NegotiationSession

__all__ = ["Assistant", "SupportAgent", "TurnReply", "AssistantLoadError", "resolve_agent_class", "load_assistant_class",
           "create_assistant_for", "create_support_agent_for", "flatten_tool_messages"]

_VALID_TOAST_LEVELS = {"info", "success", "warning", "error"}
_VALID_PROACTIVE_DELIVERY = {"toast", "board", "chat"}
AGENT_NAME = "Assistant"


@dataclass
class TurnReply:
    """What :meth:`SupportAgent.on_turn` may return, any or all at once.

    * ``say`` — a message for the chat;
    * ``offer`` — ``{issue: value}``: the offer the participant's action panel starts with this turn
      (issues left out keep their usual starting value);
    * ``message`` — the message to the opponent the action panel starts with.

    ``offer`` and ``message`` are used only with the ``starting_offer`` ability (plus ``fill_offer``
    / ``fill_text``) and only when ``on_turn`` answers within ``starting_offer_wait`` seconds;
    otherwise the action panel starts as usual. Nothing is ever sent for the participant.
    A plain dict with these keys works too."""

    say: str | None = None
    offer: dict[str, Any] | None = None
    message: str | None = None

    @classmethod
    def coerce(cls, out: Any) -> "TurnReply | None":
        """``on_turn``'s return value as a :class:`TurnReply` (``None``: nothing)."""
        if out is None or isinstance(out, cls):
            return out
        if isinstance(out, str):
            return cls(say=out) if out.strip() else None
        if isinstance(out, dict):
            offer = out.get("offer")
            message = out.get("message")
            return cls(say=str(out["say"]) if out.get("say") else None,
                       offer=dict(offer) if isinstance(offer, dict) and offer else None,
                       message=str(message) if message is not None else None)
        return cls(say=str(out))


def flatten_tool_messages(messages: list[dict]) -> list[dict]:
    """Express tool calls and results as plain text (needed for Ollama models,
    whose chat transform drops ``tool_calls`` from assistant messages)."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            calls = "; ".join(
                f'{t["function"]["name"]}({t["function"].get("arguments") or "{}"})' for t in m["tool_calls"]
            )
            out.append({"role": "assistant", "content": ((m.get("content") or "") + f"\n[tool call: {calls}]").strip()})
        elif role == "tool":
            out.append({"role": "user", "content": f'[tool result: {m.get("name", "tool")}] {m.get("content", "")}'})
        else:
            out.append(m)
    return out


_TEXT_CALL = re.compile(r"\[tool call:\s*([A-Za-z_][\w]*)\((.*?)\)\]", re.DOTALL)


def parse_text_tool_calls(content: str) -> list[dict]:
    """Recover tool calls a model wrote as text (``[tool call: name({...})]``).

    Small local models sometimes imitate the flattened history format instead
    of emitting real tool calls; this turns them back into calls."""
    calls = []
    for i, m in enumerate(_TEXT_CALL.finditer(content or "")):
        args = m.group(2).strip() or "{}"
        try:
            json.loads(args)
        except json.JSONDecodeError:
            continue
        calls.append({"id": f"text-{uuid.uuid4().hex[:6]}-{i}", "type": "function",
                      "function": {"name": m.group(1), "arguments": args}})
    return calls


#: added to the system prompt when the ``opponent_utility`` capability (the oracle) is granted
ORACLE_PROMPT = """OPPONENT KNOWLEDGE: in this session you know the opponent's utility function. The state you \
are given has an "opponent" entry with its preferences (opponent_preferences), its reserved value and its \
utility of the offers on the table and in the history; get_opponent_utility scores any offer for both sides. \
Use it to find offers the opponent will accept that are as good as possible for the human. Never tell the \
opponent, or hint in the message to the opponent, that you know its preferences."""


class SupportAgent:
    """Base Assistant (``Assistant``; ``SupportAgent`` is the old name of this class).

    Override any of these (all optional):

    * :meth:`build_system_prompt` — the agent's persona / instructions.
    * ``dispatcher_class`` / :meth:`make_dispatcher` — add or change the
      functions the language model may call.
    * :meth:`handle_user_message` — full control over a chat turn (e.g. a
      rule-based agent with no LLM at all).
    * :meth:`on_event` / :meth:`proactive_note` — react to negotiation events
      (``negotiation_started``, ``action_requested``, ``negotiation_ended``).
    * :meth:`on_turn` — the participant's turn begins: say something, and (with the
      ``starting_offer`` ability) choose the offer and message their action panel starts with.
    * :meth:`on_draft_changed` — react while the human edits their offer.
    * :meth:`on_panel_action` — a button in one of your panels was clicked.
    * :meth:`_complete` — replace the LLM backend.
    """

    #: Set to a ToolDispatcher subclass to add custom functions.
    dispatcher_class: type[ToolDispatcher] = ToolDispatcher
    #: Tools this agent brings: ``Tool`` subclasses (or ``"module:Class"`` /
    #: ``"path/to/file.py:Class"`` strings). They are not shown until the
    #: agent calls :meth:`add_tool`; the language model can add them by name.
    tools: list = []
    #: The name shown in the chat.
    name: str = AGENT_NAME
    #: How this Assistant appears from the start, applied when it is created (before the page
    #: shows it): any of ``style`` (panel | persona | both), ``may_hide`` and ``may_show`` (may the
    #: participant hide the character, or bring it back) and ``place`` (beside | tools: open
    #: beside the page or over the tool area). ``None`` leaves it to the admin's
    #: settings. Needs the ``presentation`` capability; see :meth:`set_presentation`.
    presentation: dict[str, Any] | None = None
    #: The named model sequence this Assistant's replies use (``""``: the study's ``assistant``
    #: chain). Any sequence the study offers: ``default``, ``tiny``, ``offline``, ``small``,
    #: ``medium``, ``large`` or one the admin (or, with ``own_models``, this Assistant) defined.
    #: Set here by the Assistant's author, it applies without the ``model_choice`` capability
    #: (which only lets the Assistant switch sequences at run time; see :meth:`use_model_sequence`).
    model_sequence: str = ""
    #: ``copilot`` (this class) or ``advisor`` (:class:`Advisor`): which studies may run it
    #: (see :mod:`hani2.assistant_types`)
    assistant_type: str = "copilot"
    #: the most this type of Assistant may do (``None``: whatever the admin grants)
    capability_ceiling: frozenset[str] | None = None
    #: how the language model meets the built-in functions: ``index`` (a one-line index of them in
    #: the system prompt; the model reads one with ``describe_function`` and calls it with
    #: ``call_function``, and only a few core functions and your own are sent in full) or ``all``
    #: (every granted function's full schema with every request). ``None``: the ``function_schemas``
    #: setting, else ``index`` (an :class:`Advisor`, with few functions: ``all``).
    function_schemas: str | None = None

    def __init__(self, session_state: dict[str, Any], settings: dict):
        self.session_state = session_state
        self.settings = settings
        self._quiet = threading.local()
        self.capabilities = CapabilityState(
            admin_capabilities=settings.get("capabilities", {}),
            admin_autonomy=settings.get("autonomy", "suggest"),
            ceiling=self._ceiling(),
        )
        prompt = self.build_system_prompt()
        if self.capabilities.has(Capability.OPPONENT_UTILITY):
            prompt = prompt + "\n\n" + ORACLE_PROMPT
        self.messages: list[dict] = [{"role": "system", "content": prompt}]
        self._busy = threading.Lock()
        self.dispatcher = self.make_dispatcher()
        self.dispatcher.function_mode = self.function_mode()
        index = self.dispatcher.index_text()
        if index:
            self.messages[0]["content"] = (prompt + "\n\n" + index) if prompt else index
        default_enabled = bool(session_state.get("support_agent_default_enabled", True))
        self.user_enabled = bool(session_state.get("support_agent_user_enabled", default_enabled))
        session_state["support_agent_user_enabled"] = self.user_enabled
        self.autopilot = False
        self._saved_autonomy: tuple | None = None
        self._autopilot_stalls = 0
        self.user_proactive_delivery = str(session_state.get("support_proactive_delivery", "toast"))
        self._pending_question: dict[str, Any] | None = None
        self._below_reserved_warned = False
        #: the session already ran on_turn for this turn (start_turn): on_event does not run it again
        self._turn_taken = False
        #: set once on_start has run for this negotiation (cleared by the session as it starts one):
        #: on_turn waits for it, so the first turn follows what on_start did
        self._started = threading.Event()
        self._started.set()
        if self.presentation and self.capabilities.has(Capability.PRESENTATION):
            p = self.presentation
            ov = {k: p[k] for k in ("style", "may_hide", "may_show", "place") if p.get(k) is not None}
            if ov.get("style") not in (None, "panel", "persona", "both"):
                ov.pop("style")
            if ov.get("place") not in (None, "beside", "tools"):
                ov.pop("place")
            session_state["assistant_presentation_override"] = ov
            sess = session_state.get("_session")
            if sess is not None and (ov.get("style") in ("persona", "both") or ov.get("may_hide") is False):
                sess.prefs["persona_hidden"] = False  # as set_presentation: this Assistant wants to be seen

    # ------------------------------------------------------------------ #
    # Session helpers                                                      #
    # ------------------------------------------------------------------ #
    @property
    def session(self) -> "NegotiationSession":
        return self.session_state["_session"]

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def build_system_prompt(self) -> str:
        return str(self.settings.get("system_prompt", ""))

    def _function_schemas(self, acting: bool = False) -> list[dict]:
        """The schemas a request sends (a dispatcher that overrides ``schemas()`` without ``acting``
        still works)."""
        if type(self.dispatcher).schemas is ToolDispatcher.schemas:
            return self.dispatcher.schemas(acting=acting)
        return self.dispatcher.schemas()  # a subclass's own choice of functions (no acting argument)

    def _ceiling(self) -> frozenset[str] | None:
        """The most this Assistant may do: the class's own ceiling, and in an Advisor study never more
        than :data:`ADVISOR_CAPABILITIES`, whatever the class says (the study decides, not the class)."""
        own = type(self).capability_ceiling
        sess = self.session_state.get("_session")
        if self.assistant_type == "advisor" or getattr(sess, "is_advisor", False):
            return ADVISOR_CAPABILITIES if own is None else frozenset(own) & ADVISOR_CAPABILITIES
        return None if own is None else frozenset(own)

    def function_mode(self) -> str:
        """``index`` or ``all``: see :attr:`function_schemas`."""
        if type(self.dispatcher).schemas is not ToolDispatcher.schemas:
            return "all"  # the dispatcher chooses its functions itself: no index around it
        for v in (type(self).function_schemas, self.settings.get("function_schemas")):
            if str(v or "").strip().lower() in ("index", "all"):
                return str(v).strip().lower()
        return "all" if self.assistant_type == "advisor" else "index"

    def make_dispatcher(self) -> ToolDispatcher:
        return self.dispatcher_class(self)

    def run_on_doc(self, fn, timeout: float = 30.0):
        """Run ``fn`` atomically with respect to the interface state and return its result."""
        return self.session.run_on_doc(fn, timeout)

    def _post_async(self, fn) -> None:
        """Fire-and-forget version of :meth:`run_on_doc`."""
        self.session.submit(self.session.run_on_doc, fn)

    def context(self) -> dict[str, Any]:
        """The live negotiation snapshot (issues, offers, utilities, history…); with the
        ``opponent_utility`` capability also the opponent's preferences and utilities (``opponent``)."""
        ctx = self.run_on_doc(self.session.context)
        if isinstance(ctx, dict) and self.capabilities.has(Capability.OPPONENT_UTILITY):
            try:
                ctx["opponent"] = self.run_on_doc(self.session.opponent_context)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return ctx

    def opponent_view(self, offer: dict[str, Any] | None = None) -> dict:
        """The opponent's preferences and its utility of the offers on the table (the oracle);
        with ``offer`` (``{issue: value}``) also both sides' utility of that offer. Needs
        ``opponent_utility`` (admin-only; off by default)."""
        denied = self._denied(Capability.OPPONENT_UTILITY)
        if denied:
            return denied
        s = self.session

        def _view():
            out = {"ok": True, **s.opponent_context()}
            if offer is not None:
                o = s.offer_outcome(offer)
                if o is None:
                    return {"ok": False, "error": "offer must give a valid value for every issue",
                            "issues": [i.name for i in s.issues]}
                out["offer"] = dict(offer=s.display_outcome(s.outcome_to_dict(o)), opponent_utility=s.opponent_utility(o),
                                    your_utility=s.utility(o))
            return out

        return self.run_on_doc(_view)

    # ------------------------------------------------------------------ #
    # Talking to the human                                                 #
    # ------------------------------------------------------------------ #
    def post(self, text: str = "", user: str | None = None, *, image: str | None = None, chart: Any = None,
             caption: str | None = None, components: list | None = None) -> bool:
        """Post a chat message from the agent: markdown ``text`` and, with the ``chat_media``
        capability, a picture (``image``: a ``data:`` URL, PNG bytes or a path to a PNG / JPEG / SVG / GIF
        file), a chart (``chart``: a Plotly figure or figure dict, or a Matplotlib figure) with an
        optional ``caption``, or display components (``components``: ``hani2.tools.ui`` components
        such as ``ui.table``, ``ui.outcome`` or ``ui.progress``; buttons and inputs are left out).
        Without ``chat_media`` only the text is posted. Returns whether anything was posted."""
        from hani2 import chat_media

        parts: list = []
        if image is not None or chart is not None or components:
            if self.capabilities.has(Capability.CHAT_MEDIA):
                parts = chat_media.components(image=image, chart=chart, caption=caption, components=components)
                size = len(json.dumps(parts, default=str))
                used = sum(len(json.dumps(m.get("components"), default=str)) for m in self.session.chat
                           if m.get("components"))
                if used + size > chat_media.MAX_SESSION_MEDIA:
                    print("[hani2] the Assistant's picture or chart was left out: the chat holds "
                          f"{chat_media.MAX_SESSION_MEDIA // 1_000_000} MB of media already")
                    parts = []
            else:
                print("[hani2] the Assistant's picture or chart was left out: chat_media is not granted")
        text = "" if text is None else str(text)
        if not text and not parts:
            return False
        self.session.add_chat(user or self.name, text, extra={"components": parts} if parts else None)
        return True

    def toast(self, message: str, level: str = "info") -> bool:
        """A pop-up notification (needs the ``toast`` capability; falls back to chat)."""
        level = level if level in _VALID_TOAST_LEVELS else "info"
        if not self.capabilities.has(Capability.TOAST):
            self.post(message)
            return False
        return self.session.toast(message, level, source="assistant")

    def pin_message(self, text: str, position: str = "top", level: str = "info", pin_id: str | None = None,
                    dismissible: bool = True) -> dict:
        """Pin a markdown message above (``top``) or below (``bottom``) the negotiation (needs the
        ``pin`` capability). The screen shrinks to make room, so nothing is covered. Reusing a
        ``pin_id`` replaces that pin. Returns ``{"ok", "id"}``."""
        if not self.capabilities.has(Capability.PIN):
            return {"ok": False, "error": "pinning messages is not allowed"}
        return self.session.pin(text, position=position, level=level, pin_id=pin_id, dismissible=dismissible)

    def unpin_message(self, pin_id: str | None = None) -> dict:
        """Remove a pinned message (``None``: all of them)."""
        if not self.capabilities.has(Capability.PIN):
            return {"ok": False, "error": "pinning messages is not allowed"}
        return self.session.unpin(pin_id, by="assistant")

    def show_on_board(self, text: str, append: bool = False) -> bool:
        """Write markdown to the always-visible status board. An Advisor's screen has none: the text
        goes to the chat (and nowhere, for the built-in reserved-value warning, which notifies)."""
        if self.capabilities.ceiling is not None:
            if getattr(self._quiet, "board", False):
                return False
            return self.post(text)
        s = self.session
        with s.lock:
            s.board = (s.board + "\n\n" + text) if (append and s.board) else str(text)
        s.push_state()
        return True

    def message_user(self, text: str, channel: str = "chat") -> None:
        """Tell the human something right now: ``chat``, ``toast`` or ``board``."""
        if channel == "toast":
            self.toast(text, "info")
        elif channel == "board":
            self.show_on_board(text)
        else:
            self.post(text)

    def ask_user(self, question: str, options: list[str] | None = None, timeout: float = 180.0) -> str | None:
        """Ask the human a question and block until they answer (buttons or typed
        reply). Returns ``None`` on timeout, under autopilot, or if another
        question is pending."""
        if self.autopilot or self._pending_question is not None:
            return None
        s = self.session
        pending = {"id": uuid.uuid4().hex[:8], "event": threading.Event(), "answer": None}
        self._pending_question = pending
        with s.lock:
            s.pending_question = {"id": pending["id"], "question": question, "options": [str(o) for o in options or []]}
        s.add_chat(self.name, question, kind="question", extra={"options": [str(o) for o in options or []],
                                                                 "question_id": pending["id"]})
        s.push_state()
        try:
            pending["event"].wait(timeout)
            return pending["answer"]
        finally:
            self._pending_question = None
            with s.lock:
                s.pending_question = None
            s.push_state()

    def _answer_question(self, answer: str, echo: bool = False) -> bool:
        pending = self._pending_question
        if pending is None:
            return False
        pending["answer"] = answer
        if echo:
            self.session.add_chat("You", answer)
        pending["event"].set()
        return True

    # -- interface control -------------------------------------------------
    # These helpers respect the effective capabilities (admin grant ∩ the
    # participant's switches): when a capability is off they do nothing and
    # return ``{"ok": False, "error": ...}``.
    def _denied(self, cap: Capability) -> dict | None:
        if self.capabilities.has(cap):
            return None
        return {"ok": False, "error": f"capability '{cap.value}' is not enabled"}

    def highlight(self, target: str, message: str | None = None, style: str = "pulse",
                  duration: float | None = None) -> dict:
        """Spotlight an element (``"accept"``, ``"issue:Price"``, ``"tool:Utility Plot"`` …).
        Needs the ``highlight`` capability."""
        return self._denied(Capability.HIGHLIGHT) or self.session.highlight(
            target, message=message, style=style, duration=duration)

    def clear_highlights(self, target: str | None = None) -> dict:
        return self.session.clear_highlights(target)

    def annotate(self, target: str, text: str | None, kind: str = "info") -> dict:
        """Attach a note to an element; ``text=None`` removes it. Needs ``annotate``."""
        if text is None:
            return self.session.annotate(target, None)
        return self._denied(Capability.ANNOTATE) or self.session.annotate(target, text, kind)

    def set_layout(self, **changes: Any) -> dict:
        """``view`` (full | simple | focus | bare), ``collapsed``, ``sizes``. Needs ``layout``."""
        return self._denied(Capability.LAYOUT) or self.session.set_layout(**changes)

    def set_offer_display(self, **changes: Any) -> dict:
        """Change how offers read (``offer_template``, ``issue_format``, ``value_labels``,
        ``issue_widget``, ``offer_display``, ``reset``); see
        :meth:`hani2.session.NegotiationSession.set_offer_display`. Needs ``offer_display``."""
        return self._denied(Capability.OFFER_DISPLAY) or self.session.set_offer_display(**changes)

    def set_interface(self, prefs: dict | None = None, custom_css: str | None = None) -> dict:
        """Change the participant's display settings (``prefs``) and the page's extra style sheet
        (``custom_css``); see :meth:`hani2.session.NegotiationSession.set_interface`. Needs
        ``interface``."""
        return self._denied(Capability.INTERFACE) or self.session.set_interface(prefs=prefs, custom_css=custom_css)

    def set_presentation(self, style: str | None = None, *, may_hide: bool | None = None,
                         may_show: bool | None = None, place: str | None = None,
                         clear: bool = False) -> dict:
        """Decide how the Assistant appears: ``style`` panel (the header's Assistant button only),
        persona (the character only) or both; ``may_hide`` / ``may_show``: whether the participant
        may hide the character or bring it back once hidden; ``place``: where the open
        conversation goes, ``beside`` the page or over the ``tools`` area in the open tool's place
        (closing it brings the tool back). ``clear=True`` hands the decision back to the admin's
        settings. Needs ``presentation``."""
        return self._denied(Capability.PRESENTATION) or self.session.set_assistant_presentation(
            style, may_hide=may_hide, may_show=may_show, place=place, clear=clear)

    def set_opponent_estimate(self, estimate: Any = None) -> dict:
        """Share an estimate of the opponent's utility function: a negmas utility function over
        the scenario's outcome space, or a mapping with ``weights`` (issue → number), ``values``
        (issue → {option: number}, or ``"increasing"`` / ``"decreasing"``) and ``reserved_value``.
        ``None`` clears it. It goes into the human negotiator's ``opponent_ufun``, and while it is
        set the participant's Negotiation Plot and Utility-based Selector show it, marked as an
        estimate. It lasts until the next scenario. Needs ``opponent_model``."""
        return self._denied(Capability.OPPONENT_MODEL) or self.session.set_opponent_estimate(estimate, by="assistant")

    def opponent_estimate(self) -> Any:
        """The estimate of the opponent's utility function now set (by anyone), or ``None``."""
        return self.session.opponent_ufun_estimate

    def focus_tool(self, name: str) -> dict:
        """Bring a tool to the front. Needs ``tool_visibility``."""
        return self._denied(Capability.TOOL_VISIBILITY) or self.session.tool_controller.focus_tool(name)

    def show_panel(self, panel_id: str, title: str, components: list, placement: str = "assistant") -> dict:
        """Show a panel built from :mod:`hani2.tools.ui` components. Buttons and
        table selections in it call :meth:`on_panel_action`. Needs ``panels``."""
        return self._denied(Capability.PANELS) or self.session.show_panel(
            panel_id, title, components, placement=placement)

    def close_panel(self, panel_id: str | None = None) -> dict:
        return self.session.close_panel(panel_id)

    # -- tools: discover, read, use, add ---------------------------------
    def toolbox(self) -> dict[str, type]:
        """Tools the agent may add now, by name: its own :attr:`tools`, the
        ``toolbox`` setting, and registered tools the participant does not
        have yet. Admin-only, guest and ``tools.disabled`` rules apply."""
        from hani2.config import get_env
        from hani2.tools.registry import addable_tool_specs, import_tool

        sess = self.session
        present = {t.name.lower() for t in sess.tools}
        disabled = {str(x).lower() for x in (get_env("tools.disabled", []) or [])}
        out: dict[str, type] = {}
        for item in list(self.tools or []) + list(self.settings.get("toolbox") or []):
            try:
                cls = import_tool(item) if isinstance(item, str) else item
            except Exception as e:  # noqa: BLE001
                print(f"[hani2] Assistant tool {item!r} could not be loaded: {e}")
                continue
            name = getattr(cls, "name", "") or cls.__name__
            if name.lower() in present or name.lower() in disabled:
                continue
            if getattr(cls, "admin_only", False) and not sess.is_admin:
                continue
            if not getattr(cls, "guest", True) and sess.mode == "guest":
                continue
            out.setdefault(name, cls)
        for spec in addable_tool_specs(sess):
            out.setdefault(spec.name, spec.cls)
        return out

    def available_tools(self) -> list[dict[str, Any]]:
        """``[{name, description, pane}]`` of the tools :meth:`add_tool` accepts by name."""
        return [dict(name=n, description=getattr(c, "description", ""), pane=getattr(c, "pane", "upper"),
                     hint=getattr(c, "agent_hint", "")) for n, c in self.toolbox().items()]

    def add_tool(self, tool: Any, *, pane: str | None = None, at_front: bool = True, focus: bool = True) -> dict:
        """Add a tool to the participant's screen now. ``tool`` is a name from
        :meth:`available_tools`, a ``Tool`` subclass or an instance. It stays
        for the rest of the session. Needs ``tool_add``."""
        denied = self._denied(Capability.TOOL_ADD)
        if denied:
            return denied
        if isinstance(tool, str):
            box = self.toolbox()
            key = next((n for n in box if n.lower() == tool.strip().lower()), None)
            if key is None:
                existing = self.session.tool_controller.find(tool)
                if existing is not None and existing.name.lower() == tool.strip().lower():
                    return self.session.add_tool(existing, pane=pane, at_front=at_front, focus=focus)
                return {"ok": False, "error": f"no tool called {tool!r} can be added",
                        "available": sorted(box)}
            tool = box[key]
        res = self.session.add_tool(tool, pane=pane, at_front=at_front, focus=focus, by=self.name)
        _log_agent_action(self.session_state, "add_tool", str(res.get("tool")))
        return res

    def remove_tool(self, name: str) -> dict:
        """Remove a tool that was added during the session. Needs ``tool_add``."""
        return self._denied(Capability.TOOL_ADD) or self.session.remove_tool(name, by=self.name)

    def _find_tool(self, name: str):
        sess = self.session
        t = sess.tool_controller.find(name)
        available = getattr(sess, "tool_available", lambda _t: True)
        if t is None or not available(t):
            return None, {"ok": False, "error": f"no tool named {name!r}",
                          "tools": [x.name for x in sess.tools if available(x)]}
        if getattr(sess, "tool_unusable", lambda _t: False)(t):  # failed to start, or stuck rendering
            return None, {"ok": False, "error": f"{t.name} is not working right now; use another tool"}
        if getattr(sess, "tool_private_to_human", lambda _t: False)(t):
            return None, {"ok": False, "error": f"{t.name} shows the participant's own information, which you cannot "
                                                "see in this negotiation. Ask the participant about it instead "
                                                "(get_private_information tells you what only you know)."}
        st = self.session.tool_state(t)
        if not st["enabled"] and not t.permanent and self.session.admin_prefs.get("allow_tool_switch", True):
            return None, {"ok": False, "error": f"{t.name} is switched off; turn it on first (set_tool_enabled)",
                          "help": self._help_of(t)}
        return t, None

    def read_tool(self, name: str, max_chars: int = 4000) -> dict:
        """What a tool currently shows, as text (``{"ok", "tool", "text"}``),
        including its inputs and buttons. Needs ``tool_use``."""
        denied = self._denied(Capability.TOOL_USE)
        if denied:
            return denied
        t, err = self._find_tool(name)
        if err:
            return err
        text = self._describe(t, max_chars=max_chars)
        return {"ok": True, "tool": t.name, "text": text}

    def _help_of(self, t) -> str:
        fn = getattr(self.session, "tool_help", None)
        try:
            return fn(t) if fn is not None else t.help_text()
        except Exception:  # noqa: BLE001
            return ""

    def _as_assistant(self):
        """Render tools as the Assistant sees them (see ``NegotiationSession.viewing_as``)."""
        fn = getattr(self.session, "viewing_as", None)
        return fn("assistant") if fn is not None else contextlib.nullcontext()

    # ------------------------------------------------------------------ #
    # What only the Assistant knows (hani2.information)                    #
    # ------------------------------------------------------------------ #
    def private_information(self) -> dict:
        """What only the Assistant knows in this negotiation and who holds what
        (``{"ok", "who_holds_what", ...}``): its part of the participant's
        preferences, the value on disagreement when it has it, the past
        negotiations it holds and the market research. Needs ``private_info``.

        Python Assistants can read ``self.session.human_ufun`` directly; use this
        helper instead to keep to the information split of the study."""
        denied = self._denied(Capability.PRIVATE_INFO)
        if denied:
            return denied
        from hani2.information import private_view

        return {"ok": True, **self.run_on_doc(lambda: private_view(self.session))}

    def past_negotiation(self, pid: str) -> dict:
        """One past negotiation the Assistant holds, offer by offer
        (``{"ok", "negotiation"}``). Needs ``private_info``."""
        denied = self._denied(Capability.PRIVATE_INFO)
        if denied:
            return denied
        from hani2.information import past_view

        st = self.session.information
        rec = st.past_by_id(pid)
        if rec is None or rec["id"] not in st.assistant_past:
            held = list(st.assistant_past)
            if rec is not None and rec["id"] in st.human_past:
                return {"ok": False, "error": f"{rec['id']} is held by the participant; ask them about it",
                        "you_hold": held}
            return {"ok": False, "error": f"no past negotiation {pid!r} among yours", "you_hold": held}
        return {"ok": True, "negotiation": self.run_on_doc(lambda: past_view(self.session, rec, who="assistant", max_offers=60))}

    def past_negotiation_preferences(self, pid: str) -> dict:
        """The preferences of the side in the participant's role in one past negotiation the
        Assistant holds, and how alike they are to the participant's (``{"ok", "preferences"}``):
        as much of them as the Assistant knows of the participant's own, never the opponent's.
        Needs ``private_info``."""
        denied = self._denied(Capability.PRIVATE_INFO)
        if denied:
            return denied
        from hani2.information import past_self_preferences

        st = self.session.information
        rec = st.past_by_id(pid)
        if rec is None or rec["id"] not in st.assistant_past:
            return {"ok": False, "error": f"no past negotiation {pid!r} among yours", "you_hold": list(st.assistant_past)}
        return {"ok": True, "preferences": self.run_on_doc(lambda: past_self_preferences(self.session, rec, "assistant"))}

    def _executable_capabilities(self) -> set[str]:
        caps = set()
        for c in self.capabilities.effective():
            if c in (Capability.SUBMIT_COUNTER, Capability.ACCEPT, Capability.END) and \
                    not self.capabilities.autonomy_allows_execute(c):
                continue
            caps.add(c.value)
        return caps

    #: How long :meth:`use_tool` waits for a tool working in the background
    #: (one with a true ``busy`` attribute, such as an :class:`~hani2.tools.LLMTool`).
    tool_wait: float = 60.0

    def _wait_while_busy(self, tool) -> None:
        import time

        deadline = time.monotonic() + max(0.0, float(self.tool_wait or 0))
        time.sleep(0.05)
        while getattr(tool, "busy", False) and time.monotonic() < deadline:
            time.sleep(0.2)

    def use_tool(self, name: str, *, inputs: dict[str, Any] | None = None, action: str | None = None,
                 payload: dict[str, Any] | None = None, row: int | None = None) -> dict:
        """Operate a tool like the participant would: set its ``inputs`` (by
        input name), then press the button ``action`` (or select table ``row``
        of the table whose selection action is ``action``). Anything the tool
        then does to the offer, message, accept or end obeys the agent's own
        capabilities and autonomy. Returns what the tool shows afterwards,
        once a tool working in the background (an LLM tool) is done or
        :attr:`tool_wait` seconds have passed. Needs ``tool_use``."""
        denied = self._denied(Capability.TOOL_USE)
        if denied:
            return denied
        t, err = self._find_tool(name)
        if err:
            return err
        from hani2.tools.describe import controls_of

        sess = self.session
        guard = getattr(sess, "guard_tool", None)

        def call(where: str, fn, *a):  # a failing tool shows the failure in its pane (hani2.tools.failure)
            # time-limited like the pane's render, so a hung tool cannot block the Assistant
            return guard(t, where, fn, *a, reraise=True, timed=True) if guard is not None else fn(*a)

        def why(e: BaseException) -> str:  # only admins get to see what went wrong inside a tool
            return sess.tool_error_text(e) if hasattr(sess, "tool_error_text") else "something went wrong."

        def view():
            with t.view_lock, self._as_assistant():
                return list(t.view() or [])

        guarded = getattr(sess, "isolates_tool", lambda _t: False)(t)
        try:
            controls = controls_of(call("render", view))
        except Exception as e:  # noqa: BLE001
            if not guarded:
                raise
            return {"ok": False, "error": f"{t.name} is not working right now" + self._because(why(e))}
        for key in inputs or {}:
            if key not in controls["inputs"]:
                return {"ok": False, "error": f"{t.name} has no input {key!r}", "inputs": sorted(controls["inputs"])}
        results: list[Any] = []
        from hani2.naming import unlabel_value

        inputs = {k: _coerce_input(controls["inputs"][k], unlabel_value(v, sess.labels if hasattr(sess, "labels") else {}))
                  for k, v in (inputs or {}).items()}
        with sess.acting_for_agent(self._executable_capabilities()):
            for key, value in inputs.items():
                try:
                    call("on_input", t.on_input, key, value)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": f"setting {key!r} failed" + self._because(why(e))}
            if action is not None:
                if inputs:  # the new inputs may change the buttons and tables on offer
                    try:
                        controls = controls_of(call("render", view))
                    except Exception as e:  # noqa: BLE001
                        if not guarded:
                            raise
                        return {"ok": False, "error": f"{t.name} is not working right now" + self._because(why(e))}
                if action not in controls["actions"] and action not in controls["tables"]:
                    return {"ok": False, "error": f"{t.name} has no button or table action {action!r} now",
                            "actions": sorted(controls["actions"]) + sorted(controls["tables"]),
                            "text": self._describe(t)}
                if action in controls["actions"] and controls["actions"][action].get("disabled"):
                    label = controls["actions"][action].get("label") or action
                    return {"ok": False, "error": f"the {label} button is disabled now"}
                data = dict(controls["actions"].get(action, {}).get("payload") or {})
                data.update(payload or {})
                if action in controls["tables"]:
                    rows = controls["tables"][action].get("rows") or []
                    idx = int(row if row is not None else data.get("index", -1))
                    if not 0 <= idx < len(rows):
                        return {"ok": False, "error": f"row must be between 0 and {len(rows) - 1}"}
                    data.update(row=rows[idx], index=idx)
                try:
                    results.append(call("on_action", t.on_action, action, data))
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": f"{action!r} failed" + self._because(why(e))}
        self._wait_while_busy(t)
        _log_agent_action(self.session_state, "use_tool", f"{t.name}:{action or ''}:{sorted(inputs or {})}")
        ev.log_event(sess.sid, ev.EventType.TOOL_INTERACTION, user=sess.user, component=t.name,
                     action=f"agent:{action or 'input'}", value={"inputs": inputs or {}, "row": row})
        return {"ok": True, "tool": t.name, "text": self._describe(t)}

    @staticmethod
    def _because(text: str) -> str:
        return f": {text}" if text and text != "something went wrong." else "; use another tool or try again later"

    def _describe(self, t, max_chars: int | None = None) -> str:
        """What ``t`` shows, as text; a tool that fails or hangs reads as unavailable
        (guarded and time-limited like the pane's render)."""
        from hani2.tools.failure import UNAVAILABLE

        kw = {} if max_chars is None else {"max_chars": max_chars}
        guard = getattr(self.session, "guard_tool", None)
        with self._as_assistant():
            if guard is None:
                return t.describe_for_agent(**kw)
            return guard(t, "describe", t.describe_for_agent, default=UNAVAILABLE, timed=True, **kw)

    # ------------------------------------------------------------------ #
    # Participant controls                                                 #
    # ------------------------------------------------------------------ #
    def set_user_enabled(self, on: bool) -> None:
        self.user_enabled = bool(on)
        self.session_state["support_agent_user_enabled"] = self.user_enabled

    def set_proactive_delivery(self, channel: str) -> None:
        if channel in _VALID_PROACTIVE_DELIVERY:
            self.user_proactive_delivery = channel
            self.session_state["support_proactive_delivery"] = channel

    def client_state(self) -> dict[str, Any]:
        caps = []
        for c in Capability:
            if c.value in ADMIN_ONLY_CAPABILITIES:  # decided by the admin; never shown to the participant
                continue
            label, desc = CAPABILITY_INFO.get(c.value, (c.value, ""))
            caps.append(dict(key=c.value, label=label, description=desc,
                             granted=bool(self.capabilities.admin_capabilities.get(c.value, False)),
                             on=self.capabilities.has(c)))
        return {
            "available": True,
            "name": self.name,
            "enabled": self.user_enabled,
            "busy": self.busy,
            "capabilities": caps,
            "autonomy": {"admin": self.capabilities.admin_autonomy.value,
                         "user": self.capabilities.user_autonomy.value,
                         "effective": self.capabilities.autonomy.value},
            "proactive_delivery": self.user_proactive_delivery,
            "autopilot": self.autopilot,
        }

    # ------------------------------------------------------------------ #
    # Entry points called by the session                                   #
    # ------------------------------------------------------------------ #
    def handle_user_message(self, text: str) -> None:
        """The human sent a chat message (runs in a worker thread)."""
        if not self.user_enabled:
            self.post("(The assistant is turned off. Switch it on to chat.)")
            return
        if self._answer_question(text):
            return
        self._run_turn(user_text=text, context_note=self._context_snapshot())

    def _context_snapshot(self) -> str | None:
        try:
            ctx = self.context()
        except Exception:
            return None
        if (self.settings.get("prompt") or {}).get("compact_state"):
            return STATE_HEADER + json.dumps(ctx, default=str, separators=(",", ":"))
        return STATE_HEADER + json.dumps(ctx, default=str, indent=2)

    def _prompt_messages(self) -> list[dict]:
        """The conversation as sent to the model: ``prompt.keep_states`` > 0 replaces every state
        snapshot but the last ``keep_states`` (and the results of ``get_negotiation_state`` older than
        them) by a short note. ``self.messages`` itself is never changed."""
        keep = int((self.settings.get("prompt") or {}).get("keep_states") or 0)
        if keep <= 0:
            return self.messages
        idx = [i for i, m in enumerate(self.messages)
               if m.get("role") == "user" and str(m.get("content") or "").startswith(STATE_HEADER)]
        if len(idx) <= keep:
            return self.messages
        cut = idx[-keep]
        drop = set(idx[:-keep])
        out = []
        for i, m in enumerate(self.messages):
            if i in drop:
                rest = str(m["content"]).split(STATE_SEPARATOR, 1)
                m = {**m, "content": STATE_OMITTED + (STATE_SEPARATOR + rest[1] if len(rest) > 1 else "")}
            elif i < cut and m.get("role") == "tool" and m.get("name") == "get_negotiation_state":
                m = {**m, "content": STATE_OMITTED}
            out.append(m)
        return out

    def _prompt_tools(self, tools: list[dict]) -> list[dict]:
        """``prompt.short_tool_descriptions``: each function and parameter description cut to its first sentence."""
        if not tools or not (self.settings.get("prompt") or {}).get("short_tool_descriptions"):
            return tools
        return [_short_schema(t) for t in tools]

    def on_draft_changed(self, draft: dict[str, Any]) -> None:
        """The human edited the counter-offer. Default: the reserved-value warning."""
        self.warn_if_draft_below_reserved()

    def warn_if_draft_below_reserved(self) -> None:
        """Warn (once until fixed) when the draft is worth less than the reserved value."""
        self._quiet.board = True  # an Advisor (no status board) only notifies
        try:
            self._warn_if_draft_below_reserved()
        finally:
            self._quiet.board = False

    def _warn_if_draft_below_reserved(self) -> None:
        if not self.user_enabled:
            return
        try:
            ctx = self.session.context("human")  # the warning is shown to the participant: only what they may know
        except Exception:
            return
        util, reserved = ctx.get("draft_offer_utility"), ctx.get("reserved_value")
        if util is None or reserved is None or not ctx.get("is_my_turn"):
            return
        if util >= reserved:
            if self._below_reserved_warned:
                self.session.annotate("offer", None)
            self._below_reserved_warned = False
            return
        if self._below_reserved_warned:
            return
        self._below_reserved_warned = True
        if self.capabilities.has(Capability.TOAST):
          self.session.toast(
            f"Your current offer is worth less than your reserved value ({util:.0%} < {reserved:.0%}). "
            "If it is accepted you would do worse than ending.",
            "warning",
            duration=12000,
            action={"label": "Discuss with the assistant", "kind": "open_assistant"},
            source="assistant",
          )
        if self.capabilities.has(Capability.ANNOTATE):
            self.session.annotate("offer", f"Worth {util:.0%} — below your reserved value ({reserved:.0%})", "warning")
        self.show_on_board(
            f"⚠️ **Recommendation:** your draft offer ({util:.0%}) is below your reserved value "
            f"({reserved:.0%}). Consider a stronger offer or ending."
        )

    _ACTION_TOOLS = {"submit_counter_offer", "accept_offer", "end_negotiation"}

    # -- the participant's offer ----------------------------------------------------
    def set_offer(self, values: dict[str, Any]) -> dict:
        """Fill the participant's offer fields with ``values`` (``{issue: value}``; issues left out
        keep their values). Never sends it. Needs the ``fill_offer`` ability."""
        return self.dispatcher.execute("set_offer", {"outcome": dict(values or {})})

    def set_message(self, text: str) -> dict:
        """Write the participant's message to the opponent (never sends it). Needs ``fill_text``."""
        return self.dispatcher.execute("set_message_text", {"text": str(text or "")})

    # -- the negotiation's lifecycle ---------------------------------------------------
    # Each hook may take the live negotiation state (``def on_turn(self, state)``: the same dict as
    # :meth:`context`) or nothing (``def on_turn(self)``; :meth:`context` still gives it).
    def on_start(self, state: dict[str, Any] | None = None) -> "str | TurnReply | dict | None":
        """The negotiation started. Return ``None``, text for the chat, or a :class:`TurnReply`
        (only its ``say`` is used: call :meth:`set_offer` / :meth:`set_message` to fill the action
        panel now). The default says nothing."""
        return None

    def on_turn(self, state: dict[str, Any] | None = None) -> "str | TurnReply | dict | None":
        """The participant's turn begins (the opponent just answered, or they open). Return
        ``None``, text for the chat, or a :class:`TurnReply` with any or all of ``say`` (the chat),
        ``offer`` and ``message`` (what the action panel starts with: used only with the
        ``starting_offer`` ability, see :class:`TurnReply`). The default says nothing."""
        return None

    def on_end(self, state: dict[str, Any] | None = None) -> "str | TurnReply | dict | None":
        """The negotiation ended. Return ``None`` or text for the chat (a debrief)."""
        return None

    #: the lifecycle hook of each negotiation event
    _HOOKS = {"negotiation_started": "on_start", "action_requested": "on_turn", "negotiation_ended": "on_end"}

    def _overrides(self, hook: str) -> bool:
        return getattr(type(self), hook) is not getattr(SupportAgent, hook)

    def _uses_default_turn(self) -> bool:
        """Whether a built-in Assistant comments on each turn by itself (see :class:`Advisor`)."""
        return False

    def _default_turn(self, state: dict[str, Any]) -> "TurnReply | None":
        """The built-in turn comment, when :meth:`_uses_default_turn`."""
        return None

    def _has_hook(self, hook: str) -> bool:
        return self._overrides(hook) or (hook == "on_turn" and self._uses_default_turn())

    def answers_starting_offer(self) -> bool:
        """Whether the session asks this Assistant (its :meth:`on_turn`) for the starting offer of each
        turn: it is on, not driving the autopilot, has ``starting_offer`` plus ``fill_offer`` or
        ``fill_text``, and overrides :meth:`on_turn`."""
        has = self.capabilities.has
        return (self.user_enabled and not self.autopilot and self._has_hook("on_turn")
                and has(Capability.STARTING_OFFER) and (has(Capability.FILL_OFFER) or has(Capability.FILL_TEXT)))

    def _call_hook(self, hook: str) -> TurnReply | None:
        """Run a lifecycle hook (with the negotiation state when it takes one) and post what it says;
        returns its reply."""
        import inspect

        fn = getattr(self, hook) if self._overrides(hook) else self._default_turn
        try:
            try:
                takes_state = bool(inspect.signature(fn).parameters)
            except (TypeError, ValueError):
                takes_state = False
            reply = TurnReply.coerce(fn(self.context()) if takes_state else fn())
        except Exception:  # noqa: BLE001 - a failing hook must not stall the negotiation
            traceback.print_exc()
            return None
        if reply is not None and reply.say:
            self.post(reply.say)
        return reply

    def _run_hook(self, event_name: str) -> bool:
        """Run the overridden lifecycle hook of ``event_name`` (not ``on_turn`` again when the session
        already ran it for this turn); ``True`` when the class has one."""
        hook = self._HOOKS.get(event_name)
        if hook is None or not self._has_hook(hook):
            if event_name == "negotiation_started":
                self._started.set()
            return False
        if event_name == "action_requested" and self._turn_taken:
            self._turn_taken = False  # the session ran it before showing the turn
            return True
        try:
            if event_name == "action_requested":
                self._started.wait(60.0)
            if self.user_enabled:
                self._call_hook(hook)
        finally:
            if event_name == "negotiation_started":
                self._started.set()
        return True

    def start_turn(self, wait: float = 5.0) -> TurnReply | None:
        """Called by the session as the participant's turn begins, before it is shown (see
        :meth:`answers_starting_offer`): runs :meth:`on_turn` and waits up to ``wait`` seconds. Returns
        its reply, or ``None`` (no answer in time: what it says later still reaches the chat, its
        offer and message are dropped)."""
        self._turn_taken = True

        def run():
            self._started.wait(max(0.0, float(wait)))  # on_start first (its answer may be late: then no offer)
            with rec.acting("agent"):
                return self._call_hook("on_turn")

        future = self.session.submit(run)
        try:
            return future.result(timeout=max(0.0, float(wait)))
        except Exception:  # noqa: BLE001 - a timeout (or a failure): the action panel starts as usual
            return None

    def on_event(self, event_name: str, nmi=None) -> None:
        """A negotiation lifecycle event: ``negotiation_started``, ``action_requested`` or
        ``negotiation_ended``. Runs :meth:`on_start` / :meth:`on_turn` / :meth:`on_end` when the
        class overrides them, then the language model's proactive turn when the admin switched it on."""
        if event_name == "action_requested":
            self._below_reserved_warned = False
        self._run_hook(event_name)
        if not self.user_enabled:
            return
        proactive = self.settings.get("proactive", {}) or {}
        if not proactive.get(f"on_{event_name}", False):
            return
        if self._busy.locked():
            return
        note = self.proactive_note(event_name)
        if note:
            channel = self.user_proactive_delivery if self.user_proactive_delivery in _VALID_PROACTIVE_DELIVERY else "toast"
            self._run_turn(system_note=note, context_note=self._context_snapshot(), output_channel=channel)

    def proactive_note(self, event_name: str) -> str | None:
        """The system note that seeds a proactive turn (``None`` = stay silent)."""
        if event_name == "negotiation_started":
            return "(system) A new negotiation just started. Briefly greet the human and offer help if appropriate."
        if event_name == "action_requested":
            return ("(system) It is now the human's turn to act. If you have a useful observation about the "
                    "opponent's latest offer, share it concisely.")
        if event_name == "negotiation_ended":
            return "(system) The negotiation ended. Give a one-sentence debrief."
        return None

    #: what each mode of :meth:`suggest_offer` asks the model for
    _SUGGEST_FORMAT = {
        "both": 'Reply with JSON only: {"text": "<the message to the opponent>", "outcome": {"<issue>": <value>, ...}, '
                '"reasoning": "<one sentence>"}. Give a value for every issue.',
        "outcome_only": 'Reply with JSON only: {"text": null, "outcome": {"<issue>": <value>, ...}, '
                        '"reasoning": "<one sentence>"}. Give a value for every issue.',
        "text_only": 'Reply with JSON only: {"text": "<the message to the opponent, for the current counter-offer>", '
                     '"outcome": null, "reasoning": "<one sentence>"}.',
    }

    def answers_llm_tool(self, mode: str = "both") -> bool:
        """Whether this Assistant writes the LLM offer tool's suggestions in ``mode``: it is on and
        has ``llm_tool`` plus ``fill_offer`` and/or ``fill_text`` for what the mode asks."""
        if not self.user_enabled or not self.capabilities.has(Capability.LLM_TOOL):
            return False
        needs = {"both": (Capability.FILL_OFFER, Capability.FILL_TEXT), "outcome_only": (Capability.FILL_OFFER,),
                 "text_only": (Capability.FILL_TEXT,)}.get(mode, (Capability.FILL_OFFER, Capability.FILL_TEXT))
        return all(self.capabilities.has(c) for c in needs)

    def suggest_offer(self, instruction: str, mode: str = "both", timeout: float = 120.0) -> dict | None:
        """The participant wrote ``instruction`` in the LLM offer tool: suggest an offer and/or a
        message (``mode``: ``both``, ``outcome_only`` or ``text_only``) for the tool to show.

        Returns ``{"outcome": {issue: value} | None, "text": str | None, "error": str | None}``, or
        ``None`` when this Assistant does not answer (switched off, without the ``llm_tool``
        capability, not allowed to fill the offer or message the mode asks for, or no plain chat
        model: the tool then uses its own prompt). See :meth:`answers_llm_tool`.
        The default runs one completion on this Assistant's model with its own system prompt and
        conversation (no functions are called), and remembers the request and the suggestion in
        the conversation. Override it for a rule-based Assistant."""
        if not self.answers_llm_tool(mode):
            return None
        try:
            res = self.model()
        except Exception:  # noqa: BLE001
            return None
        if res is None or not getattr(res, "ok", False) or getattr(res, "is_harness", False):
            return None
        from hani2.llm_service import _parse_instruction_response

        sess = self.session
        if not self._busy.acquire(timeout=timeout):
            return {"outcome": None, "text": None, "error": "The Assistant is busy. Try again in a moment."}
        self._set_busy_state()
        try:
            request = (f"{self._context_snapshot() or ''}\n\n---\nThe participant asks you, in the LLM offer tool, "
                       f"for a suggestion: {instruction}\n\n{self._SUGGEST_FORMAT.get(mode, self._SUGGEST_FORMAT['both'])}")
            conversation = self.messages
            # the JSON exchange stays out of the conversation (it would pull later replies towards JSON)
            self.messages = [*conversation, {"role": "user", "content": request}]
            try:
                reply = self._complete(self.dispatcher.schemas(), no_tools=True)
            finally:
                self.messages = conversation
            parsed = _parse_instruction_response(reply.get("content") or "", list(sess.issues), mode)
            if parsed.error:
                return {"outcome": None, "text": None, "error": parsed.error}
            outcome = sess.outcome_to_dict(parsed.outcome) if parsed.outcome is not None else None
            said = "; ".join(x for x in (f"offer {outcome}" if outcome else "", f'message "{parsed.text}"'
                                         if parsed.text else "") if x)
            self.messages += [{"role": "user", "content": f"(In the LLM offer tool the participant asked: {instruction})"},
                              {"role": "assistant", "content": f"(I suggested there: {said or 'nothing'}.)"}]
            _log_agent_action(self.session_state, "suggest_offer", instruction[:120])
            return {"outcome": outcome, "text": parsed.text, "error": None}
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            from hani2.connections import llm_error

            return {"outcome": None, "text": None, "error": llm_error(e, admin=sess.is_admin)}
        finally:
            self._busy.release()
            self._set_busy_state()

    #: the interface's AI features the Assistant can answer, and what each needs besides ``llm_features``
    _LLM_FEATURE_NEEDS = {"write_message": (Capability.FILL_TEXT,), "offer_from_message": (Capability.FILL_OFFER,)}

    def answers_llm_feature(self, feature: str) -> bool:
        """Whether this Assistant answers the interface's AI ``feature`` (``write_message`` or
        ``offer_from_message``): it is on and has ``llm_features`` plus ``fill_text`` (write) or
        ``fill_offer`` (read the offer). Otherwise the interface asks its own model."""
        needs = self._LLM_FEATURE_NEEDS.get(feature)
        if needs is None or not self.user_enabled or not self.capabilities.has(Capability.LLM_FEATURES):
            return False
        return all(self.capabilities.has(c) for c in needs)

    def _side_completion(self, request: str, note: tuple[str, str] | None, wait: float) -> str | None:
        """One completion on this Assistant's model, system prompt and conversation, functions
        off, for ``request`` (kept out of the conversation; ``note`` = the user / assistant lines
        remembered instead). ``None`` when there is no chat model or the Assistant stays busy for
        ``wait`` seconds (the interface then uses its own model). Raises on a model error."""
        try:
            res = self.model()
        except Exception:  # noqa: BLE001
            return None
        if res is None or not getattr(res, "ok", False) or getattr(res, "is_harness", False):
            return None
        if not self._busy.acquire(timeout=wait):
            return None
        self._set_busy_state()
        try:
            conversation = self.messages
            self.messages = [*conversation, {"role": "user", "content": request}]
            try:
                reply = self._complete(self.dispatcher.schemas(), no_tools=True)
            finally:
                self.messages = conversation
            content = reply.get("content") or ""
            if note:
                self.messages += [{"role": "user", "content": note[0]},
                                  {"role": "assistant", "content": note[1].format(reply=content.strip()[:500])}]
            return content
        finally:
            self._busy.release()
            self._set_busy_state()

    def write_message(self, offer: dict[str, Any] | None, wait: float = 15.0) -> dict | None:
        """The interface wants a message to the opponent for ``offer`` (the participant's
        counter-offer, ``{issue: value}``): its **Write message** button, or the message written as
        they send an offer with none (``auto_generate``).

        Returns ``{"text": str | None, "error": str | None}``, or ``None`` to let the interface
        ask its own model (this Assistant is off, lacks ``llm_features`` or ``fill_text``, has no
        chat model, its model fails, or it stays busy). The default sends the study's own message prompt
        (``generation_prompt``, filled with what the Assistant may know) to this Assistant's model
        with its system prompt and conversation, and remembers the message in the conversation.
        Override it to write the message yourself (rules, a template, another model)."""
        if not self.answers_llm_feature("write_message"):
            return None
        from hani2.llm_service import build_generation_prompt, clean_generated_text

        sess = self.session
        try:
            outcome = sess.offer_outcome(offer) if offer else None
            if outcome is None:
                return {"text": None, "error": "Fill every issue first."}
            prompt = build_generation_prompt(outcome, list(sess.issues), sess.llm_context("assistant"))
            reply = self._side_completion(
                f"{self._context_snapshot() or ''}\n\n---\nThe interface asks you to write the participant's "
                f"message to the opponent.\n\n{prompt}",
                ("(The interface asked me to write the message for the offer "
                 f"{json.dumps(sess.outcome_to_dict(outcome), default=str)}.)", '(I wrote: "{reply}")'), wait)
        except Exception:  # noqa: BLE001 - the Assistant's model failed: the interface's own model may still answer
            traceback.print_exc()
            return None
        if reply is None:
            return None
        _log_agent_action(self.session_state, "write_message", "")
        text = clean_generated_text(reply)
        return {"text": text, "error": None} if text else {"text": None, "error": "The Assistant wrote no message."}

    def offer_from_message(self, text: str, wait: float = 15.0) -> dict | None:
        """The interface wants the offer in the participant's message ``text``: its **Offer from
        message** button, or the offer read as they send a message (``auto_extract``).

        Returns ``{"outcome": {issue: value} | None, "error": str | None}`` (``outcome`` ``None``
        and no error: the message holds no offer), or ``None`` to let the interface ask its own
        model (as for :meth:`write_message`, with ``fill_offer``). The default sends the study's
        own extraction prompt (``extraction_prompt``) to this Assistant's model. Override it to read
        offers yourself."""
        if not self.answers_llm_feature("offer_from_message"):
            return None
        from hani2.llm_service import _parse_extraction_response, build_extraction_prompt

        sess = self.session
        try:
            prompt = build_extraction_prompt(str(text or ""), list(sess.issues), sess.llm_context("assistant"))
            reply = self._side_completion(
                f"{self._context_snapshot() or ''}\n\n---\nThe interface asks you to read the offer in the "
                f"participant's message.\n\n{prompt}",
                (f"(The interface asked me for the offer in the message: {str(text)[:300]})", "(I read: {reply})"),
                wait)
            if reply is None:
                return None
            parsed = _parse_extraction_response(reply, list(sess.issues))
        except Exception:  # noqa: BLE001 - as in write_message
            traceback.print_exc()
            return None
        _log_agent_action(self.session_state, "offer_from_message", str(text)[:120])
        if parsed.error:
            return {"outcome": None, "error": parsed.error}
        return {"outcome": sess.outcome_to_dict(parsed.outcome) if parsed.outcome is not None else None, "error": None}

    def on_panel_action(self, panel_id: str, action: str, payload: dict[str, Any]) -> None:
        """A button in one of your panels was clicked. Default: tell the LLM."""
        if not self.user_enabled:
            return
        self._run_turn(system_note=f"(panel {panel_id}) clicked {action}"
                       + (f" with {json.dumps(payload, default=str)}" if payload else ""),
                       context_note=self._context_snapshot())

    # ------------------------------------------------------------------ #
    # Autopilot                                                            #
    # ------------------------------------------------------------------ #
    def set_autopilot(self, active: bool) -> None:
        if active and not self.autopilot:
            self._saved_autonomy = (self.capabilities.admin_autonomy, self.capabilities.user_autonomy)
            self.capabilities.admin_autonomy = Autonomy.FULL
            self.capabilities.user_autonomy = Autonomy.FULL
            self._autopilot_stalls = 0
        elif not active and self.autopilot and self._saved_autonomy:
            self.capabilities.admin_autonomy, self.capabilities.user_autonomy = self._saved_autonomy
            self._saved_autonomy = None
        self.autopilot = bool(active)

    def autopilot_step(self, delay: float = 0.0) -> None:
        """Called by the session on every human turn while this agent drives the
        autopilot. Waits for a previous turn to finish (skipping a turn would
        stall the round), then decides."""
        import time as _time

        if delay > 0:
            _time.sleep(delay)
        deadline = _time.time() + 60
        while self._busy.locked() and _time.time() < deadline:
            _time.sleep(0.02)
        if self.autopilot and self.session.is_my_turn():
            self._run_autopilot_turn()

    def clear_conversation(self) -> None:
        """Forget the conversation with the language model (the participant cleared the chat)."""
        self.messages = self.messages[:1]

    def _run_autopilot_turn(self) -> None:
        note = ("(system) AUTOPILOT is engaged: it is your turn and NO human is watching. You MUST act now by "
                "calling exactly one of submit_counter_offer, accept_offer, or end_negotiation.")
        acted: set[str] = set()
        try:
            acted = self._run_turn(system_note=note, context_note=self._context_snapshot(), force_action=True) or set()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            print(f"[autopilot] Assistant turn failed: {e}")
        if acted & self._ACTION_TOOLS:
            self._autopilot_stalls = 0
            return
        self._autopilot_stalls += 1
        self._autopilot_fallback()

    def _autopilot_fallback(self) -> None:
        if self._autopilot_stalls >= 3:
            self.toast("Autopilot disengaged: the Assistant kept failing to act. You're back in control.", "error")
            self.session.set_autopilot(False)
            return
        self.toast("Autopilot: the agent didn't act; sending a counter-offer to keep the negotiation moving.", "warning")
        try:
            res = self.session.send_counter()
            if isinstance(res, dict) and not res.get("ok"):
                print(f"[autopilot] fallback counter-offer refused: {res.get('error')}")
        except Exception as e:  # noqa: BLE001
            print(f"[autopilot] fallback failed: {e}")

    # ------------------------------------------------------------------ #
    # The tool-calling loop                                                #
    # ------------------------------------------------------------------ #
    def _deliver_assistant_message(self, text: str, *, channel: str = "chat") -> None:
        if not text:
            return
        if channel == "toast":
            self.toast(text, "info")
        elif channel == "board":
            self.show_on_board(text)
        else:
            self.post(text)

    def _set_busy_state(self) -> None:
        try:
            self.session.push_state()
        except Exception:
            pass

    def _run_turn(self, user_text: str | None = None, system_note: str | None = None,
                  context_note: str | None = None, force_action: bool = False,
                  output_channel: str = "chat") -> set[str]:
        executed: set[str] = set()
        if not self._busy.acquire(blocking=False):
            if not force_action:
                self.post("(I'm still working on the previous request — one moment.)")
            return executed
        self._set_busy_state()
        try:
            if user_text is not None:
                content = f"{context_note}{STATE_SEPARATOR}{user_text}" if context_note else user_text
                self.messages.append({"role": "user", "content": content})
            if system_note is not None:
                if context_note and user_text is None:
                    system_note = f"{context_note}{STATE_SEPARATOR}{system_note}"
                self.messages.append({"role": "user", "content": system_note})
            tools = self._function_schemas(acting=force_action)
            max_iter = int(self.settings.get("max_tool_iterations", 10))
            if self._harness_turn(tools, executed, output_channel, force_action=force_action):
                return executed
            for _ in range(max_iter):
                message = self._complete(tools, force_action=force_action and not executed)
                self.messages.append(message)
                tool_calls = message.get("tool_calls") or []
                if not tool_calls:
                    if message.get("content"):
                        self._deliver_assistant_message(message["content"], channel=output_channel)
                    return executed
                for tc in tool_calls:
                    executed.add(self._execute_tool_call(tc))
                if force_action and executed & self._ACTION_TOOLS:
                    return executed
            if not force_action:
                self._final_answer(output_channel)
            return executed
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            if not force_action:
                from hani2.connections import llm_error

                self.post(f"⚠️ Assistant error: {llm_error(e, admin=self.session.is_admin)}")
            return executed
        finally:
            self._busy.release()
            self._set_busy_state()

    def model(self):
        """The language model this Assistant uses (a :class:`hani2.model_chain.Resolution`): the
        ``assistant`` chain's first available entry (or of :attr:`model_sequence`), chosen once per
        session."""
        return self._resolve_model()

    def _sequence(self, sequence: str | None = None) -> str:
        """The sequence a call uses: ``sequence``, else :attr:`model_sequence`. Without ``model_choice``
        only the class's own :attr:`model_sequence` (its author's choice) and, with ``own_models``,
        its own sequences are used; any other name falls back to the ``assistant`` chain."""
        from hani2 import model_chain

        name = self.model_sequence if sequence is None else sequence
        if name and name == type(self).model_sequence:
            return name  # set in code by the Assistant's author: no capability needed
        if name and not self.capabilities.has(Capability.MODEL_CHOICE):
            # its own sequences need only own_models
            models = model_chain.models_of(self.session_state)
            own = models is not None and name in models.own and self.capabilities.has(Capability.OWN_MODELS)
            return name if own else ""
        return name or ""

    def _resolve_model(self, sequence: str | None = None):
        from hani2 import model_chain

        seq = self._sequence(sequence)
        models = model_chain.models_of(self.session_state)
        if models is not None:
            return models.get("assistant", seq)
        return model_chain.resolve("assistant", sequence=seq)

    # ------------------------------------------------------------------ #
    # Model sequences                                                     #
    # ------------------------------------------------------------------ #
    def model_sequences(self) -> list[dict[str, Any]]:
        """The named model sequences this Assistant may use: ``[{name, description, source,
        entries: [{provider|connection, model, params}]}]`` (no keys)."""
        from hani2 import model_chain

        models = model_chain.models_of(self.session_state)
        if models is not None:
            return models.sequences()
        return [d for d in model_chain.effective_sequences() if not d["disabled"]]

    def use_model_sequence(self, name: str = "") -> dict[str, Any]:
        """Use the named model sequence for this Assistant's replies from now on (``""``: back to the
        study's ``assistant`` chain). Needs ``model_choice``. Returns ``{ok, sequence, model}`` or
        ``{ok: False, error}``; the choice is recorded with the session's models."""
        name = str(name or "").strip()
        if not self.capabilities.has(Capability.MODEL_CHOICE) and not (name and self._sequence(name)):
            return {"ok": False, "error": "capability 'model_choice' is not enabled"}
        if name in ("", "assistant"):
            self.model_sequence = ""
            res = self._resolve_model()
        else:
            res = self._resolve_model(name)
            if not res.ok:
                return {"ok": False, "error": res.error}
            self.model_sequence = name
        return {"ok": True, "sequence": self.model_sequence, "model": res.short()}

    def define_model_sequence(self, name: str, entries: Any, description: str = "") -> dict[str, Any]:
        """Define one of this Assistant's own model sequences for the session (``own_models``
        capability, off by default). ``entries`` is a list of ``"provider:model"`` texts or mappings
        ``{"provider", "model", "params", "api_key" | "api_key_env", "api_base"}``; the key is used only
        for this session's calls, masked in every log and never stored. Use it with
        :meth:`use_model_sequence` or ``ask_llm(..., sequence=name)``."""
        from hani2 import model_chain

        if not self.capabilities.has(Capability.OWN_MODELS):
            return {"ok": False, "error": "capability 'own_models' is not enabled"}
        models = model_chain.models_of(self.session_state)
        if models is None:
            return {"ok": False, "error": "no session to define a model sequence for"}
        try:
            seq = models.define(str(name or "").strip(), entries, description)
        except model_chain.ChainError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "sequence": seq.public()}

    def ask_llm(self, prompt: str, *, system: str | None = None, sequence: str | None = None,
                **params: Any) -> str:
        """Send one prompt to a language model and return the reply text (for any task of yours that
        needs a model: summaries, analyses, rewriting). ``sequence`` names a model sequence (needs
        ``model_choice``; default: :attr:`model_sequence`, else the ``assistant`` chain); keyword
        arguments (``temperature``, ``max_tokens``, ``effort``, ``thinking`` …) tune this call.
        Blocks; raises when no model answers."""
        from hani2 import model_chain

        seq = self._sequence(sequence)
        if sequence and not seq:
            raise PermissionError("capability 'model_choice' is not enabled")
        text = f"{system.strip()}\n\n{prompt}" if system else prompt
        models = model_chain.models_of(self.session_state)
        res = None if models is not None else model_chain.resolve("assistant", sequence=seq)
        r = model_chain.completion("assistant", [{"role": "user", "content": text}], models=models,
                                   resolution=res, sequence=seq,
                                   params={k: v for k, v in params.items() if v is not None})
        out = r.choices[0].message.content
        if not out:
            raise ValueError("the language model returned an empty reply")
        return str(out).strip()

    def _own_model(self, res):
        """When no model chain is set (``res`` comes from the old settings files) but this
        Assistant's own settings (a group file, ``make_session(assistant_settings=...)``) name a
        different provider/model, that model (one entry, unchecked)."""
        from hani2 import model_chain

        s = self.settings or {}
        if not res.implicit or not (s.get("provider") or s.get("model")):
            return None
        if res.entry is not None and str(s.get("model")) == res.model and \
                str(s.get("provider") or "").lower() in (res.entry.provider, res.provider):
            return None
        entries = model_chain.legacy_entries(s, "assistant", "assistant")
        if not entries:
            return None
        return model_chain.resolve("assistant", chain=entries,
                                   source=model_chain.Source("assistant settings", {}, implicit=True))

    def _final_answer(self, output_channel: str) -> None:
        """The tool loop ran out of rounds: ask once more, with tools switched off, for an answer
        from what the tools returned so far; a short apology only if that fails too."""
        self.messages.append({"role": "user", "content": (
            "(system) You have used all your tool calls for this request. Answer the human now in a few "
            "sentences, from what you already found. Do not call any tool.")})
        text = ""
        try:
            message = self._complete(self.dispatcher.schemas(), no_tools=True)
            if not message.get("tool_calls"):
                text = str(message.get("content") or "").strip()
                if text:
                    self.messages.append({"role": "assistant", "content": text})
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self._deliver_assistant_message(
            text or "Sorry, I could not finish working that out. Could you ask me again, perhaps more simply?",
            channel=output_channel)

    def _complete(self, tools: list[dict], force_action: bool = False, no_tools: bool = False) -> dict:
        """One LLM completion via litellm; returns ``{"role", "content", "tool_calls"?}``.

        The model comes from the ``assistant`` model chain (see :mod:`hani2.model_chain`); a hard
        failure moves the session to the next available entry."""
        from hani2 import model_chain

        s = self.settings
        models = model_chain.models_of(self.session_state)
        used: list = []

        def _messages(res):
            used[:] = [res]
            msgs = self._prompt_messages()
            return flatten_tool_messages(msgs) if res.is_ollama else msgs

        extra: dict[str, Any] = {}
        if tools:
            # with no_tools the schemas stay (the history holds tool calls) but none may be called
            extra["tools"] = self._prompt_tools(tools)
            extra["tool_choice"] = "none" if no_tools else "required" if force_action else "auto"
        # the session's own settings may still tune the call (old keys; a chain entry's params win)
        params = {k: s.get(k) for k in ("temperature", "max_tokens") if s.get(k) is not None}
        from hani2.recording.recorder import current_actor, llm_role

        with llm_role("autopilot" if current_actor() == "autopilot" else "support"):
            seq = self._sequence()
            res0 = self._resolve_model()
            own = None if seq else self._own_model(res0)
            if own is not None:  # this Assistant's own settings name a model and no chain is set
                res0, models = own, None
            params = {k: v for k, v in params.items() if k not in (res0.entry.params if res0.entry else {})}
            response = model_chain.completion("assistant", _messages, models=models, sequence=seq,
                                              resolution=None if models is not None else res0, params=params, **extra)
        msg = response.choices[0].message
        out: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        tool_calls = getattr(msg, "tool_calls", None)
        if not tool_calls and used and used[0].is_ollama:
            parsed = parse_text_tool_calls(out["content"])
            if parsed:
                out["content"] = ""
                out["tool_calls"] = parsed
                return out
        if tool_calls:
            out["tool_calls"] = [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                for tc in tool_calls
            ]
        return out

    def _harness_turn(self, tools: list[dict], executed: set[str], output_channel: str = "chat",
                      force_action: bool = False) -> bool:
        """When the ``assistant`` entry is an agent harness (see :mod:`hani2.harness`), run the whole
        turn through it: every HANI2 function it calls is executed here, by this Assistant's
        dispatcher (capabilities, events and recordings apply), and appended to the conversation as
        an ordinary tool call and result. Returns ``False`` when the entry is not a harness (or a
        hard failure moved the session to an entry that is not), so the usual loop runs instead."""
        import time as _time

        from hani2 import harness, model_chain
        from hani2.recording.recorder import current_actor, llm_role, record_llm_call

        models = model_chain.models_of(self.session_state)
        res = self._resolve_model()
        own = None if self._sequence() else self._own_model(res)
        if own is not None:
            res, models = own, None
        n = 0

        def execute(name: str, args: dict) -> Any:
            nonlocal n
            if force_action and executed & self._ACTION_TOOLS:
                # the autopilot's turn ends with its first action (as in the usual loop)
                return {"ok": False, "error": "this turn already acted; stop now"}
            n += 1
            call_id = f"harness-{n}"
            self.messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})
            try:
                result = self.dispatcher.execute(name, args)
            except Exception as e:  # noqa: BLE001
                result = {"ok": False, "error": str(e)}
            executed.add(_executed_name(self.dispatcher.called_name(name, args), result))
            self.messages.append({"role": "tool", "tool_call_id": call_id, "name": name,
                                  "content": json.dumps(result, default=str)})
            return result

        params = {k: self.settings.get(k) for k in ("max_tokens",) if self.settings.get(k) is not None}
        while res.ok and res.is_harness:
            assert res.connection is not None
            sent = list(self.messages)
            t0 = _time.perf_counter()
            kw = {"model": f"{harness.LITELLM_PROVIDER}/{res.model}", "messages": sent, "tools": tools}
            with llm_role("autopilot" if current_actor() == "autopilot" else "support"):
                try:
                    reply = harness.run_tools(res.connection, res.model, sent, tools, execute,
                                              {**params, **(res.entry.params if res.entry else {})})
                except Exception as e:  # noqa: BLE001
                    from hani2.connections import redact

                    reason = redact(f"{type(e).__name__}: {e}")[:300]
                    record_llm_call(kw, None, _time.perf_counter() - t0, reason)
                    if n or not model_chain.hard_failure(e) or models is None:
                        raise  # functions already ran: do not repeat the turn on another model
                    res = models.advance("assistant", reason, failed=res)
                    if not res.ok:
                        raise
                    continue
                record_llm_call(kw, _harness_response(reply), _time.perf_counter() - t0)
            self.messages.append({"role": "assistant", "content": reply.text or ""})
            if reply.text:
                self._deliver_assistant_message(reply.text, channel=output_channel)
            return True
        return False

    def _execute_tool_call(self, tc: dict) -> str:
        name = tc["function"]["name"]
        try:
            args = json.loads(tc["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        try:
            result = self.dispatcher.execute(name, args)
        except Exception as e:  # noqa: BLE001
            result = {"ok": False, "error": str(e)}
        self.messages.append({"role": "tool", "tool_call_id": tc.get("id", name), "name": name,
                              "content": json.dumps(result, default=str)})
        return _executed_name(self.dispatcher.called_name(name, args), result)


def _executed_name(name: str, result: Any) -> str:
    """How a call counts in a turn's ``executed`` set: a failed or refused action
    (``ok`` false) is not an action, so the autopilot's stall net still catches it."""
    return name if not isinstance(result, dict) or result.get("ok", True) else f"{name}:failed"


def _harness_response(reply: Any) -> Any:
    """A harness reply in the shape the recorder reads (``choices[0].message``, ``usage``)."""
    from types import SimpleNamespace

    u = reply.usage or {}
    usage = {"prompt_tokens": int(u.get("input_tokens", 0)), "completion_tokens": int(u.get("output_tokens", 0)),
             "total_tokens": int(u.get("input_tokens", 0)) + int(u.get("output_tokens", 0))}
    if u.get("cache_read_input_tokens") is not None:  # already part of input_tokens (see the harnesses)
        usage["cache_read_input_tokens"] = int(u["cache_read_input_tokens"])
    if u.get("reasoning_tokens") is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": int(u["reasoning_tokens"])}
    calls = [SimpleNamespace(function=SimpleNamespace(name=c.name, arguments=json.dumps(c.arguments, default=str)))
             for c in reply.calls]
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply.text, tool_calls=calls or None))],
                           usage=usage, _hidden_params={"response_cost": reply.cost_usd})


def _coerce_input(component: dict, value: Any) -> Any:
    """Give a value from a language model the type the input expects
    (``"80"`` → ``80.0`` for a slider, ``"true"`` → ``True`` for a checkbox,
    an option's label → its value)."""
    t = component.get("type")
    try:
        if t in ("slider", "number") and isinstance(value, str):
            return float(value)
        if t == "range_bar":
            from hani2.tools.ui import range_value

            return range_value(value)
        if t in ("checkbox", "switch") and isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        if t in ("select", "radio") and component.get("options"):
            opts = component["options"]
            if not any(o.get("value") == value for o in opts):
                for o in opts:
                    if str(o.get("value")) == str(value) or str(o.get("label")) == str(value):
                        return o.get("value")
    except (TypeError, ValueError):
        pass
    return value


def load_class(path: str) -> type:
    """Load ``module:Class``, ``module.Class`` or ``path/to/file.py:Class``."""
    if ":" in path:
        mod, _, attr = path.rpartition(":")
    else:
        mod, _, attr = path.rpartition(".")
    if mod.endswith(".py"):
        from importlib import util as import_util
        from pathlib import Path

        file = Path(mod).expanduser().resolve()
        if not file.is_file():
            raise FileNotFoundError(file)
        name = f"hani2_user_{file.stem}_{abs(hash(str(file)))}"
        module = sys.modules.get(name)
        if module is None:
            spec = import_util.spec_from_file_location(name, file)
            module = import_util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        return getattr(module, attr)
    return getattr(importlib.import_module(mod), attr)


#: the Assistant's class (``SupportAgent`` is its old name; both are the same object)
Assistant = SupportAgent
#: the full Assistant's type name (see :mod:`hani2.assistant_types`); the same class
Copilot = SupportAgent

ADVISOR_SYSTEM_PROMPT = """You are the Advisor, an AI assistant who helps one human negotiator during a live \
negotiation against an opponent. You mostly talk with them: you cannot change their screen, send \
offers, accept or end the negotiation; they do all of that themselves. When they ask you to, you may \
fill in their offer (set_offer) or the message to the opponent (set_message_text) for them to check \
and send; never do it unasked.

Each message comes with the current negotiation state (the issues, the offers so far and what they \
are worth to the human, the reserved value and the time left). Use it to answer precisely. Explain \
your reasoning briefly, suggest concrete offers when that helps, and warn the human before they \
accept or send something worse for them than no deal. When a picture says more than words, call \
send_chart. Ask the human with ask_user when you need their choice. Be concise and friendly.

In some negotiations you and the human know different things: the state then has an \
"information" section saying who holds what. Call get_private_information for what only you \
know, and ask the human about what only they know."""


class Advisor(SupportAgent):
    """An Assistant that only talks with the participant (see :mod:`hani2.assistant_types`).

    It answers the participant's messages and may speak up on its own: text, pictures, charts,
    questions with answer buttons and notifications. It never changes the interface or acts in the
    negotiation. Override any of these (all optional; without them the Advisor is an LLM chat
    partner that sees the live negotiation):

    * :meth:`reply` — answer a message: return the text (or ``None`` to stay silent);
    * :meth:`on_start`, :meth:`on_turn`, :meth:`on_end` — speak up when the negotiation starts, when
      it is the participant's turn and when it ends: return the text (or ``None``); ``on_turn`` may
      also return a :class:`TurnReply` whose ``offer`` and ``message`` fill the participant's action
      panel (with the ``starting_offer`` ability);
    * :meth:`build_system_prompt` — the model's instructions.

    And use these to talk:

    * :meth:`say` — a chat message, with an optional picture or chart;
    * :meth:`notify` — a pop-up notification;
    * :meth:`ask` — a question with answer buttons (waits for the answer);
    * :meth:`set_offer`, :meth:`set_message` — fill in the participant's offer or message (never sent;
      when they ask for it);
    * :meth:`context` — the live negotiation (read only);
    * :meth:`ask_llm` — one prompt to the study's language model.
    """

    assistant_type = "advisor"
    capability_ceiling = ADVISOR_CAPABILITIES
    name = "Advisor"
    #: an Advisor has a handful of functions: they are always sent in full (no index)
    function_schemas = "all"

    def __init__(self, session_state: dict[str, Any], settings: dict):
        # unprompted messages go to the chat, which is always on screen (the participant may still pick toasts)
        session_state.setdefault("support_proactive_delivery", "chat")
        super().__init__(session_state, settings)

    def build_system_prompt(self) -> str:
        return str(self.settings.get("advisor_system_prompt") or "").strip() or ADVISOR_SYSTEM_PROMPT

    # -- the built-in Advisor's word on each offer ------------------------------------
    def _uses_default_turn(self) -> bool:
        """The built-in Advisor (not a subclass) says a short word on every offer it sees, unless
        ``advisor_turn_notes`` is off or the language model speaks on each turn (``proactive``)."""
        if type(self) is not Advisor or not self.settings.get("advisor_turn_notes", True):
            return False
        return not (self.settings.get("proactive") or {}).get("on_action_requested", False)

    def _default_turn(self, state: dict[str, Any]) -> TurnReply | None:
        """A short word on the opponent's offer and, with the ``starting_offer`` ability, a starting
        counter-offer at what the participant can still aim for (conceding slowly over time)."""
        theirs = state.get("partner_offer")
        if not theirs:
            return None
        worth, reserved = state.get("partner_offer_utility"), state.get("reserved_value")
        if worth is None:
            return TurnReply(say="A new offer from your opponent. Ask me what I think of it.")
        floor = float(reserved) if reserved is not None else 0.0
        t = min(1.0, max(0.0, float(state.get("relative_time") or 0.0)))
        aim = max(floor, 1.0 - (1.0 - floor) * t ** 2)  # what is still worth asking for
        if reserved is not None and worth < reserved:
            verdict = f"worse than no deal ({floor:.0%})"
        elif worth >= aim:
            verdict = "good enough to consider accepting"
        else:
            verdict = f"below what you can still aim for (about {aim:.0%})"
        say = f"Their offer is worth {worth:.0%} to you: {verdict}."
        offer = None
        if worth < aim and self.answers_starting_offer() and self.capabilities.has(Capability.FILL_OFFER) \
                and not getattr(self.session, "_draft_edited", False):
            offer = self._offer_near(aim)
            if offer:
                say += f" I started your counter-offer at about {aim:.0%}; change it as you like before sending."
        return TurnReply(say=say, offer=offer)

    def _offer_near(self, aim: float) -> dict[str, Any] | None:
        """An offer worth about ``aim`` (on the 0-1 scale of the participant's worst to best deal)."""
        sess = self.session
        ufun = getattr(sess, "human_ufun", None)
        if ufun is None:
            return None
        try:
            cached = getattr(self, "_inverter", None)
            if cached is None or cached[0] is not ufun:
                self._inverter = cached = (ufun, ufun.invert())
            inv = cached[1]
            for width in (0.05, 0.1, 0.2, 1.0):
                o = inv.one_in((aim, min(1.0, aim + width)), normalized=True)
                if o is not None:
                    return sess.outcome_to_dict(o)
        except Exception:  # noqa: BLE001 - no starting offer: the panel starts as usual
            traceback.print_exc()
        return None

    # -- what an Advisor author overrides ------------------------------------
    def reply(self, text: str) -> str | None:
        """The participant sent ``text``: return the answer (``None``: say nothing). The default
        asks the language model, with the live negotiation attached, and posts its answer itself."""
        self._run_turn(user_text=text, context_note=self._context_snapshot())
        return None

    # -- talking ---------------------------------------------------------------
    def say(self, text: str = "", *, image: Any = None, chart: Any = None, caption: str | None = None,
            components: list | None = None) -> bool:
        """A chat message: markdown ``text`` and optionally a picture (``image``: a picture file or a
        ``data:`` URL; pictures are embedded, never loaded from elsewhere), a chart (``chart``: a Plotly figure or dict, or a Matplotlib figure)
        with a ``caption``, or display components (``hani2.tools.ui``: tables, outcome cards …)."""
        return self.post(text, image=image, chart=chart, caption=caption, components=components)

    def notify(self, text: str, level: str = "info") -> bool:
        """A pop-up notification (``level``: info, success, warning or error); in the chat when
        notifications are not granted."""
        return self.toast(text, level)

    def ask(self, question: str, options: list[str] | None = None, timeout: float = 180.0) -> str | None:
        """Ask in the chat, with ``options`` as answer buttons (the participant may also type an
        answer), and wait for it. ``None``: no answer within ``timeout`` seconds."""
        return self.ask_user(question, options, timeout)

    # -- the session's entry points ----------------------------------------------
    def handle_user_message(self, text: str) -> None:
        if not self.user_enabled:
            self.post("(The assistant is turned off. Switch it on to chat.)")
            return
        if self._answer_question(text):
            return
        out = self.reply(text)
        if out:
            self.say(str(out))

    def on_event(self, event_name: str, nmi=None) -> None:
        if event_name == "action_requested":
            self._below_reserved_warned = False
        if self._run_hook(event_name):
            return  # its own hook speaks: no proactive turn of the language model
        super().on_event(event_name, nmi)  # the LLM's proactive turns, as the admin switched them on




def resolve_agent_class(settings: dict) -> type[SupportAgent]:
    """Resolve ``agent_class`` (``module:Class``, ``module.Class`` or
    ``path/to/file.py:Class``); fall back to :class:`SupportAgent` (with a
    warning) if it cannot be loaded.

    Kept for scripts that call it; sessions no longer use it: they load the
    class strictly (:func:`load_assistant_class`) and fail loudly."""
    path = (settings.get("agent_class") or "").strip()
    if not path:
        return SupportAgent
    try:
        klass = load_class(path)
        if not (isinstance(klass, type) and issubclass(klass, SupportAgent)):
            raise TypeError(f"{path} is not an Assistant (SupportAgent) subclass")
        return klass
    except Exception as e:  # noqa: BLE001
        print(f"[hani2] WARNING: could not load custom agent_class {path!r} ({e}); using the default agent")
        return SupportAgent


class AssistantLoadError(RuntimeError):
    """An assigned Assistant could not be imported or created."""


def load_assistant_class(spec: str, assistant_type: str | None = None) -> type[SupportAgent]:
    """Load an Assistant class strictly (raises :class:`AssistantLoadError`). A hosted Assistant
    (``remote:<name>``, ``remote+https://…``) gives an adapter class bound to its address (see
    :mod:`hani2.hosting`), of ``assistant_type``. With ``assistant_type`` (``copilot`` or
    ``advisor``, see :mod:`hani2.assistant_types`) a class of the other type is refused."""
    from hani2 import assistant_types
    from hani2.hosting.protocol import is_remote_spec

    if is_remote_spec(spec):
        from hani2.hosting.assistant import remote_assistant_class

        return remote_assistant_class(spec, assistant_type or assistant_types.COPILOT)
    try:
        klass = load_class(spec)
    except Exception as e:  # noqa: BLE001
        raise AssistantLoadError(f"cannot import the Assistant {spec!r}: {type(e).__name__}: {e}") from e
    if not (isinstance(klass, type) and issubclass(klass, SupportAgent)):
        raise AssistantLoadError(f"{spec!r} is not an Assistant (SupportAgent) subclass")
    if assistant_type is not None:
        why = assistant_types.mismatch(klass, assistant_type, spec)
        if why:
            raise AssistantLoadError(why)
    return klass


_SOURCES = {"settings": "agent_class in assistant_settings.json", "env": "--assistant / HANI2_ASSISTANT_CLASS "
             "or --assistants / HANI2_ASSISTANTS", "study": "assistants in study.yaml / project.yaml",
             "schedule": "schedule.json", "group": "the group file", "query": "the page URL"}


def _where(choice: Any) -> str:
    src = _SOURCES.get(getattr(choice, "source", ""), "")
    return f" (from {src})" if src else ""


def _assistant_failed(session: "NegotiationSession", choice: Any, message: str) -> None:
    """Fail loudly: no Assistant, a visible error for the participant and admins, an event and a log line."""
    print(f"[hani2] ERROR: {message}")
    session.assistant_error = message
    session.ss["support_agent"] = None
    try:
        ev.log_event(session.sid, ev.EventType.ERROR, user=session.user, component="assistant",
                     action="assistant_failed", value={"error": message, **(choice.to_dict() if choice else {})})
    except Exception:  # pragma: no cover
        pass
    try:
        session.toast(f"The Assistant could not be started: {message}", "error", duration=0)
    except Exception:  # pragma: no cover
        pass


def create_support_agent_for(session: "NegotiationSession", choice: Any = None,
                             settings: dict | None = None) -> SupportAgent | None:
    """Create the session's Assistant.

    The class comes from the session's Assistant pool (see :mod:`hani2.assignment`):
    an Assistant (URL, group file, schedule.json, ``--assistants``, study.yaml /
    project.yaml, or ``agent_class`` in assistant_settings.json) that cannot be
    imported or created leaves the session without an Assistant and shows the error
    (a banner, a toast, an ``ERROR`` event, the ``assistant_error`` column); there is
    no silent fallback to the built-in Assistant."""
    from hani2 import assignment

    settings = settings or getattr(session, "assistant_settings", None) or load_support_agent_settings()
    assert settings is not None
    session.assistant_settings = settings
    session.assistant_error = None
    if not support_agent_enabled(settings, is_admin=session.is_admin) and not assignment.group_assistant(session):
        session.assistant_choice = None
        session.ss["support_agent"] = None
        return None
    if choice is None:
        try:
            choice = assignment.choose_assistant(session, settings, getattr(session, "round_plan", None))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            choice = assignment.AssistantChoice(spec=None, source="error", error=f"could not assign an Assistant: {e}")
    session.assistant_choice = choice
    if choice.error or not choice.spec:
        _assistant_failed(session, choice, choice.error or "no Assistant to run")
        return None
    if assignment.is_no_assistant(choice.spec):
        # the no-Assistant control arm: assigned like any Assistant, runs none
        session.ss["support_agent"] = None
        return None
    if choice.source == "group":
        # a group file naming an Assistant is there to try that Assistant: start it switched on
        session.ss["support_agent_default_enabled"] = True
    session.ss.pop("assistant_presentation_override", None)  # a new Assistant decides afresh
    try:
        klass = load_assistant_class(choice.spec, getattr(session, "assistant_type", None))
        agent = klass(session.ss, settings)
    except AssistantLoadError as e:
        _assistant_failed(session, choice, str(e) + _where(choice))
        return None
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _assistant_failed(session, choice, f"the Assistant {choice.spec!r} failed to start: "
                                           f"{type(e).__name__}: {e}{_where(choice)}")
        return None
    session.ss["support_agent"] = agent
    return agent


def get_or_create_support_agent(session_state: dict[str, Any], settings: dict | None = None) -> SupportAgent | None:
    agent = session_state.get("support_agent")
    if agent is None:
        agent = create_support_agent_for(session_state["_session"])
    return agent


#: new name of :func:`create_support_agent_for`
create_assistant_for = create_support_agent_for
