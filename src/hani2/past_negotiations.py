"""Simulated past negotiations: the conditions they are generated under, the generator, and the
plain data each record keeps.

A past negotiation is an earlier negotiation in the same scenario (the same issues and options),
between a party in the participant's role ("your side") and an opponent. Six independent
choices decide how it relates to the negotiation being played:

============================  =====================================================================
``self_preferences``          your side's utility function: ``same``, ``similar`` or ``any``
``opponent_preferences``      the opponent's utility function: ``same``, ``similar`` or ``any``
``self_reserved``             your side's value on disagreement: ``same``, ``similar`` or ``any``
``opponent_reserved``         the opponent's value on disagreement: ``same``, ``similar`` or ``any``
``self_agent``                who negotiated for your side: ``same``, ``variable`` or ``runtime``
``opponent_agent``            who negotiated for the opponent: ``same``, ``variable`` or ``runtime``
============================  =====================================================================

``similar`` moves the function (or the value) by about ``noise``; ``any`` draws an unrelated one
over the same outcome space (``different`` is an old name of ``any``). An agent choice is
``{"mode": ..., "agent": ..., "agents": [...]}``: ``same`` plays every record with ``agent`` (or
one agent chosen at random from ``agents``), ``variable`` picks one from ``agents`` (empty: any of
the standard negotiators) for each record, and ``runtime`` uses, at run time, the opponent the
participant is facing (``opponent_agent``) or the autopilot of the participant's Assistant
(``self_agent``).

The conditions are saved with the records (``conditions`` in ``_past_negotiations.yaml``) and shown
to the admin, the participant's tool and the Assistant.
"""

from __future__ import annotations

import copy
import math
import traceback
from typing import Any, Callable

import numpy as np

__all__ = ["CHOICES", "AGENT_MODES", "KEEP", "DEFAULT_COUNT", "mode", "agent_choice", "conditions",
           "conditions_text", "needs_runtime", "ufun_data", "ufun_from_data", "similarity", "generate"]

#: how a past party's preferences or value on disagreement relate to this negotiation's
CHOICES = ("same", "similar", "any")
#: who negotiated in a past negotiation
AGENT_MODES = ("same", "variable", "runtime")
#: what a record keeps: every message (``full``) or only the offers (``offers``)
KEEP = ("full", "offers")
#: how many past negotiations the generator writes by default (the CLI, the scenario explorer)
DEFAULT_COUNT = 10
#: the standard negotiators of ``variable`` / ``same`` with no agents given
STANDARD_AGENTS = ["BoulwareTBNegotiator", "LinearTBNegotiator", "ConcederTBNegotiator",
                   "NaiveTitForTatNegotiator", "AspirationNegotiator"]
#: the driver name of the Assistant playing the human's seat (see hani2.support_agent.autopilot)
ASSISTANT = "Assistant"


def mode(v: Any, default: str | None = "similar") -> str | None:
    """``v`` as one of :data:`CHOICES` (``different`` is ``any``); ``default`` when it names none."""
    s = str(v or "").strip().lower()
    if s == "different":
        return "any"
    return s if s in CHOICES else default


def agent_choice(raw: Any, default_agents: list[str] | None = None) -> dict[str, Any]:
    """An agent choice as ``{"mode", "agent", "agents"}``. A string is a mode (``same``,
    ``variable``, ``runtime``) or an agent name (``same`` with that agent)."""
    agents = [str(a) for a in (default_agents or []) if str(a).strip()]
    if isinstance(raw, str):
        s = raw.strip()
        raw = {"mode": s.lower()} if s.lower() in AGENT_MODES else ({"mode": "same", "agent": s} if s else {})
    if not isinstance(raw, dict):
        raw = {}
    m = str(raw.get("mode") or "variable").strip().lower()
    if m not in AGENT_MODES:
        m = "variable"
    given = raw.get("agents")
    if isinstance(given, str):
        given = [x.strip() for x in given.split(",")]
    own = [str(a).strip() for a in (given or []) if str(a).strip()]
    agent = str(raw.get("agent") or "").strip() or None
    return {"mode": m, "agent": agent, "agents": own or agents}


