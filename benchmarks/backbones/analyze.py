"""Aggregate results/*.jsonl into the tables of the benchmark report (Markdown on stdout).

    .venv/bin/python benchmarks/backbones/analyze.py > benchmarks/backbones/tables.md
"""
from __future__ import annotations

import json
import random
import statistics as st
from collections import defaultdict
from pathlib import Path

RES = Path(__file__).parent / "results"


def load(role: str) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for f in sorted(RES.glob(f"{role}-*.jsonl")):
        for line in f.read_text().splitlines():
            r = json.loads(line)
            out[r["model"]].append(r)
    return out


def mean(xs):
    xs = [x for x in xs if x is not None]
    return st.mean(xs) if xs else None


def boot_ci(xs, n=2000, seed=0):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return None
    rnd = random.Random(seed)
    ms = sorted(st.mean(rnd.choices(xs, k=len(xs))) for _ in range(n))
    return ms[int(0.025 * n)], ms[int(0.975 * n)]


def pct(x):
    return "—" if x is None else f"{100 * x:.0f}%"


def f2(x):
    return "—" if x is None else f"{x:.2f}"


def calls_stats(rows, key="llm_candidate"):
    c = [r.get(key) or {} for r in rows]
    n = sum(x.get("calls", 0) for x in c)
    return {
        "calls_per_neg": n / len(rows) if rows else 0,
        "err_rate": (sum(x.get("errors", 0) for x in c) / n) if n else None,
        "empty_rate": (sum(x.get("empty", 0) for x in c) / n) if n else None,
        "rate_limited": sum(x.get("rate_limited", 0) for x in c),
        "lat_med": mean([x.get("lat_median") for x in c]),
        "lat_p90": max([x.get("lat_p90") or 0 for x in c] or [0]) or None,
        "in_per_neg": mean([x.get("prompt_tokens") for x in c]),
        "out_per_neg": mean([x.get("completion_tokens") for x in c]),
    }


def cell(r):
    return (r["scenario"], r["persona"], r["opponent"], r["seed"])


def main() -> None:
    A, O, C = load("assistant"), load("opponent"), load("control")
    ctrl = {cell(r): r for rows in C.values() for r in rows}

    print("### Assistant role\n")
    print("| Backbone | Trials | Valid | Deal | Goal met | Human utility | Gain vs no Assistant [95% CI] | "
          "Suggestions taken / neg. | LLM calls / neg. | Median latency (s) | Empty replies | Errors | "
          "Tokens in / out per neg. |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|")
    rank = []
    for m, rows in sorted(A.items()):
        ok = [r for r in rows if r.get("valid")]
        diffs = [r["human_utility"] - ctrl[cell(r)]["human_utility"] for r in rows
                 if cell(r) in ctrl and r.get("human_utility") is not None and ctrl[cell(r)].get("human_utility") is not None]
        g, ci = mean(diffs), boot_ci(diffs)
        cs = calls_stats(rows)
        rank.append((g if g is not None else -9, m))
        print(f"| {m} | {len(rows)} | {pct(len(ok) / len(rows))} | {pct(mean([float(bool(r.get('deal'))) for r in rows]))} | "
              f"{pct(mean([float(r['goal_met']) for r in ok if r.get('goal_met') is not None]))} | "
              f"{f2(mean([r.get('human_utility') for r in rows]))} | "
              f"{'—' if g is None else f'{g:+.3f}'} {'' if not ci else f'[{ci[0]:+.3f}, {ci[1]:+.3f}]'} | "
              f"{f2(mean([r.get('suggestions_taken') for r in rows]))} | {cs['calls_per_neg']:.1f} | {f2(cs['lat_med'])} | "
              f"{pct(cs['empty_rate'])} | {pct(cs['err_rate'])} | "
              f"{(cs['in_per_neg'] or 0) / 1000:.0f}k / {(cs['out_per_neg'] or 0) / 1000:.1f}k |")
    if C:
        crow = [r for rows in C.values() for r in rows]
        print(f"\n*No-Assistant control: {len(crow)} trials, deal {pct(mean([float(bool(r.get('deal'))) for r in crow]))}, "
              f"human utility {f2(mean([r.get('human_utility') for r in crow]))}.*\n")

    print("\n### Opponent role\n")
    print("| Backbone | Trials | Valid | Deal | Opponent utility | Human utility | Welfare | LLM calls / neg. | "
          "Median latency (s) | p90 latency (s) | Empty replies | Errors | Tokens in / out per neg. |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|")
    for m, rows in sorted(O.items()):
        ok = [r for r in rows if r.get("valid")]
        cs = calls_stats(rows)
        welfare = mean([(r.get("human_utility") or 0) + (r.get("agent_utility") or 0) for r in rows
                        if r.get("agent_utility") is not None])
        print(f"| {m} | {len(rows)} | {pct(len(ok) / len(rows))} | {pct(mean([float(bool(r.get('deal'))) for r in rows]))} | "
              f"{f2(mean([r.get('agent_utility') for r in rows]))} | {f2(mean([r.get('human_utility') for r in rows]))} | "
              f"{f2(welfare)} | {cs['calls_per_neg']:.1f} | {f2(cs['lat_med'])} | {f2(cs['lat_p90'])} | "
              f"{pct(cs['empty_rate'])} | {pct(cs['err_rate'])} | "
              f"{(cs['in_per_neg'] or 0) / 1000:.0f}k / {(cs['out_per_neg'] or 0) / 1000:.1f}k |")

    print("\n### Invalid trials\n")
    for role, D in (("assistant", A), ("opponent", O)):
        for m, rows in sorted(D.items()):
            bad = [r for r in rows if not r.get("valid")]
            if bad:
                reasons = defaultdict(int)
                for r in bad:
                    reasons[(r.get("invalid_reason") or r.get("status") or "?")[:60]] += 1
                print(f"- {role}, {m}: " + "; ".join(f"{k} ×{v}" for k, v in reasons.items()))


if __name__ == "__main__":
    main()
