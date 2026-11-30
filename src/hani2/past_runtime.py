"""Past negotiations generated at run time: with the opponent the participant is facing
(``opponent_agent: runtime``) or the participant's Assistant on autopilot (``self_agent:
runtime``); see :mod:`hani2.past_negotiations`.

They can only be played once the negotiation's opponent is known, so the session starts them
when it makes the negotiation (:func:`start`) and they arrive in the background: until then the
round's information state says ``past_pending``. The Assistant plays your side in a headless
session of its own (:func:`assistant_runner`) that writes no result, recording or event, and
whose own past negotiations are switched off.
"""

from __future__ import annotations

import copy
import threading
import time
import traceback
import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from hani2.session import NegotiationSession

__all__ = ["runtime_agents", "start", "assistant_runner"]

#: how long one past negotiation played by the Assistant may take (seconds)
ASSISTANT_TIMEOUT = 600.0
_CACHE: dict[str, list[dict[str, Any]]] = {}
_LOCK = threading.Lock()


def runtime_agents(session: "NegotiationSession", partner: Any) -> tuple[dict[str, str | None], list[str]]:
    """The run-time agents of this negotiation (``{"opponent": spec, "self": spec}``) and warnings
    for those that cannot be used (they then vary as in ``variable``)."""
    from hani2 import matches
    from hani2.support_agent import autopilot as ap

    warnings: list[str] = []
    opp: str | None = None
    if partner is None or matches.is_human(partner) or session.match is not None:
        warnings.append("the opponent is a person, who cannot play past negotiations: their opponents vary instead")
    elif str(session.ss.get("last_partner_type") or "").startswith("remote:") or session.ss.get("hosted_opponent"):
        warnings.append("a self-hosted opponent does not play past negotiations: their opponents vary instead")
    else:
        opp = partner if isinstance(partner, str) else getattr(partner, "__module__", "") + ":" + getattr(partner, "__name__", "")
    me: str | None = None
    try:
        drv = ap.resolve_driver(session)
    except Exception:  # noqa: BLE001
        drv = None
    if drv and ap.is_negotiator_driver(drv):
        me = str(drv)
    elif drv and session.support_agent is not None and not session.is_advisor:
        me = "Assistant"
    else:
        warnings.append("no Assistant or autopilot negotiator can play your side (an Advisor does not negotiate): "
                        "your side's negotiators vary instead")
    return {"opponent": opp, "self": me}, warnings


def start(session: "NegotiationSession", partner: Any) -> None:
    """Generate this round's run-time past negotiations in the background (when it has any)."""
    st = session.information
    if not st.past_pending:
        return
    scenario = session.scenario
    runtime, warnings = runtime_agents(session, partner)
    st.warnings.extend(warnings)
    from hani2.past_negotiations import realised

    if st.past_conditions:  # what is played, not only what was asked for
        st.past_conditions = {**realised(st.past_conditions, runtime), "count": st.past_conditions.get("count")}
    from hani2 import information as info

    p = dict(st.settings["past_negotiations"])
    sdir = session.ss.get("scenario_dir")
    key = (f"{sdir}|{session.human_index}|{st.human_role}|{sorted(p.items(), key=str)}|{sorted(runtime.items(), key=str)}"
           if sdir else None)

    def run() -> None:
        records: list[dict[str, Any]] = []
        error = ""
        try:
            with _LOCK:
                cached = copy.deepcopy(_CACHE.get(key)) if key else None
            if cached is not None:
                records = cached
            else:
                runner = assistant_runner(session) if runtime.get("self") == "Assistant" else None
                records = info.simulate_past_negotiations(
                    scenario, {**p, "human_role": st.human_role}, runtime=runtime, self_runner=runner,
                    models=getattr(session, "models", None),
                    seed_text=f"{getattr(scenario.outcome_space, 'name', '')}|{sdir or ''}|{st.human_role}")
                if key and records:
                    with _LOCK:
                        if len(_CACHE) > 64:
                            _CACHE.clear()
                        _CACHE[key] = copy.deepcopy(records)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            error = str(e)
        with session.lock:
            if session.information is not st:
                return  # the round is over: these records were for it
            st.set_past(records)
            st.past_pending = False
            st.past_error = error or ("" if records else "no past negotiation could be played")
            if st.past_error:
                st.warnings.append(f"past negotiations: {st.past_error}")
            session.ss["information"] = st.record()
        try:
            for t in list(session.tools):
                session.tool_changed(t)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        session.push_state()

    threading.Thread(target=run, name=f"hani2-past-{session.sid[:12]}", daemon=True).start()


