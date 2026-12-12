# Campaign budget agent — "Are the Campaigns Working?"

An agent that reads each client request, retrieves the brief, scopes, delivery, outcome,
secondary, limit, A/B and video-segment evidence available by `as_of`, inspects the
creatives, and returns a funded plan (ads × scopes × USD), the unallocated budget, the
metrics behind it, creative recommendations, completed/proposed comparisons, citations
and a rationale. An evaluator reviews every case from retrieval to decision.

## Setup

Requires Python 3.10+ (developed on 3.12) and `ffmpeg` on `PATH` (video frame sampling).

```bash
cd code
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export ANTHROPIC_API_KEY=...        # or put ANTHROPIC_API_KEY=... in code/.env.local or ../.env.local
```

Optional environment variables: `CAMPAIGN_AGENT_MODEL` (default `claude-opus-5-5`),
`CAMPAIGN_AGENT_EFFORT` (default `low`). No credentials are stored in the repository.

The dataset is read from `../dataset/` (the kickoff folder next to `code/`).

## Package layout (`code.zip`)

The files in `code.zip` are the contents of the `code/` folder: unzip them into `code/` of
the challenge checkout, next to `dataset/`. `evaluation/evaluation.md` has one verdict per
scored case. `evaluation/usage_report.md` has the token and cost figures of the run that
produced the submitted `output.csv`. `evaluation/traces/<case_id>.json` holds the 500 scored
agent traces; a local run writes new traces to `runs/traces/`, and the evaluator reads that
folder first, then the shipped copy. `.env.example` is the configuration template.

## Reproduce `output.csv`

From the repository root:

```bash
code/.venv/bin/python code/main.py --batch     # 500 scored requests -> ./output.csv (Message Batches API, 50% price)
code/.venv/bin/python code/evaluate.py         # -> code/evaluation/evaluation.md (one verdict per case)
code/.venv/bin/python code/usage_report.py     # -> code/evaluation/usage_report.md
```

`python code/main.py` without `--batch` runs the same agent with synchronous calls.
`--sample` runs the 37 worked samples; `python code/evaluate.py --sample --gold` diffs
them against `dataset/sample_output.csv`; `python code/check_samples.py` is a 0-token
regression of the allocation logic against the samples.

## How it works

```
request ──► tools (SQLite + briefs, cutoff-tagged) ──► parse (LLM) ──► planner (Python) ──► facts (Python) ──► narrate (LLM) ──► validate ──► row + trace
                     ▲                                                                                        ▲
        media descriptions (LLM, once per file) ── creative rubric (LLM, once per campaign) ──────────────────┘
```

| File | Role |
|---|---|
| `tools.py` | Evidence tools: brief, case scopes, deliveries, outcome/secondary reports, ad limits, A/B tests (including other-scope arms), video segments, creatives. Records dated after `as_of` are tagged, not silently dropped, so the evaluator can verify they were ignored. |
| `media.py` | Multimodal inspection. Images are sent as-is; videos are sampled at 1 fps with ffmpeg, stamped `t=MM:SS` from the start of the original video and tiled into 3×3 contact sheets. One structured description per file (timeline, on-screen text, first appearance of product/offer/brand/CTA, market cues), cached. |
| `agent.py` | Orchestration (`Case` stages), creative rubric per campaign, prompt payloads, deterministic post-validation and per-case traces in `runs/traces/`. |
| `prompts.py` | System prompts and JSON schemas (structured outputs) for parse, rubric and narrate. |
| `planner.py` | Deterministic decision core (below). |
| `facts.py` | Decision metrics, stress margins, pooled completed-A/B arms, proposed-test cost/timing, segment CTA rates, core citations. |
| `llm.py` | Claude client: structured outputs, prompt-cache breakpoint on the system prompt, on-disk response cache, usage log, Message Batches API with sync retry. |
| `evaluate.py` | Evaluator (below). |
| `usage_report.py` | Token/cost report from the run's usage log. |

### Decision rules (deterministic)

- Fund only eligible scopes of the case; a blank scope cap means uncapped.
- One option per (ad, scope): when the same ad ran more than once in a placement, spend,
  outcomes and secondary counts are pooled, and a pending report on any of them makes the
  pooled value pending.
- Primary metric uses the request's `success_event` from outcome-stage reports, latest
  report with `reported_on <= as_of`; dashboard placeholders, operational exports and
  rolling windows never count; a null count is **pending** and not fundable.
