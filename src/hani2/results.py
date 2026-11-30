"""Saving and reading negotiation results.

Per user directory ``<results root>/<user>/``:

* ``results.csv`` — one row per negotiation
* ``logs/<mechanism id>.csv`` — the full trace
* ``scenarios/<mechanism id>/`` — the scenario as negotiated
* ``mechanisms/<mechanism id>.json`` — mechanism parameters
"""

from __future__ import annotations

import json
from attrs import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from negmas.helpers.inout import add_records, dump
from negmas.preferences.ops import (
    calc_outcome_distances,
    calc_outcome_optimality,
    calc_scenario_stats,
    estimate_max_dist,
)
from negmas.sao import SAOMechanism, SAOState
from negmas.serialization import serialize

from hani2.config import results_root

TRACE_COLUMNS = ["time", "relative_time", "step", "negotiator", "offer", "responses", "state", "text", "data"]
DEFAULT_COLUMNS = ["scenario", "agent_type", "status", "ended_by", "human_utility", "agent_utility", "human_advantage", "nash_optimality", "ended_at"]


def negotiation_advantage(ufun, utility: float) -> float:
    """``(u - reserved) / (max - reserved)`` — the HAN *advantage* metric."""
    try:
        r = float(ufun.reserved_value)
    except Exception:
        r = float("nan")
    try:
        mn, mx = ufun.minmax()
        mn, mx = float(mn), float(mx)
    except Exception:
        return 0.0
    u = float(utility)
    if (np.isinf(r) and r < 0) or np.isnan(r):
        return u - mn if not np.isnan(mn) else 0.0
    if mx != r:
        return (u - r) / (mx - r)
    return 0.0


def _stamp(ss: dict[str, Any]) -> dict[str, str]:
    """The ``project`` and ``study`` columns (from the session, not the calling thread)."""
    from hani2 import projects

    sess = ss.get("_session")
    return projects.stamp(sess.study_ref) if sess is not None else projects.stamp()


#: columns naming who took part besides the human (added after the existing ones)
ATTRIBUTION_COLUMNS = ["assistant", "assistant_group", "assistant_class", "assistant_error", "opponent_group"]
#: the scheduling methods that chose the opponent, the Assistant and the scenario type
#: (see hani2.scheduling; "" when HANI2 did not schedule that part)
#: the experimental condition (see NegotiationSession.ablation_condition and hani2.evaluation.ablation)
CONDITION_COLUMNS = ["assistant_condition", "oracle", "opponent_info_tools", "autopilot_driver", "assistant_type"]


def _condition(ss: dict) -> dict[str, Any]:
    s = ss.get("_session")
    try:
        c = s.ablation_condition() if s is not None else {}
    except Exception:  # noqa: BLE001
        c = {}
    drv = c.get("autopilot_driver") or ""
    return dict(assistant_condition=c.get("assistant", ""), oracle=bool(c.get("oracle")),
                opponent_info_tools=bool(c.get("opponent_info_tools")),
                autopilot_driver=drv if ss.get("autopilot_used") else "",
                # copilot | advisor: the type of Assistant the study runs (see hani2.assistant_types)
                assistant_type=str(ss.get("assistant_type") or "copilot"))


SCHEDULING_COLUMNS = ["opponent_scheduling", "assistant_scheduling", "scenario_scheduling"]

#: the study's mode and how the negotiation was paired (see hani2.pairing): ``study_mode`` (the
#: planned mode), ``pairing`` (``cells``, ``order``, ``random``, ``fallback``, ``code`` or empty),
#: ``match_cell`` (``"<scenario>|<A>@0|<B>@1"``, the same in both rows), ``side`` (the human's ufun
#: index), the other side's Assistant, entrant and participant index, the human's Assistant entrant
#: and whether it is their own team's, the Assistant's position in the person's plan and the plan's
#: size (K), and whether the match joined people of two studies
PAIRED_COLUMNS = ["study_mode", "pairing", "match_cell", "side", "opponent_assistant", "opponent_assistant_entrant",
                  "opponent_participant", "assistant_entrant", "own_assistant", "assistant_position", "plan_size",
                  "cross_study"]