def conditions(p: dict) -> dict[str, Any]:
    """The conditions past negotiations are generated under, from resolved ``past_negotiations``
    settings (see :func:`hani2.information.resolve_settings`): the six choices and how many, what
    is kept, the rounds, the noise of ``similar`` and the seed."""
    base = mode(p.get("preferences"), "similar")
    self_pref = mode(p.get("self_preferences"), None) or base
    opp_pref = mode(p.get("opponent_preferences"), None) or base
    agents = list(p.get("negotiators") or STANDARD_AGENTS)
    return {
        "self_preferences": self_pref,
        "opponent_preferences": opp_pref,
        # None: moves with the preferences (same preferences keep it, others move it a little)
        "self_reserved": mode(p.get("self_reserved"), None) or ("same" if self_pref == "same" else "similar"),
        "opponent_reserved": mode(p.get("opponent_reserved"), None) or ("same" if opp_pref == "same" else "similar"),
        "self_agent": agent_choice(p.get("self_agent"), agents),
        "opponent_agent": agent_choice(p.get("opponent_agent"), agents),
        "count": int(p.get("count") or 0),
        "keep": p.get("keep") if p.get("keep") in KEEP else "full",
        "n_steps": int(p.get("n_steps") or 20),
        "noise": float(p.get("noise", 0.25)),
        "seed": p.get("seed", 0),
    }


def needs_runtime(c: dict) -> bool:
    """Whether some records can only be generated once the negotiation starts."""
    return any((c.get(k) or {}).get("mode") == "runtime" for k in ("self_agent", "opponent_agent"))


def uses_llm(c: dict) -> bool:
    """Whether an agent the records may be played by talks to a language model (they are then
    played in the background, once the negotiation starts, never while a scenario loads)."""
    from hani2.agents import LLM_NEGOTIATORS

    names = {str(x) for k in ("self_agent", "opponent_agent") for x in
             [(c.get(k) or {}).get("agent")] + list((c.get(k) or {}).get("agents") or []) if x}
    return any(n in LLM_NEGOTIATORS or n.split(":")[-1].split(".")[-1].startswith("LLM") for n in names)


def realised(c: dict, runtime: dict | None = None) -> dict:
    """The conditions as they were played: a ``runtime`` agent with no run-time agent to play it
    (``runtime[side]`` empty: a person, a self-hosted opponent, no autopilot, or no session at
    all) varied instead, so it says ``variable`` (``requested: runtime``)."""
    out = copy.deepcopy(c)
    runtime = runtime or {}
    for key, side in (("self_agent", "self"), ("opponent_agent", "opponent")):
        a = out.get(key) or {}
        if a.get("mode") == "runtime" and not runtime.get(side):
            out[key] = {**a, "mode": "variable", "requested": "runtime"}
    return out


_WORDS = {"same": "the same as in this negotiation", "similar": "similar to this negotiation's",
          "any": "unrelated to this negotiation's (drawn at random)"}


def _agent_words(a: dict, side: str) -> str:
    m = a.get("mode")
    if m == "same":
        return f"always {a['agent']}" if a.get("agent") else "one negotiator for every record"
    if m == "runtime":
        return ("the opponent you are facing now" if side == "opponent"
                else "the participant's Assistant on autopilot (or its autopilot negotiator)")
    pool = a.get("agents") or []
    text = f"varies between records ({', '.join(pool)})" if pool else "varies between records"
    if a.get("requested") == "runtime":
        text += (" — asked for the opponent faced, who could not play them" if side == "opponent"
                 else " — asked for the Assistant on autopilot, which could not play them")
    return text


def conditions_text(c: dict | None) -> dict[str, str]:
    """The conditions in words, keyed for a reader ("your side's preferences", ...)."""
    if not c:
        return {}
    out = {
        "your side's preferences": _WORDS.get(str(c.get("self_preferences")), str(c.get("self_preferences"))),
        "opponent's preferences": _WORDS.get(str(c.get("opponent_preferences")), str(c.get("opponent_preferences"))),
        "your side's value on disagreement": _WORDS.get(str(c.get("self_reserved")), str(c.get("self_reserved"))),
        "opponent's value on disagreement": _WORDS.get(str(c.get("opponent_reserved")), str(c.get("opponent_reserved"))),
        "who negotiated for your side": _agent_words(c.get("self_agent") or {}, "self"),
        "who negotiated for the opponent": _agent_words(c.get("opponent_agent") or {}, "opponent"),
    }
    if c.get("count"):
        out["how many"] = str(c["count"])
    out["kept"] = "only the offers" if c.get("keep") == "offers" else "every message, with its text"
    if c.get("n_steps"):
        out["rounds"] = str(c["n_steps"])
    return out


