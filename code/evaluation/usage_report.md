# Token usage and cost report

Run: `scored`, the full-dataset run that produced the submitted `output.csv` (500 requests).

## Providers and models

- Anthropic `claude-opus-5-5` (structured JSON outputs, effort `low`). Parse and narrate calls were sent through the Message Batches API (50% price); creative descriptions and rubrics were synchronous.

## How this run was executed

The run log spans several invocations of the same command, all counted here: the first was stopped by an account spend limit after the parse batch (the 500 parse results were kept in the response cache); it was resumed and the narrate batch completed; after the evaluator found 10 cases where one ad ran twice in the same placement, the planner was fixed to pool those deliveries and only the affected narrate calls were re-issued (a further small rerun followed a formatting fix). Every billed call is included in the totals below. The submitted rows use one parse and one narrate response per request (500 + 500); other calls were replayed from the cache at no cost.

## Totals for this run

- Model calls billed: **1020** (plus 2480 answered from the local response cache, 0 tokens)
- Input tokens (incl. cache reads/writes): **5,375,644**
- Output tokens (incl. thinking): **664,600**
- Total tokens: **6,040,244**; average per request: **12,080**
- Estimated cost: **$13.16**; per request: **$0.0263**

## Per model

| group | billed calls | replayed from cache | input | cache write | cache read | output | total tokens | est. cost USD |
|---|---|---|---|---|---|---|---|---|
| claude-opus-5-5 | 1020 | 2480 | 3,141,564 | 4,393 | 2,229,687 | 664,600 | 6,040,244 | 13.16 |

## Per agent step

| group | billed calls | replayed from cache | input | cache write | cache read | output | total tokens | est. cost USD |
|---|---|---|---|---|---|---|---|---|
| narrate | 520 | 980 | 2,462,975 | 1,879 | 975,201 | 466,327 | 3,906,382 | 9.69 |
| parse | 500 | 1500 | 678,589 | 2,514 | 1,254,486 | 198,273 | 2,133,862 | 3.47 |

## Creative inspection done before this run (reused from cache)

Media descriptions (one per file, videos as timestamped 1 fps contact sheets) and the per-campaign creative rubric were produced once in earlier development runs and replayed from cache here. Their one-time cost was 118 synchronous calls, 414,781 input and 87,549 output tokens, **$3.06**. Including it, the full cost of producing the submission's plans is **$16.22** ($0.0324 per request).

## Pricing assumptions

Per million tokens for claude-opus-5-5: input $4.00, output $20.00, cache read $0.20, cache write $5.00 (1.25x input). Batch requests are billed at 50% of these rates. Costs are estimates from the API's reported usage fields.

## Why the cost is low

- Retrieval, metrics, caps, allocation, A/B arm pooling and test cost/timing are deterministic Python (0 tokens).
- The model is called twice per request (parse, narrate) with compact JSON facts, not raw tables.
- Each media file is described once and each campaign's creative rubric is scored once, then reused across cases.
- Stable system prompts carry a prompt-cache breakpoint; batch pricing halves the per-request calls.
