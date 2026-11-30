"""Admin API: the details of a scenario type (roles, issues, sample utilities, an example).

Listing, uploading, linking and removing scenario types and editing scenario sets are the
library's (``/api/admin/library/scenarios``, :mod:`hani2.library`); this adds what it has
not: ``GET /api/admin/scenarios/{name}`` describes one type as participants would see it.
"""

from __future__ import annotations

import math
import secrets
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from hani2 import scenario_links
from hani2 import scenario_store as store
from hani2.admin_common import admin_dep, need_layer
from hani2.config import DEFAULT_SCENARIOS
from hani2.layers import Layer, binding
from hani2.scenarios import registry

router = APIRouter(dependencies=[Depends(admin_dep)])

_GEN_INFO: dict[str, dict] = {}
_GEN_LOCK = threading.Lock()


def _display_py(folder: Path | None) -> bool:
    if folder is None or not folder.is_dir():
        return False
    return (folder / "display.py").exists() or any((p / "display.py").exists() for p in store.pool_of(folder))


def _generated_info(name: str) -> dict:
    """The title and descriptions of a generator's scenarios (from its story, else its first scenario)."""
    t = registry.get(name)
    if t is not None and t.story is not None:
        st = t.story
        return {"title": st.title, "short_description": st.short_description, "source": st.source}
    with _GEN_LOCK:
        if name in _GEN_INFO:
            return _GEN_INFO[name]
    info: dict = {}
    try:
        s = registry.MAKERS[name](0)
        info = dict(s.info or {})
    except Exception:  # noqa: BLE001 - a broken generator must not break the list
        pass
    with _GEN_LOCK:
        _GEN_INFO[name] = info
    return info


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def describe_scenario(name: str, layer: Layer, scenario: str | None, generate: int | None,
                      rule: str | None = None) -> dict:
    """One scenario of type ``name`` as participants would see it: a pool scenario (``scenario``,
    else the first), or a draw ``generate`` of its generator by the generation ``rule``
    (:data:`hani2.scenario_store.GENERATION_RULES`; ``None``: the layer's own rule)."""
    from negmas import Scenario

    from hani2.scenarios import simple

    warnings: list[str] = []
    with binding(layer):
        registry.load_plugins()
        reg = registry.get(name)
        folder = store.category_dir(name)
        linked = folder is not None and scenario_links.find(name) == folder
        pool: list[str] = []
        path: Path | None = None
        generated = False
        layer_rule = store.default_rule()
        if rule is not None and rule not in store.GENERATION_RULES:
            raise HTTPException(400, f"unknown generation rule {rule!r}")
        used_rule = rule or layer_rule
        if generate is not None:
            if reg is None:
                raise HTTPException(400, f"{name} has no generator")
            s = store.generate_scenario(name, generate, used_rule)
            generated = True
        elif folder is not None and store.pool_of(folder):
            folders = store.pool_of(folder)
            pool = [p.name for p in folders]
            if scenario:
                match = [p for p in folders if p.name == scenario]
                if not match:
                    raise HTTPException(404, f"{name} has no scenario {scenario!r}")
                path = match[0]
            else:
                path = folders[0]
            try:
                s = Scenario.load(path, load_stats=False)
            except Exception as e:  # noqa: BLE001
                raise HTTPException(400, f"cannot load {path}: {e}") from None
            s.info = store._read_info(path) or (s.info or {})
        elif reg is not None:
            s = store.generate_scenario(name, 0, used_rule)
            generated = True
        elif (DEFAULT_SCENARIOS / name).is_dir():
            path = DEFAULT_SCENARIOS / name
            s = Scenario.load(path, load_stats=False)
            s.info = store._read_info(path) or (s.info or {})
        else:
            raise HTTPException(404, "Unknown scenario type")
    if s is None:
        raise HTTPException(400, "the scenario could not be loaded")
    info = dict(s.info or {})
    gi = _generated_info(name) if reg is not None else {}
    roles = []
    human_idx = store.assign_human(s, "auto", 1)
    rdesc = info.get("role_descriptions") or {}
    for i, u in enumerate(s.ufuns):
        rn = str(getattr(u, "name", "") or "")
        roles.append({"name": rn, "description": str(rdesc.get(rn, "") or ""),
                      "reserved_value": _num(getattr(u, "reserved_value", None)), "human": i == human_idx})
    idesc = info.get("issue_description") or {}
    issues = []
    for iss in s.outcome_space.issues:
        try:
            vals = [str(v) for v in list(iss.all)[:60]]
        except Exception:  # noqa: BLE001 - continuous issues have no value list
            vals = []
        card = _num(getattr(iss, "cardinality", None))
        issues.append({"name": str(iss.name), "type": type(iss).__name__,
                       "n_values": int(card) if card is not None else None, "values": vals,
                       "description": str(idesc.get(iss.name, "") or "")})
    card = _num(getattr(s.outcome_space, "cardinality", None))
    sample = _sample(s)
    pic_dir = None if generated else (path or folder)
    plot_token = _remember(s, human_idx, name, pic_dir)
    summaries = []
    for r, u in zip(roles, s.ufuns):
        try:
            from hani2.tools.ufun_views import preference_summary

            text = preference_summary(u)
        except Exception:  # noqa: BLE001 - a summary must not break the details
            text = ""
        summaries.append({"role": r["name"], "human": r["human"], "summary": text})
    if len(s.ufuns) < 2:
        warnings.append(f"needs a utility function per role, found {len(s.ufuns)}")
    for k in store.REQUIRED_INFO:
        if not str(info.get(k) or gi.get(k) or "").strip():
            warnings.append(f"no {k}")
    found = folder is not None and bool(store.pool_of(folder))
    folder_for_display = (folder if found else path) if not generated else None
    return {
        "name": name, "title": str(info.get("title") or gi.get("title") or name),
        "short_description": str(info.get("short_description") or gi.get("short_description") or ""),
        "long_description": str(info.get("long_description") or ""),
        "source": str(info.get("source") or gi.get("source") or ""),
        "kind": ("story" if reg and reg.story else "generator") if reg and generated
        else ("link" if found and linked else "folder" if found else "sample"),
        "roles": roles, "issues": issues, "n_outcomes": int(card) if card is not None else None, "pool": pool,
        "loaded_from": str(path) if path else None, "generated": generated, "sample": sample,
        "has_display_py": _display_py(folder_for_display), "warnings": warnings,
        "plot_token": plot_token, "summaries": summaries,
        "rules": [{"value": k, **v} for k, v in store.GENERATION_RULES.items()],
        "layer_rule": layer_rule, "rule": used_rule if generated else None,
        "simple": bool(simple.is_simple(s)) if generated else bool(info.get(simple.SIMPLE_KEY)),
    }