# --------------------------------------------------------------------------- #
# Utility functions as plain data                                              #
# --------------------------------------------------------------------------- #
def _plain(v: Any) -> Any:
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.floating):
        return float(v)
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def ufun_data(u: Any, max_outcomes: int = 5000) -> dict[str, Any] | None:
    """A utility function over a discrete outcome space as plain data (to save with a record):
    ``{"type": "additive", "weights": [...], "values": [[[option, value], ...] per issue], "bias",
    "reserved_value"}`` for a weighted sum, else ``{"type": "table", "outcomes": [[outcome, value]]}``
    for up to ``max_outcomes`` outcomes. ``None`` when it cannot be written."""
    from hani2.information import is_additive

    if u is None:
        return None
    rv = float(getattr(u, "reserved_value", 0.0) or 0.0)
    rv = rv if math.isfinite(rv) else None
    try:
        issues = list(u.outcome_space.issues)
        if not all(i.is_discrete() for i in issues):
            return None
    except Exception:  # noqa: BLE001
        return None
    try:
        if is_additive(u):
            return {"type": "additive", "weights": [round(float(w), 6) for w in u.weights],
                    "values": [[[_plain(x), round(float(fn(x)), 6)] for x in i.all] for i, fn in zip(issues, u.values)],
                    "bias": float(getattr(u, "bias", 0.0) or 0.0), "reserved_value": rv}
        outs = list(u.outcome_space.enumerate_or_sample(max_cardinality=max_outcomes))
        if len(outs) > max_outcomes:
            return None
        return {"type": "table", "outcomes": [[_plain(list(o)), round(float(u(o)), 6)] for o in outs], "reserved_value": rv}
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return None


def ufun_from_data(d: dict | None, os_: Any, name: str = "") -> Any:
    """The utility function :func:`ufun_data` wrote (over ``os_``), or ``None``."""
    if not isinstance(d, dict) or os_ is None:
        return None
    from negmas.preferences import LinearAdditiveUtilityFunction, MappingUtilityFunction
    from negmas.preferences.value_fun import TableFun

    rv = d.get("reserved_value")
    rv = float(rv) if rv is not None else float("-inf")
    try:
        if d.get("type") == "additive":
            issues = list(os_.issues)
            vals = []
            for i, table in zip(issues, d.get("values") or []):
                by = {str(k): float(v) for k, v in table}
                vals.append(TableFun({x: by.get(str(_plain(x)), 0.0) for x in i.all}))
            return LinearAdditiveUtilityFunction(values=tuple(vals), weights=tuple(float(w) for w in d["weights"]),
                                                 bias=float(d.get("bias") or 0.0), outcome_space=os_,
                                                 reserved_value=rv, name=name or None)
        if d.get("type") == "table":
            by: dict[Any, Any] = {tuple(o): float(v) for o, v in d.get("outcomes") or []}
            return MappingUtilityFunction(by, outcome_space=os_, reserved_value=rv, name=name or None)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return None


def similarity(a: Any, b: Any, outcomes: list | None = None, max_outcomes: int = 2000) -> float | None:
    """How alike two utility functions over the same outcomes are: the correlation of their
    utilities over the outcomes (1: they rank and space every deal alike, 0: unrelated, -1:
    opposed). It does not change when either is rescaled, so a normalized copy scores the same."""
    if a is None or b is None:
        return None
    if a is b:
        return 1.0
    try:
        if outcomes is None:
            outcomes = list(a.outcome_space.enumerate_or_sample(max_cardinality=max_outcomes))
        x = np.array([float(a(o)) for o in outcomes], dtype=float)
        y = np.array([float(b(o)) for o in outcomes], dtype=float)
        ok = np.isfinite(x) & np.isfinite(y)
        x, y = x[ok], y[ok]
        if len(x) < 2:
            return None
        if x.std() < 1e-12 or y.std() < 1e-12:
            return 1.0 if np.allclose(x - x.mean(), y - y.mean()) else 0.0
        return round(float(np.corrcoef(x, y)[0, 1]), 4)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# Generation                                                                   #
# --------------------------------------------------------------------------- #
def _span(u: Any) -> tuple[float, float]:
    try:
        mn, mx = u.minmax()
        return float(mn), float(mx - mn) or 1.0
    except Exception:  # noqa: BLE001
        return 0.0, 1.0


