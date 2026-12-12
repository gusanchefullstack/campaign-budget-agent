"""Build the static data behind the Decision Explorer page (docs/index.html).

Reads the submitted output.csv, the scored requests, the campaign briefs, the
evaluator verdicts and the per-case agent traces, and writes:

  docs/data/index.json          one summary row per scored case (loaded up front)
  docs/data/cases/<case_id>.json request + submitted decision + agent trace steps (loaded on demand)

No model calls. Run from the repository root:

  python3 code/build_explorer.py [--traces submission-stage/evaluation/traces]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSON_COLS = (
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
)


def finite(o):
    """Browsers reject NaN/Infinity in JSON (traces carry e.g. -inf scores): write them as null."""
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    if isinstance(o, dict):
        return {k: finite(v) for k, v in o.items()}
    if isinstance(o, list):
        return [finite(v) for v in o]
    return o


def load_briefs(brief_dir: Path) -> dict[str, dict]:
    """campaign_id -> {brand, title} from each brief's heading and Campaign ID line."""
    out = {}
    for f in sorted(brief_dir.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        head = re.search(r"^#\s+(.+)$", text, re.M)
        cid = re.search(r"Campaign ID\*\*\s*`([^`]+)`", text)
        if not (head and cid):
            continue
        brand, _, title = head.group(1).partition(" · ")
        out[cid.group(1)] = {"brand": brand.strip(), "title": title.strip(), "brief": f.stem}
    return out


def load_verdicts(path: Path) -> dict[str, dict]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*(case_\w+)\s*\|\s*(\w+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|$", line)
        if m:
            out[m.group(1)] = {"verdict": m.group(2), "reason": m.group(3), "checks": m.group(4)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output", default=str(ROOT / "output.csv"))
    ap.add_argument("--requests", default=str(ROOT / "dataset" / "marketing_requests.csv"))
    ap.add_argument("--briefs", default=str(ROOT / "dataset" / "campaign_briefs"))
    ap.add_argument("--evaluation", default=str(ROOT / "code" / "evaluation" / "evaluation.md"))
    ap.add_argument("--traces", default=str(ROOT / "submission-stage" / "evaluation" / "traces"))
    ap.add_argument("--dest", default=str(ROOT / "docs" / "data"))
    ap.add_argument("--submitted", default=None,
                    help="the submitted output.csv; rows that differ from it are marked as regenerated")
    ap.add_argument("--label", default="submitted output.csv", help="what --output is, shown on the page")
    args = ap.parse_args()

    csv.field_size_limit(sys.maxsize)
    requests = {r["case_id"]: r for r in csv.DictReader(open(args.requests, encoding="utf-8"))}
    briefs = load_briefs(Path(args.briefs))
    verdicts = load_verdicts(Path(args.evaluation))
    traces = Path(args.traces)
    submitted = {r["case_id"]: r for r in csv.DictReader(open(args.submitted, encoding="utf-8"))} if args.submitted else {}

    dest = Path(args.dest)
    (dest / "cases").mkdir(parents=True, exist_ok=True)
    for old in (dest / "cases").glob("*.json"):
        old.unlink()

    index, mismatches, missing = [], [], []
    for row in csv.DictReader(open(args.output, encoding="utf-8")):
        cid = row["case_id"]
        decision = {k: (json.loads(v) if k in JSON_COLS else v) for k, v in row.items()}
        decision["unallocated_budget_usd"] = float(row["unallocated_budget_usd"])
        req = requests[cid]
        camp = briefs.get(req["campaign_id"], {})

        tpath = traces / f"{cid}.json"
        steps = []
        if tpath.exists():
            trace = json.loads(tpath.read_text(encoding="utf-8"))
            steps = trace["steps"]
            # The page shows the submitted CSV row; flag any trace whose final output differs.
            if any(trace["output"].get(k) != decision[k] for k in JSON_COLS):
                mismatches.append(cid)
        else:
            missing.append(cid)

        comps = decision["comparisons_json"]
        allocated = sum(a["allocation_usd"] for a in decision["allocations_json"])
        v = verdicts.get(cid, {})
        index.append({
            "id": cid,
            "campaign": req["campaign_id"],
            "brand": camp.get("brand", req["campaign_id"]),
            "campaign_title": camp.get("title", ""),
            "question": req["question"],
            "as_of": req["as_of"],
            "deadline": req["decision_deadline"],
            "budget": float(req["budget_usd"]),
            "objective": req["objective"],
            "success_event": req["success_event"],
            "secondary": {"metric": req["secondary_metric"], "op": req["secondary_operator"],
                          "limit": req["secondary_limit_pct"]},
            "allocated": allocated,
            "unallocated": decision["unallocated_budget_usd"],
            "funded": sorted({a["ad_variant_id"] for a in decision["allocations_json"]}),
            "placements": len(decision["allocations_json"]),
            "completed_comparisons": sum(1 for c in comps if c.get("status") != "proposed"),
            "proposed_tests": sum(1 for c in comps if c.get("status") == "proposed"),
            "creative_recs": len(decision["creative_recommendations_json"]),
            "evidence": len(decision["evidence_refs_json"]),
            "verdict": v.get("verdict", "n/a"),
            "has_trace": bool(steps),
            "regenerated": bool(submitted) and submitted.get(cid) != row,
        })
        case = {"request": req, "campaign": camp, "decision": decision, "evaluation": v, "steps": steps}
        if index[-1]["regenerated"]:
            old = submitted[cid]
            case["submitted"] = {k: old[k] for k in row if old.get(k) != row[k]}
        (dest / "cases" / f"{cid}.json").write_text(
            json.dumps(finite(case), allow_nan=False, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    index.sort(key=lambda r: int(re.sub(r"\D", "", r["id"]) or 0))
    meta = {
        "cases": len(index),
        "budget": sum(r["budget"] for r in index),
        "allocated": sum(r["allocated"] for r in index),
        "pass": sum(1 for r in index if r["verdict"] == "PASS"),
        "proposed_tests": sum(r["proposed_tests"] for r in index),
        "completed_comparisons": sum(r["completed_comparisons"] for r in index),
        "brands": len({r["brand"] for r in index}),
        "source": args.label,
        "regenerated": [r["id"] for r in index if r["regenerated"]],
    }
    (dest / "index.json").write_text(
        json.dumps(finite({"meta": meta, "cases": index}), allow_nan=False, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    print(f"wrote {len(index)} cases to {dest}  meta={meta}")
    if missing:
        print(f"WARNING: no trace for {len(missing)} cases: {missing[:10]}")
    if mismatches:
        print(f"WARNING: trace output differs from output.csv for {len(mismatches)} cases: {mismatches[:10]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