def paired_columns(ss: dict[str, Any]) -> dict[str, Any]:
    """The :data:`PAIRED_COLUMNS` of a negotiation (empty strings when they do not apply)."""
    match = bool(ss.get("match_id"))
    out: dict[str, Any] = {k: ss.get(k, "") for k in PAIRED_COLUMNS}
    out["study_mode"] = str(ss.get("study_mode") or "")
    out["pairing"] = str(ss.get("pairing") or "")
    out["side"] = ss.get("human_index", "")
    for k in ("match_cell", "opponent_assistant", "opponent_assistant_entrant", "opponent_participant"):
        out[k] = ss.get(k, "") if match else ""
    out["cross_study"] = bool(ss.get("cross_study")) if match else False
    for k in ("assistant_entrant", "own_assistant", "assistant_position", "plan_size"):
        v = ss.get(k, "")
        out[k] = "" if v is None else v
    return out


def _attribution(ss: dict[str, Any]) -> dict[str, str]:
    """The Assistant (spec, group, class, error), the opponent's group, the scheduling methods and
    the language models the session used (see :mod:`hani2.model_chain`)."""
    a = dict(ss.get("assistant_attribution") or {})
    out = {k: str(a.get(k) or "") for k in ATTRIBUTION_COLUMNS if k != "opponent_group"}
    out["opponent_group"] = str(ss.get("opponent_group") or "")
    out["opponent_scheduling"] = str(ss.get("opponent_scheduling") or "")
    out["assistant_scheduling"] = str(a.get("assistant_scheduling") or "")
    out["scenario_scheduling"] = str(ss.get("scenario_scheduling") or "")
    from hani2.model_chain import MODEL_COLUMNS, models_of

    models = models_of(ss)
    out.update(models.attribution() if models is not None else {k: "" for k in MODEL_COLUMNS})
    return out


#: self-hosted agents (see hani2.hosting): the version each side's host declared (a hint, never
#: checked) and how many calls to the hosts failed in the game ("" when no side is hosted). A hosted
#: side's ``<side>_llm`` holds ``remote:<provider/model>`` as its host reported it (unverified) and
#: ``<side>_llm_entry`` ``hosted:<name>@<version>``.
HOSTED_COLUMNS = ["assistant_version", "opponent_version", "hosted_failures"]