def _with_reserved(u: Any, original: Any, m: str, noise: float, rng: np.random.Generator) -> Any:
    """``u`` (a past party's function) with its value on disagreement set by ``m``: the original's
    (``same``), near it (``similar``) or anywhere in the lower 60% of the range (``any``). A copy
    when ``u`` is the scenario's own function (it is never changed)."""
    if m == "same" and u is original:
        return u
    orig = float(getattr(original, "reserved_value", 0.0) or 0.0)
    if not math.isfinite(orig):
        orig = 0.0
    mn, span = _span(u)
    if m == "same":
        rv = orig
    elif m == "similar":
        rv = float(np.clip(orig + rng.normal(0.0, max(noise, 0.02) * 0.15 * span), mn, mn + span * 0.9))
    else:
        rv = float(mn + rng.uniform(0.0, 0.6) * span)
    if u is original:
        u = copy.deepcopy(u)
    try:
        u.reserved_value = rv
    except Exception:  # noqa: BLE001
        pass
    return u


def _pick(choice: dict, rng: np.random.Generator, fixed: dict, key: str, runtime: str | None) -> tuple[str, str]:
    """``(agent spec, how it was chosen)`` of one side of one record."""
    pool = choice.get("agents") or list(STANDARD_AGENTS)
    m = choice.get("mode")
    if m == "runtime":
        if runtime:
            return runtime, "runtime"
        m = "variable"  # no run-time agent (no session, a person, the generator): any of the pool
    if m == "same":
        if key not in fixed:
            fixed[key] = choice.get("agent") or pool[int(rng.integers(len(pool)))]
        return fixed[key], "same"
    return pool[int(rng.integers(len(pool)))], "variable"


def _style(spec: str) -> str:
    from hani2.information import _style as style

    from hani2.agents import short_name

    return style(short_name(spec))


#: ``fn(scenario, ufuns, roles, self_index, opponent_spec, n_steps) -> outcome of one record`` that
#: plays your side with the Assistant on autopilot (set by the session for run-time records)
SelfRunner = Callable[..., dict]


def _offer_dict(issues: list, outcome: Any) -> dict[str, Any] | None:
    if outcome is None:
        return None
    return {str(i.name): _plain(v) for i, v in zip(issues, outcome)}


def play_negmas(os_: Any, roles: list[str], ufuns: list, specs: list[str], n_steps: int, name: str,
                models: Any = None) -> dict:
    """Play one negotiation between ``specs`` (agent specs, see :func:`hani2.agents.make_agent`)
    with ``ufuns``. Returns ``{"steps", "agreement", "trace": [(step, role, outcome, text)],
    "ended_by"}``."""
    from negmas import SAOMechanism

    from hani2.agents import make_agent

    m = SAOMechanism(outcome_space=os_, n_steps=n_steps, name=name, ignore_negotiator_exceptions=True)
    for r, u, spec in zip(roles, ufuns, specs):
        m.add(make_agent(spec, {"name": r, "id": r}, models=models), ufun=u)
    m.run()
    trace = []
    for row in m.full_trace:
        step, neg, offer, text, data = row.step, row.negotiator, row.offer, row.text, row.data
        if not text and isinstance(data, dict) and data.get("text"):
            text = data.get("text")
        trace.append((int(step), str(neg), offer, str(text) if text else None))
    st = m.state
    ended = "agreement" if st.agreement is not None else "timeout" if st.timedout else "ended" if st.ended or st.broken else ""
    return {"steps": int(st.step), "agreement": st.agreement, "trace": trace, "ended_by": ended}


