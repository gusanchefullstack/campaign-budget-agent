"""Build evaluation/usage_report.md from a run's usage log (runs/<run>/usage.jsonl).

Prices are Anthropic first-party list prices per million tokens for claude-opus-5-5
(input $4, output $20, cache read $0.20, 5-minute cache write 1.25x input = $5).
The Message Batches API bills every token class at 50%.

    python code/usage_report.py --run scored --requests 500
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PRICES = {"claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.0}}


def load(run: str) -> list[dict]:
    p = ROOT / "runs" / run / "usage.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def cost(r: dict) -> float:
    p = PRICES[r["model"]]
    c = (r["input_tokens"] * p["input"] + r["output_tokens"] * p["output"]
         + r["cache_read_input_tokens"] * p["cache_read"] + r["cache_creation_input_tokens"] * p["cache_write"]) / 1e6
    return c * (0.5 if r.get("batch") else 1.0)


def table(recs: list[dict], key) -> list[str]:
    agg = defaultdict(lambda: {"calls": 0, "replayed": 0, "in": 0, "out": 0, "cr": 0, "cw": 0, "cost": 0.0})
    for r in recs:
        a = agg[key(r)]
        if r["cached"]:
            a["replayed"] += 1
            continue
        a["calls"] += 1
        a["in"] += r["input_tokens"]; a["out"] += r["output_tokens"]
        a["cr"] += r["cache_read_input_tokens"]; a["cw"] += r["cache_creation_input_tokens"]
        a["cost"] += cost(r)
    lines = ["| group | billed calls | replayed from cache | input | cache write | cache read | output | total tokens | est. cost USD |",
             "|---|---|---|---|---|---|---|---|---|"]
    for k, a in sorted(agg.items()):
        tot = a["in"] + a["out"] + a["cr"] + a["cw"]
        lines.append(f"| {k} | {a['calls']} | {a['replayed']} | {a['in']:,} | {a['cw']:,} | {a['cr']:,} | {a['out']:,} | {tot:,} | {a['cost']:.2f} |")
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="scored")
    ap.add_argument("--requests", type=int, default=500)
    ap.add_argument("--prior-runs", default="pilot1,sample", help="runs that produced the cached creative descriptions/rubrics")
    ap.add_argument("--out", default=str(ROOT / "evaluation" / "usage_report.md"))
    a = ap.parse_args()

    recs = load(a.run)
    billed = [r for r in recs if not r["cached"]]
    tin = sum(r["input_tokens"] + r["cache_read_input_tokens"] + r["cache_creation_input_tokens"] for r in billed)
    tout = sum(r["output_tokens"] for r in billed)
    total_cost = sum(cost(r) for r in billed)
    n = a.requests

    prior = []
    for run in a.prior_runs.split(","):
        try:
            prior += [r for r in load(run) if not r["cached"] and r["purpose"] in ("media_description", "creative_rubric")]
        except FileNotFoundError:
            pass
    prior_cost = sum(cost(r) for r in prior)

    models = sorted({r["model"] for r in recs})
    L = ["# Token usage and cost report", "",
         f"Run: `{a.run}`, the full-dataset run that produced the submitted `output.csv` ({n} requests).", "",
         "## Providers and models", "",
         *[f"- Anthropic `{m}` (structured JSON outputs, effort `low`). Parse and narrate calls were sent through the "
           f"Message Batches API (50% price); creative descriptions and rubrics were synchronous." for m in models], "",
         "## How this run was executed", "",
         "The run log spans several invocations of the same command, all counted here: the first was stopped by an account "
         "spend limit after the parse batch (the 500 parse results were kept in the response cache); it was resumed and the "
         "narrate batch completed; after the evaluator found 10 cases where one ad ran twice in the same placement, the planner "
         "was fixed to pool those deliveries and only the affected narrate calls were re-issued (a further small rerun followed a "
         "formatting fix). Every billed call is included in the totals below. The submitted rows use one parse and one narrate "
         "response per request (500 + 500); other calls were replayed from the cache at no cost.", "",
         "## Totals for this run", "",
         f"- Model calls billed: **{len(billed)}** (plus {len(recs) - len(billed)} answered from the local response cache, 0 tokens)",
         f"- Input tokens (incl. cache reads/writes): **{tin:,}**",
         f"- Output tokens (incl. thinking): **{tout:,}**",
         f"- Total tokens: **{tin + tout:,}**; average per request: **{(tin + tout) / n:,.0f}**",
         f"- Estimated cost: **${total_cost:.2f}**; per request: **${total_cost / n:.4f}**", "",
         "## Per model", "", *table(recs, lambda r: r["model"]), "",
         "## Per agent step", "", *table(recs, lambda r: r["purpose"]), "",
         "## Creative inspection done before this run (reused from cache)", "",
         f"Media descriptions (one per file, videos as timestamped 1 fps contact sheets) and the per-campaign creative rubric "
         f"were produced once in earlier development runs and replayed from cache here. Their one-time cost was "
         f"{len(prior)} synchronous calls, {sum(r['input_tokens'] + r['cache_read_input_tokens'] + r['cache_creation_input_tokens'] for r in prior):,} input and "
         f"{sum(r['output_tokens'] for r in prior):,} output tokens, **${prior_cost:.2f}**. "
         f"Including it, the full cost of producing the submission's plans is **${total_cost + prior_cost:.2f}** "
         f"(${(total_cost + prior_cost) / n:.4f} per request).", "",
         "## Pricing assumptions", "",
         "Per million tokens for claude-opus-5-5: input $4.00, output $20.00, cache read $0.20, cache write $5.00 (1.25x input). "
         "Batch requests are billed at 50% of these rates. Costs are estimates from the API's reported usage fields.", "",
         "## Why the cost is low", "",
         "- Retrieval, metrics, caps, allocation, A/B arm pooling and test cost/timing are deterministic Python (0 tokens).",
         "- The model is called twice per request (parse, narrate) with compact JSON facts, not raw tables.",
         "- Each media file is described once and each campaign's creative rubric is scored once, then reused across cases.",
         "- Stable system prompts carry a prompt-cache breakpoint; batch pricing halves the per-request calls.",
         ]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {a.out}: {len(billed)} billed calls, {tin + tout:,} tokens, ${total_cost:.2f} (+${prior_cost:.2f} prior creative work)")


if __name__ == "__main__":
    main()
