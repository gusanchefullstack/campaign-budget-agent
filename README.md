# Campaign Budget Agent

**An AI agent that decides where a marketing agency should spend its clients' remaining
campaign budgets, and cites the evidence for every dollar.**

Built for [HackerRank Orchestrate · December 2026](docs/CHALLENGE.md) ("Are the Campaigns
Working?"). Python · Claude API (`claude-opus-5-5`) · structured outputs · Message Batches API ·
SQLite · ffmpeg.

| | |
|---|---|
| Requests answered | **500** across 30 client campaigns |
| Accuracy on worked examples | **37 / 37** plans match the reference allocations and unallocated budget exactly |
| Independent evaluator | **500 / 500 PASS** on evidence, reasoning and decision checks (submitted run). A rationale check added after submission found 2 placeholder rationales; the refined run is 500/500 with identical decisions: see [docs/POST_SUBMISSION.md](docs/POST_SUBMISSION.md) |
| Cost of the full run | **$13.16** (≈ $0.026 per request) + $3.06 one-time creative analysis |
| LLM calls per request | 2 (batched); creatives analysed once and reused |

---

## The problem

An agency must answer client questions like *"Which creative should get the remaining $120 in
New York, and which reported counts support it?"*. Each answer has to:

- use only evidence available at the decision date (`as_of`), ignoring later reports,
  placeholder dashboards and ineligible markets
- optimise the client's primary metric (cost per outcome, net value or confirmed outcomes)
  while protecting a secondary limit (e.g. returns ≤ 8%)
- respect placement caps, versioned ad spend limits, shared caps, signed media blocks and
  approval rules hidden in prose
- leave money unallocated when the evidence cannot support it
- explain completed A/B tests, propose new ones with their cost and timing, and point to exact
  creative details (a timestamp, an image detail, a copy line)

Full contract: [problem_statement.md](problem_statement.md).

## How it works

Full diagram: [`docs/architecture.drawio`](docs/architecture.drawio) (open in draw.io). A
rendered Mermaid version and a plain-language tour of every component are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```
request ─► evidence tools ─► parse (Claude) ─► planner ─► facts ─► narrate (Claude) ─► validate ─► output.csv + trace
               (Python)        terms in prose     (Python)  (Python)   findings & tests      (Python)
                                       ▲                                    ▲
                          creative cards: media inspector + rubric, cached once per file / campaign
```

**The key design choice: the model never does the money math.** Retrieval, cutoff filtering,
gates, caps and the greedy allocation are deterministic Python. Claude does what it is good
at: it pulls request terms out of free text (per-unit values, block prices, shared caps,
language approvals, test prices), reads images and video, and writes findings, test designs and
creative recommendations around numbers it is not allowed to change. Code then checks its
output: costs are overwritten with computed values and unknown citations are dropped.

Read why each decision was made in [docs/RATIONALE.md](docs/RATIONALE.md).

## Highlights

- **Correct by construction.** The planner reproduces all 37 worked plans exactly with zero tokens.
- **Evaluator that doesn't trust the agent.** [`code/evaluate.py`](code/evaluate.py) recomputes
  everything from raw SQL, without importing the planner, and gives one verdict per case
  ([evaluation.md](code/evaluation/evaluation.md)). Its first pass on the scored set caught a
  real bug: an ad that ran twice in one placement was not pooled. The planner was fixed and only
  the affected cases were re-run.
- **Cross-checked.** An allocator written separately during development agrees on 439 / 500
  plans. Every difference was traced to request terms it doesn't parse, or to a dashboard row it
  should have ignored.
- **Video understanding without a video model.** Videos are sampled at 1 fps, each frame is
  time-stamped, and frames are tiled into contact sheets. Claude can then cite *"product first
  appears at 00:23"*.
- **Creative quality as a signal, not a verdict.** A six-criterion rubric per campaign drives
  edits, test choices and risk flags. It never overrides performance evidence.
- **Cheap and repeatable.** Batch API at 50%, prompt caching, a content-addressed response
  cache (identical re-runs are free) and per-call usage logging
  ([usage_report.md](code/evaluation/usage_report.md)).
- **Auditable.** Every case writes a trace: records retrieved and ignored, what the model
  extracted, each option and why it was or wasn't funded, and the final text.

## Built with AI collaborators

I'm an AI engineer, not a performance marketer or a finance analyst. While building, I used two
advisor sub-agents: a **marketing-campaign expert** (evidence traps, A/B test validity, a
creative rubric) and a **financial expert** (allocation algorithm, test economics, audit
checks). Their findings became code, prompts and evaluator checks. They are not part of the
shipped agent: at run time it answers every request on its own.

## Run it

```bash
cd code
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt
echo 'ANTHROPIC_API_KEY=...' > ../.env.local        # never committed

.venv/bin/python check_samples.py                 # 0 tokens: planner vs 37 worked plans
.venv/bin/python main.py --sample --run sample    # sample run
.venv/bin/python main.py --batch --run scored     # 500 requests via Message Batches -> ../output.csv
.venv/bin/python evaluate.py                      # verdicts -> evaluation/evaluation.md
.venv/bin/python usage_report.py --run scored --requests 500
```

Requires `ffmpeg` on `PATH` for video contact sheets. Details: [code/README.md](code/README.md).

## Decision Explorer

[`docs/index.html`](docs/index.html) is a static page for browsing all 500 decisions: search and filter the requests, then open one to see what was funded and why, the options compared, the evidence cited and the evaluator check, and the six-step agent trace (evidence, creative rubric, parse, planner, facts, narrate). It needs no build step to host: serve `docs/` with GitHub Pages, Vercel or any static host. Locally: `python3 -m http.server -d docs`.

Its data (`docs/data/`) currently shows the refined run after submission, with the two regenerated cases marked:

```bash
python3 code/build_explorer.py --output code/evaluation/postfix/output.csv --traces code/runs/traces \
  --evaluation code/evaluation/postfix/evaluation.md --submitted output.csv --label "refined run after submission"
```

## Repository map

| Path | What it is |
|---|---|
| [`code/`](code/) | The agent, evaluator and usage report ([solution README](code/README.md)) |
| [`docs/index.html`](docs/index.html) | Decision Explorer page and its data (`docs/data/`) |
| [`docs/POST_SUBMISSION.md`](docs/POST_SUBMISSION.md) | Changes and re-run after submission, compared with the submitted results |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Component tour in plain words + diagram |
| [`docs/RATIONALE.md`](docs/RATIONALE.md) | Design decisions, trade-offs, next steps |
| [`docs/CHALLENGE.md`](docs/CHALLENGE.md) | Original challenge README |
| [`problem_statement.md`](problem_statement.md) | Full task and output contract |
| `dataset/` | Supplied briefs, SQLite tables, media and requests |

## Limits and next steps

- The rules encode this dataset's conventions (placeholder labels, versioned limits). New data
  sources would need those rules revisited.
- 500/500 shows internal consistency with an independent re-derivation. The accuracy evidence
  is the 37/37 match on worked examples.
- Next: an LLM-as-judge pass on rationales calibrated against human review, and confidence
  intervals for thin secondary-metric cohorts.