def generate(scenario: Any, settings: dict, *, self_role: str | None = None, seed_text: str = "",
             runtime: dict[str, str | None] | None = None, self_runner: SelfRunner | None = None,
             start: int = 0, models: Any = None) -> list[dict[str, Any]]:
    """``settings["count"]`` past negotiations of ``scenario`` under the conditions of ``settings``
    (resolved ``past_negotiations`` settings). ``self_role`` is your side's role (the participant's;
    default: the first role). ``runtime``: the run-time agents (``{"opponent": spec, "self":
    spec}``; ``self`` ``"Assistant"`` needs ``self_runner``). Deterministic for the same seed text,
    settings and run-time agents. ``start``: the first record's number (``P<start+1>``).

    A record is plain data, keyed by role names::

        {"id": "P1", "roles": [r0, r1], "self_role": r1, "agents": {r0: spec, r1: spec},
         "styles": {...}, "preferences": {r0: mode, r1: mode}, "reserved_modes": {...},
         "n_steps": 20, "steps": 12, "agreement": {issue: value} | None, "ended_by": "agreement",
         "utilities": {r0: u, r1: u}, "reserved_values": {r0: rv, r1: rv},
         "similarity": {r0: s, r1: s}, "ufuns": {r0: data, r1: data},
         "offers": [{"step": 0, "by": r0, "offer": {...}, "utilities": {r0: u, r1: u}, "text": "..."}]}

    ``similarity`` compares each role's function with the scenario's (see :func:`similarity`);
    ``ufuns`` holds the past parties' functions (:func:`ufun_data`).
    """
    from hani2.information import perturb_ufun, stable_seed

    c = conditions(settings)
    count = int(c["count"])
    if count <= 0 or scenario is None:
        return []
    os_ = scenario.outcome_space
    issues = list(os_.issues)
    ufuns = list(scenario.ufuns)
    roles = [str(u.name) for u in ufuns]
    self_role = self_role if self_role in roles else roles[min(1, len(roles) - 1)]
    si = roles.index(self_role)
    noise = c["noise"]
    runtime = dict(runtime or {})
    base = stable_seed(seed_text, c["seed"], c["self_preferences"], c["opponent_preferences"], c["self_reserved"],
                       c["opponent_reserved"], noise, c["n_steps"], count,
                       *(f"{k}={runtime.get(k)}" for k in sorted(runtime)))
    try:
        sample = list(os_.enumerate_or_sample(max_cardinality=2000))
    except Exception:  # noqa: BLE001
        sample = None
    fixed: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for k in range(start, start + count):
        rng = np.random.default_rng(base + k)
        past, pref_modes, rv_modes, specs, how = [], {}, {}, [], {}
        for i, u in enumerate(ufuns):
            mine = i == si
            pm = c["self_preferences"] if mine else c["opponent_preferences"]
            rm = c["self_reserved"] if mine else c["opponent_reserved"]
            v = perturb_ufun(u, pm, noise, rng)
            v = _with_reserved(v, u, rm, noise, rng)
            past.append(v)
            pref_modes[roles[i]], rv_modes[roles[i]] = pm, rm
        for i, r in enumerate(roles):
            mine = i == si
            spec, kind = _pick(c["self_agent"] if mine else c["opponent_agent"], rng, fixed,
                               "self" if mine else "opponent", runtime.get("self" if mine else "opponent"))
            specs.append(spec)
            how[r] = kind
        try:
            if specs[si] == ASSISTANT:
                if self_runner is None:
                    raise RuntimeError("the Assistant can play past negotiations only in a session")
                res = self_runner(scenario, past, roles, si, specs[1 - si], c["n_steps"])
            else:
                res = play_negmas(os_, roles, past, specs, c["n_steps"], f"past-{k + 1}", models=models)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            continue
        offers = []
        for step, by, outcome, text in res["trace"]:
            if outcome is None and not text:
                continue
            o: dict[str, Any] = {"step": step, "by": by, "offer": _offer_dict(issues, outcome)}
            if outcome is not None:
                o["utilities"] = {r: round(float(u(outcome)), 4) for r, u in zip(roles, past)}
            if text and c["keep"] == "full":
                o["text"] = text
            if outcome is None and c["keep"] != "full":
                continue  # a message without an offer: only its text, which is not kept
            offers.append(o)
        agreement = res["agreement"]
        out.append({
            "id": f"P{k + 1}",
            "roles": roles,
            "self_role": self_role,
            "agents": {r: str(s) for r, s in zip(roles, specs)},
            "agent_choice": how,
            "styles": {r: _style(s) for r, s in zip(roles, specs)},
            "preferences": pref_modes,
            "reserved_modes": rv_modes,
            "n_steps": c["n_steps"],
            "steps": int(res["steps"]),
            "agreement": _offer_dict(issues, agreement),
            "ended_by": res.get("ended_by", ""),
            "utilities": {r: round(float(u(agreement)), 4) for r, u in zip(roles, past)},
            "reserved_values": {r: round(float(getattr(u, "reserved_value", 0.0) or 0.0), 4) for r, u in zip(roles, past)},
            "similarity": {r: similarity(u, v, sample) for r, u, v in zip(roles, ufuns, past)},
            "ufuns": {r: ufun_data(v) for r, v in zip(roles, past)},
            "keep": c["keep"],
            "offers": offers,
            **({"runtime": True} if any(x == "runtime" for x in how.values()) else {}),
        })
    return out