def assistant_runner(parent: "NegotiationSession"):
    """A :data:`hani2.past_negotiations.SelfRunner` that plays your side with ``parent``'s
    Assistant on autopilot, in a headless session of its own per negotiation."""
    from hani2.testing import TestSession

    class _PastSession(TestSession):
        """A headless session that records nothing: no result row, recording, evaluation or event."""

        def _finish(self) -> None:  # type: ignore[override]
            with self.lock:
                if self.phase not in ("running", "starting"):
                    return
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                self._record_new_trace()
                self.phase = "ended"
                self.ss["negotiation_running"] = False

    def run(scenario, ufuns, roles, si, opponent_spec, n_steps) -> dict:
        from hani2.information import InformationState
        from hani2.support_agent.runtime import create_support_agent_for
        from hani2.testing import _Collector

        # a throwaway user (its results folder is removed afterwards); events.SILENT_PREFIX keeps the
        # session out of the event log and the recordings
        tag = uuid.uuid4().hex[:10]
        user = f"_past_{tag}"
        s = _PastSession(f"past:{tag}", user, mode="simulated", query={"opponents": str(opponent_spec)},
                         hub=_Collector(), study=parent.study_ref)
        folder = s.ss["user_path"]  # in the study's results folder
        try:
            s.trust_url_opponents = True  # the opponent spec comes from this server, not a browser
            s.admin_prefs["n_steps"] = n_steps
            s.admin_prefs["time_limit"] = None
            settings = {**(parent.assistant_settings or {}), "mode": "on"}
            s.support_agent = create_support_agent_for(s, choice=parent.assistant_choice, settings=settings)
            if s.support_agent is None:
                raise RuntimeError("the Assistant could not be started for a past negotiation")
            s.recorder = None
            s.admin_prefs["information"] = {"past_negotiations": {"enabled": False}}
            sc = copy.copy(scenario)  # the same outcome space, the past parties' preferences
            sc.ufuns = tuple(ufuns)
            sc.mechanism_params = dict(getattr(scenario, "mechanism_params", None) or {})
            sc.info = dict(getattr(scenario, "info", None) or {})
            with s.lock:
                s.ss["scenario"] = sc
                s.ss["scenario_info"] = dict(parent.ss.get("scenario_info") or {})
                s.ss["scenario_dir"] = None
                s.ss["scenario_type"] = parent.ss.get("scenario_type")
                s.ss["outcome_display"] = parent.ss.get("outcome_display")
                s.ss["human_index"] = si
                s.ss["human_ufun"] = sc.ufuns[si]
                s.ss["human_id"] = f"{roles[si]} (You)"
                s.ss["mechanism"] = None
                s.information = InformationState()
                s.round_plan = {}
                s.history = []
                s.phase = "ready"
            s.autopilot_active = True
            s.support_agent.set_autopilot(True)
            s.start()
            deadline = time.time() + ASSISTANT_TIMEOUT
            while time.time() < deadline and s.phase in ("running", "starting"):
                time.sleep(0.05)
            m = s.mechanism
            if m is None:
                raise RuntimeError("the past negotiation did not start")
            names = {f"{roles[si]} (You)": roles[si], f"{roles[1 - si]} (AI)": roles[1 - si]}
            trace = []
            for row in m.full_trace:
                text = row.text or (row.data.get("text") if isinstance(row.data, dict) else None)
                trace.append((int(row.step), names.get(str(row.negotiator), str(row.negotiator)), row.offer,
                              str(text) if text else None))
            st = m.state
            ended = ("agreement" if st.agreement is not None else "timeout" if st.timedout else "ended")
            return {"steps": int(st.step), "agreement": st.agreement, "trace": trace, "ended_by": ended}
        finally:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            import shutil

            shutil.rmtree(folder, ignore_errors=True)

    return run