_SHOWN: OrderedDict[str, tuple[Any, int | None, str, Path | None]] = OrderedDict()
"""The scenarios last described, by plot token, so their plot (fetched after the details, to not
delay them) shows the very scenario on screen: generators do not repeat a draw."""
_SHOWN_MAX = 64
_SHOWN_LOCK = threading.Lock()


def _remember(s, human_idx: int | None, name: str = "", folder: Path | None = None) -> str:
    token = secrets.token_urlsafe(12)
    with _SHOWN_LOCK:
        _SHOWN[token] = (s, human_idx, name, folder)
        while len(_SHOWN) > _SHOWN_MAX:
            _SHOWN.popitem(last=False)
    return token


def _shown(token: str) -> tuple[Any, int | None, str, Path | None]:
    with _SHOWN_LOCK:
        hit = _SHOWN.get(token)
        if hit is not None:
            _SHOWN.move_to_end(token)
    if hit is None:
        raise HTTPException(404, "This example is no longer available; reload the details to see it.")
    return hit


def scenario_plots(token: str) -> dict:
    """The plots of a scenario described before (``plot_token`` of its details)."""
    s, human_idx, _, _ = _shown(token)
    plots, note = _plots(s, human_idx)
    return {"plots": plots, "plot_note": note}


def scenario_picture(token: str, layer: Layer) -> dict:
    """``{"light", "dark"}`` browser URLs of the picture of a scenario described before (``None``: none)."""
    from hani2 import scenario_pictures

    s, _, name, folder = _shown(token)
    with binding(layer):
        light, dark = scenario_pictures.sources(folder, name, dict(s.info or {}))
    return {"light": light, "dark": dark}