def participant_role(scenario: Any) -> str:
    """The role the participant plays in ``scenario`` by the default role rule."""
    from hani2.scenario_store import assign_human

    ufuns = list(scenario.ufuns)
    return str(ufuns[assign_human(scenario, "auto", 1)].name)


def settings_for(**choices: Any) -> dict[str, Any]:
    """Resolved ``past_negotiations`` settings with ``choices`` (``count``, the six conditions,
    ``keep``, ``n_steps``, ``noise``, ``seed``, ``negotiators``) over the defaults; ``None``
    values keep the default. ``count`` defaults to :data:`DEFAULT_COUNT`."""
    from hani2.information import resolve_settings

    raw = {k: v for k, v in choices.items() if v is not None}
    raw.setdefault("count", DEFAULT_COUNT)
    return resolve_settings({"past_negotiations": raw})["past_negotiations"]


def generate_for(scenario: Any, settings: dict, *, roles: list[str] | None = None,
                 seed_text: str = "") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(records, conditions)`` of a scenario: ``settings["count"]`` records for each of ``roles``
    as your side (default: the participant's role), numbered on. Run-time agents cannot be known
    here, so they vary (the conditions keep ``runtime`` and the records say how each was chosen)."""
    all_roles = [str(u.name) for u in scenario.ufuns]
    roles = [r for r in (roles or [participant_role(scenario)]) if r in all_roles] or [participant_role(scenario)]
    out: list[dict[str, Any]] = []
    for r in roles:
        out += generate(scenario, settings, self_role=r, seed_text=f"{seed_text}|{r}", start=len(out))
    c = realised(conditions(settings))  # no session here: run-time agents varied
    c["roles"] = roles
    c["count"] = len(out)
    return out, c


def utility_figure(os_: Any, rec: dict, own: str, other: str, height: int = 380):
    """A past negotiation in utility space (a Plotly figure): every outcome by the past parties'
    own functions (when the record keeps them), each side's offers, the agreement and the values on
    disagreement (dotted). Your side (``own``) up, the opponent across."""
    import plotly.graph_objects as go

    from hani2.tools.plotting import AGENT_COLOR, HUMAN_COLOR, base_layout

    fig = go.Figure()
    uf = rec.get("ufuns") or {}
    a, b = ufun_from_data(uf.get(own), os_), ufun_from_data(uf.get(other), os_)
    if a is not None and b is not None:
        try:
            outs = list(os_.enumerate_or_sample(max_cardinality=3000))
            fig.add_trace(go.Scatter(x=[float(b(o)) for o in outs], y=[float(a(o)) for o in outs], mode="markers",
                                     name="Outcomes", marker=dict(color="rgba(128,128,128,0.4)", size=4),
                                     hoverinfo="skip"))
        except Exception:  # noqa: BLE001
            pass
    offers = [o for o in rec.get("offers") or [] if o.get("offer") is not None]
    for who, color, mine in (("Your side", HUMAN_COLOR, True), ("Opponent", AGENT_COLOR, False)):
        pts = [o for o in offers if (str(o.get("by")) == own) == mine]
        if pts:
            fig.add_trace(go.Scatter(x=[(o.get("utilities") or {}).get(other) for o in pts],
                                     y=[(o.get("utilities") or {}).get(own) for o in pts],
                                     mode="lines+markers", name=f"{who}'s offers", line=dict(color=color),
                                     text=[f"round {int(o['step']) + 1}" for o in pts]))
    if rec.get("agreement"):
        u = rec.get("utilities") or {}
        fig.add_trace(go.Scatter(x=[u.get(other)], y=[u.get(own)], mode="markers", name="Agreement",
                                 marker=dict(color="#22c55e", size=14, symbol="star")))
    fig.update_layout(**base_layout(height, xaxis_title=f"Opponent ({other}) utility",
                                    yaxis_title=f"Your side ({own}) utility"))
    rv = rec.get("reserved_values") or {}
    if rv.get(own) is not None:
        fig.add_hline(y=float(rv[own]), line_dash="dot", line_color=HUMAN_COLOR)
    if rv.get(other) is not None:
        fig.add_vline(x=float(rv[other]), line_dash="dot", line_color=AGENT_COLOR)
    return fig


def agent_options() -> list[str]:
    """Negotiators to offer in the explorer's agent choices."""
    names = list(STANDARD_AGENTS)
    try:
        from hani2.support_agent.autopilot import all_autopilot_negotiators

        names += [n for n in all_autopilot_negotiators() if n not in names]
    except Exception:  # noqa: BLE001
        pass
    return names