- Secondary metric is the exact `secondary_metric`, latest report by `as_of`; pending or
  zero-denominator values are not fundable; a value exactly at the limit passes.
- Ad limits: latest `effective_on` among records effective and reported by `as_of`; $0 blocks
  that ad only.
- One global merit order (lowest cost per outcome / highest net value per $ / most outcomes
  per $), each option filled to the tightest of remaining budget, scope room, ad limit and any
  shared cap from the request; whole dollars. Net value must be positive.
- Request-specific terms parsed by the model: per-ad contribution values, indivisible signed
  blocks (projected outcomes = floor(price/spend × outcomes), all-or-nothing), "at most one",
  minimum confirmed outcomes, shared caps, and rule-based exclusions (approved language,
  required creative element, other-market creative).
- `unallocated_budget_usd` = budget − rollout allocations; proposed-test cost is reported in
  the comparison (`estimated_cost_usd = arms × price + fees`, `available_for_test_usd`,
  `fits_budget`, delivery days and `fits_deadline` when a date is given) and never subtracted.

### How comparison results are used

Completed A/B tests visible by `as_of` are re-aggregated per arm across all their deliveries
(spend, qualifying outcomes, cost per outcome, secondary counts and rate, limit check). The
model writes the finding from those numbers and may credit a single creative element only
when the test changed exactly one element; otherwise the whole ad is credited. A winner on
the primary metric that fails the secondary limit is not funded. When the request asks for a
test (or more evidence would change the plan), the agent proposes one with a single varied
element, what is held fixed, and a decision rule on both metrics; cost and timing are
attached from the deterministic calculation.

### Creative quality

Each campaign's client ads are scored once on six criteria (0–2): outcome alignment, offer
and eligibility clarity, hook/product timing, CTA fit, format fit, market/language/compliance
fit, with the exact detail behind the weakest element. The score never overrides
performance evidence; it breaks near-ties, flags risks in the rationale, and picks the
element to edit or test (video segment CTA rates choose *what* to test; qualifying outcomes
decide *whether* to fund). Peer ads are used for ideas only, never as a performance
benchmark unless goal, audience and window are comparable.

## Evaluator

`evaluate.py` re-derives every fact with its own SQL (it does not import the planner) and,
for each case, writes a verdict with reasons and the relevant steps from the agent trace:

- **Evidence**: brief and all case scopes retrieved; every cited `source_id` exists in the
  case's evidence; citations of records dated after `as_of` are flagged.
- **Reasoning**: reported outcomes, secondary rates and limit checks match the
  recomputation; analyzed comparisons exist, are visible by `as_of` and use recorded arm IDs;
  single-element credit is challenged when several elements varied; proposed-test cost equals
  arms × price + fees and `fits_budget` matches the money left after rollout.
- **Coverage** (warnings): a requested test design, test cost, creative edit or brief, or
  analysis of a visible completed comparison is present.
- **Decision**: allocations + unallocated = budget; only eligible case scopes; funded options
  are confirmed and meet the secondary limit; scope caps, ad limits and shared caps hold; no
  fundable cheaper option was left with room while budget sat idle.

Results:

- Worked samples (accuracy): 37/37 PASS, 37/37 allocation and unallocated-budget matches with
  the worked plans, and a comparison is produced for every sample that has one.
- Scored set (internal consistency): 500/500 PASS in `evaluation/evaluation.md` (submitted run; with the rationale check added later it is 498/500, and the refined run is 500/500 in `evaluation/postfix/evaluation.md`, see `docs/POST_SUBMISSION.md`). The first
  pass found 10 failures (an ad that ran twice in one placement was not pooled); the planner
  was fixed and those cases re-run, not hand-edited.
- An allocator written separately during development agrees on 439 of 500 scored plans. The
  61 differences are cases with request terms it does not parse (blocks, shared caps,
  exclusions, minimum outcomes, per-ad values) or pooled deliveries, plus one case where it
  counted an operational dashboard row that the request says not to use.

## Reproducibility and cost

- All arithmetic is deterministic; model calls use structured JSON outputs at effort `low`.
  Model wording can vary between runs (the API does not offer sampling seeds for this model);
  the on-disk cache (`runs/llm_cache/`) makes re-runs on the same inputs identical and free.
- Measured cost of the submitted run with the Message Batches API: $13.16 for 500 requests
  (about $0.026 per request, including the re-issued calls after fixes) on `claude-opus-5-5`,
  plus a one-time $3.06 for creative descriptions and rubrics. Details in
  `evaluation/usage_report.md`.