def _hosted(ss: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {k: "" for k in HOSTED_COLUMNS}
    fails, any_hosted = 0, False
    for side in ("assistant", "opponent"):
        h = ss.get(f"hosted_{side}")
        if not isinstance(h, dict):
            continue
        any_hosted = True
        ver = str(h.get("version") or "")
        out[f"{side}_version"] = ver
        out[f"{side}_llm"] = f"remote:{h['model']}" if h.get("model") else "remote"
        name = str(h.get("name") or "")
        name = name[len("remote:"):] if name.startswith("remote:") else name
        out[f"{side}_llm_entry"] = f"hosted:{name}" + (f"@{ver}" if ver else "")
        fails += int(h.get("failures") or 0)
    if any_hosted:
        out["hosted_failures"] = fails
    return out


def _han_provenance(ss: dict[str, Any], m: SAOMechanism) -> dict[str, Any]:
    """``opponent_han_year``, ``opponent_han_source`` and ``opponent_han_version`` when the AI
    opponent is a HAN agent (see :mod:`hani2.han_submissions`); empty otherwise."""
    from hani2 import han_submissions

    empty = {k: "" for k in han_submissions.PROVENANCE_COLUMNS}
    if ss.get("match_id"):
        return empty
    try:
        hi = int(ss.get("human_index", 0))
        others = [n for i, n in enumerate(m.negotiators) if i != hi]
        got = han_submissions.provenance(ss.get("last_partner_type"), str(ss.get("opponent_group") or ""),
                                         others[0] if len(others) == 1 else None)
        y = ss.get("group_han_year")
        if not got.get("opponent_han_year") and y and str(ss.get("last_partner_type") or "") in (ss.get("group_agents") or []):
            # an agent the group file names by class path, with the file's han_year
            got = {**got, "opponent_han_year": int(y), "opponent_han_source": han_submissions.SOURCE_GROUP_FILE}
        return got
    except Exception as e:  # noqa: BLE001 — the row is written anyway
        print(f"[hani2] could not tell the HAN agent's source: {e}")
        return empty


#: who sat in the human seat: ``mode`` (``simulated`` for a simulated participant, see
#: :mod:`hani2.simulator`), ``participant_type`` (from the pre-questionnaire, or the persona's
#: difficulty), ``persona`` and, for simulated participants, ``goal_met`` and ``sim_invalid`` (why the
#: trial says nothing about the Assistant, ``""`` when it is valid)
#: the look of the Assistant and the opponent in this negotiation (env.json → interface.vary_appearance,
#: see hani2.appearance): a colour and an icon key each, empty when that side kept the usual look
APPEARANCE_COLUMNS = ["assistant_color", "assistant_icon", "opponent_color", "opponent_icon"]


def _appearance(ss: dict[str, Any]) -> dict[str, str]:
    look = ss.get("appearance") or {}
    out = {k: "" for k in APPEARANCE_COLUMNS}
    for who in ("assistant", "opponent"):
        side = look.get(who) or {}
        out[f"{who}_color"] = str(side.get("color") or "")
        out[f"{who}_icon"] = str(side.get("icon") or "")
    return out


PARTICIPANT_COLUMNS = ["mode", "participant_type", "persona", "goal_met", "sim_invalid"]


def _participant(ss: dict[str, Any], ufun, utility: float, agreed: bool) -> dict[str, Any]:
    mode = str(ss.get("mode") or "")
    out: dict[str, Any] = {"mode": mode, "participant_type": str(ss.get("participant_type") or ""),
                           "persona": str(ss.get("persona") or ""), "goal_met": "",
                           "sim_invalid": str(ss.get("sim_invalid") or "")}
    if mode == "simulated" and not out["sim_invalid"]:
        rv = ss.get("persona_reservation")
        try:
            rv = float(ufun.reserved_value) if rv is None else float(rv)
        except Exception:
            rv = 0.0
        out["goal_met"] = bool(agreed and utility >= rv - 1e-9)
    return out


def is_simulated(df: pd.DataFrame) -> pd.Series:
    """Rows of simulated participants (``mode == simulated`` or a ``sim_`` user); rows written
    before the ``mode`` column existed count as human."""
    if df is None or len(df) == 0:
        return pd.Series([], dtype=bool)
    sim = pd.Series(False, index=df.index)
    if "mode" in df:
        sim |= df["mode"].astype(str) == "simulated"
    if "user" in df:
        sim |= df["user"].astype(str).str.startswith("sim_")
    return sim


def is_practice(df: pd.DataFrame) -> pd.Series:
    """Rows of practice rounds (``practice`` true); they never count towards scores or ranks."""
    if df is None or len(df) == 0 or "practice" not in df:
        return pd.Series(False, index=None if df is None else df.index, dtype=bool)
    return df["practice"].astype(str).str.lower().isin(["true", "1", "1.0"])


def _state_record(state: Any) -> dict[str, Any]:
    """The mechanism state as columns, with any stored key or token masked in its error texts."""
    d = asdict(state)
    if d.get("error_details"):
        from hani2.connections import redact

        d["error_details"] = redact(d["error_details"])
    return d


def get_status(state: SAOState) -> str:
    if state.agreement is not None:
        return "success"
    if state.broken:
        return "broken"
    if state.timedout:
        return "timedout"
    if state.has_error:
        return "erred"
    return "ended"


def _information(ss: dict[str, Any], m: Any = None) -> dict[str, Any]:
    """The round's information split as flat columns (none when nothing was split; see hani2.information).
    ``constraints_met``: whether the agreement keeps the hidden constraints of the briefings."""
    rec = ss.get("information") or {}
    if not rec.get("split"):
        return {}
    extra: dict[str, Any] = {}
    if rec.get("constraints"):
        from hani2.information import check_constraints

        agreement = getattr(m, "agreement", None)
        issues = list(ss["scenario"].outcome_space.issues) if ss.get("scenario") is not None else []
        agr = {str(i.name): v for i, v in zip(issues, agreement)} if agreement is not None else None
        met, bad = check_constraints(rec["constraints"], agr)
        extra = {"constraints_met": met, "constraint_violations": len(bad) if met is not None else None}
    return extra | {
        "information_split": True,
        "info_human_preferences": rec.get("human_preferences"),
        "info_assistant_preferences": rec.get("assistant_preferences"),
        "info_human_reserved_value": rec.get("human_reserved_value"),
        "info_assistant_reserved_value": rec.get("assistant_reserved_value"),
        "info_past_negotiations": rec.get("past_negotiations"),
        "info_past_source": rec.get("past_source"),
        "info_human_past": ",".join(rec.get("human_past") or []),
        "info_assistant_past": ",".join(rec.get("assistant_past") or []),
        "info_market_research": rec.get("market_research"),
        # ids and audiences only: the texts are private (they are in the recording)
        "info_briefings": ",".join(f"{b['id']}:{b['to']}" for b in rec.get("briefings") or []),
        "info_human_only_issues": ",".join(rec.get("human_only_issues") or []),
        "info_human_only_actions": ",".join(rec.get("human_only_actions") or []),
    }


def _counted(ss: dict[str, Any]) -> bool:
    """Whether the human is counted (see :func:`hani2.assignment.counts_as_human`); ``True`` without a session."""
    s = ss.get("_session")
    if s is None:
        return True
    try:
        from hani2 import assignment

        return bool(assignment.counts_as_human(s))
    except Exception:  # noqa: BLE001
        return True


def save_result(ss: dict[str, Any], m: SAOMechanism) -> tuple[dict, dict]:
    """Write all result files for a finished negotiation.

    Returns ``(row, summary)`` where ``summary`` has ``n_human_actions``,
    ``status``, ``ended_by``, ``agent_failed`` and ``agent_error``.
    """
    scenario = ss["scenario"]
    ufuns = scenario.ufuns
    human_index = ss["human_index"]
    human_ufun = ss["human_ufun"]
    utils = tuple(u(m.agreement) for u in ufuns)
    human_utility = float(human_ufun(m.agreement))
    human_advantage = negotiation_advantage(human_ufun, human_utility)
    agent_utility = float(sum(u(m.agreement) for i, u in enumerate(ufuns) if i != human_index))
    human_id = str(ss.get("human_id", ""))

    agent_failed = bool(getattr(m.state, "has_error", False)) and (
        str(getattr(m.state, "erred_negotiator", "")) != human_id
    )
    agent_error = ""
    if agent_failed:
        from hani2.connections import redact

        agent_error = redact(str(getattr(m.state, "error_details", "")) or "agent raised an exception")
        try:
            agent_utility = float(ufuns[1 - human_index].minmax()[0])
        except Exception:
            agent_utility = 0.0

    agent_type = str(ss.get("last_partner_type", "")).strip() or "+".join(
        type(n).__name__ for i, n in enumerate(m.negotiators) if i != human_index
    )

    n_human_actions = 0
    step_times: list[float] = []
    for row in m.full_trace:
        if len(row) > 3 and str(row[3]) == human_id:
            n_human_actions += 1
            try:
                step_times.append(float(row[1]))
            except (TypeError, ValueError):
                pass
    per_round, prev = [], 0.0
    for t in step_times:
        per_round.append(round(max(0.0, t - prev), 3))
        prev = t

    status = get_status(m.state)
    if status == "success":
        n_human_actions = max(n_human_actions, 1)
    ended_by = ""
    if status == "broken":
        ended_by = "human" if ss.get("human_ended_negotiation") else "agent"
    elif status == "success":
        last = ""
        for row in reversed(m.full_trace):
            if len(row) > 4 and row[4] is not None:
                last = str(row[3])
                break
        ended_by = "agent" if last == human_id else ("human" if last else "")
    if agent_failed:
        status, ended_by = "agent_failed", "agent"

    try:
        stats = calc_scenario_stats(ufuns)
        optimality = asdict(
            calc_outcome_optimality(calc_outcome_distances(utils, stats), stats, estimate_max_dist(ufuns))
        )
    except Exception as e:  # pragma: no cover - continuous / huge spaces
        print(f"[hani2] could not compute optimality: {e}")
        optimality = {}

    now = datetime.now()
    load_at, start_at = ss.get("load_at_dt"), ss.get("start_at_dt")
    scenario_name = str(scenario.outcome_space.name).split("/")[-1].split(".")[0]
    row = serialize(
        dict(ss.get("scenario_info") or {})
        | dict(
            scenario=scenario_name,
            human_index=human_index,
            human_id=human_id,
            user=ss["user"],
            agent_type=agent_type,
            agreement=m.agreement,
            human_utility=human_utility,
            human_advantage=human_advantage,
            agent_utility=agent_utility,
            welfare=human_utility + agent_utility,
            ended_at=str(now),
            status=status,
            ended_by=ended_by,
            agent_error=agent_error,
            mechanism_name=m.name,
            mechanism_id=m.id,
            practice=bool(ss.get("is_practice_round", False)),
            n_human_actions=n_human_actions,
            load_at=load_at.isoformat() if load_at else "",
            start_at=start_at.isoformat() if start_at else "",
            load_to_start_seconds=round((start_at - load_at).total_seconds(), 3) if load_at and start_at else None,
            duration_seconds=round((now - start_at).total_seconds(), 3) if start_at else None,
            per_round_times=json.dumps(per_round),
            view_mode=ss.get("view_mode", ""),
            view_source=ss.get("view_source", ""),
            user_agent=ss.get("user_agent", ""),
            device=ss.get("device", ""),
            orientation=ss.get("orientation", ""),
            support_agent=bool(ss.get("support_agent_used", False)),
            autopilot=bool(ss.get("autopilot_used", False)),
            # a human opponent (hani2.matches): both participants' rows share match_id and mechanism_id
            opponent_kind=str(ss.get("last_partner_type") or "human") if ss.get("match_id") else "agent",
            match_id=ss.get("match_id") or "",
            opponent_user=ss.get("opponent_user") or "",
            # who left a human-opponent negotiation: "self", "opponent" or ""
            abandoned=ss.get("match_abandoned") or "",
            # a guest who came through an invitation (hani2.sso): who invited them, else empty
            invited_by=ss.get("invited_by") or "",
            # whether the game counts for boards and balance (not an admin, a playground or a test run)
            counted=_counted(ss),
        )
        | _condition(ss)
        | _attribution(ss)
        | _hosted(ss)
        | _han_provenance(ss, m)
        | paired_columns(ss)
        | _participant(ss, human_ufun, human_utility, m.agreement is not None)
        | _appearance(ss)
        | _information(ss, m)
        | _stamp(ss)
        | _state_record(m.state)
        | {k: v for k, v in asdict(m.nmi).items() if not k.startswith("_") and not k.startswith("outcome_space")}
        | optimality,
        python_class_identifier="type",
    )
    user_path: Path = ss["user_path"]
    user_path.mkdir(parents=True, exist_ok=True)
    add_records(user_path / "results.csv", [row])
    try:
        (user_path / "logs").mkdir(exist_ok=True, parents=True)
        pd.DataFrame.from_records(m.full_trace, columns=TRACE_COLUMNS).to_csv(
            user_path / "logs" / f"{m.id}.csv", index=True, index_label="index"
        )
        sdir = user_path / "scenarios" / f"{m.id}"
        from hani2.scenario_store import save_scenario

        if ss.get("scenario_evaluation") is not None:  # put back the evaluation criteria taken out at load
            import copy

            scenario = copy.copy(scenario)
            scenario.info = {**(scenario.info or {}), "evaluation": ss["scenario_evaluation"]}
        save_scenario(scenario, sdir)  # the same files as the pool slot it came from
        (user_path / "mechanisms").mkdir(exist_ok=True, parents=True)
        dump(
            dict(
                id=m.nmi.id,
                end_on_no_response=m.nmi.end_on_no_response,
                one_offer_per_step=m.nmi.one_offer_per_step,
                n_outcomes=m.nmi.n_outcomes,
                time_limit=m.nmi.time_limit,
                pend=m.nmi.pend,
                pend_per_second=m.nmi.pend_per_second,
                step_time_limit=m.nmi.step_time_limit,
                negotiator_time_limit=m.nmi.negotiator_time_limit,
                n_steps=m.nmi.n_steps,
            ),
            user_path / "mechanisms" / f"{m.id}.json",
        )
    except Exception as e:  # pragma: no cover
        print(f"[hani2] could not save trace/scenario: {e}")
    summary = dict(
        n_human_actions=n_human_actions,
        status=status,
        ended_by=ended_by,
        agent_failed=agent_failed,
        agent_error=agent_error,
        human_utility=human_utility,
        agent_utility=agent_utility,
        human_advantage=human_advantage,
    )
    return row, summary


# --------------------------------------------------------------------------- #
# Reading                                                                      #
# --------------------------------------------------------------------------- #
def read_user_results(user: str) -> pd.DataFrame:
    f = results_root() / user / "results.csv"
    if not f.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(f, index_col=None)
    except Exception:
        return pd.DataFrame()


def read_all_results() -> pd.DataFrame:
    frames = []
    for d in sorted(results_root().glob("*")):
        f = d / "results.csv"
        if f.is_file():
            try:
                frames.append(pd.read_csv(f, index_col=None))
            except Exception:
                pass
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def scenario_scores(df: pd.DataFrame, normalize_by_time: bool = False) -> tuple[float, dict[str, tuple[float, int]]]:
    """The participant score: per scenario the mean of the best (≤3) results excluding
    the worst one, averaged over scenarios (×100)."""
    scores: dict[str, tuple[float, int]] = {}
    if df is None or len(df) == 0 or "scenario" not in df:
        return 0.0, scores
    for s in df["scenario"].unique():
        lst = sorted(df[df["scenario"] == s]["human_utility"].astype(float).tolist(), reverse=True)
        n = len(lst)
        if n < 2:
            scores[str(s)] = (0.0, n)
            continue
        best = lst[:-1][:3]
        scores[str(s)] = (sum(best) / len(best) if best else 0.0, n)
    score = 100 * sum(v for v, _ in scores.values()) / len(scores) if scores else 0.0
    if normalize_by_time and "time" in df:
        base = df["time"].sum()
        score = 0.0 if base < 1e-3 else score / base
    return score, scores


def _types(df: pd.DataFrame) -> pd.Series:
    if "participant_type" not in df:
        return pd.Series("", index=df.index)
    return df["participant_type"].fillna("").astype(str).replace("nan", "")


def leaderboard(df: pd.DataFrame, participant_type: str | None = None) -> list[dict]:
    """Human participants ranked by score; simulated participants are never ranked here (see
    :func:`simulated_leaderboard`). Each row has the user's ``participant_type`` (from the
    pre-questionnaire, ``""`` when unknown); pass one to rank only that stratum. Practice rounds
    are left out."""
    if df is None or len(df) == 0 or "user" not in df:
        return []
    df = df[~is_simulated(df) & ~is_practice(df)]
    types = _types(df)
    if participant_type is not None:
        df, types = df[types == participant_type], types[types == participant_type]
    out = []
    for user in df["user"].unique():
        mask = df["user"] == user
        sub = df[mask]
        score, _ = scenario_scores(sub)
        known = [t for t in types[mask] if t]
        out.append(dict(user=str(user), score=score, negotiations=len(sub),
                        mean_utility=float(sub["human_utility"].astype(float).mean()),
                        participant_type=known[-1] if known else ""))
    return sorted(out, key=lambda r: -r["score"])


def leaderboard_by_type(df: pd.DataFrame) -> dict[str, list[dict]]:
    """The human leaderboard stratified by participant type (``""``: type unknown)."""
    if df is None or len(df) == 0 or "user" not in df:
        return {}
    df = df[~is_simulated(df) & ~is_practice(df)]
    return {t: leaderboard(df, t) for t in sorted(set(_types(df)))}


def simulated_leaderboard(df: pd.DataFrame, max_k: int = 4) -> list[dict]:
    """The qualifying table of simulated runs: per Assistant and persona, the valid trials, the goal
    rate (a deal worth at least the persona's reservation value) and pass^k per scenario, averaged.
    Every run of an Assistant spec is pooled; invalid trials are left out."""
    if df is None or len(df) == 0:
        return []
    df = df[is_simulated(df)]
    if len(df) == 0:
        return []
    from hani2.evaluation import pass_hat_k

    # invalid trials (time-outs, simulator failures, failing opponents) say nothing about the Assistant
    bad = pd.Series(False, index=df.index)
    if "sim_invalid" in df:
        bad |= df["sim_invalid"].fillna("").astype(str).replace("nan", "") != ""
    if "status" in df:
        bad |= df["status"].astype(str).isin(["agent_failed", "erred"])
    df = df[~bad]
    if len(df) == 0:
        return []

    who = df["assistant"].fillna("").astype(str) if "assistant" in df else pd.Series("", index=df.index)
    persona = df["persona"].fillna("").astype(str) if "persona" in df else df["user"].astype(str).str[4:]
    goal = df["goal_met"].astype(str).str.lower().isin(["true", "1", "1.0"]) if "goal_met" in df \
        else pd.Series(False, index=df.index)
    out = []
    for (a, p), idx in df.groupby([who, persona]).groups.items():
        sub, ok = df.loc[idx], goal.loc[idx]
        row = dict(assistant=a or "(none)", persona=p, participant_type=_types(sub).iloc[-1], trials=len(sub),
                   goal_rate=float(ok.mean()), mean_utility=float(sub["human_utility"].astype(float).mean()))
        per = {s: ok[sub["scenario"] == s].tolist() for s in sub["scenario"].unique()}
        kmax = min([max_k] + [len(v) for v in per.values()])
        for k in range(1, kmax + 1):
            row[f"pass^{k}"] = float(np.mean([pass_hat_k(len(v), sum(v), k) for v in per.values()]))
        out.append(row)
    return sorted(out, key=lambda r: (r["persona"], -r["goal_rate"]))