def scenario_statistics(token: str, force: bool = False) -> dict:
    """The negmas statistics of a scenario described before (``plot_token`` of its details), as
    :func:`hani2.scenario_stats.view` shows them. Cached ones come at once; otherwise they are
    computed in the background and this says ``pending`` (ask again)."""
    from hani2 import scenario_stats

    s, human_idx, _, folder = _shown(token)
    if folder is not None and not store._is_scenario_dir(Path(folder)):
        folder = None
    result = scenario_stats.request(s, folder, force=force)
    ufuns = list(s.ufuns)
    human = (str(getattr(ufuns[human_idx], "name", "") or "") or None
             if human_idx is not None and 0 <= human_idx < len(ufuns) else None)
    return scenario_stats.view(result, human)


class _ViewSession:
    """What the Preferences tool asks of a session when it renders outside one."""

    @staticmethod
    def relabel_text(text: str) -> str:
        return text


def scenario_preferences(token: str, role: int, values: dict | None = None) -> dict:
    """The Preferences tool of a scenario described before, as role ``role`` sees it there
    (``values``: the tool's inputs, e.g. the issue its option values show)."""
    from hani2.tools.builtin import PreferencesTool

    s, human_idx, _, _ = _shown(token)
    ufuns = list(s.ufuns)
    if not 0 <= role < len(ufuns):
        raise HTTPException(404, f"no role {role}")
    u = ufuns[role]
    tool = PreferencesTool({"scenario": s, "human_ufun": u, "human_index": role,
                            "human_id": str(getattr(u, "name", "") or ""), "_session": _ViewSession()})
    tool.values = dict(values or {})
    from hani2.tools.ui import jsonable

    return jsonable({"role": _role_names(s)[role], "human": role == human_idx, "components": tool.render()})


PLOT_MAX_OUTCOMES = 5_000
"""Outcome spaces larger than this (or continuous ones) are plotted from a random sample."""


def _role_names(s) -> list[str]:
    names: list[str] = []
    for i, u in enumerate(s.ufuns):
        n = str(getattr(u, "name", "") or "") or f"role {i + 1}"
        while n in names:
            n = f"{n} ({i + 1})"
        names.append(n)
    return names


def _plots(s, human_idx: int | None) -> tuple[list[dict], str]:
    """The outcome space in utility space (negmas ``plot_2dutils``), one Plotly figure per pair of
    roles: the participant's role against each other role. Returns ``(figures, note)``; a failure
    gives no figures and the reason in the note, never an error for the whole page."""
    import json

    from negmas.plots.util import plot_2dutils

    ufuns = list(s.ufuns)
    if len(ufuns) < 2:
        return [], "Needs two roles to plot."
    try:
        card = _num(s.outcome_space.cardinality)
        sampled = card is None or card > PLOT_MAX_OUTCOMES
        outcomes = (list(s.outcome_space.sample(PLOT_MAX_OUTCOMES, with_replacement=False, fail_if_not_enough=False))
                    if sampled else list(s.outcome_space.enumerate()))
        names = _role_names(s)
        h = human_idx if human_idx is not None and 0 <= human_idx < len(ufuns) else 0
        pairs = [(h, j) for j in range(len(ufuns)) if j != h] if len(ufuns) > 2 else [(h, 1 - h)]
        figs = []
        for i, j in pairs:
            pn = [names[i], names[j]]
            fig = plot_2dutils(
                [], [ufuns[i], ufuns[j]], pn, offering_negotiators=pn,
                outcome_space=s.outcome_space, outcomes=outcomes,
                show_annotations=False, show_total_time=False, show_relative_time=False,
                show_n_steps=False,
            )
            figs.append({"title": f"{names[i]} vs {names[j]}", "figure": _tidy(json.loads(fig.to_json()), pn)})
    except Exception as e:  # noqa: BLE001 - the plot is a nicety; the details must still load
        return [], f"Could not plot this scenario: {e}"
    note = (f"Plotted from a random sample of {len(outcomes)} outcomes; the frontier and the "
            "bargaining solutions are those of the sample.") if sampled else ""
    return figs, note


