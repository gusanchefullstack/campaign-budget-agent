# Changes after submission

The files submitted to HackerRank (root `output.csv`, `code/evaluation/evaluation.md`, `code/evaluation/usage_report.md`) are left exactly as submitted. This page records what changed in the repository afterwards and how the results compare.

## What was added

| Change | Where | Model cost |
|---|---|---|
| Rationale check before a row is written: one retry that states the reason, then a rationale built from the planner's facts | `code/checks.py`, `validate_narration` in `code/agent.py` | only on failure |
| The same check in the evaluator (hard fail); advisory warning when unallocated budget is not explained | `code/evaluate.py` | none |
| Evaluator checks each parsed shared-cap amount against its quoted source or the ad-limit records it cites | `code/evaluate.py` | none |
| Evidence notes the model suggested but the agent did not use are listed in the trace (new `validate` step) | `code/agent.py` | none |
| Unknown or missing objective: fund nothing and say why, with no silent fallback to outcomes per dollar | `code/planner.py`, `code/facts.py` | none |
| Signed blocks also respect the ad's own limit and shared caps | `code/planner.py` | none |
| Response cache entries carry model, request id, time and a SHA-256 of the result; edited entries are refused | `code/llm.py` | none |

The cache hash only protects entries written after this change. Older entries have no hash and are still accepted, so it would not have caught the two junk responses. The rationale check is what caught them.
| Zero-token tests for these guards | `code/test_guards.py` | none |

## Re-evaluating the submitted output with the new checks

`python code/evaluate.py --csv output.csv --traces <submitted traces>` gives **498 PASS, 2 FAIL**. The submitted rationale was `PLACEHOLDER` for case_503 and `x` for case_575. Both came from saved model responses, kept unchanged in `code/evaluation/postfix/quarantine/`. Where that text came from could not be established. The old evaluator passed them because it did not read the rationale.

## Refined run

All 500 requests were re-run from the response cache. The output is `code/evaluation/postfix/output.csv`. A dry run with API calls disabled first confirmed 0 cache misses and 0 planner changes against the submitted traces.

- **Billed calls:** 2 (the narrate retries for case_503 and case_575): 12,004 input, 3,758 cache-write and 1,868 output tokens, about **$0.10**.
- **Evaluation:** **500/500 PASS** (`code/evaluation/postfix/evaluation.md`).
- **Decisions:** identical in all 500 rows. Allocations, unallocated budget and decision metrics did not change.
- **Rows that differ from the submission:** 2.
  - case_503: new rationale. The retry regenerates every narrate field, so the comparison finding, two creative recommendations and three evidence notes were also rewritten. They use the same figures (48 vs 104 reviews, USD 6.76 vs 3.12, 10.68% vs 11.46%) and the same conclusion.
  - case_575: new rationale that now explains the $40 left unallocated. Two evidence notes were reworded.
- **Other 498 rows:** byte-identical to the submission.
- **Traces:** the 820 model evidence notes that were not used (already-cited source IDs) are now listed in each trace's `validate` step.
- **Samples:** 37/37 sample allocations still match.

The Decision Explorer (`docs/index.html`) shows this refined run and marks the two regenerated cases with the submitted text.

## Notes for reruns

- The per-case traces of the refined run are local (`code/runs/traces`, ignored by git). Their steps are included in `docs/data/cases/`.
- Running `python code/evaluate.py` with no arguments evaluates the root (submitted) `output.csv` with the new checks against `code/runs/traces`. It overwrites `code/evaluation/evaluation.md` with 498 PASS / 2 FAIL. Pass `--out` to write elsewhere, or `git restore code/evaluation/evaluation.md` to bring back the submitted report.
- The explorer rebuild command is in the README. It reads `code/evaluation/postfix/output.csv` and needs the local traces.
