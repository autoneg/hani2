"""The negotiation session engine.

One :class:`NegotiationSession` exists per browser session (a cookie, or a
Prolific PID). It owns the scenario, the negmas mechanism, the human's draft
offer, the history, the tools, the Assistant and the autopilot, and pushes
state to every connected browser tab through :class:`hani2.hub.Hub`.

Threading model
---------------
* Every public method may be called from any thread.
* ``self.lock`` (re-entrant) guards session state; hold it only briefly.
* ``self.step_lock`` serialises mechanism stepping. Opponent steps (which may
  call slow LLMs) run in a worker thread and never hold ``self.lock``, so the
  UI, tools and the Assistant stay responsive while the opponent thinks.
* :meth:`run_on_doc` runs a callable under ``self.lock`` — it is what support
  agents use to read or change UI-owned state safely.
* Every session belongs to one study (``self.study_ref``, see
  :mod:`hani2.projects`). Work it hands to other threads (:meth:`submit`,
  :meth:`submit_ui`, timers, :meth:`in_study`) runs bound to that study, so
  settings, scenarios and results resolve for it.
"""

from __future__ import annotations

import contextlib
import contextvars
import math

import os
import random
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from negmas import ContiguousIssue, ContinuousIssue, Outcome, ResponseType, SAOResponse
from negmas.sao import SAOMechanism, SAONegotiator, SAOState

from hani2 import events as ev
from hani2 import information
from hani2 import matches
from hani2 import projects
from hani2 import scenario_store as store
from hani2.recording import recorder as rec
from hani2.agents import DEFAULT_POOL, expand_agents, make_agent, session_agent_override, short_name
from hani2.config import get_env, results_root
from hani2.tool_controller import PANES, ToolController
from hani2.tools import failure as tool_failure
from hani2.tools import ui

EXECUTOR = ThreadPoolExecutor(max_workers=int(os.environ.get("HANI2_WORKERS", "32")), thread_name_prefix="hani2")

#: Per-session preferences any participant may change.
USER_PREFS: dict[str, Any] = {
    "show_history": True,
    "show_human_offers": True,
    "offer_panel_always_visible": False,
    "last_offer_on_top": False,
    "offer_display": "text",  # text | table
    "font_scale": 1.0,
    # how the Assistant appears when the admin lets the participant choose: panel | persona | both
    "assistant_presentation": None,
    # the participant hid the Assistant's character (the header's Assistant button then shows)
    "persona_hidden": False,
    # the Scenario Info tool: the scenario's picture, and the full description opened when a scenario loads
    "show_scenario_picture": True,
    "open_scenario_description": False,
    # how the picture is shown: small | large | watermark (None: the scenario's picture_style, else small)
    "scenario_picture_style": None,
    # colour the utility bars by issue: each issue's share of the utility, most important first
    # (linear additive preferences only; needs the participant to know their utilities and weights)
    "color_utility_by_issue": False,
}

#: What a participant may adjust in their own settings (env.json → interface.participant_settings,
#: per layer). Keys of USER_PREFS are gated by the same name; the others are controls of the page.
PARTICIPANT_SETTINGS: dict[str, tuple[str, str]] = {
    "show_history": ("Show the whole history", "Off: only the latest offer stays visible"),
    "show_human_offers": ("Show my offers in the history", ""),
    "color_utility_by_issue": ("Colour the utility bars by issue",
                               "Each issue's share of the value, most important first (additive preferences only)"),
    "last_offer_on_top": ("Newest offer on top", ""),
    "offer_panel_always_visible": ("Keep the offer editor open", ""),
    "offer_display": ("Offers shown as sentences or issue chips", ""),
    "font_scale": ("Text size", ""),
    "show_scenario_picture": ("Show the scenario's picture", "In the Scenario Info tool"),
    "open_scenario_description": ("Open the full scenario description",
                                  "Expanded in the Scenario Info tool when a scenario loads"),
    "scenario_picture_style": ("Scenario picture style",
                               "Small (beside the story), large (above it) or a watermark (behind it)"),
    "device": ("Layout for phone, tablet or desktop", ""),
    "theme": ("Light or dark theme", ""),
    "layout_view": ("Full, simple, focus or bare view", "The layout menu in the header"),
    "assistant_switch": ("Switch the Assistant on and off", ""),
    "assistant_autonomy": ("How much the Assistant may do", "Only lower than the admin's grant"),
    "assistant_abilities": ("The Assistant's abilities", "Only switch off abilities the admin granted"),
    "assistant_delivery": ("Where unprompted Assistant messages appear", ""),
}

#: Defaults of env.json → interface (participant-facing behaviour; layered like every env.json key).
DEFAULT_INTERFACE: dict[str, Any] = {
    "participant_settings": {k: True for k in PARTICIPANT_SETTINGS},
    # defaults of the participant's own settings (USER_PREFS keys; filled in so the console shows them)
    "prefs": {k: v for k, v in USER_PREFS.items() if v is not None},
    "notifications": {"toast_seconds": 6, "center": True},
    # the view a session starts in (full | simple | focus | bare); ``?view=`` in the URL wins.
    # ``simple`` (the thread, the offer area and one tools column) is the default participant view.
    "view": "simple",
    # true: nobody but an admin may leave that view (not the participant, not the Assistant)
    "view_locked": False,
    # where the tools go in the simple view: right or left of the negotiation
    "simple_tools_side": "right",
    # a different colour and icon for the Assistant / the opponent in each negotiation of a
    # participant (see hani2.appearance)
    "vary_appearance": {"assistant": False, "opponent": False},
}

#: What nobody adjusts in an Advisor study: the screen is fixed and the Advisor only talks
ADVISOR_FIXED_SETTINGS = frozenset({"layout_view", "assistant_autonomy", "assistant_abilities"})

#: The sides the tools can take in the simple view (env.json → interface.simple_tools_side).
TOOLS_SIDES = ("right", "left")

#: Where the open Assistant goes: ``beside`` the page (a dock or a slide-over) or over the
#: ``tools`` area, in the open tool's place (assistant_settings.json → ``presentation.place``).
ASSISTANT_PLACES = ("beside", "tools")

#: The layout views. ``bare`` shows no tools at all: the history, the offer area and the Assistant.
LAYOUT_VIEWS = ("full", "simple", "focus", "bare")


def _is_generator(tool: Any) -> bool:
    """Whether a tool makes offers (an offer generator): an ``OutcomeSelector`` or a tool in
    the ``recommendation`` group. The page lists these first where it offers tools."""
    from hani2.tools.base import OutcomeSelector

    return isinstance(tool, OutcomeSelector) or "recommendation" in (getattr(tool, "groups", ()) or ())

#: Keys of a scenario's ``_info.yaml`` that shape how offers read (see :mod:`hani2.display`); a
#: session may override them on the fly (:meth:`NegotiationSession.set_offer_display`).
DISPLAY_KEYS = ("offer_template", "issue_format", "value_labels", "issue_widget")
ISSUE_WIDGETS = ("buttons", "select", "slider", "number")
#: Longest custom style sheet a session accepts (characters).
MAX_CUSTOM_CSS = 8000

#: How many notifications a session keeps for the notification centre.
MAX_NOTIFICATIONS = 200
#: Where pinned messages go.
PIN_POSITIONS = ("top", "bottom")

#: Per-session settings only admins may change (defaults may be overridden in
#: env.json → "negotiation").
ADMIN_PREFS: dict[str, Any] = {
    "n_steps": 100,
    "time_limit": 300,
    "pend": 0.0,
    "pend_per_second": 0.0,
    "step_time_limit": None,
    "negotiator_time_limit": None,
    "human_index": 1,
    "end_on_no_response": False,
    "allow_text_only_offers": True,
    "allow_text_agent": True,
    "allow_text_human": True,
    "text_only_mode": False,
    "auto_extract": False,
    "auto_generate": False,
    "init_with_best": True,
    "init_with_last": True,
    "allow_tool_switch": True,
    "allow_moving_tools": True,
    "load_existing": True,
    "generate_on_failure": True,
    # Generate simple scenarios (round numbers, linear and symmetric preferences); a project or
    # study setting `simple_scenarios` wins over this global default (see hani2.scenarios.simple).
    "simple_scenarios": True,
    # generated scenarios normalized (the best deal worth 1) or in points; a study setting
    # `normalized_scenarios` wins over this global default (see hani2.scenario_store).
    "normalized_scenarios": True,
    "predefined_order": True,
    "allow_scenario_selection": False,
    # The scenario set to use (None: HANI2_SCENARIO_SET, then the default set).
    "scenario_set": None,
    # How the participant's role is chosen: auto | index | roles | alternate | random.
    "role_rule": "auto",
    # Preferred roles for the "roles" rule, e.g. ["Tenant", "Buyer"].
    "human_roles": [],
    "show_opponent_type": False,
    "opponent_types": [],
    # Human opponents (pool entries "human" / "human+assistant", see hani2.matches): seconds to wait
    # for another participant (0: forever) and whether an AI opponent takes over after that.
    "human_opponent_wait": 120,
    "human_opponent_fallback": True,
    # seconds without an open page before a participant counts as having left
    "human_opponent_absent": 60,
}

#: Set while the Assistant operates a tool (see ``acting_for_agent``).
_AGENT_CONTEXT = threading.local()
#: Who tools are rendered for in this thread (see ``viewing_as``).
_VIEWER = threading.local()


def _in_own_study(fn: Callable) -> Callable:
    """Run a public session method bound to the session's study (for direct callers
    such as tests and headless runs; the server's threads are bound already)."""
    import functools

    @functools.wraps(fn)
    def _run(self, *a, **kw):
        with projects.use_study(self.study_ref):
            return fn(self, *a, **kw)

    return _run

#: what :meth:`NegotiationSession.guard_tool` returns when a render failed
_FAILED = object()
#: the tool whose start (init, scenario_loaded, ...) the current thread is running
_STARTING: contextvars.ContextVar[int | None] = contextvars.ContextVar("hani2_starting_tool", default=None)
#: hooks a tool misses while it is hung or starting; they are delivered again when it recovers
_REPLAYED = ("scenario_loaded", "negotiation_started")