# mid-tone colours that read on light and dark backgrounds
_POINT_COLORS = {"Max Welfare Points": "#3b82f6", "Kalai Point": "#22c55e", "KS Point": "#06b6d4", "Nash Point": "#ef4444"}


def _tidy(fig: dict, roles: list[str]) -> dict:
    """Drop the empty offer traces (no negotiation ran), make the frontier visible on any
    background, and label the axes and the shaded no-deal regions plainly."""
    data = []
    for t in fig.get("data", []):
        if t.get("name") in roles and not t.get("x"):
            continue
        if t.get("name") == "Pareto":
            t["marker"] = {**t.get("marker", {}), "color": "#d97706", "opacity": 0.9, "size": 9}
            t["name"] = "Pareto frontier"
        if t.get("name") in _POINT_COLORS:
            t["marker"] = {**t.get("marker", {}), "color": _POINT_COLORS[t["name"]], "opacity": 0.95}
        if t.get("name") == "Outcomes":
            t["marker"] = {**t.get("marker", {}), "color": "rgba(128,128,128,0.55)", "size": 5}
        data.append(t)
    fig["data"] = data
    lay = fig.setdefault("layout", {})
    for ax, r in (("xaxis", roles[0]), ("yaxis", roles[1])):
        a = lay.setdefault(ax, {})
        a["title"] = {**(a.get("title") or {}), "text": f"{r} utility"}
    # square, without widening the range: the plot area shrinks rather than the axis growing
    lay["xaxis"]["constrain"] = "domain"
    lay["legend"] = {"orientation": "h", "yanchor": "top", "y": -0.15, "xanchor": "left", "x": 0}
    lay["margin"] = {"l": 50, "r": 10, "t": 10, "b": 40}
    return fig


