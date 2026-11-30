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


def assistant_table(title: str, A: dict, ctrl: dict) -> None:
    print(f"### {title}\n")
    print("| Backbone | Trials | Valid | Deal | Goal met | Human utility | Gain vs no Assistant [95% CI] | "
          "Suggestions taken / neg. | LLM calls / neg. | Median latency (s) | Empty replies | Errors | "
          "Tokens in / out per neg. |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|")
    for m, rows in sorted(A.items()):
        ok = [r for r in rows if r.get("valid")]
        diffs = [r["human_utility"] - ctrl[cell(r)]["human_utility"] for r in rows
                 if cell(r) in ctrl and r.get("human_utility") is not None and ctrl[cell(r)].get("human_utility") is not None]
        g, ci = mean(diffs), boot_ci(diffs)
        cs = calls_stats(rows)
        print(f"| {m} | {len(rows)} | {pct(len(ok) / len(rows))} | {pct(mean([float(bool(r.get('deal'))) for r in rows]))} | "
              f"{pct(mean([float(r['goal_met']) for r in ok if r.get('goal_met') is not None]))} | "
              f"{f2(mean([r.get('human_utility') for r in rows]))} | "
              f"{'—' if g is None else f'{g:+.3f}'} {'' if not ci else f'[{ci[0]:+.3f}, {ci[1]:+.3f}]'} | "
              f"{f2(mean([r.get('suggestions_taken') for r in rows]))} | {cs['calls_per_neg']:.1f} | {f2(cs['lat_med'])} | "
              f"{pct(cs['empty_rate'])} | {pct(cs['err_rate'])} | "
              f"{(cs['in_per_neg'] or 0) / 1000:.0f}k / {(cs['out_per_neg'] or 0) / 1000:.1f}k |")


def prompt_comparison(A: dict, B: dict) -> None:
    """The optimised prompt (B) against the default one (A), paired by trial."""
    print("### Optimised prompt vs default prompt (Assistant role)\n")
    print("*Optimised: compact state JSON, only the newest state snapshot, short tool descriptions. "
          "Paired by trial (scenario, persona, opponent, seed).*\n")
    print("| Backbone | Valid (default → opt.) | Human utility (default → opt.) | Paired change [95% CI] | "
          "Tokens in per neg. (default → opt.) | Input change | Median latency (default → opt.) |")
    print("|---|--:|--:|--:|--:|--:|--:|")
    for m in sorted(set(A) & set(B)):
        a, b = A[m], B[m]
        bmap = {cell(r): r for r in b}
        diffs = [bmap[cell(r)]["human_utility"] - r["human_utility"] for r in a
                 if cell(r) in bmap and r.get("human_utility") is not None and bmap[cell(r)].get("human_utility") is not None]
        d, ci = mean(diffs), boot_ci(diffs)
        ca, cb = calls_stats(a), calls_stats(b)
        ia, ib = ca["in_per_neg"] or 0, cb["in_per_neg"] or 0
        va, vb = sum(bool(r.get("valid")) for r in a) / len(a), sum(bool(r.get("valid")) for r in b) / len(b)
        print(f"| {m} | {pct(va)} → {pct(vb)} | {f2(mean([r.get('human_utility') for r in a]))} → "
              f"{f2(mean([r.get('human_utility') for r in b]))} | "
              f"{'—' if d is None else f'{d:+.3f}'} {'' if not ci else f'[{ci[0]:+.3f}, {ci[1]:+.3f}]'} | "
              f"{ia / 1000:.0f}k → {ib / 1000:.0f}k | {'—' if not ia else f'{100 * (ib - ia) / ia:+.0f}%'} | "
              f"{f2(ca['lat_med'])} → {f2(cb['lat_med'])} |")
    allin = [(calls_stats(A[m])["in_per_neg"] or 0, calls_stats(B[m])["in_per_neg"] or 0) for m in set(A) & set(B)]
    ta, tb = sum(x for x, _ in allin), sum(y for _, y in allin)
    pooled = []
    for m in set(A) & set(B):
        bmap = {cell(r): r for r in B[m]}
        pooled += [bmap[cell(r)]["human_utility"] - r["human_utility"] for r in A[m]
                   if cell(r) in bmap and r.get("human_utility") is not None and bmap[cell(r)].get("human_utility") is not None]
    if ta:
        ci = boot_ci(pooled)
        print(f"\n*Across all backbones ({len(pooled)} paired trials): input tokens per negotiation {100 * (tb - ta) / ta:+.0f}%, "
              f"human utility {mean(pooled):+.3f}" + ("" if not ci else f" [{ci[0]:+.3f}, {ci[1]:+.3f}]") + ".*\n")


def pooled_gain(title: str, A: dict, ctrl: dict) -> None:
    g = [r["human_utility"] - ctrl[cell(r)]["human_utility"] for rows in A.values() for r in rows
         if cell(r) in ctrl and r.get("human_utility") is not None and ctrl[cell(r)].get("human_utility") is not None]
    ci = boot_ci(g)
    if g:
        print(f"*{title}, all backbones pooled ({len(g)} trials): gain vs no Assistant {mean(g):+.3f}"
              + ("" if not ci else f" [{ci[0]:+.3f}, {ci[1]:+.3f}]") + ".*\n")


def main() -> None:
    A, AO, O, C = load("assistant"), load("assistant_opt"), load("opponent"), load("control")
    ctrl = {cell(r): r for rows in C.values() for r in rows}

    assistant_table("Assistant role (default prompt)", A, ctrl)
    print()
    pooled_gain("Default prompt", A, ctrl)
    if C:
        crow = [r for rows in C.values() for r in rows]
        print(f"\n*No-Assistant control: {len(crow)} trials, deal {pct(mean([float(bool(r.get('deal'))) for r in crow]))}, "
              f"human utility {f2(mean([r.get('human_utility') for r in crow]))}.*\n")
    if AO:
        print()
        assistant_table("Assistant role (optimised prompt)", AO, ctrl)
        print()
        pooled_gain("Optimised prompt", AO, ctrl)
        prompt_comparison(A, AO)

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
    for role, D in (("assistant", A), ("assistant_opt", AO), ("opponent", O)):
        for m, rows in sorted(D.items()):
            bad = [r for r in rows if not r.get("valid")]
            if bad:
                reasons = defaultdict(int)
                for r in bad:
                    reasons[(r.get("invalid_reason") or r.get("status") or "?")[:60]] += 1
                print(f"- {role}, {m}: " + "; ".join(f"{k} ×{v}" for k, v in reasons.items()))


if __name__ == "__main__":
    main()