class _SessionLock:
    """The session's re-entrant lock, remembering which thread holds it (``held_by_me``), so tool
    code is never run while it is held (see :meth:`NegotiationSession.guard_tool`)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._owner: int | None = None
        self._depth = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        ok = self._lock.acquire(blocking, timeout)
        if ok:
            self._owner = threading.get_ident()
            self._depth += 1
        return ok

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
        self._lock.release()

    def held_by_me(self) -> bool:
        return self._owner == threading.get_ident()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: Any) -> None:
        self.release()
#: set inside a time-limited tool call: nested guarded calls are covered by the outer limit
_IN_TIMED_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar("hani2_in_timed_tool_call", default=False)

# old names of admin preferences, still accepted
PREF_ALIASES = {"partner_types": "opponent_types", "show_partner_type": "show_opponent_type"}


class HumanPlaceholder(SAONegotiator):
    """The human's seat. Returns the action the session queued for it (or, under
    negotiator-driven autopilot, the driver's decision)."""

    def __init__(self, *args, session: "NegotiationSession | None" = None, driver: SAONegotiator | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._session = session
        self._driver = driver

    def join(self, *args, **kwargs) -> bool:  # type: ignore[override]
        joined = super().join(*args, **kwargs)
        if joined and self._driver is not None:
            try:
                self._driver.join(*args, **kwargs)
            except Exception as e:  # pragma: no cover
                print(f"[autopilot] driver failed to join: {e}")
                self._driver = None
        return joined

    def propose(self, state, dest=None):  # pragma: no cover - __call__ is used
        return None

    def respond(self, state, source=None):  # pragma: no cover
        return ResponseType.REJECT_OFFER

    def __call__(self, state: SAOState, dest: str | None = None) -> SAOResponse:
        s = self._session
        if s is not None and ((s.closed and getattr(s, "_left_match_id", None))
                              or (s.match is not None and s.match.has_left(s))):
            return SAOResponse(ResponseType.END_NEGOTIATION, None)  # the participant left a human opponent
        if s is not None and s.autopilot_active and self._driver is not None:
            response = self._driver(state, dest=dest)
        else:
            response = s.human_action if s is not None else SAOResponse(ResponseType.REJECT_OFFER, None)
        if s is not None:
            s._tools_hook("action_to_execute", response)
            if s.recorder is not None:
                driven = s.autopilot_active and self._driver is not None
                s.recorder.action(response, "autopilot" if driven else getattr(s, "_pending_actor", "human"))
        return response


def _issue_kind(issue) -> str:
    if isinstance(issue, ContinuousIssue):
        return "float"
    if isinstance(issue, ContiguousIssue):
        return "int"
    vals = list(issue.all) if issue.is_discrete() else []
    if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return "number"
    return "category"


def _group_name(raw: Any) -> str:
    """The group a pool setting names when it is exactly one group (``:key`` or a group file's key)."""
    items = [x.strip() for x in raw.split(",")] if isinstance(raw, str) else [str(x).strip() for x in (raw or [])]
    items = [x for x in items if x]
    if len(items) != 1:
        return ""
    t = items[0]
    if t.startswith(":"):
        return t[1:]
    from hani2 import groups

    return t if "." not in t and groups.find_file(groups.OPPONENT, t) is not None else ""


class NegotiationSession:
    def __init__(self, sid: str, user: str, *, study: Any = projects.UNSET, **kwargs: Any):
        """``study``: the study this session belongs to (a :class:`~hani2.projects.StudyRef`,
        ``"project/study"`` or ``None``); default: the current study."""
        self.study_ref: projects.StudyRef | None = (
            projects.current_study() if study is projects.UNSET else projects.parse_ref(study))
        projects.register_session(sid, self.study_ref)
        with projects.use_study(self.study_ref):
            self._init(sid, user, **kwargs)

    def _init(
        self,
        sid: str,
        user: str,
        *,
        mode: str = "main",
        is_admin: bool = False,
        admin_mode: bool = False,
        query: dict[str, Any] | None = None,
        hub: Any = None,
        user_agent: str = "",
        display_name: str | None = None,
        admin_viewer: str | None = None,
    ):
        self.sid = sid
        #: the admin negotiating as a participant in this session (participant view), else None
        self.admin_viewer = admin_viewer
        self.user = user
        self.display_name = display_name or user
        self.mode = mode
        self.is_admin = is_admin
        self.admin_mode = admin_mode or is_admin
        self.query = dict(query or {})
        #: copilot (the full Assistant) or advisor (an Assistant that only talks, on a fixed screen); see
        #: hani2.assistant_types. An admin may try the other with ?assistant_type= in the URL.
        self.assistant_type: str = self._resolve_assistant_type()
        self.hub = hub
        self.lock = _SessionLock()
        self._hung_lock = threading.Lock()
        #: UI messages from the browser are applied in order on this executor.
        self.ui_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"hani2-ui-{sid[:12]}")
        self.step_lock = threading.Lock()
        self.created = time.time()
        self.last_seen = time.time()

        self.prefs: dict[str, Any] = dict(USER_PREFS)
        self.admin_prefs: dict[str, Any] = dict(ADMIN_PREFS)
        self.admin_prefs.update(
            {PREF_ALIASES.get(k, k): v for k, v in (get_env("negotiation", {}) or {}).items()}
        )
        self.prefs.update({k: v for k, v in self.interface_policy()["prefs"].items() if k in USER_PREFS})
        self._apply_study_defaults()
        if os.environ.get("HANI2_SCENARIO_SET"):
            self.admin_prefs["scenario_set"] = os.environ["HANI2_SCENARIO_SET"]
        if self.is_advisor:
            # an Advisor's screen is fixed: the participant does not hide, switch or move its tools
            self.admin_prefs["allow_tool_switch"] = False
            self.admin_prefs["allow_moving_tools"] = False
        if self.is_admin:
            # admins play under the same time and round limits as participants (they can change
            # them in the admin settings); they also see the opponent's type
            self.admin_prefs["show_opponent_type"] = True
        if mode == "guest":
            self.admin_prefs["load_existing"] = str(self.query.get("load_existing", "")).strip().lower() in ("1", "true", "yes", "on")
            self.admin_prefs["predefined_order"] = False

        self.phase = "idle"  # idle | ready | running | ended | questionnaire | finished
        self.round_number = 0
        self.history: list[dict[str, Any]] = []
        self.chat: list[dict[str, Any]] = []
        self.board: str = ""
        #: messages pinned above or below the negotiation ({id, text, position, level, source, dismissible})
        self.pins: list[dict[str, Any]] = []
        #: every notification shown this session, oldest first (the notification centre)
        self.notifications: list[dict[str, Any]] = []
        self._notification_seq = 0
        self.highlights: list[dict[str, Any]] = []
        self.annotations: dict[str, dict[str, Any]] = {}
        self.agent_panels: list[dict[str, Any]] = []
        self.layout: dict[str, Any] = {"view": self._start_view(), "sizes": {}}
        #: the session's overrides of the scenario's display keys (DISPLAY_KEYS); see set_offer_display
        self.display_overrides: dict[str, Any] = {}
        #: a style sheet the Assistant (or an admin) added to the page; see set_interface
        self.custom_css: str = ""
        self.pending_question: dict[str, Any] | None = None
        self.notice: dict[str, Any] | None = None
        self.questionnaire: dict[str, Any] | None = None
        self.finish_url: str | None = None
        self.finish_text: str | None = None
        self.draft: dict[str, Any] = {}
        #: the participant changed the offer or message since they last sent one: the Assistant's
        #: starting offer then leaves their work alone
        self._draft_edited = False
        self.draft_text: str = ""
        self.thinking = False
        self.deadline: float | None = None
        #: when this round's time limit started (``time.perf_counter_ns``; ``None``: no limit, or a match)
        self._clock_start_ns: int | None = None
        self.result: dict[str, Any] | None = None
        self.human_action: SAOResponse = SAOResponse(ResponseType.REJECT_OFFER, None)
        self.human_last_offer: Outcome | None = None
        self._trace_seen = 0
        # an estimate of the opponent's utility function (the Assistant's or anyone's; see
        # set_opponent_estimate): kept here until the negotiation starts, then in the human
        # negotiator's private_info["opponent_ufun"], where negmas looks for it
        self._opponent_estimate = None
        self._opponent_estimate_by: str | None = None
        self._opponent_estimate_seen: int | None = None
        self.opponent_estimate_version = 0
        self._timer: threading.Timer | None = None
        #: the human-opponent match of this round (see hani2.matches), else None
        self.match: matches.Match | None = None
        #: set by close(); late timer callbacks check it and do nothing
        self.closed = False
        self.autopilot_active = False
        self.autopilot_driver_name: str | None = None
        self.next_opponent: str = ""
        #: the human's own picks for the next negotiation (see hani2.choices); None: HANI2 picks
        self.chosen_opponent: Any = None
        self.chosen_assistant: str | None = None
        self._choices_state: dict[str, Any] | None = None
        #: who knows what this round (see hani2.information); the default splits nothing
        self.information = information.InformationState()
        #: the opponent group of the current pool / negotiation ("" when not from a group)
        self.opponent_group: str = ""

        user_path = results_root() / user
        if user_path.resolve().parent != results_root().resolve():
            raise ValueError(f"user name {user!r} does not name a folder inside the results folder")
        user_path.mkdir(parents=True, exist_ok=True)
        try:  # make the study's opponent group packages importable
            from hani2.agents import _prime_group_syspaths

            _prime_group_syspaths()
        except Exception:  # pragma: no cover
            pass
        self.ss: dict[str, Any] = {
            "_session": self,
            "user": user,
            "user_path": user_path,
            "is_admin": self.is_admin,
            "mode": mode,
            "results": [],
            "user_agent": user_agent,
            "view_mode": self.layout["view"],
            "view_source": "study" if self.is_advisor else "query" if self.query.get("view") in LAYOUT_VIEWS else (
                "study" if self.interface_policy().get("view") not in (None, DEFAULT_INTERFACE["view"]) else "default"),
            "negotiation_running": False,
            "assistant_type": self.assistant_type,
        }
        self.ss["actions"] = self._make_actions()
        #: records everything that happens (see :mod:`hani2.recording`)
        self.recorder: rec.SessionRecorder | None = rec.SessionRecorder(self) if rec.enabled() else None
        self._pending_actor = "human"
        self.tool_controller = ToolController(self)
        self.ss["tool_controller"] = self.tool_controller
        self.tools: list = []
        self._tool_states: dict[int, dict[str, Any]] = {}
        self.active_tabs: dict[str, str | None] = {p: None for p in PANES}
        from hani2.tools.registry import build_tools

        self._build_tools = build_tools
        self._added_timings: set[str] = set()
        self._add_tools("always")

        from hani2 import study

        self.study = study.make_study(self)
        from hani2.support_agent.runtime import create_support_agent_for

        #: the Assistant's settings, the choice made from its pool and any error (see hani2.assignment)
        self.assistant_settings: dict | None = None
        self.assistant_choice: Any = None
        self.assistant_error: str | None = None
        ev.start_session_record(sid, user, mode, user_agent=user_agent)
        from hani2.model_chain import SessionModels

        #: the language models this session uses, one per purpose, chosen once (see hani2.model_chain)
        self.models = SessionModels(self)
        self.model_error: str | None = None
        self.support_agent = create_support_agent_for(self)
        if self.support_agent is not None and not getattr(self.support_agent, "brings_own_model", False):
            # chosen at session start (the sequence the Assistant uses, if it chose one); a missing model shows a
            # banner. A remote Assistant brings its own model: no local chain or sequence applies to it.
            self.models.get("assistant", self.models.assistant_sequence())
        ev.log_event(sid, ev.EventType.SESSION_START, user=user, value={"mode": mode, **self.assistant_attribution(),
                                                                         **self._study_mode_event()})

    # ------------------------------------------------------------------ #
    # Small helpers                                                       #
    # ------------------------------------------------------------------ #
    @property
    def scenario(self):
        return self.ss.get("scenario")

    @property
    def mechanism(self) -> SAOMechanism | None:
        return self.ss.get("mechanism")

    @property
    def human_index(self) -> int:
        return int(self.ss.get("human_index", self.admin_prefs.get("human_index", 1)))

    @property
    def human_ufun(self):
        return self.ss.get("human_ufun")

    @property
    def issues(self) -> list:
        s = self.scenario
        return list(s.outcome_space.issues) if s is not None else []

    def _apply_study_defaults(self) -> None:
        """The study's / project's defaults (study.yaml, project.yaml) for this session.

        A study's ``study.yaml`` override wins over everything in ``env.json``; a project's
        ``project.yaml`` default wins over the project's and the settings' ``env.json`` but not
        over the study folder's own ``env.json`` (the more specific layer wins)."""
        ref = self.study_ref
        study = projects.get_study(ref) if ref is not None else None
        study_env: dict = {}
        if study is not None:
            from hani2.config import read_json_own_file

            study_env = (read_json_own_file(projects.study_dir(study.ref) / "env.json").get("negotiation") or {})
        for key in ("scenario_set", "role_rule", "human_roles", "time_limit", "n_steps", "information"):
            from_study = study is not None and key in study.overrides
            if not from_study and key in study_env:
                continue  # the study folder's env.json is more specific than project.yaml
            v = projects.setting(key, None, ref=ref)
            if key == "information" and isinstance(v, dict):
                v = self._layered_past_negotiations(v, ref, study)
            if v is not None:
                self.admin_prefs[key] = v
        opp = projects.setting("opponents", None, ref=ref)
        from hani2 import study_modes

        try:
            self.study_mode_info = study_modes.resolve(ref) if ref is not None else None
        except Exception as e:  # noqa: BLE001 — a broken file must not stop the session
            print(f"[hani2] could not read the study's mode: {e}")
            self.study_mode_info = None
        if not opp and self.study_mode_info is not None:
            opp = self.study_mode_info.filled.get("opponents")  # a Paired study without opponents
        if opp:
            self.admin_prefs["opponent_types"] = [o.strip() for o in opp.split(",")] if isinstance(opp, str) else list(opp)

    def _layered_past_negotiations(self, block: dict, ref: Any, study: Any) -> dict:
        """``block`` (the study's or the project's ``information``) with its ``past_negotiations``
        merged key by key over the layers below: env.json's, then the project's, then the study's.
        So a study that only switches past negotiations on keeps the project's other choices. The
        rest of the block replaces the one below as a whole."""
        layers = [(self.admin_prefs.get("information") or {}).get("past_negotiations")]
        try:
            layers.append((projects.get_project(ref).defaults.get("information") or {}).get("past_negotiations"))
        except Exception:  # noqa: BLE001
            pass
        if study is not None and isinstance(study.overrides.get("information"), dict):
            layers.append(study.overrides["information"].get("past_negotiations"))
        merged: dict = {}
        for layer in layers:
            if isinstance(layer, dict):
                merged = information._deep_merge(merged, layer)
        return {**block, "past_negotiations": merged} if merged else block

    #: the study's mode (see hani2.study_modes; ``None`` outside a study)
    study_mode_info: Any = None

    def _study_mode_event(self) -> dict:
        """``study_mode`` (the mode in use) and, when the declared mode disagreed with the pool,
        ``study_mode_error: true``, for the session's events."""
        info = self.study_mode_info
        if info is None:
            return {}
        out: dict = {"study_mode": info.mode}
        if info.mode_error:
            out["study_mode_error"] = True
            out["study_mode_declared"] = info.declared
        return out

    def in_study(self, fn: Callable) -> Callable:
        """``fn`` wrapped to run bound to this session's study (for other threads)."""
        return projects.bind(fn, self.study_ref)

    def submit(self, fn: Callable, *args, **kwargs):
        actor = rec.current_actor()

        def _run():
            try:
                with rec.bind(self.sid), projects.use_study(self.study_ref), \
                        rec.acting(actor) if actor else contextlib.nullcontext():
                    return fn(*args, **kwargs)
            except Exception:  # noqa: BLE001
                traceback.print_exc()

        return EXECUTOR.submit(_run)

    def run_on_doc(self, fn: Callable, timeout: float = 30.0):
        """Run ``fn`` under the session lock and return its result."""
        self.refresh_tool_predicates(fresh=True)  # tool code is asked first, with the lock free
        with self.lock:
            return fn()

    def emit(self, msg: dict[str, Any]) -> None:
        if self.hub is not None:
            self.hub.push(self.sid, msg)

    def push_state(self) -> None:
        if self.hub is not None:
            self.hub.push_state(self.sid)

    def toast(self, message: str, level: str = "info", duration: int | None = None, action: dict | None = None,
              source: str = "system") -> bool:
        """A notification that pops up and disappears (``duration`` ms; ``None``: the layer's
        ``interface.notifications.toast_seconds``; 0: stays until dismissed). Every notification
        is also kept for the notification centre. ``source``: ``system`` or ``assistant``."""
        with self.lock:
            self._notification_seq += 1
            note = {"id": self._notification_seq, "message": str(message), "level": level, "source": source,
                    "time": time.time()}
            self.notifications.append(note)
            del self.notifications[:-MAX_NOTIFICATIONS]
        self.emit({"type": "toast", "message": str(message), "level": level, "duration": duration, "action": action,
                   "source": source, "id": note["id"]})
        self.push_state()
        return True

    def clear_notifications(self) -> dict:
        with self.lock:
            self.notifications = []
        self.push_state()
        return {"ok": True}

    # ------------------------------------------------------------------ #
    # Pinned messages                                                     #
    # ------------------------------------------------------------------ #
    def pin(self, text: str, position: str = "top", level: str = "info", pin_id: str | None = None,
            dismissible: bool = True, source: str = "assistant") -> dict:
        """Pin a markdown message above (``top``) or below (``bottom``) the negotiation. The rest
        of the screen shrinks to make room, so nothing is covered. The same ``pin_id`` replaces
        that pin. Returns ``{"ok", "id"}``."""
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "error": "text is required"}
        if position not in PIN_POSITIONS:
            return {"ok": False, "error": "position must be top or bottom"}
        level = level if level in ("info", "success", "warning", "error") else "info"
        with self.lock:
            pid = str(pin_id or f"pin{len(self.pins) + 1}-{uuid.uuid4().hex[:4]}")[:40]
            if source != "briefing" and any(p["id"] == pid and p.get("source") == "briefing" for p in self.pins):
                return {"ok": False, "error": "that pin is the participant's private briefing"}
            item = {"id": pid, "text": text, "position": position, "level": level, "source": source,
                    "dismissible": bool(dismissible)}
            for i, p in enumerate(self.pins):
                if p["id"] == pid:
                    self.pins[i] = item
                    break
            else:
                self.pins.append(item)
                others = [p for p in self.pins if p.get("source") != "briefing"]
                if len(others) > 8:  # drop the oldest; a briefing stays
                    drop = {id(p) for p in others[:-8]}
                    self.pins = [p for p in self.pins if id(p) not in drop]
        self.push_state()
        return {"ok": True, "id": pid}

    def unpin(self, pin_id: str | None = None, *, by: str = "assistant") -> dict:
        """Remove one pin (``None``: every pin). The participant may remove dismissible pins only."""
        with self.lock:
            before = len(self.pins)
            self.pins = [p for p in self.pins if not (
                (pin_id is None or p["id"] == pin_id) and (by != "human" or p["dismissible"])
                and not (by == "assistant" and p.get("source") == "briefing"))]  # the participant's own
            removed = before - len(self.pins)
        if removed:
            self.push_state()
        return {"ok": bool(removed), "removed": removed}

    # ------------------------------------------------------------------ #
    # What the participant may adjust                                     #
    # ------------------------------------------------------------------ #
    def interface_policy(self) -> dict[str, Any]:
        """env.json → ``interface`` as it applies to this session's layer (study > project >
        start-time overrides > settings folder > defaults)."""
        from hani2.config import _deep_merge

        with projects.use_study(self.study_ref):
            raw = get_env("interface", {}) or {}
        pol = _deep_merge(DEFAULT_INTERFACE, raw if isinstance(raw, dict) else {})
        ps = pol.get("participant_settings")
        pol["participant_settings"] = {k: bool((ps or {}).get(k, True)) for k in PARTICIPANT_SETTINGS}
        if not isinstance(pol.get("prefs"), dict):
            pol["prefs"] = {}
        return pol

    def _resolve_assistant_type(self) -> str:
        from hani2 import assistant_types

        q = str(self.query.get("assistant_type") or "").strip()
        if q and self.is_admin and assistant_types.valid(q):
            return assistant_types.normalise(q)
        return assistant_types.study_assistant_type(self.study_ref)

    @property
    def is_advisor(self) -> bool:
        """Whether this session runs Advisors: an Assistant that only talks, on a fixed screen."""
        return self.__dict__.get("assistant_type") == "advisor"

    def _start_view(self) -> str:
        """The view a session opens in: ``?view=`` in the URL, else env.json → interface.view (an
        Advisor study: always its fixed ``advisor`` view)."""
        if self.is_advisor:
            from hani2.assistant_types import ADVISOR_VIEW

            return ADVISOR_VIEW
        for v in (self.query.get("view"), self.interface_policy().get("view")):
            if v in LAYOUT_VIEWS:
                return str(v)
        return str(DEFAULT_INTERFACE["view"])

    def simple_tools_side(self) -> str:
        """Where the tools go in the simple view: ``right`` or ``left`` (env.json → interface.simple_tools_side)."""
        side = str(self.interface_policy().get("simple_tools_side") or "right").lower()
        return side if side in TOOLS_SIDES else "right"

    def view_locked(self) -> bool:
        """Whether the study fixes the view (env.json → interface.view_locked; admins are never locked
        there). An Advisor study fixes it for everyone."""
        if self.is_advisor:
            return True
        return not self.is_admin and bool(self.interface_policy().get("view_locked"))

    def may_adjust(self, key: str, policy: dict | None = None) -> bool:
        """Whether the participant may change ``key`` (a PARTICIPANT_SETTINGS key). Admins may change everything."""
        if self.is_advisor and key in ADVISOR_FIXED_SETTINGS:
            return False  # the Advisor's screen and abilities are fixed (admins included)
        if self.is_admin:
            return True
        pol = policy or self.interface_policy()
        if key == "layout_view" and pol.get("view_locked"):
            return False
        return bool(pol["participant_settings"].get(key, key not in PARTICIPANT_SETTINGS))

    def assistant_presentation(self) -> dict[str, Any]:
        """How the Assistant appears.

        ``style`` is what the page shows (panel | persona | both; a hidden character makes it
        ``panel``, so the header's Assistant button shows), ``chosen`` the style before hiding,
        ``choice`` whether the participant picks the style (assistant_settings.json →
        ``presentation``), ``movable`` whether the character can be dragged, ``persona_hidden``
        whether the participant hid it, ``may_hide`` / ``may_show`` whether they may hide it or
        bring it back, and ``place`` where the open conversation goes: ``beside`` the page (a dock
        or a slide-over) or over the ``tools`` area, in the open tool's place (closing it brings
        the tool back; where no tool area is on screen it opens beside the page). The Assistant can
        fix the style, the place and the two permissions (:meth:`set_assistant_presentation`).
        An Advisor is always a panel, always on screen beside the scenario information."""
        if self.is_advisor:
            return {"style": "panel", "chosen": "panel", "choice": False, "place": "beside", "movable": False,
                    "persona_hidden": False, "may_hide": False, "may_show": False}
        sa = getattr(self, "support_agent", None)
        try:
            from hani2.support_agent.settings import load_assistant_settings

            if sa is not None:
                pres = sa.settings.get("presentation") or {}
            else:
                with projects.use_study(self.study_ref):
                    pres = load_assistant_settings().get("presentation") or {}
        except Exception:  # noqa: BLE001
            pres = {}
        style = str(pres.get("style") or "panel")
        choice = style == "choice"
        if choice:
            style = str(self.prefs.get("assistant_presentation") or pres.get("choice_default") or "panel")
        ov = (self.ss.get("assistant_presentation_override") or {}) if sa is not None else {}
        if ov.get("style") in ("panel", "persona", "both"):
            style, choice = ov["style"], False  # the Assistant decided
        if style not in ("panel", "persona", "both"):
            style = "panel"
        has_persona = style != "panel"
        hidden = has_persona and bool(self.prefs.get("persona_hidden"))
        place = ov.get("place") if ov.get("place") in ASSISTANT_PLACES else pres.get("place")
        return {"style": "panel" if hidden else style, "chosen": style, "choice": choice,
                "place": place if place in ASSISTANT_PLACES else "beside",
                "movable": bool(pres.get("persona_movable", True)), "persona_hidden": hidden,
                "may_hide": has_persona and not hidden and ov.get("may_hide", True) is not False,
                "may_show": hidden and ov.get("may_show", True) is not False}

    def set_assistant_presentation(self, style: str | None = None, *, may_hide: bool | None = None,
                                   may_show: bool | None = None, place: str | None = None,
                                   clear: bool = False) -> dict:
        """The Assistant's say in how it appears: ``style`` (panel | persona | both; ``None`` keeps
        the current one), whether the participant may hide the character (``may_hide``) or bring
        it back once hidden (``may_show``), and where its open conversation goes (``place``:
        ``beside`` the page or over the ``tools`` area, in the open tool's place). Choosing persona
        or both shows the character again, and ``may_hide=False`` brings a hidden character back.
        ``clear=True`` drops everything the Assistant set (the admin's settings and the
        participant's choice apply again)."""
        if style is not None and style not in ("panel", "persona", "both"):
            return {"ok": False, "error": "style must be panel, persona or both"}
        if place is not None and place not in ASSISTANT_PLACES:
            return {"ok": False, "error": "place must be beside or tools"}
        with self.lock:
            ov = {} if clear else dict(self.ss.get("assistant_presentation_override") or {})
            if style is not None:
                ov["style"] = style
                if style != "panel":
                    self.prefs["persona_hidden"] = False
            if may_hide is not None:
                ov["may_hide"] = bool(may_hide)
                if not may_hide:
                    self.prefs["persona_hidden"] = False
            if may_show is not None:
                ov["may_show"] = bool(may_show)
            if place is not None:
                ov["place"] = place
            self.ss["assistant_presentation_override"] = ov
        self.push_state()
        return {"ok": True, "presentation": self.assistant_presentation()}

    def _may_show_persona(self) -> bool:
        """Whether the Assistant lets the participant make its character appear."""
        sa = getattr(self, "support_agent", None)
        ov = (self.ss.get("assistant_presentation_override") or {}) if sa is not None else {}
        return ov.get("may_show", True) is not False

    # ------------------------------------------------------------------ #
    # Who knows what (hani2.information)                                  #
    # ------------------------------------------------------------------ #
    def _build_information(self, scenario, human_index: int, sdir: str | None, info: dict) -> None:
        """Work out this round's information split (past negotiations, market
        research, which part of the preferences each side knows)."""
        try:
            self.information = information.build_state(
                scenario, human_index=human_index, settings=self.admin_prefs.get("information"),
                scenario_dir=sdir, scenario_info=info, assign_seed=f"{self.user}|{self.round_number}|{sdir or ''}")
        except Exception as e:  # noqa: BLE001 - never stop a round for this
            traceback.print_exc()
            self.information = information.InformationState()
            self.information.warnings.append(f"could not set up the information split: {e}")
        self.ss["information"] = self.information.record()
        # what is private stays with the information state: no opponent, tool or saved copy sees it
        for key in information.PRIVATE_INFO_KEYS:
            (scenario.info or {}).pop(key, None)

    @property
    def anonymous_guest(self) -> bool:
        """A playground or study session without an account of its own (not a signed-in user's ``/play``)."""
        return self.mode == "guest" and not str(self.sid).startswith("play:")

    def sees_totals(self, audience: str) -> bool:
        """Whether ``audience`` (``human`` / ``assistant`` / ``shared``) may see what deals are worth."""
        st = self.information
        if audience == "human":
            return st.human_sees_totals
        if audience == "assistant":
            return st.assistant_sees_totals
        return st.human_sees_totals and st.assistant_sees_totals

    def sees_reserved(self, audience: str) -> bool:
        st = self.information
        if audience == "human":
            return st.human_sees_reserved
        if audience == "assistant":
            return st.assistant_sees_reserved
        return st.human_sees_reserved and st.assistant_sees_reserved

    def shown_utility(self, outcome, audience: str = "human") -> float | None:
        """The human's utility of ``outcome`` when ``audience`` may know it, else ``None``."""
        return self.utility(outcome) if self.sees_totals(audience) else None

    def shown_utility_value(self, value, audience: str = "human"):
        return value if self.sees_totals(audience) else None

    def shown_reserved_value(self, audience: str = "human") -> float | None:
        return self.reserved_value() if self.sees_reserved(audience) else None

    def _shown_history(self) -> list[dict[str, Any]]:
        """The history as the human may see it (no deal values when they may not know them)."""
        if self.shows_utility_parts():
            return list(self.history)
        hide = ("utility_parts",) if self.sees_totals("human") else ("utility", "below_reserved", "utility_parts")
        return [{k: v for k, v in h.items() if k not in hide} for h in self.history]

    def tool_available(self, tool, *, cached: bool = False) -> bool:
        """Whether ``tool`` is offered this round (a tool can depend on the information split).
        ``cached``: a tool from outside is not asked, its last answer is used (for callers on the
        event loop, which must never wait for tool code)."""
        if self._inline_tool(tool):
            try:
                return bool(tool.available())
            except (Exception, SystemExit):  # noqa: BLE001
                traceback.print_exc()
                return True
        return self._predicate(tool, "available", cached=cached)

    def _inline_tool(self, tool) -> bool:
        """Whether ``tool``'s small questions (``available``, ``private_now``, ``help_text``) are asked
        directly: HANI2's own tools are, and so is any tool that is not guarded. A tool from outside is asked in a time-limited
        thread of its own, never with the session lock held (the answer is then the last one given)."""
        st = self._tool_states.get(id(tool))
        builtin = st.get("builtin") if st is not None and "builtin" in st else tool_failure.is_builtin(type(tool))
        return bool(builtin) or not self.isolates_tool(tool)

    #: how long an ``available`` answer of a tool from outside is reused (``private`` is asked afresh)
    PREDICATE_TTL = 0.3

    def _predicate(self, tool, key: str, *, cached: bool = False):
        """``key`` (``available`` or ``private``) of a tool from outside, from its cache; asked again first
        when this thread may wait for tool code (not under the session lock, not ``cached``). Fails
        closed: a tool that cannot answer is offered, but private."""
        st = self._tool_states.get(id(tool))
        if st is None:
            return True
        if not cached and not self.lock.held_by_me() and not _IN_TIMED_CALL.get():
            if key == "private" or time.monotonic() - st.get("pred_at", -1e9) > self.PREDICATE_TTL:
                self._refresh_predicates(tool)
        if key == "private" and self.tool_unusable(tool):
            return True
        return bool(st.get("pred", {}).get(key, True))

    def _refresh_predicates(self, tool) -> None:
        """Ask a tool from outside ``available`` and ``private_now`` (and ``help_text`` once), guarded and
        time-limited, and keep the answers. Called with the session lock free, never on the event loop."""
        st = self._tool_states.get(id(tool))
        if st is None or self._inline_tool(tool):
            return
        pred = st.setdefault("pred", {})

        def ask():
            return bool(tool.available()), bool(tool.private_now())

        got = self.guard_tool(tool, "available", ask, default=None)
        st["pred_at"] = time.monotonic()
        if got is None:
            pred["private"] = True  # fail closed
        else:
            pred["available"], pred["private"] = got
        if "help" not in st:
            h = self.guard_tool(tool, "help_text", tool.help_text, default=_FAILED)
            if h is not _FAILED:  # only an answer is kept: a skipped or failed ask is made again
                st["help"] = h or ""

    def refresh_tool_predicates(self, *, fresh: bool = False) -> None:
        """Refresh what is asked of tools from outside, all at the same time (one time limit for
        all); call it where the lock is about to be taken, off the event loop. Answers younger than
        ``PREDICATE_TTL`` are reused unless ``fresh`` (the Assistant path)."""
        if self.lock.held_by_me():
            return
        now = time.monotonic()
        todo = [t for t in list(self.tools) if not self._inline_tool(t)
                and (fresh or "help" not in (self._tool_states.get(id(t)) or {})
                     or now - (self._tool_states.get(id(t)) or {}).get("pred_at", -1e9) > self.PREDICATE_TTL)]
        if len(todo) == 1:
            self._refresh_predicates(todo[0])
        else:
            self._run_parallel([lambda t=t: self._refresh_predicates(t) for t in todo])

    def tool_help(self, tool) -> str:
        """The tool's help text: asked directly of HANI2's own tools, kept from the last refresh for the rest."""
        if self._inline_tool(tool):
            return self.guard_tool(tool, "help_text", tool.help_text, default="", timed=False) or ""
        return (self._tool_states.get(id(tool)) or {}).get("help", "")

    def current_viewer(self) -> str:
        """Who a tool is being rendered for in this thread: ``assistant`` (inside
        :meth:`viewing_as`) or ``human``."""
        return getattr(_VIEWER, "who", None) or "human"

    @contextlib.contextmanager
    def viewing_as(self, who: str):
        """Render tools for ``who`` (``assistant`` while the Assistant reads or uses a tool)."""
        prev = getattr(_VIEWER, "who", None)
        _VIEWER.who = who
        try:
            yield
        finally:
            _VIEWER.who = prev

    def tool_private_to_human(self, tool) -> bool:
        """Whether ``tool`` shows the human's private information that the
        Assistant must not read this round (it asks the human instead). A tool that is
        failed, hung or still starting counts as private: when in doubt, nothing leaks."""
        if self.tool_unusable(tool):
            return True
        if not self._inline_tool(tool):
            return self._predicate(tool, "private")
        fn = getattr(tool, "private_now", None)
        if callable(fn):
            try:
                return bool(self.guard_tool(tool, "private_now", fn, default=True))
            except (Exception, SystemExit):  # noqa: BLE001 - fail closed
                traceback.print_exc()
                return True
        return bool(getattr(tool, "private_information", False)) and self.information.split

    def _information_client_state(self) -> dict[str, Any] | None:
        st = self.information
        if not st.split:
            return None
        return {"totals_hidden": not st.human_sees_totals, "reserved_hidden": not st.human_sees_reserved,
                "preferences": st.human_prefs, "past_negotiations": len(st.human_past),
                "market_research": st.human_market}

    def _information_note(self, audience: str) -> dict[str, Any]:
        st = self.information
        if audience == "assistant":
            return {**st.describe_split(),
                    "how_to_use": "The participant and you know different things. Call get_private_information for "
                                  "what only you know (with the past negotiations you hold and the conditions they "
                                  "were generated under), show_past_negotiation for every offer of one record and "
                                  "past_negotiation_preferences for the preferences of its side in the participant's "
                                  "role (never the opponent's). The participant "
                                  "cannot see your share unless you tell them; ask them about theirs."}
        return {"split": True}

    def utility(self, outcome) -> float | None:
        if outcome is None or self.human_ufun is None:
            return None
        try:
            return float(self.human_ufun(tuple(outcome)))
        except Exception:
            return None

    # ------------------------------------------------------------------ #
    # The utility issue by issue (the colour-coded utility bars)           #
    # ------------------------------------------------------------------ #
    def utility_issue_order(self) -> list[str] | None:
        """The issues of the human's linear additive utility function, most important (largest
        weight) first (ties in issue order), or ``None`` when it is not additive."""
        u = self.human_ufun
        if u is None or not information.is_additive(u):
            return None
        names = [str(i.name) for i in u.outcome_space.issues]  # type: ignore[union-attr]
        ws = [float(w) for w in u.weights]
        return [names[k] for k in sorted(range(len(names)), key=lambda k: (-ws[k], k))]

    def utility_parts(self, outcome) -> list[float] | None:
        """What each issue adds to the human's utility of ``outcome`` (weight x option value), in
        :meth:`utility_issue_order`; ``None`` when the utility is not a plain weighted sum of
        non-negative parts (not additive, a bias, a negative or missing value)."""
        u = self.human_ufun
        if outcome is None or u is None or not information.is_additive(u):
            return None
        try:
            outcome = tuple(outcome)
            raw = [float(w) * float(fn(x)) for x, w, fn in zip(outcome, u.weights, u.values)]
            total = float(u(outcome))
        except Exception:  # noqa: BLE001
            return None
        if any(not math.isfinite(v) or v < -1e-9 for v in raw) or abs(sum(raw) - total) > 1e-6:
            return None
        ws = [float(w) for w in u.weights]
        order = sorted(range(len(raw)), key=lambda k: (-ws[k], k))
        return [round(max(0.0, raw[k]), 6) for k in order]

    def shows_utility_parts(self) -> bool:
        """Whether the human may see their utility issue by issue: they see the totals and know
        their whole preferences (the parts reveal the weights)."""
        return self.sees_totals("human") and self.information.human_prefs == "full"

    def shown_utility_parts(self, outcome) -> list[float] | None:
        return self.utility_parts(outcome) if self.shows_utility_parts() else None

    # ------------------------------------------------------------------ #
    # The opponent's utility (the Assistant's ``opponent_utility`` oracle) #
    # ------------------------------------------------------------------ #
    def _opponent_role(self) -> str:
        """The opponent's role name (e.g. "seller"); empty when roles are relabelled or unnamed."""
        u = self.opponent_ufun
        name = str(getattr(u, "name", "") or "").strip() if u is not None else ""
        return "" if not name or name.lower() in self.labels else name

    @property
    def opponent_ufun(self):
        """The opponent's utility function (``None`` before a scenario is loaded)."""
        s = self.scenario
        if s is None or not getattr(s, "ufuns", None):
            return None
        try:
            return s.ufuns[1 - self.human_index]
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ #
    # An estimate of the opponent's utility (negmas' Negotiator.opponent_ufun) #
    # ------------------------------------------------------------------ #
    def _human_negotiator(self):
        m = self.mechanism
        if m is None:
            return None
        try:
            return m.negotiators[self.human_index]
        except Exception:  # noqa: BLE001
            return None

    @property
    def opponent_ufun_estimate(self):
        """The estimate of the opponent's utility function, or ``None``: the human negotiator's
        ``opponent_ufun`` (its ``private_info["opponent_ufun"]``, as in negmas) once the negotiation
        has started, else the one set for the coming negotiation. Never the real one."""
        neg = self._human_negotiator()
        if neg is not None:
            try:
                return (getattr(neg, "private_info", None) or {}).get("opponent_ufun")
            except Exception:  # noqa: BLE001
                return None
        return self._opponent_estimate

    @property
    def opponent_estimate_by(self) -> str | None:
        """Who set the estimate (``assistant``, ``code``, ...), when it was set through
        :meth:`set_opponent_estimate`."""
        return self._opponent_estimate_by if self.opponent_ufun_estimate is not None else None

    def set_opponent_estimate(self, ufun, *, by: str = "code") -> dict:
        """Set (or, with ``None``, clear) the estimate of the opponent's utility function for this
        scenario. It goes into the human negotiator's ``private_info["opponent_ufun"]`` (now, or
        when the negotiation starts), and while it is set the Negotiation Plot (with the estimate,
        clearly marked) and the Utility-based Selector's opponent options appear. ``ufun`` is a
        negmas utility function over this scenario's outcome space, or a mapping for
        :meth:`opponent_estimate_from_spec`."""
        if self.scenario is None:
            return {"ok": False, "error": "no scenario is loaded"}
        if ufun is not None and isinstance(ufun, dict):
            try:
                ufun = self.opponent_estimate_from_spec(ufun)
            except ValueError as e:
                return {"ok": False, "error": str(e)}
        if ufun is not None and not callable(ufun):
            return {"ok": False, "error": "the estimate must be a utility function or a mapping"}
        with self.lock:
            self._opponent_estimate = ufun
            self._opponent_estimate_by = by if ufun is not None else None
            neg = self._human_negotiator()
            if neg is not None:
                pi = neg.private_info
                if ufun is None:
                    pi.pop("opponent_ufun", None)
                else:
                    pi["opponent_ufun"] = ufun
        ev.log_event(self.sid, "opponent_estimate", user=self.user, component=by,
                     action="clear" if ufun is None else "set")
        self._sync_opponent_estimate(force=True)
        return {"ok": True, "estimate": self.opponent_estimate_summary()}

    def opponent_estimate_from_spec(self, spec: dict):
        """A linear additive utility function from plain data: ``weights`` (issue → number; equal
        when missing), ``values`` (issue → {option: number}, or ``"increasing"`` /
        ``"decreasing"`` for numeric issues) and ``reserved_value`` (default 0). Raises
        ``ValueError`` for unknown issues or options."""
        from negmas.preferences import LinearAdditiveUtilityFunction
        from negmas.preferences.value_fun import AffineFun, TableFun

        sc = self.scenario
        if sc is None:
            raise ValueError("no scenario is loaded")
        issues = list(sc.outcome_space.issues)
        by_name = {i.name.lower(): i for i in issues}
        if self.labels:
            from hani2.naming import unlabel_value

            def find(n):
                return by_name.get(str(n).lower()) or by_name.get(str(unlabel_value(str(n), self.labels)).lower())
        else:
            def find(n):
                return by_name.get(str(n).lower())
        weights_in = spec.get("weights") or {}
        values_in = spec.get("values") or {}
        if not isinstance(weights_in, dict) or not isinstance(values_in, dict):
            raise ValueError("weights and values must map issue names to numbers / option values")
        for n in list(weights_in) + list(values_in):
            if find(n) is None:
                raise ValueError(f"unknown issue {n!r}; the issues are {', '.join(i.name for i in issues)}")
        weights = {i.name: 1.0 for i in issues} if not weights_in else {i.name: 0.0 for i in issues}
        for n, w in weights_in.items():
            try:
                weights[find(n).name] = max(0.0, float(w))
            except (TypeError, ValueError):
                raise ValueError(f"the weight of {n!r} must be a number") from None
        total = sum(weights.values())
        if total <= 0:
            raise ValueError("at least one weight must be positive")
        given = {find(n).name: v for n, v in values_in.items()}
        funs = []
        for issue in issues:
            v = given.get(issue.name)
            kind = _issue_kind(issue)
            numeric = kind in ("int", "float", "number")
            lo = hi = None
            if numeric:
                try:
                    lo, hi = float(issue.min_value), float(issue.max_value)
                except Exception:  # noqa: BLE001
                    lo = hi = None
            if isinstance(v, str) and v.lower() in ("increasing", "decreasing", "higher", "lower"):
                if lo is None or hi is None or hi - lo <= 0:
                    raise ValueError(f"{issue.name!r} is not numeric: give a value per option")
                up = v.lower() in ("increasing", "higher")
                funs.append(AffineFun(slope=(1 if up else -1) / (hi - lo), bias=(-lo if up else hi) / (hi - lo)))
                continue
            if v is None:
                v = {}
            if not isinstance(v, dict):
                raise ValueError(f"the values of {issue.name!r} must map options to numbers")
            if kind == "float":
                raise ValueError(f"{issue.name!r} is continuous: use \"increasing\" or \"decreasing\"")
            options = list(issue.all)
            table = {o: 0.0 for o in options}
            for opt, val in v.items():
                o = self._coerce(issue, opt)
                if o not in table:
                    raise ValueError(f"{opt!r} is not an option of {issue.name!r}")
                try:
                    table[o] = float(val)
                except (TypeError, ValueError):
                    raise ValueError(f"the value of {opt!r} in {issue.name!r} must be a number") from None
            funs.append(TableFun(table))
        try:
            rv = float(spec.get("reserved_value", 0.0) or 0.0)
        except (TypeError, ValueError):
            raise ValueError("reserved_value must be a number") from None
        return LinearAdditiveUtilityFunction(
            values=funs, weights=[weights[i.name] / total for i in issues], outcome_space=sc.outcome_space,
            reserved_value=rv, name="opponent (estimate)")

    def opponent_estimate_summary(self) -> dict[str, Any] | None:
        """The estimate as plain data (its reserved value and best outcome), or ``None``."""
        u = self.opponent_ufun_estimate
        if u is None:
            return None
        out: dict[str, Any] = {"by": self.opponent_estimate_by,
                               "reserved_value": float(getattr(u, "reserved_value", 0.0) or 0.0)}
        try:
            best = max(self.scenario.outcome_space.enumerate_or_sample(max_cardinality=2000), key=lambda o: float(u(o)))
            out["best_outcome"] = self.outcome_str(best)
        except Exception:  # noqa: BLE001
            pass
        return out

    def _sync_opponent_estimate(self, force: bool = False) -> None:
        """Notice a new, changed or removed estimate (also one set straight on the negotiator's
        ``private_info``): bump :attr:`opponent_estimate_version`, add the Negotiation Plot for a
        participant who does not have it, remove that plot again when the estimate goes, and
        redraw the tools that show it."""
        u = self.opponent_ufun_estimate
        key = id(u) if u is not None else None
        if not force and key == self._opponent_estimate_seen:
            return
        self._opponent_estimate_seen = key
        self.opponent_estimate_version += 1
        from hani2.tools.builtin import NegotiationPlotTool, UtilitySelectorTool

        plot = next((t for t in self.tools if isinstance(t, NegotiationPlotTool)), None)
        if u is not None and plot is None:
            self._add_estimate_plot()
        elif u is None and plot is not None and getattr(plot, "estimate_only", False):
            self.remove_tool(plot.name, by="system")
        for t in list(self.tools):
            if isinstance(t, (NegotiationPlotTool, UtilitySelectorTool)):
                t.refresh()

    def _add_estimate_plot(self) -> None:
        """Give this participant the Negotiation Plot, limited to the estimate, unless the tool is
        disabled or not offered here, or the participant may not see what deals are worth."""
        from hani2.tools import registry
        from hani2.tools.builtin import NegotiationPlotTool

        try:
            with projects.use_study(self.study_ref):
                spec = next((sp for sp in registry.tool_specs() if sp.cls is NegotiationPlotTool), None)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return
        if spec is None:
            return
        if not spec.guest and getattr(self, "anonymous_guest", self.mode == "guest"):
            return
        if not self.sees_totals("human"):
            return
        inst = NegotiationPlotTool(self.ss, enabled=True)
        inst.name = spec.name
        inst.estimate_only = True
        self.add_tool(inst, pane=spec.pane, at_front=False, focus=False,
                      by=self._opponent_estimate_by or "system")

    def opponent_utility(self, outcome) -> float | None:
        u = self.opponent_ufun
        if outcome is None or u is None or any(v is None for v in outcome):
            return None
        try:
            return float(u(tuple(outcome)))
        except Exception:  # noqa: BLE001
            return None

    def opponent_preferences(self, top: int = 8) -> dict[str, Any]:
        """The opponent's preferences as plain data: issue weights and option values for a linear
        additive utility function, else its ``top`` best outcomes."""
        u = self.opponent_ufun
        if u is None:
            return {}
        out: dict[str, Any] = {"reserved_value": float(getattr(u, "reserved_value", 0.0) or 0.0)}
        weights, values = getattr(u, "weights", None), getattr(u, "values", None)
        if weights is not None and values is not None and len(weights) == len(self.issues):
            issues = []
            for issue, w, fn in zip(self.issues, weights, values):
                info: dict[str, Any] = {"name": issue.name, "weight": round(float(w), 4)}
                if _issue_kind(issue) not in ("int", "float") or getattr(issue, "cardinality", 1e9) <= 30:
                    try:
                        info["option_values"] = {
                            str(self.display_outcome({"v": ui.jsonable(v)})["v"]): round(float(fn(v)), 4)
                            for v in list(issue.all)[:30]}
                    except Exception:  # noqa: BLE001
                        pass
                issues.append(info)
            out["kind"] = "linear additive: utility = sum of weight x option value"
            out["issues"] = issues
            return out
        try:
            from itertools import islice

            outcomes = list(islice(self.scenario.outcome_space.enumerate_or_sample(max_cardinality=20_000), 20_000))
            ranked = sorted(outcomes, key=lambda o: -(self.opponent_utility(o) or 0.0))[:top]
            out["best_outcomes"] = [dict(offer=self.display_outcome(self.outcome_to_dict(o)),
                                         utility=self.opponent_utility(o)) for o in ranked]
        except Exception:  # noqa: BLE001
            pass
        return out

    def opponent_context(self) -> dict[str, Any]:
        """What the ``opponent_utility`` oracle adds to the Assistant's view of the negotiation."""
        partner = self.partner_offer()
        draft_t = self.draft_outcome()
        hist = []
        for h in self.history[-14:]:
            if h.get("kind") != "offer":
                continue
            o = self.offer_outcome(h.get("offer"))
            hist.append({"by": "you" if h["by"] == "human" else "partner",
                         "offer": self.display_outcome(h.get("offer")), "opponent_utility": self.opponent_utility(o)})
        return {
            "opponent_preferences": self.opponent_preferences(),
            "partner_offer_opponent_utility": self.opponent_utility(partner),
            "draft_offer_opponent_utility": self.opponent_utility(draft_t) if draft_t else None,
            "history_opponent_utility": hist,
        }

    def offer_outcome(self, values: dict[str, Any] | None):
        """An offer given as ``{issue: value}`` (display names allowed) as an outcome tuple, or ``None``
        when an issue is missing or invalid."""
        if not isinstance(values, dict) or not self.issues:
            return None
        out = []
        for issue in self.issues:
            key = next((k for k in values if self._resolve_issue(k) is issue), None)
            if key is None:
                return None
            v = self._coerce(issue, values[key])
            try:
                if not issue.is_valid(v):
                    return None
            except Exception:  # noqa: BLE001
                return None
            out.append(v)
        return tuple(out)

    @property
    def labels(self) -> dict[str, str]:
        """Display names for side words (``{"human": "You", "agent": "Opponent"}``)
        when relabelling applies (see :mod:`hani2.naming`), else ``{}``."""
        key = id(self.scenario)
        cached = self.__dict__.get("_labels")
        if cached is not None and cached[0] == key:
            return cached[1]
        from hani2.naming import role_labels

        m = role_labels(self)
        if "support_agent" in self.__dict__:  # decided once the agent exists, per scenario
            self._labels = (key, m)
        return m

    def relabel(self, components: Any) -> Any:
        """Tool components as the participant should see them (see :mod:`hani2.naming`)."""
        from hani2.naming import relabel_components

        return relabel_components(components, self.labels)

    def relabel_text(self, text: str | None) -> str | None:
        from hani2.naming import relabel_text

        return relabel_text(text, self.labels)

    def display_outcome(self, d: dict[str, Any] | None) -> dict[str, Any] | None:
        from hani2.naming import relabel_value

        m = self.labels
        if d is None or not m:
            return d
        return {k: relabel_value(v, m) for k, v in d.items()}

    def outcome_to_dict(self, outcome) -> dict[str, Any] | None:
        if outcome is None:
            return None
        return {i.name: ui.jsonable(v) for i, v in zip(self.issues, outcome)}

    # ------------------------------------------------------------------ #
    # How offers are shown (the scenario's OfferDisplay, see hani2.display)
    # ------------------------------------------------------------------ #
    @property
    def offer_display(self):
        from hani2.display import OfferDisplay

        return self.ss.get("outcome_display") or OfferDisplay()

    def offer_context(self, surface: str, *, from_human: bool = False, done: bool = False, outcome=None):
        from hani2.display import OfferContext

        m = self.mechanism
        return OfferContext(
            self.scenario, surface=surface, from_human=from_human, is_done=done,
            role=str(self.ss.get("human_id", "")).replace(" (You)", ""),
            utility=self.shown_utility(outcome, "human") if outcome is not None and all(v is not None for v in outcome)
            else None,
            reserved_value=self.shown_reserved_value("human"), is_my_turn=self.is_my_turn(),
            step=getattr(m.state, "step", None) if m is not None else None,
            opponent_offer=self.outcome_to_dict(self.partner_offer()),
            overrides=dict(self.display_overrides),
        )

    def display_info(self) -> dict[str, Any]:
        """The scenario's info with this session's display overrides on top."""
        from hani2.display import merge_display_info

        return merge_display_info((self.scenario.info or {}) if self.scenario is not None else {},
                                  self.display_overrides)

    def set_offer_display(self, *, offer_template: str | None = None, issue_format: dict | None = None,
                          value_labels: dict | None = None, issue_widget: dict | None = None,
                          offer_display: str | None = None, reset: bool | list = False) -> dict:
        """Change how offers read in this session, over the scenario's own settings:
        ``offer_template`` (the text line, e.g. ``"{Quantity} items at {Price}"``; ``""`` drops
        it), ``issue_format`` (issue → format string such as ``"${:,}"``), ``value_labels``
        (issue → {value: shown name}), ``issue_widget`` (issue → buttons | select | slider |
        number), ``offer_display`` (the participant's text | table preference). ``reset``:
        true drops every override, or a list of the keys to drop. Offers already in the history
        are shown the new way too. An ``offer_template`` also replaces the text and offer views of
        a scenario's own ``display.py``; the other keys reach it only where it uses the context's
        formatting (:meth:`hani2.display.OfferContext.fmt`)."""
        from hani2.display import OfferContext, OfferDisplay, merge_display_info

        if self.scenario is None:
            return {"ok": False, "error": "no scenario is loaded yet"}
        names = [i.name for i in self.issues]
        new = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.display_overrides.items()}
        if reset is True:
            new = {}
        elif isinstance(reset, (list, tuple)):
            for k in reset:
                new.pop(str(k), None)

        def _issues(arg: str, d: Any) -> dict | str:
            if not isinstance(d, dict):
                return f"{arg} must map issue names to settings"
            unknown = [k for k in d if k not in names]
            if unknown:
                return f"{arg}: unknown issues {unknown} (issues: {names})"
            return d

        if offer_template is not None:
            if not isinstance(offer_template, str) or len(offer_template) > 500:
                return {"ok": False, "error": "offer_template must be a string of at most 500 characters"}
            if offer_template:
                try:
                    offer_template.format_map({n: "x" for n in names})
                except (KeyError, ValueError, IndexError, AttributeError) as e:
                    return {"ok": False, "error": f"offer_template does not fit the issues {names}: {e!r}; "
                                                  "use {Issue} placeholders"}
            new["offer_template"] = offer_template
        if issue_format is not None:
            d = _issues("issue_format", issue_format)
            if isinstance(d, str):
                return {"ok": False, "error": d}
            for k, f in d.items():
                if f is None:
                    continue
                try:
                    str(f).format(1)
                except (KeyError, ValueError, IndexError) as e:
                    return {"ok": False, "error": f"issue_format[{k}] is not a format for one value: {e!r}"}
            new["issue_format"] = {**(new.get("issue_format") or {}), **{k: (None if f is None else str(f))
                                                                         for k, f in d.items()}}
        if value_labels is not None:
            d = _issues("value_labels", value_labels)
            if isinstance(d, str) or not all(isinstance(x, dict) or x is None for x in d.values()):
                return {"ok": False, "error": d if isinstance(d, str) else "value_labels maps issue -> {value: label}"}
            merged = dict(new.get("value_labels") or {})
            for k, x in d.items():
                merged[k] = None if x is None else {**(merged.get(k) or {}),
                                                    **{str(a): str(b)[:80] for a, b in x.items()}}
            new["value_labels"] = merged
        if issue_widget is not None:
            d = _issues("issue_widget", issue_widget)
            if isinstance(d, str):
                return {"ok": False, "error": d}
            bad = {k: w for k, w in d.items() if w is not None and w not in ISSUE_WIDGETS}
            if bad:
                return {"ok": False, "error": f"issue_widget: unknown widgets {bad} (use {', '.join(ISSUE_WIDGETS)})"}
            new["issue_widget"] = {**(new.get("issue_widget") or {}), **d}
        if offer_display is not None and offer_display not in ("text", "table"):
            return {"ok": False, "error": "offer_display must be text or table"}
        # a template that no longer formats an offer falls back silently in OfferDisplay.text; check it here
        try:
            ctx = OfferContext(self.scenario, overrides=new)
            OfferDisplay().text({n: None for n in names}, ctx)
            merge_display_info(self.scenario.info, new)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"these settings do not work: {e!r}"}
        with self.lock:
            self.display_overrides = {k: v for k, v in new.items() if v not in (None, {})}
            if offer_display is not None:
                self.prefs["offer_display"] = offer_display
            self._rerender_history()
        self.push_state()
        return {"ok": True, "overrides": dict(self.display_overrides),
                "offer_display": self.prefs.get("offer_display")}

    def _rerender_history(self) -> None:
        """Show the offers already in the history the current way (display overrides changed).
        Call with the lock held."""
        for h in self.history:
            if h.get("kind") != "offer" or h.get("offer") is None:
                continue
            by_human = h.get("by") == "human"
            try:
                offer = tuple(h["offer"].get(i.name) for i in self.issues)
                h["offer_str"] = self.relabel_text(self.outcome_str(offer, by_human))
                h["view"] = self.offer_view("history", offer, by_human)
            except Exception:  # noqa: BLE001
                traceback.print_exc()

    def _display_call(self, method: str, *args):
        """Call a display method; a failing custom display is reported once and
        the default is used instead, so a broken ``display.py`` never stops a
        negotiation."""
        disp = self.offer_display
        try:
            return getattr(disp, method)(*args)
        except Exception:  # noqa: BLE001
            key = (id(disp), method)
            failed = self.__dict__.setdefault("_display_failures", set())
            if key not in failed:
                failed.add(key)
                print(f"[hani2] {type(disp).__name__}.{method} failed; using the default")
                traceback.print_exc()
            return None

    def outcome_str(self, outcome, from_human: bool = False, done: bool = False) -> str:
        """The offer as one line of text (:meth:`OfferDisplay.text`)."""
        if self.scenario is None:
            return str(outcome)
        ctx = self.offer_context("text", from_human=from_human, done=done, outcome=outcome)
        # a session's own offer sentence wins over the scenario's display.py
        r = None if self.display_overrides.get("offer_template") else self._display_call("text", ctx.as_dict(outcome), ctx)
        if r is None:
            from hani2.display import OfferDisplay

            try:
                r = OfferDisplay().text(ctx.as_dict(outcome), ctx)
            except Exception:  # noqa: BLE001
                r = str(outcome)
        return str(r)

    def _view(self, components) -> list[dict] | None:
        if not components:
            return None
        if isinstance(components, dict):
            components = [components]
        if not isinstance(components, (list, tuple)) or not all(isinstance(c, dict) for c in components):
            return None
        return self.relabel(ui.jsonable(list(components)))

    def offer_view(self, surface: str, outcome, from_human: bool = False) -> list[dict] | None:
        """Custom components for an offer in the ``history`` or on the
        ``table``, or ``None`` for the default view."""
        if outcome is None or self.scenario is None or self.display_overrides.get("offer_template"):
            return None  # no scenario, or the session's own offer sentence replaces custom views
        ctx = self.offer_context(surface, from_human=from_human, outcome=outcome)
        method = "history" if surface == "history" else "on_table"
        return self._view(self._display_call(method, ctx.as_dict(outcome), ctx))

    def draft_controls(self) -> list[dict] | None:
        """Custom counter-offer controls, or ``None`` for the default editor."""
        if self.scenario is None:
            return None
        ctx = self.offer_context("controls", from_human=True, outcome=self.draft_outcome())
        return self._view(self._display_call("controls", dict(self.draft), ctx))

    def issue_widget(self, name: str) -> str | None:
        if self.scenario is None:
            return None
        try:
            return self.offer_display.widget_for(name, self.offer_context("controls", from_human=True))
        except Exception:  # noqa: BLE001
            return None

    def draft_input(self, name: str, value: Any) -> dict:
        """A custom control changed: an issue name sets that issue, any other
        name goes to :meth:`OfferDisplay.on_input`."""
        if self._resolve_issue(name) is not None:
            return self.set_draft({name: value})
        ctx = self.offer_context("controls", from_human=True, outcome=self.draft_outcome())
        updates = self._display_call("on_input", str(name), value, dict(self.draft), ctx)
        if not updates:
            self.push_draft()
            return {"ok": True, "applied": {}}
        return self.set_draft(dict(updates))

    def draft_action(self, action: str, payload: dict | None = None) -> dict:
        """A button of the custom controls was clicked (:meth:`OfferDisplay.on_action`)."""
        ctx = self.offer_context("controls", from_human=True, outcome=self.draft_outcome())
        updates = self._display_call("on_action", str(action), dict(payload or {}), dict(self.draft), ctx)
        if not updates:
            self.push_draft()
            return {"ok": True, "applied": {}}
        return self.set_draft(dict(updates))

    def push_draft(self, by_agent: bool = False) -> None:
        """Send the draft (and the custom controls drawn from it) to the browser."""
        self.emit({"type": "draft", "draft": self.draft, "utility": self.shown_utility(self.draft_outcome(), "human"),
                   "utility_parts": self.shown_utility_parts(self.draft_outcome()),
                   "controls": self.draft_controls(), "by_agent": by_agent})

    # ------------------------------------------------------------------ #
    # Tools                                                               #
    # ------------------------------------------------------------------ #
    def tool_state(self, tool) -> dict[str, Any]:
        return self._tool_states[id(tool)]

    def tool_by_id(self, tid: str):
        for t in self.tools:
            if self._tool_states[id(t)]["id"] == tid:
                return t
        return None

    def _add_tools(self, timing: str) -> None:
        if timing in self._added_timings:
            return
        self._added_timings.add(timing)
        new = self._build_tools(self, timing)
        with self.lock:
            present = {t.name.lower() for t in self.tools}
            new = [(spec, tool) for spec, tool in new if tool.name.lower() not in present]
            front: dict[str, float] = {}
            started: list = []
            for spec, tool in new:
                shift = 0 if spec.at_front else 1000
                # where the tool goes in each view (see hani2.tool_groups); the current view's applies now
                views = {v: dict(pane=p.get("pane", spec.pane), order=int(p.get("order", spec.order)) + shift,
                                 visible=bool(p.get("visible", True)))
                         for v, p in (spec.placement or {}).items()}
                here = views.get(self.layout.get("view") or "full") or dict(pane=spec.pane, order=spec.order + shift,
                                                                             visible=True)
                pane = here["pane"]
                self._tool_states[id(tool)] = dict(
                    id=uuid.uuid4().hex[:10],
                    pane=pane,
                    order=here["order"],
                    visible=here["visible"],
                    enabled=bool(tool.enabled),
                    # only a tool placed differently per view moves when the view changes
                    views=views if len({tuple(sorted(p.items())) for p in views.values()}) > 1 else None,
                    builtin=bool(spec.builtin),
                    starting=True,  # until its init has run (below): not rendered, not called from elsewhere
                )
                self.tools.append(tool)
                if isinstance(tool, tool_failure.FailedTool):  # its constructor raised (hani2.tools.registry)
                    self.tool_failed(tool, "create", failure=tool.failure)
                started.append(tool)
                # an at-front tool opens its pane; of several added together, the first by order
                if here["visible"] and ((spec.at_front and here["order"] < front.get(pane, float("inf")))
                                        or self.active_tabs.get(pane) is None):
                    self.active_tabs[pane] = tool.name
                    if spec.at_front:
                        front[pane] = here["order"]
        # tool code runs outside the session lock (see guard_tool). Tools from outside start at the same
        # time, so k hung inits cost one time limit, not k; HANI2's own tools start one after the other
        scenario = timing in ("load", "start", "end") and self.scenario is not None
        outside = [t for t in started if not self._inline_tool(t)]
        for t in started:
            if t not in outside:
                self._start_tool(t, scenario=scenario)
        self._run_parallel([lambda t=t: self._start_tool(t, scenario=scenario) for t in outside])
        self.push_state()

    def _start_tool(self, tool, *, scenario: bool, negotiation: bool = False) -> None:
        """``init`` of a new tool, then the hooks it has missed (the scenario, a running negotiation);
        the tool is never left ``starting``."""
        token = _STARTING.set(id(tool))
        try:
            for where, on, args in (("init", True, ()), ("scenario_loaded", scenario, (self.scenario,)),
                                    ("negotiation_started", negotiation, (self._human_nmi(),))):
                if on:
                    try:
                        self.guard_tool(tool, where, getattr(tool, where), self.ss, *args)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
        finally:
            _STARTING.reset(token)
            st = self._tool_states.get(id(tool))
            if st is not None:
                st.pop("starting", None)
        try:
            if not self._inline_tool(tool):
                self._refresh_predicates(tool)
            self._replay_missed(tool)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        tool.refresh()

    def _human_nmi(self):
        m = self.mechanism
        if m is None:
            return None
        try:
            return m.negotiators[self.human_index].nmi
        except Exception:  # noqa: BLE001
            return m.nmi

    def _replay_missed(self, tool) -> None:
        """Deliver again the ``scenario_loaded`` / ``negotiation_started`` a tool missed while it was
        hung or starting (they are not repeated by anyone else)."""
        st = self._tool_states.get(id(tool))
        if st is None or st.get("hung") or st.get("starting") or (st.get("failure") or {}).get("where") in tool_failure.START:
            return  # (a tool that gave up rendering still gets its hooks)
        missed = st.pop("missed", None) or set()
        if "scenario_loaded" in missed and self.scenario is not None:
            self.guard_tool(tool, "scenario_loaded", tool.scenario_loaded, self.ss, self.scenario)
        if "negotiation_started" in missed and self.phase == "running" and self.mechanism is not None:
            self.guard_tool(tool, "negotiation_started", tool.negotiation_started, self.ss, self._human_nmi())

    def _run_parallel(self, fns: list[Callable]) -> None:
        """Run ``fns`` at the same time, each in a daemon thread of its own (with this thread's
        context), and wait for all of them."""
        threads = []
        viewer, caps = getattr(_VIEWER, "who", None), getattr(_AGENT_CONTEXT, "caps", None)

        def in_context(fn: Callable) -> Callable:
            def run() -> None:
                _VIEWER.who, _AGENT_CONTEXT.caps = viewer, caps  # thread-locals do not follow on their own
                fn()
            return run

        for fn in fns:
            ctx = contextvars.copy_context()
            th = threading.Thread(target=ctx.run, args=(in_context(fn),), name="hani2-tool-start", daemon=True)
            th.start()
            threads.append(th)
        for th in threads:
            th.join()

    def _tools_hook(self, hook: str, *args) -> None:
        self._sync_opponent_estimate()
        nmi = None
        m = self.mechanism
        if m is not None:
            try:
                nmi = m.negotiators[self.human_index].nmi
            except Exception:
                nmi = m.nmi
        for t in list(self.tools):
            try:
                if hook == "scenario_loaded":
                    self.guard_tool(t, hook, t.scenario_loaded, self.ss, *args)
                elif hook in ("action_to_execute", "action_executed"):
                    self.guard_tool(t, hook, getattr(t, hook), self.ss, nmi, *args)
                elif hook == "draft_changed":
                    fn = getattr(t, "draft_changed", None)
                    if fn:
                        self.guard_tool(t, hook, fn, self.ss, *args)
                else:
                    self.guard_tool(t, hook, getattr(t, hook), self.ss, nmi)
            except Exception:
                traceback.print_exc()

    def tool_changed(self, tool) -> None:
        if self.hub is None or id(tool) not in self._tool_states:
            return
        self.hub.tool_changed(self.sid, self._tool_states[id(tool)]["id"])

    def shown_tool_names(self) -> set[str]:
        """Tools the browser can be showing: the active (or first) tab of each
        pane, the active tab of combined tab strips (``all``), an enlarged
        tool (``max``) and a tool open in a popup (``popup``). Other tools are rendered when their tab is opened."""
        # runs on the event loop: tool code is never asked here, only its last answers are read
        with self.lock:
            names: set[str] = set()
            visible = [t for t in self.tools
                       if self._tool_states[id(t)]["visible"] and self.tool_available(t, cached=True)]
            for pane in PANES:
                in_pane = sorted((t for t in visible if self._tool_states[id(t)]["pane"] == pane),
                                 key=lambda t: self._tool_states[id(t)]["order"])
                if not in_pane:
                    continue
                active = self.active_tabs.get(pane)
                names.add(active if any(t.name == active for t in in_pane) else in_pane[0].name)
            for key in ("all", "max", "popup"):
                if self.active_tabs.get(key):
                    names.add(str(self.active_tabs[key]))
            return names

    def tool_is_shown(self, tid: str) -> bool:
        t = self.tool_by_id(tid)
        return t is not None and t.name in self.shown_tool_names()

    @_in_own_study
    def render_tool(self, tid: str) -> dict[str, Any] | None:
        t = self.tool_by_id(tid)
        if t is None or not self.tool_available(t):
            return None
        st = self.tool_state(t)
        if st.get("starting"):  # its init is still running (the tool refreshes itself when it is done)
            return None
        if not st["enabled"] and not t.permanent and self.admin_prefs.get("allow_tool_switch", True):
            return {"id": tid, "view": None}
        if not self.isolates_tool(t):  # a built-in tool with tools.isolate_builtin off: as it always was
            return {"id": tid, "view": self.relabel(t.render())}
        if self.tool_unusable(t):  # failed to start, or an earlier render still has not returned
            t._dirty = False
            return {"id": tid, "view": self._failure_view(t, st)}
        view = self.guard_tool(t, "render", self._render_strict, t, default=_FAILED)
        if view is _FAILED:
            return {"id": tid, "view": self._failure_view(t, st)}
        f = st.get("failure")
        if f is not None:  # a hook, input or button failed: say so above the view
            view = tool_failure.failure_banner(t.name, f, self.is_admin) + list(view)
        return {"id": tid, "view": view}

    def _render_strict(self, t) -> list:
        """``t``'s view, relabelled, letting its errors through to :meth:`guard_tool`
        (:meth:`Tool.render` would turn them into an alert that shows the error to everyone)."""
        from hani2.tools.base import Tool

        if type(t).render is not Tool.render:  # the tool renders itself
            comps = list(t.render() or [])
        else:
            t._dirty = False
            with t.view_lock:
                comps = list(t.view() or [])
        return self.relabel(comps)

    # -- failing tools (hani2.tools.failure) ------------------------------- #
    def isolates_tool(self, tool) -> bool:
        """Whether ``tool``'s failures are caught and shown in its pane: always for
        external tools, for built-in ones when ``tools.isolate_builtin`` is on."""
        st = self._tool_states.get(id(tool))
        builtin = st.get("builtin") if st is not None and "builtin" in st else tool_failure.is_builtin(type(tool))
        return not builtin or self._tool_setting("isolate_builtin", tool_failure.isolate_builtin)

    def _tool_setting(self, key: str, read: Callable[[], Any]) -> Any:
        """A ``tools.*`` setting of this session's study, read at most every few seconds: it is
        needed for every tool call and render, and the layered settings are too slow to read that
        often (a changed setting applies within seconds)."""
        now = time.monotonic()
        cache = self.__dict__.setdefault("_tool_settings", {})
        hit = cache.get(key)
        if hit is None or now - hit[1] > 5.0:
            with projects.use_study(self.study_ref):
                hit = cache[key] = (read(), now)
        return hit[0]

    def guard_tool(self, tool, where: str, fn: Callable, *args, default: Any = None, reraise: bool = False,
                   timed: bool | None = None, **kw):
        """Call ``fn`` (a method of ``tool``) so that its failure cannot break the
        session: the error is recorded on the tool (shown in its pane, logged once)
        and ``default`` returned (``reraise`` raises it again after recording; a
        ``SystemExit`` or ``KeyboardInterrupt`` of the tool is raised as
        :class:`~hani2.tools.failure.ToolCallFailed`).
        Built-in tools with ``tools.isolate_builtin`` off are called unguarded. A tool
        that failed to start, is hung in an earlier call or is still starting is not called
        (``scenario_loaded`` and ``negotiation_started`` it misses are delivered again later).

        The call gets ``tools.render_timeout`` seconds (``tools.input_timeout`` for an input or a
        button; ``timed``: by default every call but ``render``, which :mod:`hani2.hub` times itself):
        past them it is abandoned, the tool is marked hung and skipped until that call returns, and
        ``default`` is returned.

        Tool code is never run with the session lock held: a call from a thread that holds it (the
        Assistant's actions run under it) is made by a thread of its own after the lock is free, and
        ``default`` is returned. HANI2's own tools are the exception and run where they are called."""
        if not self.isolates_tool(tool):
            return fn(*args, **kw)
        st = self._tool_states.get(id(tool))
        f = st.get("failure") if st is not None else None
        name = getattr(tool, "name", "the tool")
        skip = None
        if st is not None and st.get("hung"):  # (a hung init is also a failed start: it recovers)
            skip = "hung"
        elif st is not None and st.get("starting") and _STARTING.get() != id(tool):
            skip = "starting"
        elif f is not None and f["where"] in tool_failure.START:
            skip = "failed to start"
        elif st is not None and st.get("gave_up") and where in ("render", "describe"):
            skip = "gave up"
        if skip is not None:
            if skip in ("hung", "starting") and where in _REPLAYED:
                st.setdefault("missed", set()).add(where)
            if reraise:
                raise tool_failure.ToolUnavailable(f"{name} is not working right now")
            return default
        trusted = self._inline_tool(tool)
        if self.lock.held_by_me() and not trusted and not _IN_TIMED_CALL.get():
            self._defer_call(tool, where, fn, args, kw)
            return default
        limit = None
        if (where != "render") if timed is None else timed:
            # no time limit inside another limited call (it covers this one) or when HANI2's own tool is
            # called with the session lock held (it cannot be handed to another thread)
            if not _IN_TIMED_CALL.get() and not self.lock.held_by_me():
                limit = self._tool_setting("render_timeout", tool_failure.render_timeout)
                if where in ("on_input", "on_action"):
                    short = self._tool_setting("input_timeout", tool_failure.input_timeout)
                    if limit is not None and short is not None:  # no render limit means no limit at all
                        limit = min(limit, short)
        try:
            if limit is None:
                result = fn(*args, **kw)
            else:
                ok, result = self._call_limited(tool, where, limit, fn, args, kw)
                if not ok:  # timed out (already recorded)
                    if reraise:
                        raise tool_failure.ToolUnavailable(f"{name} took too long")
                    return default
                if where == "render" and st is not None:
                    st.pop("render_timeouts", None)
        except (Exception, SystemExit, KeyboardInterrupt) as e:  # noqa: BLE001 - a broken tool must not break the session
            if isinstance(e, tool_failure.ToolUnavailable):
                raise
            self.tool_failed(tool, where, e)
            if reraise:
                if isinstance(e, Exception):
                    raise
                raise tool_failure.ToolCallFailed(f"{type(e).__name__} raised by the tool") from e
            return default
        if f is not None and (f["where"] == where or (where == "render" and f["where"] in tool_failure.RENDER)):
            st.pop("failure", None)  # the call that failed works again
            if where not in tool_failure.RENDER:
                tool.refresh()
        return result

    def _defer_call(self, tool, where: str, fn: Callable, args: tuple, kw: dict) -> None:
        """Make a call of a tool from outside later, in a thread of its own, because the caller holds the
        session lock (calls of one tool stay in order)."""
        st = self._tool_states.get(id(tool))
        order = st.setdefault("defer_lock", threading.Lock()) if st is not None else threading.Lock()
        ctx = contextvars.copy_context()
        viewer, caps = getattr(_VIEWER, "who", None), getattr(_AGENT_CONTEXT, "caps", None)

        def run() -> None:
            _VIEWER.who, _AGENT_CONTEXT.caps = viewer, caps
            with order:
                try:
                    with rec.bind(self.sid), projects.use_study(self.study_ref):
                        self.guard_tool(tool, where, fn, *args, **kw)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

        threading.Thread(target=ctx.run, args=(run,), name="hani2-tool-deferred", daemon=True).start()

    def _call_limited(self, tool, where: str, limit: float, fn: Callable, args: tuple, kw: dict) -> tuple[bool, Any]:
        """``fn(*args, **kw)`` in a daemon thread of its own, waited for at most ``limit`` seconds.
        Returns ``(True, result)`` (an error is raised again here) or ``(False, None)``: the
        call timed out and was abandoned, the tool is marked hung (and failed) until it returns.
        Finishing and timing out are decided under one lock, so a call finishing at the limit
        is never left hanging, and a call that has not started when it times out never runs."""
        mu = threading.Lock()
        done = threading.Event()
        recorded = threading.Event()  # the timeout is on the tool: only then may a late return clear it
        box: dict[str, Any] = {"state": "running"}
        ctx = contextvars.copy_context()
        viewer, caps = getattr(_VIEWER, "who", None), getattr(_AGENT_CONTEXT, "caps", None)

        def run() -> Any:
            _IN_TIMED_CALL.set(True)
            _VIEWER.who, _AGENT_CONTEXT.caps = viewer, caps
            with rec.bind(self.sid), projects.use_study(self.study_ref):
                return fn(*args, **kw)

        def work() -> None:
            with mu:
                abandoned = box["state"] == "timed_out"
            if abandoned:  # the caller has given up before the call started: do not run it
                out: tuple[str, Any] = ("skipped", None)
            else:
                try:
                    out = ("ok", ctx.run(run))
                except BaseException as e:  # noqa: BLE001 - handed to the caller (or recorded when late)
                    out = ("err", e)
            with mu:
                late = box["state"] == "timed_out"
                if not late:
                    box.update(state="done", out=out)
            done.set()
            if late:
                recorded.wait(10)
                try:
                    self._late_return(tool, where, out)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

        threading.Thread(target=work, name="hani2-tool-call", daemon=True).start()
        done.wait(limit)
        with mu:
            if box["state"] == "running":
                box["state"] = "timed_out"
        if box["state"] == "timed_out":
            try:
                self._tool_timed_out(tool, where, limit)
            finally:
                recorded.set()
            return False, None
        kind, value = box["out"]
        if kind == "err":
            raise value
        return True, value

    def _hung_add(self, st: dict) -> None:
        with self._hung_lock:
            st["hung"] = st.get("hung", 0) + 1

    def _hung_done(self, st: dict) -> bool:
        """One abandoned call has returned; whether none is left (the tool may be called again)."""
        with self._hung_lock:
            n = st.get("hung", 0) - 1
            if n <= 0:
                st.pop("hung", None)
                return True
            st["hung"] = n
            return False

    def _tool_timed_out(self, tool, where: str, seconds: float) -> None:
        """A call of ``tool`` took longer than ``seconds``: mark it hung and failed."""
        st = self._tool_states.get(id(tool))
        if st is None:
            return
        self._hung_add(st)
        if where == "render":
            st["render_timeouts"] = st.get("render_timeouts", 0) + 1
            tool._dirty = False
            self.tool_failed(tool, "timeout", failure=tool_failure.make_failure(
                "timeout", error_type="TimeoutError", message=f"it took longer than {seconds:g} s to render"))
        else:
            self.tool_failed(tool, where, failure=tool_failure.make_failure(
                where, error_type="TimeoutError", message=f"it took longer than {seconds:g} s"))

    def _late_return(self, tool, where: str, out: tuple[str, Any]) -> None:
        """A call that was abandoned for taking too long has returned: the tool may be called again once
        every abandoned call has."""
        kind, value = out
        if where == "render":
            self.tool_render_returned_for(tool)
            return
        st = self._tool_states.get(id(tool))
        recovered = True
        if st is not None:
            recovered = self._hung_done(st)
            f = st.get("failure")
            if recovered and kind == "ok" and f is not None and f["where"] == where and f["error_type"] == "TimeoutError":
                st.pop("failure", None)
        if kind == "err" and isinstance(value, (Exception, SystemExit, KeyboardInterrupt)):
            self.tool_failed(tool, where, value)
        if recovered:
            self._replay_missed(tool)
        tool.refresh()

    def tool_failed(self, tool, where: str, exc: BaseException | None = None, *, failure: dict | None = None) -> None:
        """Record that ``tool`` failed in ``where`` (shown in its pane; logged and
        recorded as an ``error`` event once per kind of failure)."""
        f = failure or tool_failure.make_failure(where, exc)
        st = self._tool_states.get(id(tool))
        name = getattr(tool, "name", None) or type(tool).__name__
        seen = st.setdefault("failures_logged", set()) if st is not None else set()
        key = (f["where"], f["error_type"])
        if key not in seen:
            seen.add(key)
            print(f"[hani2] tool {name!r} failed in {f['where']}: {f['error_type']}: {f['message']}\n"
                  + (f.get("traceback") or ""), flush=True)
            try:
                ev.log_event(self.sid, ev.EventType.ERROR, user=self.user, component=name,
                             action=f"tool_failed:{f['where']}",
                             value={"error_type": f["error_type"], "message": f["message"],
                                    "builtin": bool(st.get("builtin")) if st is not None else None})
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        if st is None:
            return
        old = st.get("failure")
        if old is None or old["where"] not in tool_failure.START:  # a failed start stays the reason
            st["failure"] = f
        if f["where"] not in tool_failure.RENDER and f["where"] not in ("available", "private_now", "help_text"):
            tool.refresh()  # show it (a failed render already shows it, and must not loop; a failed question
            # about the tool is asked again by whoever needs the answer, and refreshing would ask it again)

    def tool_failure(self, tool) -> dict | None:
        """``tool``'s current failure (``{where, error_type, message, traceback, at}``) or ``None``."""
        st = self._tool_states.get(id(tool))
        return None if st is None else st.get("failure")

    def tool_unusable(self, tool) -> bool:
        """Whether ``tool`` must not be called now: it failed to start or is still starting, a call of it
        that took too long has not returned yet (it still holds the tool), or it gave up rendering."""
        if not self.isolates_tool(tool):
            return False
        st = self._tool_states.get(id(tool)) or {}
        f = st.get("failure")
        return (bool(st.get("hung")) or bool(st.get("gave_up")) or bool(st.get("starting"))
                or (f is not None and f["where"] in tool_failure.START))

    def tool_render_timeout(self, tid: str) -> float | None:
        """Seconds the hub waits for ``tid`` to render (``tools.render_timeout``), ``None``: no limit."""
        t = self.tool_by_id(tid)
        if t is None or not self.isolates_tool(t):
            return None
        return self._tool_setting("render_timeout", tool_failure.render_timeout)

    @_in_own_study
    def tool_render_timed_out(self, tid: str, seconds: float) -> dict[str, Any] | None:
        """A render of ``tid`` took longer than ``seconds``: mark the tool hung (not
        rendered again until that render returns) and return the failure view."""
        t = self.tool_by_id(tid)
        if t is None:
            return None
        st = self.tool_state(t)
        self._tool_timed_out(t, "render", seconds)
        return {"id": tid, "view": self._failure_view(t, st)}

    def tool_view_unsendable(self, tid: str, exc: BaseException) -> dict[str, Any] | None:
        """``tid``'s view could not be turned into JSON: a render failure of the tool."""
        t = self.tool_by_id(tid)
        if t is None or not self.isolates_tool(t):
            return None
        self.tool_failed(t, "render", exc)
        return {"id": tid, "view": self._failure_view(t, self.tool_state(t))}

    def tool_render_returned(self, tid: str) -> bool:
        """The render that took too long has returned. Returns whether the tool may be rendered
        again: not after :data:`~hani2.tools.failure.MAX_TIMEOUTS` timeouts in a row (the failure
        then stays until :meth:`retry_tool`)."""
        t = self.tool_by_id(tid)
        return t is None or self.tool_render_returned_for(t)

    def tool_render_returned_for(self, tool) -> bool:
        st = self._tool_states.get(id(tool))
        if st is None:
            return False
        if not self._hung_done(st):  # another abandoned call is still stuck in the tool
            return False
        if st.get("render_timeouts", 0) >= tool_failure.MAX_TIMEOUTS:
            st["gave_up"] = True
            # the late render may have succeeded and cleared the failure: it is still too slow
            n = st["render_timeouts"]
            st["failure"] = tool_failure.make_failure(
                "timeout", error_type="TimeoutError",
                message=f"it was too slow to render {n} times in a row, so it is not tried again until it is retried")
            tool._dirty = True
            tool.refresh()  # the pane shows that it gave up, with a button to try again
            return False
        self._replay_missed(tool)
        tool.refresh()
        return True

    def tool_render_in_time(self, tid: str) -> None:
        """A render of ``tid`` finished within its time limit: forget earlier timeouts."""
        t = self.tool_by_id(tid)
        st = self._tool_states.get(id(t)) if t is not None else None
        if st is not None and not st.get("hung") and not st.get("gave_up"):  # a skipped render proves nothing
            st.pop("render_timeouts", None)

    def retry_tool(self, tool) -> None:
        """Explicit retry (the participant opened the tool's tab): a tool given up for being
        too slow is rendered again."""
        st = self._tool_states.get(id(tool))
        if st is not None and st.pop("gave_up", None):
            st.pop("render_timeouts", None)
            if (st.get("failure") or {}).get("where") == "timeout":
                st.pop("failure", None)
            self._replay_missed(tool)
            tool.refresh()

    def _failure_view(self, tool, st: dict) -> list:
        """The pane of a tool that cannot be shown (with a button to retry one that gave up)."""
        return tool_failure.failure_view(tool.name, st.get("failure"), self.is_admin, retry=bool(st.get("gave_up")))

    def tool_error_text(self, e: BaseException | str, generic: str = "something went wrong.") -> str:
        """Text about a tool's error for a participant or the Assistant: the error for admins
        only, ``generic`` for everyone else."""
        return tool_failure.public_error(e, self.is_admin, generic)

    @_in_own_study
    def tool_input(self, tid: str, name: str, value: Any) -> None:
        t = self.tool_by_id(tid)
        if t is None:
            return
        try:
            self.guard_tool(t, "on_input", t.on_input, name, value)
        except Exception:
            traceback.print_exc()
        from hani2.tools.ufun_views import WEIGHTS_CHART_INPUT

        # the chart the human picked for the issue weights is kept with the event (a small, known value)
        ev.log_event(self.sid, ev.EventType.TOOL_INTERACTION, user=self.user, component=t.name, action=f"input:{name}",
                     value=value if name == WEIGHTS_CHART_INPUT and isinstance(value, str) else None)

    @_in_own_study
    def tool_action(self, tid: str, action: str, payload: dict[str, Any]) -> None:
        t = self.tool_by_id(tid)
        if t is None:
            return
        if action == tool_failure.RETRY_ACTION and self.isolates_tool(t):  # the failure view's own button
            self.retry_tool(t)
            return
        try:
            self.guard_tool(t, "on_action", t.on_action, action, payload or {}, reraise=True)
        except Exception as e:  # noqa: BLE001
            if not self.isolates_tool(t):  # a guarded failure is logged already
                traceback.print_exc()
            self.toast(f"{t.name}: {self.tool_error_text(e)}", "error")
        ev.log_event(self.sid, ev.EventType.TOOL_INTERACTION, user=self.user, component=t.name, action=action)

    # ------------------------------------------------------------------ #
    # Preferences                                                         #
    # ------------------------------------------------------------------ #
    def set_pref(self, key: str, value: Any) -> bool:
        key = PREF_ALIASES.get(key, key)
        if key == "assistant_presentation":
            pres = self.assistant_presentation()
            if not (pres["choice"] or self.is_admin) or value not in ("panel", "persona", "both"):
                return False
            # the Assistant's locks: picking a style must not hide or bring back the character
            shown, shows = pres["style"] != "panel", value != "panel"
            if shown and not shows and not pres["may_hide"] or not shown and shows and not self._may_show_persona():
                return False
        elif key == "persona_hidden":
            pres = self.assistant_presentation()
            if not isinstance(value, bool) or (value and not pres["may_hide"]) or (not value and pres["persona_hidden"]
                                                                                   and not pres["may_show"]):
                return False
        elif key in USER_PREFS and not self.may_adjust(key):
            return False
        elif key == "scenario_picture_style" and value not in (None, "small", "large", "watermark"):
            return False
        with self.lock:
            if key in USER_PREFS:
                self.prefs[key] = value
                if key == "assistant_presentation" and value != "panel":
                    self.prefs["persona_hidden"] = False  # picking the character shows it
            elif key in ADMIN_PREFS and self.is_admin:
                self.admin_prefs[key] = value
            else:
                return False
        if key in ("show_scenario_picture", "open_scenario_description", "scenario_picture_style"):
            from hani2.tools.builtin import ScenarioInfoTool

            for t in self.tools:
                if isinstance(t, ScenarioInfoTool):
                    t.refresh()
        self.push_state()
        return True

    # ------------------------------------------------------------------ #
    # Scenario loading                                                    #
    # ------------------------------------------------------------------ #
    @_in_own_study
    def load(self, scenario_type: str | None = None, name: str | None = None) -> None:
        """Load the next scenario (no negotiation is started)."""
        with self.lock, contextlib.ExitStack() as hold:
            if self.phase in ("running", "starting", "questionnaire"):
                return
            self._reset_choices_if_due()
            if self.study.finished():
                self.study.finish()  # the post-session questionnaire (if any), then the end page
                self.push_state()
                return
            if not self.can_choose_scenario():
                scenario_type = name = None
            user_pick = False
            if self.is_admin or not (scenario_type or name):
                pass
            else:
                from hani2 import choices

                pol = choices.configured_policy(self)["scenario"]
                if pol is not False:  # (the old allow_scenario_selection switch allows any type, unchecked)
                    allowed = choices.scenario_options(self, pol)
                    if scenario_type not in allowed or (name and name not in store.list_scenarios(scenario_type)):
                        self.toast("That scenario is not one you may choose.", "warning")
                        return
                    user_pick = True
            plan = self.study.plan_round(scenario_type, name)
            if user_pick:  # the human chose it (see hani2.choices); a study's own schedule may not take it
                plan["type"], plan["name"] = scenario_type, name
                plan["scenario_scheduling"] = "user"
            if self._out_of_assistants(plan):
                return
            idx = plan.get("index")
            if idx is None and self.ss.get("fixed_scenario_index") is not None:
                idx = int(self.ss["fixed_scenario_index"])  # simulated trials replay the same task
            if idx is None:
                idx = store.next_index(self.ss["user_path"])
            stype = plan.get("type") or store.pick_type(idx, bool(self.admin_prefs.get("predefined_order", True)),
                                                        self.admin_prefs.get("scenario_set"))
            self._leave_match()
            joined, hosting = None, False
            self._pair_ctx = None  # the cell-aware pairing of this round (see hani2.pairing)
            self._paired_assistant = None
            self.ss["pairing"] = ""
            decision, self._opponent_decision = getattr(self, "_opponent_decision", None), None
            if plan.get("partner") is not None and not matches.is_human(plan["partner"]) and self.people_only():
                plan.pop("partner")  # a study's own AI pick (schedule, practice) never plays a people-only group
            self._choice_kinds = None
            matches.LOBBY.watch_choice(self, False)
            if decision == "ai" and not self.people_only():
                self._plan_ai(plan)
            elif decision == "ai":
                decision = None
            if decision != "ai" and self._plans_human(plan):
                # a human opponent: join a participant waiting for one (and take their scenario). Who
                # has an Assistant decides who fits whom, so settle this round's Assistant first --
                # except in a Paired HI study, where every side has one and the joiner's Assistant is
                # chosen at pairing (late binding, see hani2.pairing)
                from hani2 import pairing

                eff = pairing.settings(self)
                pctx = pairing.context(self, plan, stype, eff) if eff is not None else None
                if pctx is not None and pctx["late"]:
                    if not pctx["remaining"]:  # every Assistant planned for this person was used
                        from hani2 import assignment

                        assignment.log_finished_early(
                            self, f"{self.user} has no Assistant left to play (used: "
                                  f"{', '.join(assignment.played_assistants(self)) or 'none'}; skipped: "
                                  f"{', '.join(assignment.skipped_assistants(self)) or 'none'}), so they "
                                  "finish early", {"study_mode": "paired"})
                        self._paired_exhausted = True
                        self.study.finish()
                        self.push_state()
                        return
                    has = True
                else:
                    self.refresh_assistant(plan)
                    has = self.support_agent is not None
                    if pctx is not None:
                        a = (self.assistant_choice.spec if self.assistant_choice is not None and has else None)
                        pctx["assistant"] = a or "none"
                        pctx["remaining"] = [pctx["assistant"]]
                self._pair_ctx = pctx
                want = plan.get("human_kinds") or matches.kinds(matches.wants_assistant(plan["partner"]))
                self._warn_unpairable(want, has)
                if decision is None and self.opponent_choice_enabled():
                    # the participant first chooses between a person and an AI: nobody is paired yet
                    self._choice_kinds = (want, has)
                    matches.LOBBY.watch_choice(self, True)
                else:
                    # one load at a time per match key, from looking for a partner to waiting: two
                    # participants loading together must not both end up waiting
                    hold.enter_context(matches.LOBBY.loading(self))
                    joined = matches.LOBBY.pair(self, want, has,
                                                select=pairing.selector(pctx) if pctx is not None else None)
                    hosting = joined is None
                    if pctx is not None and joined is not None:
                        mine = dict(joined.ctx.get(joined.index_of(self)) or pctx)
                        hctx = next((c for i, c in joined.ctx.items() if i != joined.index_of(self)), {})
                        mine["scenario"] = hctx.get("scenario") or joined.scenario_type
                        mine["scenario_type"] = joined.scenario_type
                        mine["remaining"] = [mine.get("assistant")] if mine.get("assistant") else mine.get("remaining")
                        self._pair_ctx = mine
                        with joined.lock:  # if the host leaves before the start, this seat hosts with it
                            if joined.index_of(self) is not None:
                                joined.ctx[joined.index_of(self)] = dict(mine)
                        if pctx["late"]:
                            self._paired_assistant = mine.get("assistant")
                        plan["scenario_scheduling"] = "host"  # the joiner plays the host's scenario
                    elif pctx is not None:
                        # the host commits one Assistant of its set and the scenario type now
                        types = [stype] if pctx["fixed_type"] else \
                            (list(store.scenario_order(self.admin_prefs.get("scenario_set"))) or [stype])
                        h, t = pairing.commit(pctx, types, stype)
                        if pctx["late"]:
                            pctx["assistant"] = h
                            self._paired_assistant = h
                        if t and t != stype:
                            stype = t
                            plan["type"] = t
                            plan["scenario_scheduling"] = "cells"  # the host's balanced pick
                        pctx["scenario_type"] = stype
            try:
                if joined is not None:
                    scenario, info, sdir = joined.scenario, dict(joined.info or {}), joined.sdir
                else:
                    scenario, info, sdir = store.load_scenario(
                        stype,
                        idx,
                        load_existing=bool(plan.get("load_existing", self.admin_prefs.get("load_existing", True))),
                        generate_on_failure=bool(self.admin_prefs.get("generate_on_failure", True)),
                        name=plan.get("name"),
                        strict=store.strict_scenarios(self.study_ref),  # a project/study setting, not an admin pref
                        simple_mode=store.simple_scenarios(self.study_ref,
                                                           self.admin_prefs.get("simple_scenarios", True)),
                        normalized=store.normalized_scenarios(self.study_ref,
                                                              self.admin_prefs.get("normalized_scenarios", True)),
                    )
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.toast(f"Could not load a scenario: {e}", "error")
                return
            if joined is None:  # the host of a match normalized the shared scenario already
                scenario = store.normalize_for_play(scenario, self.study_ref)
            self.round_plan = plan
            # a participant who joined plays the waiting participant's scenario (and its type)
            self.ss["scenario_type"] = (info.get("scenario_type") or stype) if joined is not None else stype
            self.refresh_assistant(plan)  # a schedule slot or a new ?group= may name another Assistant
            pctx = self._pair_ctx
            if pctx is not None and hosting:
                if pctx["cell_scenario"] == "name":
                    pctx["scenario"] = str(info.get("scenario_name") or getattr(scenario.outcome_space, "name", "")
                                           or stype).split("/")[-1]
                else:
                    pctx["scenario"] = self.ss["scenario_type"]
                if not pctx["late"]:
                    a = self.assistant_choice.spec if self.assistant_choice is not None and self.support_agent else None
                    pctx["assistant"] = a or "none"
                    pctx["remaining"] = [pctx["assistant"]]
            self._set_plan_position(pctx)
            self.ss["is_practice_round"] = bool(plan.get("practice", False))
            # the scenario's evaluation criteria are for evaluation only: keep them out of what the
            # opponent, the Assistant and the browser see (the recording stores them)
            criteria = (scenario.info or {}).get("evaluation")
            if criteria is not None:
                scenario.info = {k: v for k, v in (scenario.info or {}).items() if k != "evaluation"}
            if joined is not None:
                criteria = joined.evaluation  # the host already took them out of the shared scenario
            self.ss["scenario_evaluation"] = criteria
            self._opponent_estimate, self._opponent_estimate_by = None, None  # it was for the last scenario
            self.ss["scenario"] = scenario
            self.ss["scenario_info"] = info
            self.ss["scenario_dir"] = sdir
            if sdir and joined is None:
                # the scenario's statistics, cached next to it, in the background (hani2.scenario_stats)
                from hani2 import scenario_stats

                scenario_stats.request(folder=sdir, with_stats=False)
            self.ss["outcome_display"] = store.display_for(scenario, sdir)
            self.display_overrides = {}  # overrides name the previous scenario's issues
            if joined is not None:
                hi = int(joined.index_of(self))  # the side the waiting participant left free
            else:
                hi = store.assign_human(
                    scenario,
                    rule=str(self.admin_prefs.get("role_rule") or "auto"),
                    human_index=int(self.admin_prefs.get("human_index", 1)),
                    preferred_roles=list(self.admin_prefs.get("human_roles") or []),
                    counter=self.round_number,
                )
            self.ss["human_index"] = hi
            # a project's or study's forced value on disagreement: this participant's side only (an AI
            # opponent keeps the scenario's; in a match each participant forces their own side)
            rv = store.forced_reserved_value(self.study_ref)
            if "forced_reserved_value" in info:  # the host's, copied with the shared scenario
                info = {k: v for k, v in info.items() if k != "forced_reserved_value"}
                self.ss["scenario_info"] = info
            if store.force_reserved_value(scenario, rv, indices=(hi,)):
                info = {**info, "forced_reserved_value": rv}
                self.ss["scenario_info"] = info
            self.ss["human_ufun"] = scenario.ufuns[hi]
            self.ss["human_id"] = f"{scenario.ufuns[hi].name} (You)"
            self._build_information(scenario, hi, sdir, info)
            self.ss["mechanism"] = None
            self.ss["load_at_dt"] = datetime.now()
            self.ss["start_at_dt"] = None
            self.ss["negotiation_running"] = False
            self.ss["human_ended_negotiation"] = False
            self.ss["match_abandoned"] = ""
            self.ss["opponent_user"] = None
            for k in ("match_cell", "opponent_assistant", "opponent_assistant_entrant", "opponent_participant"):
                self.ss[k] = ""
            self.ss["cross_study"] = False
            self.ss["support_agent_used"] = False
            self.ss["autopilot_used"] = self.autopilot_active
            self.history = []
            self.highlights = []
            self.annotations = {}
            self.result = None
            self.notice = None
            self.questionnaire = None
            self.draft = {}
            self.draft_text = ""
            self._draft_edited = False
            self.human_last_offer = None
            self.human_action = SAOResponse(ResponseType.REJECT_OFFER, None)
            self.highlights = []
            self.annotations = {}
            self.agent_panels = []
            self.board = ""
            self.pins = []
            self.phase = "ready"
            if joined is not None:
                self.match = joined
                self.ss["match_id"] = joined.id
                self.ss["pairing"] = joined.pairing or ("code" if matches.match_key(self).startswith("code:") else "random")
            elif hosting:
                matches.LOBBY.host(self, hi, scenario, info, sdir, criteria, want, has)
                self.ss["match_id"] = self.match.id if self.match is not None else None
            else:
                self.ss["match_id"] = None
        if joined is not None:
            host = joined.other(self)
            if host is not None:
                host.submit(host._match_paired)
        self._update_choices()
        if self.recorder is not None:
            self.recorder.begin()
            self.recorder.scenario()
        self._add_tools("load")
        self._tools_hook("scenario_loaded", scenario)
        ev.log_event(self.sid, ev.EventType.SCENARIO_LOADED, user=self.user, scenario_id=str(info.get("scenario_name")),
                     value={"information": self.information.record()} if self.information.split else None)
        for w in self.information.warnings:
            if self.is_admin:
                self.toast(f"Information split: {w}", "warning")
        self.push_state()
        # a participant's first round opens the pre-questionnaire (if configured) before anything starts
        if not self.study.maybe_pre_questionnaire():
            self.study.after_load()

    # ------------------------------------------------------------------ #
    # The Assistant: which one, attribution                               #
    # ------------------------------------------------------------------ #
    def _out_of_assistants(self, plan: dict) -> bool:
        """Solo (and not-declared Paired) studies: the pool shrank during the study and this person
        has used every Assistant left in it, which the study does not repeat
        (``scheduling.assistant_repeats``): they finish early, with a ``finished_early`` event."""
        from hani2 import assignment, pairing
        from hani2.support_agent.settings import support_agent_enabled

        if self.study_ref is None or self.phase in ("running", "starting"):
            return False
        eff = pairing.settings(self)
        if eff is not None and eff.get("declared"):
            return False  # Paired: the remaining set decides (see the pairing below)
        st = self.assistant_settings
        if st is None or not (support_agent_enabled(st, is_admin=self.is_admin) or assignment.group_assistant(self)):
            return False
        reason = assignment.assistants_used_up(self, st, plan)
        if not reason:
            return False
        assignment.log_finished_early(self, reason, {"study_mode": "solo"})
        self._assistants_exhausted = True
        self.toast("You have used every Assistant this study has left for you: the study ends here.",
                   "info", duration=10000)
        self.study.finish()
        self.push_state()
        return True

    @_in_own_study
    def refresh_assistant(self, plan: dict | None = None) -> None:
        """Re-resolve the Assistant this session should run (the URL's group, a
        schedule slot, the pool) and swap it in when it changed (between negotiations only)."""
        from hani2 import assignment
        from hani2.support_agent.runtime import create_support_agent_for
        from hani2.support_agent.settings import support_agent_enabled

        if self.phase in ("running", "starting"):
            return
        settings = self.assistant_settings
        if settings is None or (not support_agent_enabled(settings, is_admin=self.is_admin)
                                and not assignment.group_assistant(self)):
            return
        try:
            choice = assignment.choose_assistant(self, settings, plan)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return
        self._check_confounded(choice, plan)
        cur = self.assistant_choice
        if cur is not None and choice.spec == cur.spec and choice.error == cur.error and \
                (self.support_agent is not None or self.assistant_error):
            cur.group, cur.source, cur.pool = choice.group, choice.source, choice.pool
            cur.scheduling = choice.scheduling  # e.g. external:repeat for the same Assistant again
            return
        self.support_agent = create_support_agent_for(self, choice=choice, settings=settings)
        if self.support_agent is not None and self.autopilot_active:
            try:  # the new Assistant drives the autopilot like the old one did
                from hani2.support_agent import autopilot as ap

                drv = ap.resolve_driver(self, ap.load_autopilot_settings())
                self.support_agent.set_autopilot(not ap.is_negotiator_driver(drv))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        ev.log_event(self.sid, ev.EventType.SUPPORT_AGENT, user=self.user, component="assistant",
                     action="assistant_changed", value=self.assistant_attribution())

    def _check_confounded(self, choice: Any, plan: dict | None) -> None:
        """Warn (once per session) when the Assistant and the opponent of every negotiation come
        from the same counterbalancing rule over pools of the same size and the human is not
        crossed (``scheduling.cross: none``): then each Assistant always meets the same opponent,
        and their effects cannot be told apart."""
        from hani2.scheduling import MISSING_SUFFIX

        if self.__dict__.get("_confound_warned") or choice is None or choice.scheduling not in ("latin_square", "cyclic"):
            return
        opp = str((plan or {}).get("opponent_scheduling") or "").removesuffix(MISSING_SUFFIX)
        if opp != choice.scheduling:
            return
        from hani2 import assignment

        if assignment.cross_rule(self) == "shift":  # crossed (scheduling.cross): not confounded
            return
        st = self.study
        pool = st.finalists() if callable(getattr(st, "finalists", None)) else list(self.opponent_pool())
        if len(pool) != len(choice.pool) or len(pool) < 2:
            return
        self._confound_warned = True
        msg = (f"the study schedules both Assistants and opponents with '{opp}' over pools of {len(pool)}: "
               "each Assistant always meets the same opponent, so their effects are confounded. Use "
               "scheduling.cross: shift, one opponent, or a different method for one of them")
        print(f"[hani2] WARNING: {msg}")
        try:
            ev.log_event(self.sid, ev.EventType.ERROR, user=self.user, component="scheduling",
                         action="scheduling_confounded", value={"error": msg})
        except Exception:  # pragma: no cover
            pass

    def ablation_condition(self) -> dict[str, Any]:
        """The experimental condition of this negotiation, as orthogonal axes (recorded in the
        recording's ``start`` record; see :mod:`hani2.evaluation.ablation`):

        * ``assistant`` — ``on`` (an Assistant runs), ``none`` (assigned the no-Assistant arm),
          ``off`` (switched off in the settings) or ``error`` (it failed to start);
        * ``oracle`` — the Assistant has the ``opponent_utility`` capability;
        * ``opponent_info_tools`` — the participant's tools (and so the Assistant through them) may
          show the opponent's utilities (admins, or env.json ``tools.show_opponent_utility``);
        * ``autopilot_driver`` — the driver autopilot would use now (``""`` when not allowed).
        """
        from hani2.assignment import is_no_assistant
        from hani2.config import get_env
        from hani2.support_agent import autopilot as ap
        from hani2.support_agent.capabilities import Capability

        c = self.__dict__.get("assistant_choice")
        sa = self.__dict__.get("support_agent")
        if c is not None and is_no_assistant(c.spec):
            assistant = "none"
        elif sa is not None:
            assistant = "on"
        else:
            assistant = "error" if self.__dict__.get("assistant_error") else "off"
        try:
            oracle = sa is not None and sa.capabilities.has(Capability.OPPONENT_UTILITY)
        except Exception:  # noqa: BLE001
            oracle = False
        try:
            s = ap.load_autopilot_settings()
            driver = (ap.resolve_driver(self, s) or "") if ap.autopilot_allowed(s) else ""
        except Exception:  # noqa: BLE001
            driver = ""
        return dict(assistant=assistant, oracle=bool(oracle),
                    opponent_info_tools=bool(self.is_admin or get_env("tools.show_opponent_utility", False)),
                    autopilot_driver=driver)

    def assistant_attribution(self) -> dict[str, Any]:
        """``assistant``, ``assistant_group``, ``assistant_class``, ``assistant_error`` (results rows,
        events, recordings)."""
        from hani2.hosting.protocol import is_remote_spec, recorded_spec

        c = self.assistant_choice
        sa = self.__dict__.get("support_agent")
        spec = (c.spec or "") if c is not None else ""
        return dict(
            assistant=recorded_spec(spec) if is_remote_spec(spec) else spec,  # a hosted one: its name, no address
            assistant_group=(c.group or "") if c is not None else "",
            assistant_source=c.source if c is not None else "",
            assistant_class=f"{type(sa).__module__}.{type(sa).__qualname__}" if sa is not None else "",
            assistant_error=self.__dict__.get("assistant_error") or "",
            assistant_scheduling=(c.scheduling or "") if c is not None else "",
        )

    def can_choose_scenario(self) -> bool:
        if self.is_admin:
            return True
        from hani2 import choices

        return choices.policy(self)["scenario"] is not False

    # ------------------------------------------------------------------ #
    # The human's own choices (see hani2.choices)                         #
    # ------------------------------------------------------------------ #
    def _update_choices(self) -> None:
        """Recompute what the browser offers the human to choose (after a load, a choice, an end)."""
        from hani2 import choices

        self._choices_state = None if self.is_admin else choices.client_state(self)

    def _reset_choices_if_due(self) -> None:
        """A choice holds for one negotiation: the first load after it ends goes back to HANI2's picks
        (not at the end itself, so a reload before the next load keeps that negotiation's Assistant)."""
        if self.__dict__.get("_choices_reset_due"):
            self._choices_reset_due = False
            self.chosen_opponent = None
            self.chosen_assistant = None

    @_in_own_study
    def choose(self, kind: str, value: Any) -> dict:
        """The human picks the ``opponent`` or the ``assistant`` of the next negotiation from the
        allowed set (``value`` empty: back to HANI2's own pick). Only between negotiations."""
        from hani2 import choices

        if kind not in ("opponent", "assistant"):
            return {"ok": False, "error": f"cannot choose {kind!r}"}
        if self.phase in ("running", "starting", "questionnaire", "finished"):
            return {"ok": False, "error": "You can choose only before a negotiation starts."}
        value = str(value).strip() if value not in (None, "") else None
        pol = choices.policy(self)[kind]
        self._reset_choices_if_due()  # a pick after a negotiation is for the next one
        if kind == "opponent":
            pick = None
            if value is not None:
                opts = choices.opponent_options(self, pol)
                pick = next((o for o in opts if choices.spec_key(o) == value), None)
                if pick is None:
                    return {"ok": False, "error": "That opponent is not one you may choose."}
            self.chosen_opponent = pick
            if pick is not None and self.match is not None:  # an AI opponent instead of a waiting room
                self._leave_match()
                self.ss["match_id"] = None
        else:
            if self.match is not None:  # the pairing depends on whether this side has an Assistant
                return {"ok": False, "error": "You cannot change the Assistant while paired with another participant."}
            if value is not None and value not in choices.assistant_options(self, pol):
                return {"ok": False, "error": "That Assistant is not one you may choose."}
            self.chosen_assistant = value
            self.refresh_assistant(getattr(self, "round_plan", None))
        ev.log_event(self.sid, ev.EventType.BUTTON_CLICKED, user=self.user, component="choices", action=f"choose_{kind}", value={"choice": value})
        self._update_choices()
        self.push_state()
        return {"ok": True}

    # ------------------------------------------------------------------ #
    # Opponents                                                           #
    # ------------------------------------------------------------------ #
    @_in_own_study
    def opponent_pool(self) -> list:
        """:meth:`_opponent_pool_raw`, checked against the study's declared mode when it comes from
        the page's group file (see :meth:`_mode_checked_pool`), and keeping only its human entries in
        a people-only group (``"ai_fallback": false``; see :meth:`_people_only_pool`)."""
        return self._people_only_pool(self._mode_checked_pool(self._opponent_pool_raw()))

    def _mode_checked_pool(self, pool: list) -> list:
        """A group file's pool (``?group=``) against the study's ``study_mode``, when the study sets
        one: a Paired study drops the file's AI entries, a Solo study refuses a file with a human entry
        and uses its own pool (see :func:`hani2.study_modes.filter_group_pool`). An admin's
        ``?opponents=`` is a test link and is never checked."""
        from hani2 import study_modes

        info = self.study_mode_info
        if info is None or not info.explicit or getattr(self, "_pool_source", "") != "group":
            return pool
        kept, warn = study_modes.filter_group_pool(info.mode, pool)
        if kept is None:
            kept = self._base_pool()
        if warn and not self.__dict__.get("_mode_pool_warned"):
            self._mode_pool_warned = True
            print(f"[hani2] WARNING: {warn}")
            try:
                ev.log_event(self.sid, ev.EventType.ERROR, user=self.user, component="matches",
                             action="study_mode_group", value={"error": warn, "study_mode": info.mode})
            except Exception:  # noqa: BLE001
                pass
        return kept

    def _opponent_pool_raw(self) -> list:
        """The opponents this session may face, first match wins: the page's
        ``?opponents=`` / ``?group=``, ``hani2 --opponents`` (``HANI2_OPPONENTS``),
        the admin session setting ``opponent_types`` (study.yaml / project.yaml
        ``opponents``), ``opponents`` in env.json, else the built-in default pool.
        Old names (``?agents=``, ``HANI2_AGENTS``, ``agents``) are still read.
        :attr:`opponent_group` names the group the pool came from (when it came from one)."""
        # ?opponents= is for admins (also an admin playing ?as_participant=1) and for sessions made in
        # code (hani2.testing); anyone may use ?group=
        admin = bool(self.is_admin or getattr(self, "admin_viewer", None) or self.trust_url_opponents)
        override = session_agent_override(self.query, allow_files=admin, allow_specs=admin)
        if override:
            q = self.query
            raw = (q.get("opponents") or q.get("agents")) if admin else None
            self.opponent_group = _group_name(raw) if raw else str(q.get("group") or "").strip().lstrip(":")
            #: where the pool came from: ``url`` (an admin's ?opponents=), ``group`` (?group=) or ``base``
            self._pool_source = "url" if raw else "group"
            return override
        self._pool_source = "base"
        return self._base_pool()

    def _base_pool(self) -> list:
        """The opponent pool without the page's own choice: ``hani2 --opponents``, the study's
        ``opponents``, env.json, else the built-in default pool."""
        cmdline = (os.environ.get("HANI2_OPPONENTS") or os.environ.get("HANI2_AGENTS") or "").strip()
        if cmdline:
            pool = expand_agents(cmdline)
            if pool:
                self.opponent_group = _group_name(cmdline)
                return pool
        pool = expand_agents(self.admin_prefs.get("opponent_types") or [])
        if pool:
            self.opponent_group = _group_name(self.admin_prefs.get("opponent_types"))
            return pool
        from hani2.hosting.registry import hosted_pool

        pool = hosted_pool("opponent", self.study_ref)  # the self-hosted mode (``hosted: {opponents: true}``)
        if pool:
            self.opponent_group = "hosted"
            return pool
        env = get_env("opponents", []) or get_env("agents", []) or []
        pool = expand_agents(env)
        self.opponent_group = _group_name(env) if pool else ""
        return pool or list(DEFAULT_POOL)

    partner_pool = opponent_pool  # old name

    def _people_only_pool(self, pool: list) -> list:
        """The pool of a ``?group=`` page: with ``"ai_fallback": false`` in its group file only the
        human entries stay (AI entries are dropped, whether the file or the study lists them). A pool
        with no human entry stays as it is, and the switch does nothing (a warning says so)."""
        from hani2 import assignment

        try:
            strict = assignment.group_people_only(self)
        except Exception:  # noqa: BLE001
            strict = False
        if not strict:
            return pool
        people = [x for x in pool if matches.is_human(x)]
        dropped = [x for x in pool if not matches.is_human(x)]
        warn = None
        if not people:
            warn = ("the page's group file says ai_fallback: false but the opponent pool has no human "
                    "entry: the switch is ignored and its AI opponents play")
        elif dropped:
            warn = (f"the page's group file says ai_fallback: false: the AI entries "
                    f"{', '.join(map(str, dropped))} are dropped from the pool (people only)")
        if warn and not self.__dict__.get("_people_only_warned"):
            self._people_only_warned = True
            print(f"[hani2] WARNING: {warn}")
            try:
                ev.log_event(self.sid, ev.EventType.ERROR, user=self.user, component="matches",
                             action="people_only_group", value={"error": warn})
            except Exception:  # noqa: BLE001
                pass
        return people or pool

    def people_only(self) -> bool:
        """This session's round comes from a group file with ``"ai_fallback": false`` (and human
        entries): never an AI opponent — no wait-time fallback, no "Play an AI opponent" button,
        no person / AI choice screen, no AI pick; the server refuses any request for one."""
        from hani2 import assignment

        try:
            if not assignment.group_people_only(self):
                return False
        except Exception:  # noqa: BLE001
            return False
        return any(matches.is_human(x) for x in self.opponent_pool())

    #: whether ``?opponents=`` in :attr:`query` is honoured for a non-admin (set for sessions made in code)
    trust_url_opponents = False

    def choose_partner(self) -> str:
        plan = getattr(self, "round_plan", {}) or {}
        if self.chosen_opponent is not None and not self._group_fixes_opponents():  # the human's own pick wins over the schedule
            self.opponent_group = ""
            return self.chosen_opponent
        if plan.get("partner"):
            if plan.get("opponent_group") is not None:
                self.opponent_group = plan["opponent_group"]
            return plan["partner"]
        if self.admin_mode and self.next_opponent:
            self.opponent_group = ""
            return self.next_opponent
        return random.choice(self.opponent_pool())

    # ------------------------------------------------------------------ #
    # Starting a negotiation                                              #
    # ------------------------------------------------------------------ #
    @_in_own_study
    def start(self) -> None:
        with self.lock:
            if self.phase != "ready" or self.scenario is None:
                return
            if self.opponent_choice_pending:
                self.toast("Choose first: play a person or an AI opponent.", "info")
                return
            self.phase = "starting"
            self.thinking = True
            match = self.match
        self.push_state()
        if match is not None:
            # a human opponent: the negotiation begins once both sides are ready
            if not match.seat_ready(self):
                with self.lock:
                    if self.phase == "starting" and self.match is match and not match.began:
                        self.thinking = False
                self.push_state()
            return
        self._start_with_agent()

    def _start_with_agent(self) -> None:
        if self.people_only():
            # a people-only invitation never plays an AI: back to the waiting room instead
            print(f"[hani2] WARNING: {self.user}: an AI opponent was about to start in a people-only group "
                  f"({self.opponent_group!r}); waiting for a person instead")
            with self.lock:
                self.phase = "ready"
                self.thinking = False
                self._choice_kinds = None
                self.round_plan = {k: v for k, v in (getattr(self, "round_plan", {}) or {}).items()
                                   if k not in ("partner", "human_kinds")}
            self.toast("This game is with another person only: waiting for someone to join.", "info")
            self.load()
            return
        try:
            self._make_mechanism()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            with self.lock:
                self.phase = "ready"
                self.thinking = False
            self.toast(f"Could not start the negotiation: {e}", "error")
            self.push_state()
            return
        self._start_running()

    def _start_running(self) -> None:
        """The mechanism exists (an AI opponent's, or a match's): the negotiation runs."""
        if self.closed:
            return
        appearance = self.appearance()  # the look this negotiation was announced with
        with self.lock:
            self.round_number += 1
            self.ss["appearance"] = appearance
            self.phase = "running"
            self.ss["negotiation_running"] = True
            self.ss["start_at_dt"] = datetime.now()
            tl = self.mechanism.nmi.time_limit if self.mechanism else None
            self.deadline = (time.time() + float(tl)) if tl and tl != float("inf") else None
            if self.match is None:  # a match keeps its own start (_make_match_mechanism)
                # negmas starts its clock at the first step, which may come much later (a slow start,
                # or a participant who moves first and waits): the limit runs from here instead, as
                # the participant's countdown does (set back after each step: before the first one, negmas
                # would time out a negotiation that never started, which is never ``done``)
                self._clock_start_ns = time.perf_counter_ns() if self.deadline is not None else None
        self._mark_paired_used()
        if self.match is not None:
            self._start_past_negotiations(None)  # a person: the run-time opponent cannot play them
        if self.recorder is not None:
            self.recorder.start()
        self._add_tools("start")
        self._reveal_own_preferences()
        self._pin_briefings()
        self._tools_hook("negotiation_started")
        ev.log_event(self.sid, ev.EventType.SCENARIO_STARTED, user=self.user, scenario_id=self._scenario_name(),
                     value={"partner": self.ss.get("last_partner_type"), "opponent_group": self.ss.get("opponent_group", ""),
                            "opponent_scheduling": self.ss.get("opponent_scheduling", ""),
                            "scenario_scheduling": self.ss.get("scenario_scheduling", ""),
                            **({"appearance": appearance} if appearance else {}),
                            **(self.ss.get("assistant_attribution") or {}),
                            **self._paired_columns()})
        self._schedule_timeout()
        self._agent_event("negotiation_started")
        self.push_state()
        if self.match is not None:
            self._match_turn()
            return
        self._step_to_human(wait=30.0)  # a step of the previous round may still be finishing

    # ------------------------------------------------------------------ #
    # Human opponents (see hani2.matches)                                 #
    # ------------------------------------------------------------------ #
    @property
    def opponent_is_human(self) -> bool:
        return self.match is not None

    @property
    def waiting_for_opponent(self) -> bool:
        """Waiting for another participant to join, or to press Start."""
        m = self.match
        return m is not None and not m.began and self.phase in ("ready", "starting")

    def _opponent_kind(self) -> str:
        """``agent``, ``human`` (another participant alone) or ``human+assistant``."""
        m = self.match
        if m is None:
            return "agent"
        i = m.index_of(self)
        if i is None:
            return matches.HUMAN
        o = 1 - i
        if o in m.has:
            return matches.HUMAN_ASSISTED if m.has[o] else matches.HUMAN
        # before pairing: what this side asked for
        return matches.HUMAN_ASSISTED if m.wants.get(i) == frozenset({True}) else matches.HUMAN

    def _opponent_choice_state(self) -> dict[str, Any] | None:
        ck = self.__dict__.get("_choice_kinds")
        if ck is None or not self.opponent_choice_pending:
            return None
        try:
            n = matches.LOBBY.n_fitting(self, ck[0], ck[1])
        except Exception:  # noqa: BLE001
            n = 0
        return {"people_waiting": n}

    def _can_play_ai_instead(self) -> bool:
        m = self.match
        if m is None or m.paired or m.began or self.phase not in ("ready", "starting") or self.people_only():
            return False
        from hani2 import pairing

        if pairing.fallback(self) in ("wait", "end"):
            return False
        return self.opponent_choice_enabled() or self._pref_on("human_opponent_fallback", True)

    def _plans_human(self, plan: dict) -> bool:
        """Whether the coming round's opponent is another participant. When the pool contains
        ``human``, the opponent is drawn now (into ``plan``) so the session can be paired as it loads.
        With ``human_opponents_first`` every round looks for a person first, of any human kind the
        pool lists (``plan["human_kinds"]``); the pool's AI opponents are the fallback."""
        if self.chosen_opponent is not None and not self._group_fixes_opponents():
            return matches.is_human(self.chosen_opponent)  # the human's own pick (hani2.choices offers no human entries)
        if self.admin_mode and self.next_opponent and plan.get("partner") is None:
            return matches.is_human(self.next_opponent)
        if self.human_opponents_first():
            pool = self.opponent_pool()
            found = matches.kinds_of(pool)
            if found:
                plan["partner"] = matches.HUMAN_ASSISTED if found == {True} else matches.HUMAN
                plan["human_kinds"] = found
                plan.setdefault("opponent_group", self.opponent_group)
                return True
        if plan.get("partner") is not None:
            return matches.is_human(plan["partner"])
        pool = self.opponent_pool()
        if not any(matches.is_human(x) for x in pool):
            return False
        plan["partner"] = random.choice(pool)
        plan.setdefault("opponent_group", self.opponent_group)
        return matches.is_human(plan["partner"])

    def _group_fixes_opponents(self) -> bool:
        """The page's group file names the opponents (an invitation to play its agent): no other pick."""
        from hani2 import assignment

        return not (self.is_admin and (self.query or {}).get("opponents")) and bool(assignment.group_agents(self))

    def _pref_on(self, key: str, default: bool = False) -> bool:
        v = self.admin_prefs.get(key, default)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    def human_opponents_first(self) -> bool:
        """``human_opponents_first`` (a study / admin setting): look for a person first in every round."""
        return self._pref_on("human_opponents_first")

    def opponent_choice_enabled(self) -> bool:
        """Whether the participant chooses between a person and an AI before pairing:
        ``human_opponent_choice`` (a study / admin setting) or ``?opponent_choice=1`` on the page;
        never in a people-only group (``"ai_fallback": false``)."""
        if self.people_only():
            return False
        q = (self.query or {}).get("opponent_choice")
        if isinstance(q, (list, tuple)):
            q = q[0] if q else None
        return self._pref_on("human_opponent_choice") or str(q or "").strip().lower() in ("1", "true", "yes", "on")

    def _plan_ai(self, plan: dict) -> None:
        """This round's opponent is an AI from the rest of the pool."""
        from hani2 import pairing

        plan["partner"] = pairing.fallback_partner(self)
        plan.pop("human_kinds", None)

    @property
    def opponent_choice_pending(self) -> bool:
        return self.__dict__.get("_choice_kinds") is not None and self.phase in ("ready", "questionnaire")

    def choose_opponent_kind(self, kind: str) -> dict:
        """The participant's choice before pairing (``person`` or ``ai``), or, while waiting for a
        person, ``ai``: an AI opponent now."""
        kind = str(kind or "").strip().lower()
        if kind not in ("person", "ai"):
            return {"ok": False, "error": "choose 'person' or 'ai'"}
        if kind == "ai" and self.people_only():
            return {"ok": False, "error": "This game is with another person only: please wait for them to join."}
        if kind == "ai" and self.match is not None:
            from hani2 import pairing

            if pairing.fallback(self) in ("wait", "end"):
                return {"ok": False, "error": "This study pairs you with another person only: please wait for them to join."}
        with self.lock:
            m = self.match
            waiting = m is not None and not m.paired and not m.began and self.phase in ("ready", "starting")
            pending = self.opponent_choice_pending
            if not (pending or (kind == "ai" and waiting)):
                return {"ok": False, "error": "There is nothing to choose now."}
            starting = self.phase == "starting"
        ev.log_event(self.sid, ev.EventType.BUTTON_CLICKED, user=self.user, component="opponent_choice",
                     action=f"play_{kind}", value=None)
        if kind == "person":
            self._opponent_decision = "person"
            self.load()
            return {"ok": True}
        with self.lock:
            if waiting:
                self._leave_match()
                self.ss["match_id"] = None
                self.ss["pairing"] = "fallback"  # waited for a person, plays an AI instead
            self._choice_kinds = None
            matches.LOBBY.watch_choice(self, False)
            plan = dict(getattr(self, "round_plan", {}) or {})
            self._plan_ai(plan)
            self.round_plan = plan
        if starting:
            self._start_with_agent()
        else:
            self.push_state()
        return {"ok": True}

    def _warn_unpairable(self, want: Any, has: bool) -> None:
        """A side that wants the same kind of opponent as it is (``human`` with an Assistant, or
        ``human+assistant`` without one) can only meet another study's participants: say so once."""
        if has in matches.kinds(want) or getattr(self, "_warned_unpairable", False):
            return
        self._warned_unpairable = True
        need = "with" if True in matches.kinds(want) else "without"
        msg = (f"{self.user} has {'an' if has else 'no'} Assistant and wants a human opponent {need} one: "
               f"only participants of another study in this project (or with the same ?match= code) fit; "
               f"otherwise the fallback applies after human_opponent_wait seconds")
        print(f"[hani2] WARNING: {msg}")
        try:
            ev.log_event(self.sid, ev.EventType.ERROR, user=self.user, component="matches",
                         action="unpairable_alone", value={"error": msg})
        except Exception:  # noqa: BLE001
            pass

    # -- Paired studies (see hani2.pairing) ------------------------------------
    def _set_plan_position(self, pctx: dict | None) -> None:
        """``assistant_position`` (the Assistant's position in the person's plan: in a Paired study
        how many Assistants they used before, else the counted negotiation) and ``plan_size`` (K),
        for the row; empty outside a study and for admins and guests."""
        from hani2 import assignment

        info = self.study_mode_info
        self.ss["study_mode"] = info.mode if info is not None else ""
        self.ss["assistant_position"] = ""
        self.ss["plan_size"] = ""
        try:  # the HAN year of the AI agents a group file names by class path (group key han_year)
            g0 = assignment.group_file(self)
            ok = g0 is not None and not g0.error
            self.ss["group_han_year"] = getattr(g0, "han_year", None) if ok else None
            self.ss["group_agents"] = list(g0.members) if ok else []
        except Exception:  # noqa: BLE001
            self.ss["group_han_year"], self.ss["group_agents"] = None, []
        if self.study_ref is None or not assignment.counts_as_human(self):
            return
        try:
            self.ss["plan_size"] = assignment._plan_size(self)
            if pctx is not None and pctx.get("late"):
                self.ss["assistant_position"] = int(pctx.get("position") or 0)
            else:
                self.ss["assistant_position"] = assignment._assistant_slot(self)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        try:
            g = assignment.group_file(self)
            entrant = getattr(g, "entrant", None) if g is not None and not g.error else None
            own = getattr(g, "own", None) if g is not None and not g.error else None
        except Exception:  # noqa: BLE001
            entrant = own = None
        self.ss["assistant_entrant"] = str(entrant or "")
        self.ss["own_assistant"] = "" if own is None else bool(own)

    def _paired_columns(self) -> dict[str, Any]:
        """The Paired result columns of this negotiation (as :func:`hani2.results.save_result` writes
        them), for the ``scenario_started`` event."""
        from hani2.results import paired_columns

        return paired_columns(self.ss)

    def _mark_paired_used(self) -> None:
        """A negotiation in a Paired study started: its Assistant is now used by this person (even
        if the match is abandoned later; an AI fallback counts too)."""
        pctx = self.__dict__.get("_pair_ctx")
        if pctx is None:
            return
        from hani2 import assignment

        c = self.assistant_choice
        spec = c.spec if c is not None and self.support_agent is not None else None
        if not spec:
            return
        m = self.match
        mid = m.id if m is not None else f"fallback:{getattr(self.mechanism, 'id', '') or uuid.uuid4().hex[:8]}"
        try:
            assignment.mark_used(self, spec, mid)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _cell_row_written(self, summary: dict) -> None:
        """This side's row of a match was written: fill the match's cell once both rows are clean,
        release it when this one is not (abandoned, erred)."""
        m = self.match
        if m is None or m.cell_ref is None:
            return
        from hani2 import assignment

        ok = not self.ss.get("match_abandoned") and summary.get("status") != "erred"
        try:
            assignment.cell_row_written(m.cell_ref, m.id, int(self.ss.get("human_index") or 0), ok)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _paired_end(self, match) -> None:
        """``pairing.fallback: end``: nobody could be paired with this person's Assistant. It is
        skipped (not used) and the next one is tried; with nothing left (or nothing else to try:
        one Assistant for every match, no Assistant), the person finishes early."""
        from hani2 import assignment

        pctx = self.__dict__.get("_pair_ctx") or {}
        if self.phase == "questionnaire":
            # still answering the consent form or pre-questionnaire: wait until they are done
            matches.LOBBY.requeue(match)
            return
        with self.lock:
            self.match = None
            self.ss["match_id"] = None
            if self.phase == "starting":
                self.phase, self.thinking = "ready", False
        a = pctx.get("assistant")
        if pctx.get("late") and a:
            assignment.skip_assistant(self, str(a))
            self.toast("Nobody could be paired with you right now: you move on to the next negotiation.",
                       "info", duration=10000)
            self.load()
            return
        self._paired_exhausted = True
        self.toast("Nobody could be paired with you right now: the study ends here.", "info", duration=10000)
        with self.lock:
            self.study.finish()
        self.push_state()

    def _leave_match(self) -> None:
        m, self.match = self.match, None
        if m is not None:
            self._left_match_id = m.id
            m.leave(self)

    def _match_paired(self) -> None:
        if self.closed or self.match is None:
            return
        self.toast("Another participant joined: you will negotiate with them.", "success")
        self.push_state()

    def _match_partner_left(self, began: bool) -> None:
        if self.closed or self.match is None:
            return
        if not began:
            self.toast("The other participant left before the negotiation started. Waiting for someone else…",
                       "warning")
            self.push_state()
            return
        m = self.mechanism
        if m is None or m.state.done:
            return
        self.toast("The other participant left the negotiation.", "warning")
        if not self.is_my_turn():
            self._step_absent_seat()

    def _match_kicked(self, match, index: int, want: bool, has: bool) -> None:
        """The other participant pressed Start and this one did not in time (or its page was
        closed): wait for someone else with the same scenario and side."""
        if self.closed or self.match is not match:
            return
        with self.lock:
            self.match = None
            if self.phase == "starting":
                self.phase, self.thinking = "ready", False
            if self.phase in ("ready", "questionnaire") and self.scenario is not None:
                matches.LOBBY.host(self, index, self.scenario, dict(self.ss.get("scenario_info") or {}),
                                   self.ss.get("scenario_dir"), self.ss.get("scenario_evaluation"), want, has)
                self.ss["match_id"] = self.match.id if self.match is not None else None
        self.toast("The other participant could not wait: you will be paired with someone else.", "warning")
        self.push_state()

    def _no_human_opponent(self, match) -> None:
        """Nobody joined in time: an AI opponent from the rest of the pool (unless the admin
        setting ``human_opponent_fallback`` is off, or the page's group file says
        ``"ai_fallback": false``: then keep waiting)."""
        if self.closed or self.match is not match or match.paired or match.began:
            return
        from hani2 import pairing

        fb = pairing.fallback(self)
        if fb == "wait" or not self.admin_prefs.get("human_opponent_fallback", True) or self.people_only():
            matches.LOBBY.requeue(match)
            return
        if not matches.LOBBY.claim(match):
            return  # someone joined just now
        if fb == "end":
            self._paired_end(match)
            return
        partner = pairing.fallback_partner(self)
        with self.lock:
            self.match = None
            self.ss["match_id"] = None
            self.ss["pairing"] = "fallback"
            self.round_plan = dict(getattr(self, "round_plan", {}) or {}, partner=partner)
            starting = self.phase == "starting"
        self.toast("No other participant is available right now: you will negotiate with an AI opponent.",
                   "info", duration=10000)
        if starting:
            self._start_with_agent()
        else:
            self.push_state()

    def _make_match_mechanism(self, match) -> SAOMechanism:
        """Build the shared mechanism of ``match`` (called on its host, with both seats ready)."""
        from hani2.support_agent import autopilot as ap

        scenario = match.scenario
        seats = dict(match.seats)
        negotiators: list = [None, None]
        drivers = {}
        for i, s in seats.items():
            with projects.use_study(s.study_ref):
                driver = ap.make_negotiator_driver(s)
            drivers[i] = driver
            est = s._opponent_estimate
            hid = str(s.ss.get("human_id") or f"{scenario.ufuns[i].name} (You)")
            if i == 1 and hid == str(seats[0].ss.get("human_id")):
                hid = f"{scenario.ufuns[i].name} (You 2)"  # two sides with the same role name
                s.ss["human_id"] = hid
            negotiators[i] = HumanPlaceholder(name=hid, id=hid, session=s, driver=driver,
                                              private_info={"opponent_ufun": est} if est is not None else None)
        scenario.mechanism_params = dict(scenario.mechanism_params or {}) | self._mechanism_params()
        m = scenario.make_session(negotiators=negotiators)
        # negmas starts its clock at the first step, and nobody steps here until a side acts: the
        # clock is set back to this moment after each step (see _rewind_clock), so the time limit
        # runs from the start, as the participants' countdown does
        match.start_ns = time.perf_counter_ns()
        for i, s in seats.items():
            with s.lock:
                s._trace_seen = 0
                s.ss["mechanism"] = m
                s.ss["human_ufun"] = scenario.ufuns[i]
                s.ss["autopilot_driver"] = drivers[i]
                s.ss["match_id"] = match.id
                other = seats[1 - i]
                s.ss["last_partner_type"] = matches.HUMAN_ASSISTED if match.has.get(1 - i) else matches.HUMAN
                s.ss["opponent_user"] = other.user
                s.ss["opponent_group"] = s.opponent_group
                with projects.use_study(s.study_ref):
                    s.ss["assistant_attribution"] = s.assistant_attribution()
                plan = getattr(s, "round_plan", {}) or {}
                s.ss["opponent_scheduling"] = str(plan.get("opponent_scheduling") or "")
                s.ss["scenario_scheduling"] = str(plan.get("scenario_scheduling") or "")
        self._match_columns(match, seats)
        return m

    @staticmethod
    def _match_columns(match, seats: dict) -> None:
        """Both seats' Paired columns: the match cell, the other side's Assistant, entrant and
        participant index, how the match was formed and whether it crosses two studies."""
        from hani2 import assignment

        specs: dict[int, str] = {}
        for i, s in seats.items():
            c = s.assistant_choice
            specs[i] = (c.spec or "") if c is not None and s.__dict__.get("support_agent") is not None else ""
        key = match.cell
        if not key:
            hctx = match.ctx.get(next(iter(seats))) or {}
            scen = hctx.get("scenario") or match.scenario_type or str((match.info or {}).get("scenario_type") or "")
            key = assignment.cell_key(scen, specs.get(0) or "none", specs.get(1) or "none")
        index: dict[int, Any] = {}
        for i, s in seats.items():
            try:
                with projects.use_study(s.study_ref):
                    pi = assignment.participant_index(s) if s.study_ref is not None else None
            except Exception:  # noqa: BLE001
                pi = None
            index[i] = "" if pi is None else pi
        for i, s in seats.items():
            o = seats[1 - i]
            with s.lock:
                s.ss["match_cell"] = key
                s.ss["opponent_assistant"] = specs.get(1 - i) or "none"
                s.ss["opponent_assistant_entrant"] = str(o.ss.get("assistant_entrant") or "")
                s.ss["opponent_participant"] = index[1 - i]
                s.ss["cross_study"] = str(s.study_ref or "") != str(o.study_ref or "")
                if not s.ss.get("pairing"):
                    s.ss["pairing"] = match.pairing or ("code" if str(match.key).startswith("code:") else "random")

    def _rewind_own_clock(self, m) -> None:
        """Against an AI opponent: keep the mechanism's clock on the participant's countdown (negmas
        restarts it during the first step)."""
        self._set_clock_back(self._clock_start_ns, m)

    @classmethod
    def _rewind_clock(cls, match, m) -> None:
        cls._set_clock_back(getattr(match, "start_ns", None), m)

    @staticmethod
    def _set_clock_back(start: int | None, m) -> None:
        cur = getattr(m, "_start_time", None)
        if start is not None and cur is not None and cur > start:
            m._start_time = start

    def _match_failed(self, error: str) -> None:
        with self.lock:
            if self.phase == "starting":
                self.phase = "ready"
            self.thinking = False
        self.toast(f"Could not start the negotiation: {error}", "error")
        self.push_state()

    def _match_turn(self) -> None:
        """The shared mechanism moved (or the negotiation started): show it, and take the turn
        when it is ours."""
        if self.closed:
            return
        m = self.mechanism
        if m is None or self.match is None:
            return
        with self.lock:
            self._record_new_trace()
            self.thinking = False
        if m.state.done:
            self._finish()
            return
        if self.is_my_turn():
            self._on_human_turn()
        else:
            self.push_state()

    def _step_absent_seat(self) -> None:
        """Step the seat of a participant who left (it ends the negotiation)."""
        match = self.match
        m = self.mechanism
        if match is None or m is None:
            return
        with match.step_lock:
            while not m.state.done and m.next_negotitor_ids()[0] not in match.seat_ids():
                with rec.llm_role("opponent"):
                    m.step()
                self._rewind_clock(match, m)
        absent = match.other(self)
        if absent is not None and not absent.closed:
            absent.submit(absent._match_turn)  # its page shows the end (and its row is saved)
        self._match_turn()

    def _pin_briefings(self) -> None:
        """Pin the participant's private briefings above the negotiation (see hani2.information)."""
        st = self.information
        if st.human_only_issues or st.human_only_actions:
            self.pin(f"Only you can {st.decisions_text()} here. Your Assistant can suggest, "
                     "but the decision is yours.", position="top", level="info", pin_id="briefing-control",
                     source="briefing")
        for b in st.briefings_for("human"):
            if b.get("pin"):
                try:
                    self.pin(f"**Your private briefing.** {b['text']}", position="top", level="warning",
                             pin_id=f"briefing-{b['id']}", source="briefing")
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

    def _reveal_own_preferences(self) -> None:
        """When a negotiation starts the participant must see their own
        preferences: bring the Preferences tool to the front of its pane, make
        sure that pane is not collapsed, and tell the browser to reveal it
        (open the tool tray on tablets, switch to Tools on phones; in the
        focus view, open it in the popup and stay in the focus view)."""
        from hani2.tools.builtin import PreferencesTool

        tool = next((t for t in self.tools if isinstance(t, PreferencesTool)), None)
        if tool is None:
            tool = next((t for t in self.tools if t.name == "Preferences"), None)
        if tool is None:
            return
        with self.lock:
            st = self.tool_state(tool)
            st["visible"] = True
            if not st["enabled"]:
                st["enabled"] = True
                tool.enabled = True
            self.active_tabs[st["pane"]] = tool.name
            self.active_tabs["all"] = tool.name
            region = "side" if st["pane"] == "side" else "tools"
            collapsed = [c for c in (self.layout.get("collapsed") or []) if c != region]
            self.layout["collapsed"] = collapsed
            # the focus view stays the focus view: the preferences open in the popup over it
            popup = self.layout.get("view") == "focus"
            if popup:
                self.active_tabs["popup"] = tool.name
            self._reveal_seq = getattr(self, "_reveal_seq", 0) + 1
            self.reveal = {"tool": tool.name, "pane": st["pane"], "seq": self._reveal_seq, "popup": popup}
        try:
            tool.refresh()
        except Exception:
            traceback.print_exc()

    def _scenario_name(self) -> str:
        s = self.scenario
        return str(s.outcome_space.name) if s is not None else ""

    def _make_mechanism(self) -> None:
        scenario = self.scenario
        plan = getattr(self, "round_plan", {}) or {}
        hi = self.human_index
        partner = self.choose_partner()
        self.ss["last_partner_type"] = partner if isinstance(partner, str) else getattr(partner, "__name__", str(partner))
        self.ss["opponent_group"] = self.opponent_group
        self.ss["assistant_attribution"] = self.assistant_attribution()
        # the scheduling methods that chose this negotiation's opponent and scenario type ("" when
        # HANI2 did not schedule it: outside a study, admins, guests, test links, an admin's choice)
        self.ss["opponent_scheduling"] = ("user" if self.chosen_opponent is not None else
                                          str(plan.get("opponent_scheduling") or "") if plan.get("partner") else "")
        self.ss["scenario_scheduling"] = str(plan.get("scenario_scheduling") or "")
        if matches.is_human(partner):  # an admin's pick after loading, or the pool changed: nobody to pair with
            partner = matches.fallback_opponent(self.opponent_pool())
            self.ss["last_partner_type"] = partner if isinstance(partner, str) else getattr(partner, "__name__", str(partner))
            self.toast("No other participant is waiting for this scenario: you will negotiate with an AI opponent.",
                       "info")
        scenario.mechanism_params = dict(scenario.mechanism_params or {}) | self._mechanism_params()
        human_name = f"{scenario.ufuns[hi].name} (You)"
        agent_name = f"{scenario.ufuns[1 - hi].name} (AI)"
        agent = make_agent(
            partner,
            {"name": agent_name, "id": agent_name},
            practice=bool(self.ss.get("is_practice_round")),
            verbose=os.environ.get("HANI2_VERBOSE") == "1",
            models=self.models,
        )
        self.ss.pop("hosted_opponent", None)
        if getattr(agent, "is_remote", False):  # a self-hosted opponent: record its name, never its address
            from hani2.hosting.protocol import recorded_spec

            self.ss["last_partner_type"] = recorded_spec(partner)
            agent.attach(self)
        self.ss["opponent_user"] = None
        self._finish_make_mechanism(scenario, hi, agent, human_name)
        self._start_past_negotiations(partner)

    def _start_past_negotiations(self, partner: Any) -> None:
        """Play this round's run-time past negotiations in the background (see :mod:`hani2.past_runtime`)."""
        try:
            from hani2 import past_runtime

            past_runtime.start(self, partner)
        except Exception:  # noqa: BLE001 - never stop a round for this
            traceback.print_exc()

    def _mechanism_params(self) -> dict[str, Any]:
        """The negotiation's mechanism parameters (admin settings and the round's time limit)."""
        p = self.admin_prefs
        plan = getattr(self, "round_plan", {}) or {}
        time_limit = plan.get("time_limit", p.get("time_limit"))
        mech_params = dict(
            n_steps=p.get("n_steps") or None,
            time_limit=float(time_limit) if time_limit else None,
            pend=float(p.get("pend") or 0),
            pend_per_second=float(p.get("pend_per_second") or 0),
            step_time_limit=p.get("step_time_limit") or None,
            negotiator_time_limit=p.get("negotiator_time_limit") or None,
            hidden_time_limit=float("inf"),
            ignore_negotiator_exceptions=True,
            one_offer_per_step=True,
            sync_calls=True,
            end_on_no_response=bool(p.get("end_on_no_response", False)),
        )
        if p.get("allow_text_only_offers", True):
            mech_params["allow_none_with_data"] = True
        return mech_params

    def _finish_make_mechanism(self, scenario, hi: int, agent, human_name: str) -> None:
        from hani2.support_agent import autopilot as ap

        driver = ap.make_negotiator_driver(self)
        est = self._opponent_estimate
        human = HumanPlaceholder(name=human_name, id=human_name, session=self, driver=driver,
                                 private_info={"opponent_ufun": est} if est is not None else None)
        negotiators = [None, None]
        negotiators[hi] = human
        negotiators[1 - hi] = agent
        m = scenario.make_session(negotiators=negotiators)
        self._trace_seen = 0
        self.ss["mechanism"] = m
        self.ss["human_id"] = human.id
        self.ss["human_ufun"] = scenario.ufuns[hi]
        self.ss["autopilot_driver"] = driver
        try:
            from hani2 import llm_logging

            if llm_logging.enabled():
                llm_logging.install()
                llm_logging.attach_mechanism(m, self.ss["user_path"] / "llm_logs" / f"{m.id}.jsonl")
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------------ #
    # Stepping                                                            #
    # ------------------------------------------------------------------ #
    def is_my_turn(self) -> bool:
        m = self.mechanism
        if m is None or m.state.done or self.phase != "running":
            return False
        try:
            return m.next_negotitor_ids()[0] == self.ss.get("human_id")
        except Exception:
            return False

    def _record_new_trace(self) -> None:
        m = self.mechanism
        if m is None:
            return
        trace = m.full_trace
        human_id = self.ss.get("human_id")
        new = trace[self._trace_seen :]
        self._trace_seen = len(trace)
        for row in new:
            t, rel, step, neg, offer, responses, state, text, data = (list(row) + [None] * 9)[:9]
            by_human = str(neg) == str(human_id)
            if by_human and not self.prefs.get("show_human_offers", True):
                continue
            if not by_human and not self.admin_prefs.get("allow_text_agent", True):
                text = None
            extra = {}
            if isinstance(data, dict):
                extra = {k: ui.jsonable(v) for k, v in data.items() if k not in ("text",)}
            util = self.utility(offer)
            self.history.append(
                dict(
                    id=len(self.history),
                    kind="offer",
                    by="human" if by_human else "agent",
                    name=str(neg),
                    offer=self.outcome_to_dict(offer),
                    offer_str=self.relabel_text(self.outcome_str(offer, by_human)) if offer is not None else None,
                    view=self.offer_view("history", offer, by_human),
                    text=self._shown_text(text, data, by_human),
                    data=extra or None,
                    utility=util,
                    utility_parts=self.utility_parts(offer),
                    below_reserved=(util is not None and util < self.reserved_value()),
                    step=int(step) if step is not None else None,
                    relative_time=float(rel) if rel is not None else None,
                    time=time.time(),
                )
            )
        if new:
            self.emit({"type": "history", "items": self._shown_history()})

    def reserved_value(self) -> float:
        try:
            return float(getattr(self.human_ufun, "reserved_value", 0.0) or 0.0)
        except Exception:
            return 0.0

    def partner_offer(self) -> Outcome | None:
        m = self.mechanism
        if m is None:
            return None
        st = m.state
        if st.current_offer is None:
            return None
        if str(st.current_proposer) == str(self.ss.get("human_id")):
            return None
        return st.current_offer

    def partner_data(self) -> dict | None:
        m = self.mechanism
        if m is None or self.partner_offer() is None:
            return None
        return getattr(m.state, "current_data", None)

    def act(self, response: SAOResponse, on_accepted: Callable[[], None] | None = None) -> bool:
        """Queue the human's response and advance in the background.

        ``on_accepted`` runs under the lock only once the action is taken, so a refused
        action (not the human's turn, double click) changes and logs nothing."""
        with self.lock:
            accepted = self.is_my_turn() and not self.thinking
            if accepted:
                if on_accepted is not None:
                    on_accepted()
                self.thinking = True
                self.highlights = []
                self._pending_actor = self._actor()
        self.push_state()  # also when refused: the page acted on a turn that is not open, so show it the real one
        if not accepted:
            return False
        self.submit(self._advance, response)
        return True

    def _advance(self, response: SAOResponse) -> None:
        if self.match is not None:
            self._advance_match(response)
            return
        with self.step_lock:  # wait for it: the action was accepted, so it must never be dropped
            m = self.mechanism
            if m is None or m.state.done:
                return
            self.human_action = response
            with rec.llm_role("opponent"):
                m.step()
            self._rewind_own_clock(m)
            with self.lock:
                self._record_new_trace()
            self._tools_hook("action_executed", response)
        # finish (or continue) outside the step lock, so a new round can start right away
        if m.state.done:
            self._finish()
            return
        self._step_to_human()

    def _advance_match(self, response: SAOResponse) -> None:
        """Our action against a human opponent: step the shared mechanism once (our seat), then
        wake the other side. Only the side whose turn it is ever steps."""
        match = self.match
        m = self.mechanism
        if match is None or m is None:
            return
        with match.step_lock:
            if m.state.done or m.next_negotitor_ids()[0] != self.ss.get("human_id"):
                with self.lock:
                    self.thinking = False
                self.push_state()
                return
            self.human_action = response
            m.step()
            self._rewind_clock(match, m)
            with self.lock:
                self._record_new_trace()
        self._tools_hook("action_executed", response)
        if m.state.done:
            self._finish()
        else:
            with self.lock:
                self.thinking = False
            self.push_state()
        match.after_step(self)

    def _step_to_human(self, wait: float | None = None) -> None:
        """Step the opponent until it is the human's turn. ``wait`` seconds to
        wait for a step in progress (``None``: skip if one is running)."""
        if not (self.step_lock.acquire(timeout=wait) if wait else self.step_lock.acquire(blocking=False)):
            return
        try:
            m = self.mechanism
            if m is None:
                return
            with self.lock:
                self.thinking = True
            self.push_state()
            human_id = self.ss.get("human_id")
            while not m.state.done and m.next_negotitor_ids()[0] != human_id:
                with rec.llm_role("opponent"):
                    m.step()
                self._rewind_own_clock(m)
                with self.lock:
                    self._record_new_trace()
            with self.lock:
                if not m.state.done:
                    # fill the counter-offer fields before the turn is visible as ours
                    self._init_draft()
                # the turn opens in _on_human_turn, once the step lock is free: an action taken
                # before that would meet the lock, or be reopened under the participant
                self.thinking = not m.state.done
        finally:
            self.step_lock.release()
        if m.state.done:
            self._finish()
            return
        self._on_human_turn()

    def _on_human_turn(self) -> None:
        with self.lock:
            self._init_draft()
        try:
            start = None
            if self._wants_starting_offer():
                with self.lock:
                    self.thinking = True  # the participant acts once the starting offer is in place
                start = self._assistant_starting_offer()
            if self.recorder is not None:
                self.recorder.turn()
            if start is not None:
                self._apply_starting_offer(start)
        finally:
            with self.lock:
                self.thinking = False  # however the Assistant fared, the turn opens
        self._tools_hook("action_requested")
        self.push_state()
        self._agent_event("action_requested")
        if self.autopilot_active and self.ss.get("autopilot_driver") is not None:
            from hani2.support_agent import autopilot as ap

            delay = float(ap.load_autopilot_settings().get("step_delay", 0.0) or 0.0)

            def _go():
                if delay > 0:
                    time.sleep(delay)
                if self.autopilot_active and self.is_my_turn():
                    self.act(SAOResponse(ResponseType.REJECT_OFFER, None))

            self.submit(_go)

    def _wants_starting_offer(self) -> bool:
        """Whether the Assistant is asked for the starting offer of the participant's turn."""
        sa = self.support_agent
        if sa is None or self.autopilot_active:
            return False
        try:
            return bool(sa.answers_starting_offer())
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return False

    def _assistant_starting_offer(self):
        """With the ``starting_offer`` ability: the Assistant's ``on_turn`` reply for this turn (what the
        action panel starts with), waited for up to ``starting_offer_wait`` seconds before the turn is
        shown; ``None``: the action panel starts as usual (:meth:`_init_draft`)."""
        sa = self.support_agent
        if sa is None:
            return None
        try:
            wait = float((getattr(self, "assistant_settings", None) or {}).get("starting_offer_wait", 5.0) or 0.0)
            reply = sa.start_turn(wait)
        except Exception:  # noqa: BLE001 - the Assistant failing never holds up the turn
            traceback.print_exc()
            return None
        return reply if reply is not None and (reply.offer or reply.message is not None) else None

    def _apply_starting_offer(self, reply) -> None:
        """Fill the action panel with the Assistant's starting ``offer`` and ``message`` (each needs its
        ability; invalid values and issues only the participant may set keep their usual start). What
        the participant changed since they last sent an offer is kept: the Assistant does not overwrite it."""
        sa = self.support_agent
        if sa is None or self._draft_edited:
            return
        try:
            with rec.acting("agent"):
                if reply.offer:
                    sa.set_offer(reply.offer)
                if reply.message is not None:
                    sa.set_message(reply.message)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _init_draft(self) -> None:
        """Initial values of the counter-offer fields: last human offer, else the
        human's best outcome."""
        if self.draft and all(i.name in self.draft for i in self.issues):
            return
        outcome = None
        if self.admin_prefs.get("init_with_last", True) and self.human_last_offer is not None:
            outcome = self.human_last_offer
        elif self.admin_prefs.get("init_with_best", True) and self.human_ufun is not None \
                and self.information.human_sees_totals:
            try:
                outcome = self.human_ufun.best()
            except Exception:
                outcome = None
        if outcome is None and self.scenario is not None:
            outcome = tuple(
                (i.min_value if hasattr(i, "min_value") and _issue_kind(i) in ("int", "float") else list(i.all)[0])
                for i in self.issues
            )
        self.draft = self.outcome_to_dict(outcome) or {}

    # ------------------------------------------------------------------ #
    # Human actions                                                       #
    # ------------------------------------------------------------------ #
    def draft_outcome(self) -> Outcome | None:
        if not self.issues:
            return None
        try:
            return tuple(self._coerce(i, self.draft.get(i.name)) for i in self.issues)
        except Exception:
            return None

    def _coerce(self, issue, value):
        kind = _issue_kind(issue)
        if value is None:
            return None
        if self.labels and isinstance(value, str):
            from hani2.naming import unlabel_value

            value = unlabel_value(value, self.labels)
        try:
            if kind == "int":
                return int(round(float(value)))
            if kind == "float":
                return float(value)
            if kind == "number":
                for v in issue.all:
                    if float(v) == float(value):
                        return v
                return value
            for v in issue.all:
                if str(v) == str(value):
                    return v
        except (TypeError, ValueError, OverflowError):
            return value
        return value

    @_in_own_study
    def set_draft(self, values: dict[str, Any], *, by_agent: bool = False) -> dict:
        if (refused := self._agent_gate("fill_offer")) is not None:
            return refused
        applied, missing, kept = {}, [], []
        agent = self._actor() == "agent"
        with self.lock:
            for key, value in (values or {}).items():
                issue = self._resolve_issue(key)
                if issue is None:
                    missing.append(key)
                    continue
                if agent and self.information.human_only_issue(issue.name):
                    kept.append(issue.name)  # only the participant may set it (hani2.information)
                    continue
                v = self._coerce(issue, value)
                try:
                    valid = bool(issue.is_valid(v))
                except Exception:
                    valid = False
                if not valid:
                    missing.append(f"{key} (invalid value {value!r})")
                    continue
                self.draft[issue.name] = ui.jsonable(v)
                applied[issue.name] = ui.jsonable(v)
            if applied and self._actor() == "human":
                self._draft_edited = True
        util = self.utility(self.draft_outcome())
        self.emit({"type": "draft", "draft": self.draft, "utility": util if self.sees_totals("human") else None,
                   "utility_parts": self.shown_utility_parts(self.draft_outcome()),
                   "controls": self.draft_controls(),
                   "by_agent": by_agent})
        if self.recorder is not None and applied:
            # by_agent means "filled in from outside the editor" (a tool or the assistant);
            # who actually did it is the acting thread's actor
            self.recorder.draft(self.draft, self._actor(), util, via="tool" if by_agent else "editor")
        self._tools_hook("draft_changed", dict(self.draft))
        sa = self.support_agent
        if sa is not None and not by_agent:
            try:
                sa.on_draft_changed(dict(self.draft))
            except Exception:
                traceback.print_exc()
        out = {"ok": not missing, "applied": applied, "unrecognised": missing}
        if kept:
            out["human_only"] = kept
            out["note"] = (f"only the participant may set {', '.join(kept)}; suggest a value to them instead "
                           "(their current values were kept)")
        return out

    def set_draft_text(self, text: str, *, by_agent: bool = False) -> dict:
        if (refused := self._agent_gate("fill_text")) is not None:
            return refused
        if not self.admin_prefs.get("allow_text_human", True):
            return {"ok": False, "error": "no message field (text is disabled)"}
        with self.lock:
            changed = self.draft_text != (text or "")
            self.draft_text = text or ""
            if changed and self._actor() == "human":
                self._draft_edited = True
        if by_agent:
            self.emit({"type": "draft_text", "text": self.draft_text})
        if self.recorder is not None and changed and (by_agent or self._actor() != "human"):
            self.recorder.draft(self.draft, self._actor(), None, text=self.draft_text,
                                via="tool" if by_agent else "editor")
        return {"ok": True}

    def _resolve_issue(self, key: str):
        k = str(key)
        for pred in (
            lambda i: i.name == k,
            lambda i: i.name.lower() == k.lower(),
            lambda i: k.lower() in i.name.lower() or i.name.lower() in k.lower(),
        ):
            for i in self.issues:
                if pred(i):
                    return i
        return None

    @_in_own_study
    def accept(self) -> bool:
        if self._agent_gate("accept") is not None:
            return False
        offer = self.partner_offer()
        if offer is None:
            return False
        def logged():
            ev.log_event(self.sid, ev.EventType.OFFER_ACCEPTED, user=self.user, scenario_id=self._scenario_name(),
                         utility_value=self.utility(offer), round_number=self.mechanism.state.step if self.mechanism else None)

        return self.act(SAOResponse(ResponseType.ACCEPT_OFFER, offer), logged)

    @_in_own_study
    def end(self) -> bool:
        if self._agent_gate("end") is not None:
            return False
        def ended():
            self.ss["human_ended_negotiation"] = True
            ev.log_event(self.sid, ev.EventType.NEGOTIATION_ENDED, user=self.user, action="end_by_human")

        return self.act(SAOResponse(ResponseType.END_NEGOTIATION, None), ended)

    @_in_own_study
    def send_counter(self, text: str | None = None, offer: dict | None = None, text_only: bool | None = None) -> dict:
        """Send the counter-offer (the draft offer plus the message)."""
        if (refused := self._agent_gate("submit_counter")) is not None:
            return refused
        if offer:
            self.set_draft(offer)
        if text is not None:
            self.set_draft_text(text)
        p = self.admin_prefs
        # the study's setting decides for participants; only an admin may switch it per message
        text_only = bool(p.get("text_only_mode")) if text_only is None or not self.is_admin else bool(text_only)
        msg = (self.draft_text or "").strip() if p.get("allow_text_human", True) else ""
        extract = p.get("auto_extract") and not text_only and msg
        generate = p.get("auto_generate") and not text_only and not msg
        if extract or generate:
            # the model may take seconds: call it without the lock (the interface stays responsive)
            # and use the result only if the turn, offer and message are still the ones it was made for
            state = lambda: (self.round_number, self._trace_seen, dict(self.draft), self.draft_text)  # noqa: E731
            with self.lock:
                before = state()
            extracted = None
            if extract:
                extracted, _ = self._llm_offer_from_message(msg)
            if generate:
                msg = self._llm_generate_text() or ""
            with self.lock:
                if state() != before:
                    return {"ok": False, "error": "The offer or message changed while it was being prepared. "
                                                  "Check it and send again."}
                if extracted is not None:
                    self.set_draft(self.outcome_to_dict(extracted) or {})
                return self._send_prepared(msg, text_only)
        return self._send_prepared(msg, text_only)

    def _send_prepared(self, msg: str, text_only: bool) -> dict:
        p = self.admin_prefs
        if text_only and not msg:
            return {"ok": False, "error": "Write a message to send in text-only mode."}
        if text_only:
            data = {"text": msg} if msg else None
            outcome = None
        else:
            outcome = self.draft_outcome()
            if outcome is None or any(v is None for v in outcome):
                return {"ok": False, "error": "Fill every issue before sending."}
            try:
                valid = bool(self.scenario.outcome_space.is_valid(outcome))
            except Exception:
                valid = False
            if not valid:
                return {"ok": False, "error": "This offer is not valid in this scenario. Check every issue."}
            data = {"text": msg} if p.get("allow_text_human", True) else None
        def sent():
            self.human_last_offer = outcome if outcome is not None else self.human_last_offer
            self.draft_text = ""
            self._draft_edited = False
            ev.log_event(self.sid, ev.EventType.COUNTER_OFFER, user=self.user, scenario_id=self._scenario_name(),
                         value={"offer": self.outcome_to_dict(outcome), "text": msg}, utility_value=self.utility(outcome))

        ok = self.act(SAOResponse(ResponseType.REJECT_OFFER, outcome, data), sent)
        return {"ok": ok} if ok else {"ok": False, "error": "It is not your turn."}

    def llm_assistant(self, feature: str):
        """The Assistant that answers the interface's AI ``feature`` (``write_message`` or
        ``offer_from_message``) now, else ``None`` (the interface asks its own model): it is on and
        allowed (:meth:`~hani2.support_agent.runtime.SupportAgent.answers_llm_feature`), and the
        request does not come from the Assistant itself or the autopilot (it would wait on itself)."""
        from hani2.support_agent.tools import in_assistant_call

        sa = getattr(self, "support_agent", None)
        if sa is None or self._actor() != "human" or getattr(sa, "autopilot", False) or in_assistant_call():
            return None
        answers = getattr(sa, "answers_llm_feature", None)
        try:
            return sa if answers is not None and answers(feature) else None
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return None

    def _llm_write_message(self) -> tuple[str | None, str | None]:
        """A message for the counter-offer: ``(text, error)``, from the Assistant when it answers,
        else from the interface's own model."""
        sa = self.llm_assistant("write_message")
        if sa is not None:
            try:
                r = sa.write_message(self.outcome_to_dict(self.draft_outcome()))
            except Exception:  # noqa: BLE001 - a broken Assistant must not break sending
                traceback.print_exc()
                r = None
            if isinstance(r, dict):
                return (str(r["text"]) if r.get("text") else None), (str(r["error"]) if r.get("error") else None)
        try:
            from hani2.llm_service import generate_text_from_outcome

            res = generate_text_from_outcome(self.draft_outcome(), self.issues, context=self.llm_context())
            if res.error:
                from hani2.connections import llm_error

                return None, llm_error(res.error, admin=self.is_admin)
            return res.text or None, None
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return None, str(e)

    def _llm_generate_text(self) -> str | None:
        return self._llm_write_message()[0]

    def _llm_offer_from_message(self, text: str) -> tuple[Any, str | None]:
        """The offer (an outcome tuple, or ``None``) in ``text`` and an error: from the Assistant
        when it answers, else from the interface's own model."""
        sa = self.llm_assistant("offer_from_message")
        if sa is not None:
            try:
                r = sa.offer_from_message(text)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                r = None
            if isinstance(r, dict):
                if r.get("error"):
                    return None, str(r["error"])
                out = r.get("outcome")
                if out is None:
                    return None, None
                o = self.offer_outcome(out) if isinstance(out, dict) else None
                return (o, None) if o is not None else (None, "The Assistant read an invalid offer.")
        try:
            from hani2.llm_service import extract_outcome_from_text

            res = extract_outcome_from_text(text, self.issues, context=self.llm_context())
            if res.error:
                from hani2.connections import llm_error

                return None, llm_error(res.error, admin=self.is_admin)
            return res.outcome, None
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return None, str(e)

    def llm_context(self, audience: str = "human"):
        """What the interface's language-model prompts know of the negotiation, for ``audience``
        (``human``, or ``assistant`` for the Assistant's own prompts): the utility function only when
        that audience may see what deals are worth."""
        from hani2.llm_service import NegotiationContext

        hist = [
            {"role": "You" if h["by"] == "human" else "Opponent", "text": h.get("text") or "", "outcome": str(h.get("offer") or "")}
            for h in self.history[-10:]
        ]
        return NegotiationContext(
            issues=self.issues,
            outcome_space=self.scenario.outcome_space if self.scenario else None,
            ufun=self.human_ufun if self.sees_totals("assistant" if audience == "assistant" else "human") else None,
            history=hist or None,
            current_offer=self.partner_offer(),
            models=self.models,
        )

    def extract_offer_from_text(self) -> dict:
        outcome, error = self._llm_offer_from_message(self.draft_text or "")
        if error:
            return {"ok": False, "error": error}
        if outcome is None:
            return {"ok": False, "error": "No offer found in the message."}
        return self.set_draft(self.outcome_to_dict(outcome) or {})

    def generate_text(self) -> dict:
        txt, error = self._llm_write_message()
        if not txt:
            return {"ok": False, "error": error or "Could not generate text (is the LLM configured?)"}
        self.set_draft_text(txt, by_agent=True)
        return {"ok": True, "text": txt}

    # ------------------------------------------------------------------ #
    # Timeout                                                             #
    # ------------------------------------------------------------------ #
    def _schedule_timeout(self, after: float | None = None) -> None:
        """Arm the time-limit timer: just past the deadline, or in ``after`` seconds."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.deadline is None or self.closed:
            return
        delay = after if after is not None else max(0.0, self.deadline - time.time()) + 0.25
        self._timer = threading.Timer(delay, self.in_study(self._on_timeout))
        self._timer.daemon = True
        self._timer.start()

    def _on_timeout(self) -> None:
        if self.closed or self.phase != "running":
            return
        if self.autopilot_active:
            self._schedule_timeout()
            return
        if self.deadline is None or time.time() < self.deadline:
            self._schedule_timeout()  # a timer of the previous round that fired late
            return
        if self.is_my_turn() and not self.thinking:
            self.toast("Time's up!", "warning")
            # look again until the round is finished (_finish cancels this): one action may not end it
            self._schedule_timeout(after=2.0)
            self.act(SAOResponse(ResponseType.REJECT_OFFER, self.human_last_offer))
        else:
            # the opponent's own step will notice the timeout; check again shortly
            self.deadline = time.time() + 2
            self._schedule_timeout()

    # ------------------------------------------------------------------ #
    # Ending                                                              #
    # ------------------------------------------------------------------ #
    def _finish(self) -> None:
        m = self.mechanism
        if m is None:
            return
        with self.lock:
            if self.phase not in ("running", "starting") or getattr(self, "_finishing", False):
                return
            self._finishing = True
            self.thinking = False
            self._choices_reset_due = True  # the next load starts from HANI2's own picks again
            self.ss["negotiation_running"] = False
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._record_new_trace()
        try:
            row, summary = __import__("hani2.results", fromlist=["save_result"]).save_result(self.ss, m)
            self.ss["results"].append(row)
            self._cell_row_written(summary)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            row = None
            summary = {"status": "erred", "agent_error": str(e), "n_human_actions": 0, "ended_by": "",
                       "agent_failed": False, "human_utility": None, "agent_utility": None, "human_advantage": None}
        if self.recorder is not None:
            self.recorder.finish(row, summary)
            if row is not None:  # the game's evaluation entry, in the background (hani2.evaluation.eval_cache)
                try:
                    from hani2.evaluation import eval_cache

                    eval_cache.schedule(self.study_ref, self.recorder.path)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        st = m.state
        agreement = st.agreement
        with self.lock:
            self.phase = "ended"
            self.result = dict(
                summary,
                agreement=self.outcome_to_dict(agreement),
                agreement_str=self.outcome_str(agreement, done=True) if agreement is not None else None,
                step=st.step,
                relative_time=st.relative_time,
                reserved_value=self.reserved_value(),
                utility_parts=self.utility_parts(agreement),
            )
            if agreement is not None:
                msg = f"Agreement reached: {self.result['agreement_str']}"
            elif summary.get("agent_failed"):
                msg = "The AI agent failed; the negotiation ended without agreement."
            elif st.timedout:
                msg = "The negotiation timed out without agreement."
            elif summary.get("ended_by") == "human":
                msg = "You ended the negotiation without agreement."
            elif summary.get("ended_by") == "agent":
                msg = "Your opponent ended the negotiation without agreement."
            else:
                msg = "The negotiation ended without agreement."
            self.history.append(dict(id=len(self.history), kind="system", text=msg, status=summary.get("status"), time=time.time()))
            # the study's end-of-round step (notice, questionnaire, finish link) happens
            # before anyone can see or act on the ended round
            try:
                self.study.after_round(summary)
            finally:
                self._finishing = False
            self.emit({"type": "history", "items": self._shown_history()})
        self._add_tools("end")
        self._tools_hook("negotiation_ended")
        ev.log_event(self.sid, ev.EventType.NEGOTIATION_ENDED, user=self.user, scenario_id=self._scenario_name(),
                     value={k: ui.jsonable(v) for k, v in summary.items()}, utility_value=summary.get("human_utility"))
        self._agent_event("negotiation_ended")
        self.push_state()

    # ------------------------------------------------------------------ #
    # Assistant bridge                                                #
    # ------------------------------------------------------------------ #
    def _agent_event(self, name: str) -> None:
        sa = self.support_agent
        if sa is None:
            return
        if name == "negotiation_started" and hasattr(sa, "_started"):
            sa._started.clear()  # set again once its on_start has run (see Assistant._run_hook)
        if name == "action_requested" and self.autopilot_active and sa.autopilot:
            from hani2.support_agent import autopilot as ap

            delay = float(ap.load_autopilot_settings().get("step_delay", 0.0) or 0.0)
            with rec.acting("autopilot"):
                self.submit(sa.autopilot_step, delay)
            return
        nmi = None
        try:
            nmi = self.mechanism.negotiators[self.human_index].nmi if self.mechanism else None
        except Exception:
            pass
        with rec.acting("agent"):
            future = self.submit(sa.on_event, name, nmi)
            self._track_agent(future)
        if name == "negotiation_started" and hasattr(sa, "_started"):
            future.add_done_callback(lambda _f: sa._started.set())  # whatever on_event did

    def _track_agent(self, future) -> None:
        """Remember queued Assistant work so tests can wait for it."""
        with self.lock:
            pending = self.__dict__.setdefault("_agent_futures", set())
            pending.add(future)
        future.add_done_callback(lambda f: self.__dict__.get("_agent_futures", set()).discard(f))

    def agent_work_pending(self) -> bool:
        return any(not f.done() for f in list(self.__dict__.get("_agent_futures", ())))

    @_in_own_study
    def user_chat(self, text: str) -> None:
        """The participant typed in the assistant chat (gated by the on/off switch)."""
        sa = self.support_agent
        text = (text or "").strip()
        if sa is None or not text:
            return
        if sa._pending_question is not None:
            sa._answer_question(text, echo=True)
            return
        self.add_chat("You", text)
        if not sa.user_enabled:
            sa.post("(The assistant is turned off. Switch it on to chat.)")
            return
        ev.log_event(self.sid, ev.EventType.SUPPORT_AGENT, user=self.user, component="SupportAgent",
                     action="user_message", value={"actor": "human", "text": text[:500]})
        with rec.acting("agent"):
            sa.handle_user_message(text)

    def add_chat(self, user: str, text: str, *, kind: str = "text", extra: dict | None = None) -> dict:
        msg = dict(id=uuid.uuid4().hex[:8], user=user, text=text, kind=kind, time=time.time(), **(extra or {}))
        with self.lock:
            self.chat.append(msg)
            self.chat = self.chat[-300:]
        self.emit({"type": "chat", "message": msg})
        if self.recorder is not None:
            self.recorder.chat(msg)
        return msg

    # ------------------------------------------------------------------ #
    # The action API shared by the UI and the Assistant                #
    # ------------------------------------------------------------------ #
    def context(self, audience: str = "assistant") -> dict[str, Any]:
        """The live negotiation snapshot for ``audience``: ``assistant`` (the
        default: what the Assistant's language model reads), ``human`` or
        ``shared`` (a tool both see: only what both may know). Utilities and the
        value on disagreement are left out for a party that may not know them
        (see :mod:`hani2.information`)."""
        m = self.mechanism
        st = m.state if m is not None else None
        partner = self.partner_offer()
        draft_t = self.draft_outcome()

        def _issue_info(i):
            info: dict[str, Any] = {"name": i.name}
            if self.information.human_only_issue(i.name):
                info["only_the_participant_may_set"] = True
            if _issue_kind(i) in ("int", "float"):
                info["min"], info["max"] = ui.jsonable(i.min_value), ui.jsonable(i.max_value)
            else:
                try:
                    info["values"] = [self.display_outcome({"v": v})["v"] for v in ui.jsonable(list(i.all))]
                except Exception:
                    pass
            return info

        history = [
            {
                "by": "you" if h["by"] == "human" else "partner",
                "offer": self.display_outcome(h.get("offer")),
                "message": h.get("text"),
                "utility": self.shown_utility_value(h.get("utility"), audience),
            }
            for h in self.history[-14:]
            if h.get("kind") == "offer"
        ]
        return {
            "issues": [_issue_info(i) for i in self.issues],
            "partner_offer": self.display_outcome(self.outcome_to_dict(partner)),
            "partner_offer_utility": self.shown_utility(partner, audience),
            "partner_message": self.relabel_text((self.partner_data() or {}).get("text"))
            if isinstance(self.partner_data(), dict) else None,
            "draft_offer": self.display_outcome(dict(self.draft)),
            "draft_offer_utility": self.shown_utility(draft_t, audience)
            if draft_t and all(v is not None for v in draft_t) else None,
            "draft_message": self.draft_text,
            "reserved_value": self.shown_reserved_value(audience),
            "is_my_turn": self.is_my_turn(),
            "phase": self.phase,
            "step": getattr(st, "step", None),
            "n_steps": getattr(getattr(m, "nmi", None), "n_steps", None),
            "relative_time": getattr(st, "relative_time", None),
            "time_left": max(0.0, self.deadline - time.time()) if self.deadline else None,
            "history": history,
            # the issue-by-issue parts reveal the weights: not in the Assistant's view
            "result": None if self.result is None else {k: v for k, v in self.result.items() if k != "utility_parts"},
            "tools": [t.name for t in self.tools if self.tool_available(t)],
            **({"information": self._information_note(audience)} if self.information.split else {}),
            **({"names": "Values are shown with these names: "
                         + ", ".join(f"{v} = {'the participant' if k == 'human' else 'the opponent'}"
                                     for k, v in self.labels.items())
                         + ". Use these names with the participant and in offers. The message to the opponent is "
                           "read by the opponent, so there say who gets what in plain words (for example "
                           "'I get the compass, you get the rope')."} if self.labels else {}),
        }

    def _make_actions(self) -> dict[str, Callable]:
        def highlight(key: str, message: str | None = None, **kw):
            return self.highlight(key, message=message, **kw)

        gate = self._agent_gate
        return {
            "set_offer": lambda outcome: gate("fill_offer") or self.set_draft(outcome, by_agent=True),
            "set_text": lambda text: gate("fill_text") or self.set_draft_text(text, by_agent=True),
            "get_offer": lambda: dict(self.draft),
            "get_partner_offer": self.partner_offer,
            "can_act": self.is_my_turn,
            "context": self.context,
            "highlight": lambda *a, **kw: gate("highlight") or highlight(*a, **kw),
            "accept": lambda confirm=True: gate("accept") or (self.request_confirm("accept") if confirm else self.accept()),
            "end": lambda confirm=True: gate("end") or (self.request_confirm("end") if confirm else self.end()),
            "reject_counter": lambda: gate("submit_counter") or self.send_counter(),
        }

    def _actor(self) -> str:
        """Who is acting on the participant's seat in this thread: ``human``
        (a browser message), ``agent`` (the Assistant or a tool working for
        it) or ``autopilot``."""
        if getattr(_AGENT_CONTEXT, "caps", None) is not None:
            return "agent"
        return rec.current_actor() or "human"

    def _agent_gate(self, capability: str) -> dict | None:
        """While the Assistant operates a tool (:meth:`acting_for_agent`),
        refuse what the agent itself may not do; ``None`` means allowed."""
        action = {"submit_counter": "send", "accept": "accept", "end": "end"}.get(capability)
        st = self.information
        human_only = action in st.human_only_actions or (action in ("send", "accept") and bool(st.human_only_issues))
        if action and human_only and self._actor() == "agent":
            return {"ok": False, "human_only": True,
                    "error": f"only the participant may {action} in this negotiation; suggest it to them instead"}
        caps = getattr(_AGENT_CONTEXT, "caps", None)
        if caps is None or capability in caps:
            return None
        return {"ok": False, "error": f"the Assistant is not allowed to do this ({capability} is off)"}

    @contextlib.contextmanager
    def acting_for_agent(self, capabilities: set[str]):
        """Run tool callbacks on behalf of the Assistant: actions the tool
        triggers through the session are limited to ``capabilities``."""
        prev = getattr(_AGENT_CONTEXT, "caps", None)
        _AGENT_CONTEXT.caps = set(capabilities)
        try:
            yield
        finally:
            _AGENT_CONTEXT.caps = prev

    # -- tools added while the session runs -----------------------------------
    def add_tool(self, tool: Any, *, pane: str | None = None, at_front: bool = True, focus: bool = True,
                 by: str = "agent", enabled: bool = True) -> dict:
        """Add a tool now (a :class:`~hani2.tools.base.Tool` subclass or
        instance). It catches up on the scenario and a running negotiation,
        and stays for the rest of the session. ``by`` records who added it."""
        from hani2.tools.base import Tool

        try:
            inst = tool(self.ss, enabled=enabled) if isinstance(tool, type) else tool
        except (Exception, SystemExit) as e:  # noqa: BLE001
            traceback.print_exc()
            why = self.tool_error_text(e, "")
            return {"ok": False, "error": "could not create the tool" + (f": {why}" if why else "")}
        if not isinstance(inst, Tool):
            return {"ok": False, "error": "not a hani2 Tool"}
        name = inst.name or type(inst).__name__
        pane = pane or inst.pane
        if pane not in PANES:
            return {"ok": False, "error": f"pane must be one of {', '.join(PANES)}"}
        with self.lock:
            existing = next((t for t in self.tools if t.name.lower() == name.lower()), None)
            if existing is not None:
                if type(existing) is not type(inst):
                    return {"ok": False, "error": f"another tool is already called {name!r}"}
                st = self.tool_state(existing)
                st["visible"] = True
                if focus:
                    self.active_tabs[st["pane"]] = existing.name
                    self.active_tabs["all"] = existing.name
                inst = None
            else:
                in_pane = [self.tool_state(t)["order"] for t in self.tools if self.tool_state(t)["pane"] == pane]
                order = (min(in_pane, default=0) - 1) if at_front else (max(in_pane, default=0) + 1)
                self._tool_states[id(inst)] = dict(id=uuid.uuid4().hex[:10], pane=pane, order=order, visible=True,
                                                   enabled=bool(inst.enabled), added_by=by,
                                                   builtin=tool_failure.is_builtin(type(inst)),
                                                   starting=True)  # marked before it is listed
                self.tools.append(inst)
        if inst is None:
            self.push_state()
            existing.refresh()
            return {"ok": True, "tool": existing.name, "pane": self.tool_state(existing)["pane"], "already_present": True}
        self._start_tool(inst, scenario=self.scenario is not None,
                         negotiation=self.phase == "running" and self.mechanism is not None)
        if focus:
            with self.lock:
                self.active_tabs[pane] = inst.name
                self.active_tabs["all"] = inst.name
        ev.log_event(self.sid, "tool_added", user=self.user, component=inst.name, value={"by": by, "pane": pane})
        self.push_state()
        inst.refresh()
        return {"ok": True, "tool": inst.name, "pane": pane}

    def remove_tool(self, name: str, *, by: str = "agent") -> dict:
        """Remove a tool that was added while the session ran (built-in and
        configured tools can only be hidden)."""
        with self.lock:
            t = next((x for x in self.tools if x.name.lower() == str(name).strip().lower()), None)
            if t is None:
                return {"ok": False, "error": f"no tool named {name!r}"}
            st = self.tool_state(t)
            if not st.get("added_by"):
                return {"ok": False, "error": f"{t.name} was not added during the session; hide it instead"}
            self.tools.remove(t)
            self._tool_states.pop(id(t), None)
            for k, v in list(self.active_tabs.items()):
                if v == t.name:
                    self.active_tabs[k] = None
        ev.log_event(self.sid, "tool_removed", user=self.user, component=t.name, value={"by": by})
        self.push_state()
        return {"ok": True, "tool": t.name}

    def request_confirm(self, kind: str, message: str | None = None) -> dict:
        """Open the accept / end confirmation dialog for the human to approve."""
        self.emit({"type": "confirm", "kind": kind, "message": message})
        return {"ok": True, "status": "confirmation_requested", "action": kind}

    # -- highlighting, annotations, layout, agent panels ------------------
    def highlight(self, target: str, message: str | None = None, style: str = "pulse",
                  duration: float | None = None, by: str = "agent") -> dict:
        """Spotlight a UI element (see :data:`hani2.session.ANCHORS`)."""
        h = dict(id=uuid.uuid4().hex[:8], target=str(target), message=message, style=style,
                 duration=duration, by=by, time=time.time())
        with self.lock:
            self.highlights = [x for x in self.highlights if x["target"] != h["target"]] + [h]
        self.push_state()
        return {"ok": True, "highlighted": target}

    def clear_highlights(self, target: str | None = None) -> dict:
        with self.lock:
            self.highlights = [x for x in self.highlights if target is not None and x["target"] != target]
        self.push_state()
        return {"ok": True}

    def annotate(self, target: str, text: str | None, kind: str = "info") -> dict:
        """Attach a short note to an element (e.g. ``issue:Price``). ``text=None`` removes it."""
        with self.lock:
            if text:
                self.annotations[str(target)] = {"text": str(text), "kind": kind}
            else:
                self.annotations.pop(str(target), None)
        self.push_state()
        return {"ok": True}

    def set_layout(self, **changes: Any) -> dict:
        """Change the interface layout: ``view`` (full | simple | focus | bare; bare shows no
        tools; refused when the study locks the view),
        ``sizes`` (region → fraction of its container, as set by dragging the
        dividers: ``tools`` (tool column width in the full view), ``simple_tools``
        (in the simple view), ``upper`` (upper tools' share of
        the column), ``dock`` (offer area's share of the height), ``side``
        (offer generators' share of the offer row), ``assistant``; tablets use
        ``tablet_tools``, ``tablet_dock`` and ``tray``; a missing key means the
        default size), ``collapsed`` (list of region names)."""
        allowed = {"view", "sizes", "collapsed", "history_side"}
        with self.lock:
            for k, v in changes.items():
                if k in allowed and v is not None:
                    if k == "view" and v not in LAYOUT_VIEWS:
                        return {"ok": False, "error": "view must be full, simple, focus or bare"}
                    if k == "view" and v != self.layout.get("view") and self.is_advisor:
                        return {"ok": False, "error": "an Advisor's screen is fixed; the view cannot be changed"}
                    if k == "view" and v != self.layout.get("view") and self.view_locked():
                        return {"ok": False, "error": "the study fixes the view; it cannot be changed"}
                    if k == "sizes":
                        if not isinstance(v, dict):
                            return {"ok": False, "error": "sizes must map region names to fractions"}
                        clean = {}
                        for name, frac in v.items():
                            try:
                                f = float(frac)
                            except (TypeError, ValueError):
                                continue
                            if math.isfinite(f) and 0.05 <= f <= 0.95:
                                clean[str(name)[:32]] = round(f, 3)
                        v = clean
                    if k == "collapsed":
                        if not isinstance(v, (list, tuple)):
                            return {"ok": False, "error": "collapsed must be a list of region names"}
                        v = [str(x)[:32] for x in v][:32]
                    if k == "view":
                        self._switch_view(v)
                        continue
                    self.layout[k] = v
            self.ss["view_mode"] = self.layout.get("view")
        self.push_state()
        return {"ok": True, "layout": dict(self.layout)}

    def set_interface(self, prefs: dict | None = None, custom_css: str | None = None) -> dict:
        """Change the participant's interface: ``prefs`` sets their own settings (USER_PREFS keys
        such as ``font_scale``, ``show_history``, ``last_offer_on_top``, ``offer_display``; each
        only when the study lets the participant change it), ``custom_css`` replaces the page's
        extra style sheet (``""`` removes it; no ``url()``, ``@import`` or ``!important``, at most
        MAX_CUSTOM_CSS characters; the accept, end and send controls always stay visible)."""
        changed: dict[str, Any] = {}
        refused: dict[str, str] = {}
        for k, v in (prefs or {}).items():
            key = PREF_ALIASES.get(str(k), str(k))
            if key not in USER_PREFS:
                refused[key] = f"unknown setting (settings: {', '.join(USER_PREFS)})"
            elif key == "font_scale" and not (isinstance(v, (int, float)) and 0.7 <= float(v) <= 1.6):
                refused[key] = "font_scale must be a number from 0.7 to 1.6"
            elif key == "offer_display" and v not in ("text", "table"):
                refused[key] = "offer_display must be text or table"
            elif self.set_pref(key, v):
                changed[key] = v
            else:
                refused[key] = "the study does not let this be changed"
        if custom_css is not None:
            css = str(custom_css)
            low = css.lower()
            bad = [w for w in ("url(", "@import", "!important", "expression(", "</", "javascript:",
                               "behavior:", "-moz-binding") if w in low]
            if len(css) > MAX_CUSTOM_CSS:
                refused["custom_css"] = f"at most {MAX_CUSTOM_CSS} characters"
            elif bad:
                refused["custom_css"] = f"not allowed in custom_css: {bad}"
            else:
                with self.lock:
                    self.custom_css = css
                changed["custom_css"] = f"{len(css)} characters" if css else "removed"
                self.push_state()
        return {"ok": bool(changed) or not refused, "changed": changed,
                **({"refused": refused} if refused else {})}

    def _switch_view(self, view: str) -> None:
        """Change ``layout["view"]`` and move every tool to its place in the new
        view (see :mod:`hani2.tool_groups`). Where the participant moved or hid a
        tool is remembered per view. Call with the lock held."""
        old = self.layout.get("view") or "full"
        self.layout["view"] = view
        self.ss["view_mode"] = view
        if view == old:
            return
        moved = False
        for t in self.tools:
            st = self._tool_states.get(id(t))
            views = (st or {}).get("views")
            if not views:
                continue
            views[old] = dict(pane=st["pane"], order=st["order"], visible=st["visible"])
            nxt = views.get(view)
            if nxt is None:
                continue
            st["pane"], st["order"], st["visible"] = nxt["pane"], nxt["order"], nxt["visible"]
            moved = True
        if not moved:
            return
        for pane in PANES:
            active = self.active_tabs.get(pane)
            if active is not None and not any(
                    t.name == active and self._tool_states[id(t)]["pane"] == pane and self._tool_states[id(t)]["visible"]
                    for t in self.tools):
                self.active_tabs[pane] = None

    def show_panel(self, panel_id: str, title: str, components: list, *, placement: str = "assistant",
                   owner: Any = None) -> dict:
        """Show (or replace) an agent-built panel made of ``hani2.tools.ui`` components.

        ``placement``: ``assistant`` (inside the assistant dock), ``side``
        (above the action panel) or ``modal``.
        """
        p = dict(id=str(panel_id), title=title, components=components, placement=placement)
        with self.lock:
            self.agent_panels = [x for x in self.agent_panels if x["id"] != p["id"]] + [p]
            if owner is not None:
                self._panel_owner = owner
        self.push_state()
        return {"ok": True, "panel": panel_id}

    def close_panel(self, panel_id: str | None = None) -> dict:
        with self.lock:
            self.agent_panels = [x for x in self.agent_panels if panel_id is not None and x["id"] != panel_id]
        self.push_state()
        return {"ok": True}

    def panel_event(self, panel_id: str, action: str, payload: dict) -> None:
        sa = self.support_agent
        if sa is not None:
            self.submit(sa.on_panel_action, panel_id, action, payload or {})

    # ------------------------------------------------------------------ #
    # Autopilot                                                           #
    # ------------------------------------------------------------------ #
    def set_autopilot(self, active: bool, driver: str | None = None) -> dict:
        from hani2.support_agent import autopilot as ap

        return ap.set_autopilot(self, active, driver)

    # ------------------------------------------------------------------ #
    # Snapshot sent to the browser                                        #
    # ------------------------------------------------------------------ #
    def _shown_text(self, text, data, by_human: bool) -> str | None:
        t = str(text) if text else (str(data.get("text")) if isinstance(data, dict) and data.get("text") else None)
        return t if by_human else self.relabel_text(t)

    def issues_spec(self) -> list[dict[str, Any]]:
        out = []
        info = self.display_info()
        role = str(self.ss.get("human_id", "")).replace(" (You)", "")
        descs = info.get("issue_description", {}) or {}
        for i in self.issues:
            kind = _issue_kind(i)
            d: dict[str, Any] = {"name": i.name, "kind": kind}
            if kind in ("int", "float"):
                d["min"], d["max"] = ui.jsonable(i.min_value), ui.jsonable(i.max_value)
                if kind == "int" and (i.max_value - i.min_value) <= 30:
                    d["values"] = list(range(int(i.min_value), int(i.max_value) + 1))
            else:
                d["values"] = ui.jsonable(list(i.all))
            if d.get("values"):
                from hani2.display import format_value, value_key
                from hani2.naming import relabel_value

                # the shown names: the scenario's value_labels / issue_format, then side words relabelled
                shown = {value_key(v): relabel_value(format_value(info, i.name, v), self.labels) if self.labels
                         else format_value(info, i.name, v) for v in d["values"]}
                if any(str(k) != str(v) for k, v in shown.items()):
                    d["labels"] = shown
            if (w := self.issue_widget(i.name)):
                d["widget"] = w
            desc = descs.get(role, {}).get(i.name) if isinstance(descs.get(role), dict) else descs.get(i.name)
            if desc:
                d["description"] = str(desc)
            out.append(d)
        return out

    @_in_own_study
    def snapshot(self) -> dict[str, Any]:
        self.refresh_tool_predicates(fresh=True)  # tabs follow availability at once
        with self.lock:
            m = self.mechanism
            st = m.state if m is not None else None
            scenario = self.scenario
            info = (scenario.info or {}) if scenario is not None else {}
            partner = self.partner_offer()
            pdata = self.partner_data()
            draft_t = self.draft_outcome()
            show_partner = self.admin_mode or bool(self.admin_prefs.get("show_opponent_type"))
            tools = []
            for t in self.tools:
                if not self.tool_available(t):
                    continue
                s = self.tool_state(t)
                tools.append(
                    dict(id=s["id"], name=t.name, icon=t.icon, description=t.description,
                         help=self.tool_help(t), pane=s["pane"],
                         order=s["order"], visible=s["visible"], enabled=s["enabled"], permanent=t.permanent,
                         added_by=s.get("added_by"), generator=_is_generator(t), failed="failure" in s)
                )
            sa = self.support_agent
            snap = {
                "sid": self.sid,
                "user": self.user,
                "display_name": self.display_name,
                "mode": self.mode,
                "is_admin": self.is_admin,
                "admin_mode": self.admin_mode,
                "participant_view": bool(self.admin_viewer),
                "phase": self.phase,
                "round": dict(number=self.round_number, practice=bool(self.ss.get("is_practice_round")),
                              label=self.study.round_label()),
                "scenario": None
                if scenario is None
                else dict(
                    name=self._scenario_name(),
                    type=(self.ss.get("scenario_info") or {}).get("scenario_type"),
                    title=info.get("title") or self._scenario_name(),
                    short_description=self.relabel_text(info.get("short_description", "")),
                    issues=self.issues_spec(),
                    n_issue_columns=int(info.get("n_issue_columns") or (3 if len(self.issues_spec()) >= 7 else 2)),
                    role="" if str(self.ss.get("human_id", "")).replace(" (You)", "").strip().lower() in self.labels
                    else str(self.ss.get("human_id", "")).replace(" (You)", ""),
                    opponent_role=self._opponent_role(),
                ),
                "opponent": dict(
                    name=short_name(self.ss.get("last_partner_type", "")),
                    type=str(self.ss.get("last_partner_type", "")),
                )
                if show_partner and self.ss.get("last_partner_type")
                else None,
                # another participant is the opponent (they may or may not have an Assistant)
                "opponent_kind": self._opponent_kind(),
                "waiting_for_opponent": self.waiting_for_opponent,
                # before pairing: play a person (how many fit right now) or an AI opponent now
                "opponent_choice": self._opponent_choice_state(),
                "can_play_ai_instead": self._can_play_ai_instead(),
                "negotiation": dict(
                    running=self.phase == "running",
                    thinking=self.thinking,
                    is_my_turn=self.is_my_turn(),
                    step=getattr(st, "step", 0),
                    n_steps=getattr(getattr(m, "nmi", None), "n_steps", None) if m else self.admin_prefs.get("n_steps"),
                    relative_time=getattr(st, "relative_time", 0.0) if st else 0.0,
                    deadline=self.deadline,
                    time_limit=getattr(getattr(m, "nmi", None), "time_limit", None) if m else self.admin_prefs.get("time_limit"),
                    server_time=time.time(),
                ),
                "partner_offer": None
                if partner is None
                else dict(values=self.outcome_to_dict(partner), text=self.relabel_text(self.outcome_str(partner)),
                          utility=self.shown_utility(partner, "human"), view=self.offer_view("table", partner),
                          utility_parts=self.shown_utility_parts(partner),
                          message=(pdata or {}).get("text") if isinstance(pdata, dict) else None),
                "reserved_value": self.shown_reserved_value("human"),
                "information": self._information_client_state(),
                "draft": dict(values=dict(self.draft), text=self.draft_text,
                              utility=self.shown_utility(draft_t, "human")
                              if draft_t and all(v is not None for v in draft_t) else None,
                              utility_parts=self.shown_utility_parts(draft_t)
                              if draft_t and all(v is not None for v in draft_t) else None,
                              controls=self.draft_controls()),
                "result": None if self.result is None else {
                    **self.result, "agreement_str": self.relabel_text(self.result.get("agreement_str")),
                    "utility_parts": self.result.get("utility_parts") if self.shows_utility_parts() else None},
                # the issues of the colour-coded utility bars, most important first
                "utility_issues": self.utility_issue_order() if self.shows_utility_parts() else None,
                "history": self._shown_history(),  # a copy: the list grows while the state is sent
                "tools": tools,
                "active_tabs": dict(self.active_tabs),
                "reveal": getattr(self, "reveal", None),
                "prefs": dict(self.prefs),
                "settings": dict(self.admin_prefs)
                if self.is_admin
                else {k: self.admin_prefs.get(k) for k in (
                    "allow_text_human", "allow_text_agent", "allow_tool_switch", "allow_moving_tools",
                    "text_only_mode", "allow_scenario_selection")},
                "highlights": list(self.highlights),
                "annotations": dict(self.annotations),
                "layout": {**self.layout, **({"locked": True} if self.view_locked() else {}),
                           "tools_side": self.simple_tools_side()},
                "custom_css": self.custom_css or None,
                "display_overrides": dict(self.display_overrides) or None,
                "agent_panels": list(self.agent_panels),
                "board": self.board,
                "pins": [dict(p) for p in self.pins],
                "notifications": [dict(n) for n in self.notifications[-100:]],
                "interface": self._interface_state(),
                "chat": list(self.chat),
                "assistant_type": self.assistant_type,
                "pending_question": self.pending_question,
                "support": sa.client_state() if sa is not None else None,
                "autopilot": self._autopilot_state(),
                "notice": self.notice,
                "assistant_error": self.assistant_error,
                "model_error": self.__dict__.get("model_error"),
                "questionnaire": self.questionnaire,
                "finish_url": self.finish_url,
                "finish_text": self.finish_text,
                "finish_declined": bool(self.ss.get("consent_declined")),
                "project": self.study_ref.project if self.study_ref else projects.DEFAULT_PROJECT,
                "study_name": self.study_ref.study if self.study_ref else None,
                "study": self.study.client_state(),
                "can_choose_scenario": self.can_choose_scenario(),
                "choices": self._choices_state if self.phase in ("idle", "ready") else None,
                "webmcp": self.webmcp_policy(),
                "tool_maximize": self.tool_maximize_mode(),
                "next_opponent": self.next_opponent if self.admin_mode else None,
            }
        return snap

    def _interface_state(self) -> dict[str, Any]:
        """What the browser needs to show only what the participant may adjust."""
        pol = self.interface_policy()
        notes = pol.get("notifications") or {}
        try:
            secs = float(notes.get("toast_seconds", 6))
        except (TypeError, ValueError):
            secs = 6.0
        return {
            "participant_settings": {k: self.may_adjust(k, pol) for k in PARTICIPANT_SETTINGS},
            "hidden_from_participants": [k for k, v in pol["participant_settings"].items() if not v],
            "toast_ms": int(max(0.0, secs) * 1000),
            "notification_center": bool(notes.get("center", True)),
            "assistant": self.assistant_presentation(),
            "move_tools": bool(self.admin_prefs.get("allow_moving_tools", True)),
            "appearance": self.appearance(pol),
        }

    # ------------------------------------------------------------------ #
    # A different look in each negotiation (env.json → interface.vary_appearance)
    # ------------------------------------------------------------------ #
    def _negotiations_done(self) -> int:
        """How many negotiations of this participant are recorded (practice included): the index
        of their next one. Read from their results.csv, so a reload or a return continues the count."""
        import csv

        up = self.ss.get("user_path")
        f = Path(up) / "results.csv" if up else None
        try:
            st = f.stat() if f is not None else None
        except OSError:
            st = None
        if f is None or st is None:
            return 0
        key = (str(f), st.st_mtime_ns, st.st_size)
        cached = getattr(self, "_done_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        try:
            with f.open(newline="", encoding="utf-8") as fh:
                n = sum(1 for _ in csv.DictReader(fh))
        except Exception:  # noqa: BLE001
            n = 0
        self._done_cache = (key, n)
        return n

    def appearance(self, policy: dict | None = None) -> dict[str, Any] | None:
        """The look of the Assistant and the opponent in this negotiation (``None``: the usual one;
        env.json → ``interface.vary_appearance``, see :mod:`hani2.appearance`).

        Fixed when the negotiation starts and kept until it is over (questionnaire included);
        before a negotiation starts, the look it will have."""
        from hani2 import appearance as look

        flags = look.vary_flags((policy or self.interface_policy()).get("vary_appearance"))
        if not any(flags.values()):
            return None
        stored = self.ss.get("appearance")
        if stored and self.phase in ("running", "ended", "questionnaire", "finished"):
            return stored
        index = self._negotiations_done()
        if stored:  # never back to the look of the negotiation this session just played
            index = max(index, int(stored.get("index", -1)) + 1)
        return look.look_for(f"{self.study_ref or ''}|{self.user}", index, flags)

    def tool_maximize_mode(self) -> str:
        """How an enlarged tool opens: ``window`` (a large dialog), ``fullscreen``
        or ``off`` (no enlarge button); env.json → ``tools.maximize``."""
        if self.is_advisor:
            return "off"  # an Advisor's screen is fixed
        mode = str(get_env("tools.maximize", "window") or "window").lower()
        return mode if mode in ("window", "fullscreen", "off") else "window"

    def webmcp_policy(self) -> dict[str, bool]:
        """Whether the page exposes WebMCP tools, and whether they may act.

        Configured in env.json → ``webmcp``: ``enabled`` (default true),
        ``actions`` (default true; false = read-only tools) and ``studies``
        (default false: Prolific participants get no WebMCP tools, so a
        browser agent cannot play their study for them)."""
        cfg = get_env("webmcp", {}) or {}
        enabled = bool(cfg.get("enabled", True))
        if self.user.startswith("prolific_") and not cfg.get("studies", False):
            enabled = False
        return {"enabled": enabled, "actions": enabled and bool(cfg.get("actions", True))}

    def _autopilot_state(self) -> dict[str, Any]:
        try:
            from hani2.support_agent import autopilot as ap

            return ap.client_state(self)
        except Exception:
            traceback.print_exc()
            return {"available": False}

    def submit_ui(self, fn: Callable, *args, **kwargs):
        """Run a UI message handler in order with the other UI messages."""

        def _run():
            try:
                with rec.bind(self.sid), projects.use_study(self.study_ref):
                    return fn(*args, **kwargs)
            except Exception:  # noqa: BLE001
                traceback.print_exc()

        return self.ui_executor.submit(_run)

    @_in_own_study
    def close(self) -> None:
        self.closed = True
        try:
            self._leave_match()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self.study.close()
        if self.recorder is not None:
            self.recorder.close()
        self.ui_executor.shutdown(wait=False, cancel_futures=True)
        if self._timer is not None:
            self._timer.cancel()
        ev.end_session_record(self.sid)
        projects.forget_session(self.sid)


#: Element names the Assistant (or tool) can highlight / annotate.
ANCHORS = {
    "accept": "The Accept button",
    "reject": "The Reject / counter-offer button",
    "end": "The End negotiation button",
    "send": "The Send counter-offer button",
    "offer": "The counter-offer editor",
    "message": "The message box",
    "partner_offer": "The opponent's current offer",
    "history": "The negotiation history",
    "timer": "The countdown / progress area",
    "issue:<name>": "One issue field in the counter-offer editor",
    "history:last": "The latest history entry",
    "tool:<name>": "A tool tab",
    "pane:upper|lower|side": "A tool pane",
}