def _sample(s) -> list[dict]:
    try:
        outs = list(s.outcome_space.enumerate_or_sample(max_cardinality=5000))
    except Exception:  # noqa: BLE001
        return []
    if not outs:
        return []
    names = [str(i.name) for i in s.outcome_space.issues]
    ufs = list(s.ufuns)
    vals = [[float(u(o)) for u in ufs] for o in outs]
    chosen: list[int] = []
    for j in range(len(ufs)):
        b = max(range(len(outs)), key=lambda k: vals[k][j])
        if b not in chosen:
            chosen.append(b)
    step = max(1, len(outs) // 8)
    for k in range(0, len(outs), step):
        if len(chosen) >= 8:
            break
        if k not in chosen:
            chosen.append(k)
    out = []
    for k in chosen[:8]:
        out.append({"outcome": {n: str(v) for n, v in zip(names, outs[k])},
                    "utilities": {str(getattr(u, "name", j)): vals[k][j] for j, u in enumerate(ufs)}})
    return out


@router.get("/api/admin/scenarios/plot/{token}")
def admin_scenario_plot(token: str):
    """The outcome-space plots of the example a details call just showed (by its ``plot_token``)."""
    return scenario_plots(token)


@router.get("/api/admin/scenarios/stats/{token}")
def admin_scenario_stats(token: str, force: bool = False):
    """The negmas statistics of the example a details call just showed (by its ``plot_token``):
    ``status`` ``ok`` with the statistics, ``pending`` while they are computed (poll), or
    ``failed`` / ``timeout`` / ``too_large`` / ``disabled`` with a ``message``. ``force`` computes again."""
    return scenario_statistics(token, force)


@router.get("/api/admin/scenarios/picture/{token}")
def admin_scenario_picture(token: str, layer: str | None = None, study: str | None = None, project: str | None = None):
    """The picture of the example a details call just showed (by its ``plot_token``)."""
    return scenario_picture(token, need_layer(layer, study, project))


@router.post("/api/admin/scenarios/preferences/{token}")
def admin_scenario_preferences(token: str, body: dict = Body(default_factory=dict)):
    """The Preferences tool of one role (``{"role": index, "values": {...}}``) of the example a
    details call just showed (by its ``plot_token``)."""
    try:
        role = int(body.get("role", 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "role must be a role index") from None
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    return scenario_preferences(token, role, values)


@router.get("/api/admin/scenarios/{name}")
def admin_scenario(name: str, layer: str | None = None, study: str | None = None, project: str | None = None,
                   scenario: str | None = None, generate: int | None = None, rule: str | None = None):
    return describe_scenario(name, need_layer(layer, study, project), scenario, generate, rule)


# --------------------------------------------------------------------------- #
# Past negotiations of the example on screen (hani2.past_negotiations)        #
# --------------------------------------------------------------------------- #
_PAST: dict[str, dict[str, Any]] = {}
"""Per plot token: ``{"status", "records", "conditions", "error", "saved"}`` of past negotiations
generated in the explorer (a pool scenario's are also written to its folder)."""
_PAST_LOCK = threading.Lock()


def _past_folder(folder: Path | None) -> Path | None:
    """The scenario folder past negotiations of the example are saved in (``None``: a generated
    sample or a bundled template, which keep them in memory only)."""
    from hani2.config import PACKAGE_DIR

    if folder is None:
        return None
    f = Path(folder)
    try:
        if not f.is_dir() or not store._is_scenario_dir(f) or f.resolve().is_relative_to(PACKAGE_DIR.resolve()):
            return None
    except OSError:
        return None
    return f


def _past_summary(s: Any, rec: dict, own: str) -> dict:
    roles = [str(r) for r in rec.get("roles") or []]
    other = next((r for r in roles if r != own), "")
    u, rv, sim, ag = (rec.get(k) or {} for k in ("utilities", "reserved_values", "similarity", "agents"))
    return {"id": rec.get("id"), "self_role": own, "opponent_role": other,
            "self_agent": ag.get(own) or (rec.get("styles") or {}).get(own, ""),
            "opponent_agent": ag.get(other) or (rec.get("styles") or {}).get(other, ""),
            "agreement": rec.get("agreement"), "ended_by": rec.get("ended_by", ""), "steps": rec.get("steps"),
            "self_utility": _num(u.get(own)), "opponent_utility": _num(u.get(other)),
            "self_reserved": _num(rv.get(own)), "opponent_reserved": _num(rv.get(other)),
            "self_similarity": _num(sim.get(own)), "opponent_similarity": _num(sim.get(other)),
            "n_offers": len([o for o in rec.get("offers") or [] if o.get("offer") is not None]),
            "n_messages": len([o for o in rec.get("offers") or [] if o.get("text")]),
            "agent_choice": rec.get("agent_choice") or {}}


def _past_state(token: str) -> dict:
    """The past negotiations of the example (``token``): those generated here, else its folder's file."""
    from hani2 import information as info
    from hani2 import past_negotiations as pn

    s, human_idx, _, folder = _shown(token)
    roles = _role_names(s)
    with _PAST_LOCK:
        job = dict(_PAST.get(token) or {})
    pf = _past_folder(folder)
    if job.get("status") in ("pending", "failed") or job.get("records") is not None:
        records, cond = job.get("records") or [], job.get("conditions")
        source = "saved" if job.get("saved") else "generated"
    else:
        records, cond = (info.load_past_file(pf) or []), info.load_past_conditions(pf)
        source = "file" if records else "none"
    participant = roles[human_idx] if human_idx is not None and 0 <= human_idx < len(roles) else roles[0]
    return {
        "status": job.get("status") or "ok", "error": job.get("error") or "", "source": source,
        "file": str(pf / info.PAST_FILE) if pf is not None and (pf / info.PAST_FILE).exists() else None,
        "can_save": pf is not None, "roles": roles, "participant_role": participant,
        "conditions": cond, "conditions_text": pn.conditions_text(cond),
        "negotiations": [_past_summary(s, r, str(r.get("self_role") or participant)) for r in records],
        "choices": list(pn.CHOICES), "agent_modes": list(pn.AGENT_MODES), "keep": list(pn.KEEP),
        "agents": pn.agent_options(), "default_count": pn.DEFAULT_COUNT,
    }


def _past_records(token: str) -> list[dict]:
    from hani2 import information as info

    _, _, _, folder = _shown(token)
    with _PAST_LOCK:
        job = _PAST.get(token) or {}
    if job.get("records") is not None:
        return list(job["records"])
    return info.load_past_file(_past_folder(folder)) or []


def past_detail(token: str, pid: str) -> dict:
    """One past negotiation of the example: its summary, every message (as a chat) and its plot."""
    import json as _json

    from hani2 import past_negotiations as pn

    s, human_idx, _, _ = _shown(token)
    rec = next((r for r in _past_records(token) if str(r.get("id")) == pid), None)
    if rec is None:
        raise HTTPException(404, f"no past negotiation {pid!r}")
    roles = _role_names(s)
    participant = roles[human_idx] if human_idx is not None and 0 <= human_idx < len(roles) else roles[0]
    own = str(rec.get("self_role") or participant)
    other = next((r for r in rec.get("roles") or [] if r != own), "")
    messages = []
    for o in rec.get("offers") or []:
        by = str(o.get("by"))
        messages.append({"round": int(o.get("step") or 0) + 1, "by": by, "side": "self" if by == own else "opponent",
                         "offer": o.get("offer"), "text": o.get("text"),
                         "self_utility": _num((o.get("utilities") or {}).get(own)),
                         "opponent_utility": _num((o.get("utilities") or {}).get(other))})
    fig = pn.utility_figure(s.outcome_space, rec, own, other, height=460)
    figure = _json.loads(fig.to_json())
    prefs = {}
    for r in (own, other):
        u = pn.ufun_from_data((rec.get("ufuns") or {}).get(r), s.outcome_space, r)
        if u is not None:
            from hani2.information import preference_part

            prefs[r] = preference_part(u, "full")
    return {"summary": _past_summary(s, rec, own), "messages": messages, "figure": figure,
            "keep": rec.get("keep", "full"), "preferences": prefs}


def generate_past(token: str, body: dict) -> dict:
    """Generate the example's past negotiations in the background with the conditions in ``body``
    (``count``, the six choices, ``keep``, ``n_steps``, ``noise``, ``seed``, ``roles``); a pool
    scenario's are written to its folder (``save`` false keeps them here only)."""
    from hani2 import information as info
    from hani2 import past_negotiations as pn

    s, _, _, folder = _shown(token)
    keys = ("count", "self_preferences", "opponent_preferences", "self_reserved", "opponent_reserved",
            "self_agent", "opponent_agent", "keep", "n_steps", "noise", "seed")
    try:
        settings = pn.settings_for(**{k: body.get(k) for k in keys if body.get(k) not in (None, "")})
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"bad conditions: {e}") from None
    if settings["count"] <= 0 or settings["count"] > 500:
        raise HTTPException(400, "count must be between 1 and 500")
    roles = [str(r) for r in (body.get("roles") or []) if str(r)] or None
    pf = _past_folder(folder) if body.get("save", True) else None
    with _PAST_LOCK:
        if (_PAST.get(token) or {}).get("status") == "pending":
            raise HTTPException(409, "past negotiations are already being generated for this example")
        _PAST[token] = {"status": "pending", "records": None}

    def run() -> None:
        try:
            recs, cond = pn.generate_for(s, settings, roles=roles,
                                         seed_text=f"{s.outcome_space.name}|{pf.name if pf else token}")
            if pf is not None:
                info.write_past_file(pf, recs, cond)
            with _PAST_LOCK:
                _PAST[token] = {"status": "ok", "records": recs, "conditions": cond, "saved": pf is not None}
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            with _PAST_LOCK:
                _PAST[token] = {"status": "failed", "records": None, "error": str(e)}

    threading.Thread(target=run, name="hani2-explorer-past", daemon=True).start()
    return _past_state(token)


@router.get("/api/admin/scenarios/past/{token}")
def admin_scenario_past(token: str):
    """The past negotiations of the example a details call just showed (by its ``plot_token``): the
    conditions they were generated under and a summary of each (``status`` ``pending`` while they
    are generated: poll)."""
    return _past_state(token)


@router.get("/api/admin/scenarios/past/{token}/{pid}")
def admin_scenario_past_one(token: str, pid: str):
    """One past negotiation of the example: every message and its 2D utility plot."""
    return past_detail(token, pid)


@router.post("/api/admin/scenarios/past/{token}")
def admin_scenario_past_generate(token: str, body: dict = Body(default_factory=dict)):
    """Generate past negotiations for the example under the conditions in the body."""
    return generate_past(token, body)
