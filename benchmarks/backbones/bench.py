"""Backbone benchmark: one Ollama Cloud model per process, in the Assistant role or the opponent role.

    .venv/bin/python benchmarks/backbones/bench.py assistant glm-5.3 --plan pilot
    .venv/bin/python benchmarks/backbones/bench.py opponent  glm-5.3 --plan full
    .venv/bin/python benchmarks/backbones/bench.py control   none    --plan full   # no Assistant, same cells

Every trial is a real HANI2 session (hani2.simulator.simulate). The human seat is a simulated
participant; the model under test is routed through a private HANI2_HOME whose settings/models.json
names it (single entry, no fallback, so a failure counts against the model):

* assistant role: chain `assistant` = candidate; the built-in Assistant advises proactively on every
  turn; opponents are classic (non-LLM) negotiators; the LLM persona uses the fixed PERSONA_MODEL.
* opponent role: chain `opponent` = candidate, opponent spec `LLMNegotiator` (a pure LLM negotiator,
  like the HAN personality-adjusted personas); no Assistant; scripted personas on the human seat.

Each trial appends one JSON line to results/<role>-<model>.jsonl as soon as it ends. Every
litellm call is wrapped to time it and count empty replies, errors and rate limits per model.
The API key is read from OLLAMA_API_KEY and never written.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).parent
RESULTS = HERE / "results"
PERSONA_MODEL = "mimo-v2.6-flash"      # fixed model of the LLM persona (never an Assistant candidate)
PROACTIVE = {"on_negotiation_started": True, "on_action_requested": True, "on_negotiation_ended": False}

PLANS = {
    # role -> list of (scenario, persona, opponent, seed)
    "pilot": {
        "assistant": [("Trade", "skeptic", "BoulwareTBNegotiator", 1), ("Trade", "llm", "BoulwareTBNegotiator", 1)],
        "opponent": [("Trade", "skeptic", "negmas_llm.LLMNegotiator", 1), ("Trade", "stubborn", "negmas_llm.LLMNegotiator", 1)],
    },
    "full": {
        "assistant": [(sc, p, "BoulwareTBNegotiator", seed) for seed in (1, 2) for sc in ("Trade", "Island", "Grocery")
                      for p in ("skeptic", "stubborn", "llm")],
        "opponent": [(sc, p, "negmas_llm.LLMNegotiator", seed) for seed in (1, 2) for sc in ("Trade", "Island", "Grocery")
                     for p in ("follower", "skeptic", "stubborn")],
    },
}
for _p in PLANS.values():
    _p["control"] = _p["assistant_opt"] = _p["assistant"]
OPTIMISED = {"compact_state": True, "keep_states": 1, "short_tool_descriptions": True}

# ---------------------------------------------------------------- per-call accounting (litellm wrapper)
CALLS: list[dict] = []
_lock = threading.Lock()


def _install_wrapper() -> None:
    import litellm

    orig = litellm.completion

    def wrapped(*a, **kw):
        t0 = time.time()
        rec = {"model": str(kw.get("model", "")).split("/")[-1], "tools": bool(kw.get("tools"))}
        try:
            r = orig(*a, **kw)
        except Exception as e:  # noqa: BLE001
            msg = str(e).replace(os.environ.get("OLLAMA_API_KEY", "\0"), "<key>")
            rec.update(latency=time.time() - t0, error=type(e).__name__,
                       rate_limited="429" in msg or "rate limit" in msg.lower() or "too many" in msg.lower())
            with _lock:
                CALLS.append(rec)
            raise
        try:
            m = r.choices[0].message
            tcs = getattr(m, "tool_calls", None) or []
            u = getattr(r, "usage", None)
            rec.update(latency=time.time() - t0, empty=not (m.content or "").strip() and not tcs,
                       prompt_tokens=int(getattr(u, "prompt_tokens", 0) or 0),
                       completion_tokens=int(getattr(u, "completion_tokens", 0) or 0))
        except Exception:  # noqa: BLE001
            rec.update(latency=time.time() - t0, empty=True)
        with _lock:
            CALLS.append(rec)
        return r

    litellm.completion = wrapped


def _stats(calls: list[dict]) -> dict:
    lat = sorted(c["latency"] for c in calls if "error" not in c)
    q = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 2) if lat else None  # noqa: E731
    return {"calls": len(calls), "errors": sum("error" in c for c in calls),
            "rate_limited": sum(bool(c.get("rate_limited")) for c in calls),
            "empty": sum(bool(c.get("empty")) for c in calls),
            "lat_median": q(0.5), "lat_p90": q(0.9),
            "prompt_tokens": sum(c.get("prompt_tokens", 0) for c in calls),
            "completion_tokens": sum(c.get("completion_tokens", 0) for c in calls)}


# ---------------------------------------------------------------- one model, one role
def _home(role: str, model: str) -> str:
    home = tempfile.mkdtemp(prefix=f"bb-{role}-")
    chains = {"default": [{"provider": "ollama_cloud", "model": PERSONA_MODEL}]}
    if role in ("assistant", "assistant_opt"):
        chains["assistant"] = [{"provider": "ollama_cloud", "model": model}]
    elif role == "opponent":
        chains["opponent"] = [{"provider": "ollama_cloud", "model": model}]
    (Path(home) / "settings").mkdir(parents=True)
    (Path(home) / "settings" / "models.json").write_text(json.dumps(chains))
    return home


def _summary(rec_path: str | None) -> dict:
    if not rec_path:
        return {}
    from hani2.recording.format import read_records

    out = {}
    for r in read_records(rec_path):
        if r.get("k") == "result":
            s = r.get("summary") or {}
            for k in ("human_utility", "agent_utility", "human_advantage", "agent_advantage", "welfare",
                      "nash_distance", "pareto_distance", "kalai_distance", "n_human_actions", "ended_by",
                      "agent_failed", "agent_error"):
                if k in s:
                    out[k] = s[k]
        if r.get("k") == "fn":
            out["assistant_fn_calls"] = out.get("assistant_fn_calls", 0) + 1
            if (r.get("result") or {}).get("ok") is False:
                out["assistant_fn_errors"] = out.get("assistant_fn_errors", 0) + 1
    return out


def run(role: str, model: str, plan: str) -> None:
    os.environ["HANI2_HOME"] = _home(role, model)
    _install_wrapper()
    from hani2.simulator import simulate

    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{role}-{model.replace(':', '_')}.jsonl"
    done = set()
    if out.exists():
        for line in out.read_text().splitlines():
            r = json.loads(line)
            done.add((r["scenario"], r["persona"], r["opponent"], r["seed"]))
    for sc, persona, opp, seed in PLANS[plan][role]:
        if (sc, persona, opp, seed) in done:
            continue
        settings = {"mode": "off"} if role in ("opponent", "control") else {"proactive": PROACTIVE}
        if role == "assistant_opt":
            settings["prompt"] = OPTIMISED
        pkw = {"model": PERSONA_MODEL, "provider": "ollama_cloud"} if persona == "llm" else {}
        start = len(CALLS)
        t0 = time.time()
        row = {"role": role, "model": model, "plan": plan, "scenario": sc, "persona": persona, "opponent": opp,
               "seed": seed, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            tr = simulate(persona, scenario=sc, opponent=opp, seed=seed, n_steps=20, assistant_settings=settings,
                          timeout=900.0, assistant_timeout=180.0, **pkw)
            row.update(status=tr.status, deal=tr.agreement is not None, human_utility=tr.human_utility,
                       goal_met=tr.goal_met, valid=tr.valid, invalid_reason=tr.invalid_reason, turns=tr.turns,
                       suggestions_seen=tr.suggestions_seen, suggestions_taken=tr.suggestions_taken)
            row.update(_summary(tr.recording))
        except Exception as e:  # noqa: BLE001
            row.update(status="crash", valid=False, invalid_reason=f"{type(e).__name__}: {str(e)[:200]}",
                       trace=traceback.format_exc()[-800:])
        row["wall_s"] = round(time.time() - t0, 1)
        calls = CALLS[start:]
        row["llm_candidate"] = _stats([c for c in calls if c["model"] == model]) if role != "control" else {}
        row["llm_persona"] = _stats([c for c in calls if c["model"] == PERSONA_MODEL])
        with out.open("a") as f:
            f.write(json.dumps(row, default=str) + "\n")
        print(f"[{model} {role}] {sc}/{persona}/{opp}/s{seed}: {row.get('status')} deal={row.get('deal')} "
              f"hu={row.get('human_utility')} calls={row['llm_candidate'].get('calls')} {row['wall_s']}s", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("role", choices=["assistant", "assistant_opt", "opponent", "control"])
    ap.add_argument("model")
    ap.add_argument("--plan", default="pilot", choices=list(PLANS))
    a = ap.parse_args()
    run(a.role, a.model, a.plan)
