# Why the agent is built this way

## The problem in one paragraph

A marketing agency must decide, for 500 client requests across 30 campaigns, which ads to
fund, in which markets and placements, and how much, using only evidence available at a
cutoff date. Each client optimises one metric (e.g. cost per fulfilled order) while
protecting a second one (e.g. returns ≤ 8%). Money that evidence cannot support must stay
unallocated. Answers must cite their sources, explain completed A/B tests, propose new tests
when useful (with cost and timing), and point to exact creative details (a timestamp, an
image detail, a line of copy).

## Decision 1 — Put the money decision in code, not in the model

The allocation is arithmetic under constraints: filter by cutoff date and eligibility, gate
on a threshold, rank by a ratio, fill to the tightest cap. Language models are good at
reading and writing, and unreliable at exactly this kind of bookkeeping at scale. So:

- **Python decides**: retrieval, metric calculation, gates, caps, allocation, test cost and
  timing. These are verifiable and identical on every run.
- **Claude reads and writes**: it extracts terms written in prose (per-ad values, signed
  blocks, shared caps, approval rules, test prices) and writes findings, test designs,
  creative recommendations and the rationale around numbers it is not allowed to change.

Evidence it was the right call: the deterministic planner reproduces all 37 worked example
plans exactly (allocations and unallocated budget), with zero tokens.

## Decision 2 — Use expert advisors at build time, not at run time

I am an AI engineer, not a performance marketer or a finance analyst. During development two
advisor sub-agents studied the 37 worked plans and the data:

- **Marketing expert**: question archetypes across the 500 requests, the evidence traps
  (late reports, dashboard placeholder rows, ineligible decoy scopes with the best numbers,
  funnel counts presented as results, approval rules hidden in limit notes), when an A/B test
  isolates one element, when peer ads are a valid benchmark, and a creative-quality rubric.
- **Financial expert**: the exact allocation algorithm (one global merit order, fill to the
  tightest cap, latest effective limit, net value must be positive, all-or-nothing blocks),
  test cost and timing formulas, and the checks an auditor would run.

Their findings were turned into code, prompts and evaluator checks. The advisors are not
part of the shipped agent: at run time the agent alone answers current and future requests,
and nothing in `code/` reads their notes.

## Decision 3 — Spend tokens only where judgement is needed

| Lever | Effect |
|---|---|
| Deterministic core | Retrieval, math and allocation cost 0 tokens |
| Two compact calls per request | Parse (small) and narrate (facts as compact JSON, not raw tables) |
| Describe each media file once | 88 files described once, reused across 500 requests |
| Score creatives once per campaign | 30 rubric calls instead of one per request |
| Videos as contact sheets | 9 timestamped frames per image instead of one image per frame |
| Prompt caching | Stable system prompts carry a cache breakpoint |
| Response cache | Re-running identical inputs is free and identical |
| Message Batches API | Parse and narrate for all 500 requests at 50% price |
| Effort `low` | The model's job is narrow; deep reasoning is not needed |

## Decision 4 — Creative quality informs, evidence decides

The worked plans never move money because a creative looks weak; they move it on settled
outcomes and limits. Creative content matters only when a data source turns it into a rule
(for example a $0 limit because "the creative names the other market's parlour"). So the
creative rubric is used to break near-ties, flag risk in the rationale, choose which element
to edit or test (video segment click rates pick *what* to test; qualifying outcomes decide
*whether* to fund), and write briefs for new creatives. It never overrides performance
evidence, and a strong but unproven creative can be a test arm, never rollout money.

## Decision 5 — An evaluator that does not trust the agent

The evaluator re-derives every fact with its own SQL instead of importing the planner, so a
planner bug cannot hide itself. It checks each case at three levels (evidence, reasoning,
decision) and writes one verdict per case with reasons and the steps it looked at. On the
worked samples it also diffs allocations against the reference plans.

## Decision 6 — Make every run auditable

Each case saves a trace: which records were retrieved, which late records were ignored, what
the model extracted, every option with the reason it was or was not funded, the caps used,
the computed comparisons and test math, and the model's text. Every model call is logged with
its token usage, and the usage report is generated from that log rather than estimated.

## Trade-offs and limits

- The rules encode this dataset's conventions (how placeholder rows are labelled, how limits
  are versioned by date). A client with different data conventions would need those rules
  revisited.
- Parsing request terms is a model step; a misread price or cap would flow into the plan.
  The trace records exactly what was extracted, and the evaluator re-checks caps and test
  cost against the parsed values.
- Allocation assumes constant cost per outcome when scaling spend, as the worked plans do.
  Small cohorts are reported with their margin and a "one more bad event" stress test rather
  than held back, matching the reference behaviour.
- Model wording varies between runs; all numbers do not.

## What I would do next

- A small LLM-as-judge pass on a sample of rationales and creative claims, calibrated against
  human review, to complement the deterministic evaluator.
- Confidence intervals (e.g. Wilson bounds) surfaced next to thin secondary-metric cohorts.
- A portfolio-level view across campaigns for the agency, kept separate from per-client
  budgets.
