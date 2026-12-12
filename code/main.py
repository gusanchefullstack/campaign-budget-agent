"""Entry point: run the campaign agent over a request file and write output.csv.

    python code/main.py                          # 500 scored requests -> ./output.csv
    python code/main.py --sample                 # 37 sample requests -> code/runs/sample/output.csv
    python code/main.py --cases case_36,case_37  # subset
"""
from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import llm  # noqa: E402
import media  # noqa: E402
import output  # noqa: E402
import tools  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true", help="run the 37 sample requests instead of the scored set")
    ap.add_argument("--cases", default="", help="comma-separated case_ids to run")
    ap.add_argument("--out", default=None)
    ap.add_argument("--run", default=None, help="run name for the usage log (default: scored|sample)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--batch", action="store_true", help="use the Message Batches API (50%% price) for parse and narrate")
    a = ap.parse_args()

    src = tools.DATASET / ("sample_marketing_requests.csv" if a.sample else "marketing_requests.csv")
    reqs = tools.load_requests(src)
    if a.cases:
        want = set(a.cases.split(","))
        reqs = [r for r in reqs if r["case_id"] in want]
    run = a.run or ("sample" if a.sample else "scored")
    out = Path(a.out) if a.out else (REPO / "output.csv" if not a.sample else llm.ROOT / "runs" / run / "output.csv")
    print(f"run={run} model={llm.MODEL} effort={llm.EFFORT} requests={len(reqs)} usage_log={llm.set_run(run)}")

    t0 = time.time()
    # Amortised creative inspection: each media file and each campaign rubric is produced once and cached.
    paths = sorted({p for r in reqs for a_ in tools.get_campaign_ads(r["campaign_id"]) for p in agent.media_paths(a_)})
    with ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(media.describe, paths))
        list(ex.map(agent.campaign_rubric, sorted({r["campaign_id"] for r in reqs})))
    print(f"creatives ready: {len(paths)} media files in {time.time() - t0:.0f}s")

    rows, failed = {}, []
    if a.batch:
        cases = [agent.Case(r) for r in reqs]
        parsed = llm.call_json_batch([c.parse_kwargs for c in cases], label="parse")
        narr_kwargs = [c.plan(p) for c, p in zip(cases, parsed)]
        texts = llm.call_json_batch(narr_kwargs, label="narrate")
        for c, t in zip(cases, texts):
            try:
                rows[c.req["case_id"]] = c.finish(t)
            except Exception as e:
                failed.append(c.req["case_id"])
                print(f"FAILED {c.req['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)
    else:
        with ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(agent.run_case, r): r["case_id"] for r in reqs}
            for i, f in enumerate(as_completed(futs), 1):
                cid = futs[f]
                try:
                    rows[cid] = f.result()
                except Exception as e:  # surfaced, never silently filled
                    failed.append(cid)
                    print(f"FAILED {cid}: {type(e).__name__}: {e}", file=sys.stderr)
                if i % 25 == 0:
                    print(f"  {i}/{len(reqs)} done ({time.time() - t0:.0f}s)")
    if failed:
        print(f"{len(failed)} case(s) failed; output not written: {failed}", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    output.write_csv([rows[r["case_id"]] for r in reqs], out)
    problems = output.check_file(out, [r["case_id"] for r in reqs])
    print(f"wrote {out} ({len(rows)} rows) in {time.time() - t0:.0f}s; contract problems: {problems or 'none'}")
    return 0 if not problems else 2


if __name__ == "__main__":
    raise SystemExit(main())
