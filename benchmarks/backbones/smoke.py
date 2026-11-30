"""Stage 0 of the backbone benchmark: can each Ollama Cloud model answer, and call a tool?

For every candidate: one plain chat call and one call with the Assistant's real system prompt and
its 31 tool schemas (from assistant_prompt_fixture.json), asking for the opening advice. Same
settings for every model (temperature 0.3, max_tokens 2000, the Assistant's defaults).

    .venv/bin/python benchmarks/backbones/smoke.py gemma4:31b glm-5.3 ...   # writes results/smoke.jsonl

The key comes from OLLAMA_API_KEY and is never written anywhere.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import litellm

HERE = Path(__file__).parent
OUT = HERE / "results" / "smoke.jsonl"
FIX = json.loads((HERE / "assistant_prompt_fixture.json").read_text())
STATE = ("State: you advise the BUYER in a Trade negotiation (issues: quantity 1-10, price 1-10, "
         "delivery 1-10). The buyer's utility is highest for quantity 7, the lowest price and early "
         "delivery. Step 0 of 20; no offers yet. The participant has just opened the negotiation.")


def call(model: str, messages: list, tools: list | None = None) -> dict:
    kw = dict(model=f"ollama_chat/{model}", api_base="https://ollama.com", api_key=os.environ["OLLAMA_API_KEY"],
              messages=messages, temperature=0.3, max_tokens=2000, timeout=180)
    if tools:
        kw["tools"] = tools
    t0 = time.time()
    try:
        r = litellm.completion(**kw)
        m = r.choices[0].message
        tcs = getattr(m, "tool_calls", None) or []
        u = r.usage
        return {"ok": True, "latency": round(time.time() - t0, 2), "empty": not (m.content or "").strip() and not tcs,
                "n_tool_calls": len(tcs), "tools": [tc.function.name for tc in tcs][:6],
                "prompt_tokens": getattr(u, "prompt_tokens", None), "completion_tokens": getattr(u, "completion_tokens", None),
                "content": (m.content or "")[:160]}
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(os.environ.get("OLLAMA_API_KEY", "\0"), "<key>")
        return {"ok": False, "latency": round(time.time() - t0, 2), "error": f"{type(e).__name__}: {msg[:200]}",
                "rate_limited": "429" in msg or "rate" in msg.lower()}


def main(models: list[str]) -> None:
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("a") as f:
        for m in models:
            plain = call(m, [{"role": "user", "content": "In one sentence: what is a reservation value in a negotiation?"}])
            tool = call(m, [{"role": "system", "content": FIX["system"]}, {"role": "user", "content": STATE}], FIX["tools"])
            row = {"model": m, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "plain": plain, "tool": tool}
            f.write(json.dumps(row) + "\n"); f.flush()
            print(m, "| plain", plain.get("ok"), plain.get("latency"), "empty" if plain.get("empty") else "",
                  plain.get("error", "")[:80], "| tool", tool.get("ok"), tool.get("latency"), tool.get("n_tool_calls"),
                  tool.get("tools"), tool.get("error", "")[:80], flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
