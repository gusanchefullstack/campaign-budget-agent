"""Evaluator: reviews every case from evidence retrieval to the final decision.

It re-derives the facts straight from the SQLite files with its own queries (it does
not import the planner), then checks the agent's output row and trace:

Evidence   - the brief and the case's own scopes were retrieved; every cited source_id
             exists, belongs to the case's evidence and was available by as_of.
Reasoning  - each reported primary/secondary value matches an independent recomputation;
             analyzed comparisons use visible tests and correct arm IDs; single-element
             credit is only given when the test changed one element; proposed-test cost
             equals arms x price + fees and fits_budget compares it with the money left.
Text       - the rationale is a real explanation (not empty, a placeholder or a fragment);
             it should account for any unallocated budget (warning only).
Coverage   - the answer addresses what the request asked for (test design, test cost,
             creative edit or brief, completed comparison); warnings only.
Decision   - allocations + unallocated == budget; only eligible case scopes; funded
             options are confirmed and meet the secondary limit; scope caps, latest ad
             limits and parsed shared caps hold, and each parsed shared cap's amount is found in
             its quoted source or the ad-limit records it cites; no better-ranked fundable option was
             left with room while a worse one was funded (greedy optimality).

With --gold (sample run) it also diffs allocations against the worked plans.

    python code/evaluate.py                       # scored run -> code/evaluation/evaluation.md
    python code/evaluate.py --sample --gold       # sample run + diff vs sample_output.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402

ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "dataset"
OPS = {"<=": lambda v, l: v <= l + 1e-9, ">=": lambda v, l: v >= l - 1e-9, "<": lambda v, l: v < l, ">": lambda v, l: v > l}
DECOYS = ("operational dashboard", "dashboard placeholder", "rolling ")


def q(db, sql, args=()):
    con = sqlite3.connect(f"file:{DATA / db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def latest(rows, as_of):
    rows = [r for r in rows if r["reported_on"] <= as_of]
    return max(rows, key=lambda r: r["reported_on"]) if rows else None


class Ref:
    """Independent view of one case's records."""

    def __init__(self, req):
        self.req = req
        a = req["as_of"]
        self.scopes = {s["scope_id"]: s for s in q("case_scopes.sqlite", "select * from case_scopes where case_id=?", (req["case_id"],))}
        sids = list(self.scopes)
        ph = ",".join("?" * len(sids)) or "''"
        self.dels = {d["delivery_id"]: d for d in q("delivery_report.sqlite", f"select * from delivery_report where scope_id in ({ph})", tuple(sids))}
        self.limits = q("ad_limits.sqlite", f"select * from ad_limits where scope_id in ({ph})", tuple(sids))
        # Pool every delivery of the same (ad, scope): sums of spend, outcomes, numerators, denominators.
        acc = {}
        for did, d in self.dels.items():
            if d["delivery_date"] > a:
                continue
            o = latest([r for r in q("outcome_reports.sqlite", "select * from outcome_reports where delivery_id=? and event=? and stage='outcome'",
                                       (did, req["success_event"]))
                        if not any(x in (r["measurement_definition"] or "").lower()[:40] for x in DECOYS)], a)
            s = latest(q("secondary_reports.sqlite", "select * from secondary_reports where delivery_id=? and metric=?",
                         (did, req["secondary_metric"])), a)
            g = acc.setdefault((d["ad_id"], d["scope_id"]), {"spend": 0.0, "outcomes": 0, "o_ok": True, "num": 0, "den": 0, "s_ok": True})
            g["spend"] += d["spend_usd"]
            if o is None or o["count"] is None:
                g["o_ok"] = False
            else:
                g["outcomes"] += o["count"]
            if s is None or s["numerator"] is None:
                g["s_ok"] = False
            else:
                g["num"] += s["numerator"]; g["den"] += s["denominator"]
        self.opt = {}
        for k, g in acc.items():
            rate = 100 * g["num"] / g["den"] if g["s_ok"] and g["den"] else None
            self.opt[k] = {"spend": g["spend"], "outcomes": g["outcomes"] if g["o_ok"] else None, "rate": rate,
                           "meets": None if rate is None else OPS[req["secondary_operator"]](rate, float(req["secondary_limit_pct"]))}

    def ad_cap(self, scope_id, ad_id):
        a = self.req["as_of"]
        rows = [l for l in self.limits if l["scope_id"] == scope_id and l["ad_id"] == ad_id and l["effective_on"] <= a and l["reported_on"] <= a]
        if not rows:
            return math.inf
        l = max(rows, key=lambda l: (l["effective_on"], l["reported_on"]))
        return math.inf if l["max_spend_usd"] is None else l["max_spend_usd"]

    def known_ids(self):
        ids = {self.req["case_id"], *self.scopes, *self.dels, *(l["limit_id"] for l in self.limits)}
        dids = tuple(self.dels)
        if dids:
            ph = ",".join("?" * len(dids))
            for db, t, k in (("outcome_reports.sqlite", "outcome_reports", "report_id"), ("secondary_reports.sqlite", "secondary_reports", "report_id"),
                             ("video_segment_metrics.sqlite", "video_segment_metrics", "segment_report_id")):
                ids |= {r[k] for r in q(db, f"select {k} from {t} where delivery_id in ({ph})", dids)}
            ids |= {r["comparison_id"] for r in q("ab_tests.sqlite", f"select comparison_id from ab_tests where delivery_id in ({ph})", dids)}
        ids |= {r["ad_id"] for r in q("ads.sqlite", "select ad_id from ads where campaign_id=?", (self.req["campaign_id"],))}
        return ids


def record_date(source_id):
    """reported_on/delivery_date of a record, for the cutoff check."""
    for db, t, k, col in (("outcome_reports.sqlite", "outcome_reports", "report_id", "reported_on"),
                          ("secondary_reports.sqlite", "secondary_reports", "report_id", "reported_on"),
                          ("video_segment_metrics.sqlite", "video_segment_metrics", "segment_report_id", "reported_on"),
                          ("ad_limits.sqlite", "ad_limits", "limit_id", "reported_on"),
                          ("ab_tests.sqlite", "ab_tests", "comparison_id", "reported_on"),
                          ("delivery_report.sqlite", "delivery_report", "delivery_id", "delivery_date")):
        r = q(db, f"select max({col}) d from {t} where {k}=?", (source_id,))
        if r and r[0]["d"]:
            return r[0]["d"]
    return None


def evaluate_case(req, row, trace):
    issues, warns, steps = [], [], []
    ref = Ref(req)
    budget = float(req["budget_usd"])
    allocs = json.loads(row["allocations_json"])
    metrics = json.loads(row["decision_metrics_json"])
    comps = json.loads(row["comparisons_json"])
    refs = json.loads(row["evidence_refs_json"])
    creative = json.loads(row["creative_recommendations_json"])
    params = next((s["params"] for s in trace["steps"] if s.get("tool") == "planner.allocate"), {}) if trace else {}

    # ---------------- Evidence
    retrieved = set(next((s["retrieved"] for s in trace["steps"] if s.get("tool") == "gather_evidence"), [])) if trace else set()
    if not trace:
        issues.append("no agent trace")
    if trace and not any(x.startswith("brief:") for x in retrieved):
        issues.append("campaign brief not retrieved")
    if trace and not set(ref.scopes) <= retrieved:
        issues.append("not all case scopes retrieved")
    known = ref.known_ids() | retrieved
    bad = [r["source_id"] for r in refs if r["source_id"] not in known]
    if bad:
        issues.append(f"cited unknown source_ids {bad[:4]}")
    late = []
    for r in refs:
        d = record_date(r["source_id"])
        if d and d > req["as_of"] and r["source_id"].split("_")[0] not in ("ad-limit",):
            late.append(r["source_id"])
    if late:
        warns.append(f"cites records dated after as_of {late[:4]} (allowed only to explain they were ignored)")
    steps.append(f"evidence: {len(retrieved)} records retrieved, {len(refs)} cited, brief+scopes {'ok' if trace else 'n/a'}")

    # ---------------- Reasoning
    mism = 0
    for m in metrics:
        k = (m["ad_variant_id"], m["scope"]["scope_id"])
        o = ref.opt.get(k)
        if not o:
            issues.append(f"metric row for {k} has no delivery by as_of")
            continue
        if m.get("qualifying_outcomes") != o["outcomes"]:
            mism += 1
        sec = m["secondary"]["value"]
        if (sec is None) != (o["rate"] is None) or (sec is not None and abs(sec - round(o["rate"], 2)) > 0.011):
            mism += 1
        if m["secondary"]["meets_limit"] != o["meets"]:
            mism += 1
    if mism:
        issues.append(f"{mism} reported metric value(s) disagree with independent recomputation")
    for c in comps:
        if c["status"] == "analyzed":
            arms = q("ab_tests.sqlite", "select * from ab_tests where comparison_id=?", (c["comparison_id"],))
            if not arms:
                issues.append(f"analyzed comparison {c['comparison_id']} not found")
                continue
            if max(a["reported_on"] for a in arms) > req["as_of"]:
                issues.append(f"{c['comparison_id']} reported after as_of")
            if set(c["arms"]) - {a["arm_id"] for a in arms}:
                warns.append(f"{c['comparison_id']} arms {c['arms']} differ from recorded arm IDs")
            f = (c.get("finding") or "").lower()
            whole = ("as a whole", "whole ad", "not to a single", "cannot be credited", "can't be credited", "not be credited",
                     "full ad", "entire ad", "whole version", "not isolate", "does not isolate", "cannot isolate",
                     "package", "alone", "credited only to the ad")
            if len(c.get("varied", [])) > 1 and "credit" in f and not any(w in f for w in whole):
                warns.append(f"{c['comparison_id']}: several varied elements but finding credits an element")
        else:
            if c.get("comparison_id") is not None:
                issues.append("proposed comparison has a comparison_id")
            if not c.get("decision_rule"):
                issues.append("proposed comparison lacks a decision_rule")
            if "estimated_cost_usd" in c:
                tp = next((s["output"].get("test_pricing") for s in trace["steps"] if s.get("llm") == "parse"), None) if trace else None
                if tp and tp.get("per_arm_cost_usd") is not None:
                    exp = (tp.get("n_arms") or 2) * tp["per_arm_cost_usd"] + (tp.get("one_time_fees_usd") or 0)
                    if abs(exp - c["estimated_cost_usd"]) > 0.01:
                        issues.append("test cost != arms x price + fees")
                unalloc = float(row["unallocated_budget_usd"])
                if abs(c.get("available_for_test_usd", unalloc) - unalloc) > 0.01:
                    issues.append("available_for_test_usd != money left after rollout")
                if c.get("fits_budget") != (c["estimated_cost_usd"] <= c.get("available_for_test_usd", unalloc) + 1e-9):
                    issues.append("fits_budget inconsistent")
    for cr in creative:
        if cr.get("reference") and cr.get("source_id") and cr["source_id"].startswith("video-segment"):
            seg = q("video_segment_metrics.sqlite", "select * from video_segment_metrics where segment_report_id=?", (cr["source_id"],))
            if not seg:
                issues.append(f"creative cites unknown segment {cr['source_id']}")
    # Text: the rationale must be a real explanation; the same rules the agent enforces before writing a row.
    issues += checks.rationale_problems(row["rationale"])
    warns += checks.rationale_warnings(row["rationale"], float(row["unallocated_budget_usd"]),
                                       sum(a["allocation_usd"] for a in allocs))
    # Shared caps come from the parse model: check each amount against its quoted source, not the parse itself.
    for c in params.get("shared_caps") or []:
        src = c.get("source") or ""
        nums = {float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", src)}
        cited = re.findall(r"ad-limit_\d+", src)
        if cited:
            ph = ",".join("?" * len(cited))
            nums |= {r["max_spend_usd"] for r in q("ad_limits.sqlite", f"select max_spend_usd from ad_limits where limit_id in ({ph})", tuple(cited))
                     if r["max_spend_usd"] is not None}
        if float(c["cap_usd"]) not in nums:
            warns.append(f"shared cap ${c['cap_usd']:g} not found in its source text or cited limits")
    # Coverage: does the answer address what the request asked for (as parsed from the question)?
    parsed = next((s["output"] for s in trace["steps"] if s.get("llm") == "parse"), None) if trace else None
    if parsed:
        asks = parsed.get("asks") or {}
        declined = re.search(r"no (follow-up )?test (is |was )?proposed|not propos|no follow-up test", row["rationale"], re.I)
        if asks.get("proposed_test") and not any(c["status"] != "analyzed" for c in comps) and not declined:
            warns.append("request asks for a test design but no proposed comparison is given")
        if (parsed.get("test_pricing") or {}).get("per_arm_cost_usd") is not None and \
                any(c["status"] != "analyzed" and "estimated_cost_usd" not in c for c in comps):
            warns.append("test pricing was given but the proposed test has no cost fields")
        if (asks.get("creative_edit") or asks.get("new_creative_brief")) and not creative:
            warns.append("request asks for a creative edit or brief but none is given")
        visible = []
        if asks.get("completed_comparison") and ref.dels:
            ph = ",".join("?" * len(ref.dels))
            visible = q("ab_tests.sqlite", f"select distinct comparison_id from ab_tests where delivery_id in ({ph}) and reported_on<=?",
                        (*ref.dels, req["as_of"]))
        if visible and not any(c["status"] == "analyzed" for c in comps):
            warns.append("request asks about a completed comparison visible by as_of but none is analyzed")
    steps.append(f"reasoning: {len(metrics)} metric rows re-derived ({mism} mismatches), {len(comps)} comparisons, {len(creative)} creative recs")

    # ---------------- Decision
    total = sum(a["allocation_usd"] for a in allocs)
    if abs(total + float(row["unallocated_budget_usd"]) - budget) > 0.01:
        issues.append(f"allocations {total} + unallocated {row['unallocated_budget_usd']} != budget {budget}")
    if total > budget + 1e-9:
        issues.append("over budget")
    per_scope = Counter()
    funded = set()
    for a in allocs:
        sid, ad = a["scope"]["scope_id"], a["ad_variant_id"]
        s = ref.scopes.get(sid)
        if not s:
            issues.append(f"{sid} is not a scope of this case")
            continue
        if not s["eligible"]:
            issues.append(f"{sid} is not eligible")
        per_scope[sid] += a["allocation_usd"]
        o = ref.opt.get((ad, sid))
        if not o or o["outcomes"] is None:
            issues.append(f"{ad}@{sid} funded without a confirmed outcome by as_of")
        elif o["meets"] is not True:
            issues.append(f"{ad}@{sid} funded but secondary {'fails' if o['meets'] is False else 'is not settled'}")
        if a["allocation_usd"] > ref.ad_cap(sid, ad) + 1e-9:
            issues.append(f"{ad}@{sid} exceeds its ad limit")
        funded.add((ad, sid))
    for sid, amt in per_scope.items():
        cap = ref.scopes[sid]["max_spend_usd"]
        if cap is not None and amt > cap + 1e-9:
            issues.append(f"{sid} exceeds scope cap {cap}")
    for c in params.get("shared_caps") or []:
        amt = sum(a["allocation_usd"] for a in allocs if (not c["ad_ids"] or a["ad_variant_id"] in c["ad_ids"])
                  and (not c["scope_ids"] or a["scope"]["scope_id"] in c["scope_ids"]))
        if amt > c["cap_usd"] + 1e-9:
            issues.append(f"shared cap {c['cap_usd']} exceeded")
    # Greedy optimality (rate-based objectives, no block/one-option/exclusion overrides)
    simple = not (params.get("signed_block_price_by_ad") or params.get("max_funded_options") or params.get("exclusions")
                  or params.get("min_confirmed_outcomes") or params.get("value_per_outcome_by_ad"))
    if simple and float(row["unallocated_budget_usd"]) >= 1 and req["objective"] == "cost_per_outcome":
        for (ad, sid), o in ref.opt.items():
            s = ref.scopes.get(sid)
            if (ad, sid) in funded or not s or not s["eligible"] or o["outcomes"] in (None, 0) or o["meets"] is not True:
                continue
            room = min((s["max_spend_usd"] if s["max_spend_usd"] is not None else math.inf) - per_scope[sid], ref.ad_cap(sid, ad))
            if room >= 1:
                issues.append(f"fundable {ad}@{sid} (CPO {o['spend'] / o['outcomes']:.2f}) left unfunded with ${row['unallocated_budget_usd']} idle")
    steps.append(f"decision: ${total:g} allocated across {len(allocs)} placement(s), ${row['unallocated_budget_usd']} unallocated")

    verdict = "FAIL" if issues else ("PASS_WITH_WARNINGS" if warns else "PASS")
    return {"case_id": req["case_id"], "verdict": verdict, "issues": issues, "warnings": warns, "steps": steps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--gold", action="store_true")
    ap.add_argument("--csv", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--traces", default=None, help="trace folder (default: code/runs/traces, then code/evaluation/traces)")
    a = ap.parse_args()
    reqs = list(csv.DictReader(open(DATA / ("sample_marketing_requests.csv" if a.sample else "marketing_requests.csv"), encoding="utf-8")))
    path = Path(a.csv) if a.csv else (ROOT / "runs" / "sample" / "output.csv" if a.sample else ROOT.parent / "output.csv")
    rows = {r["case_id"]: r for r in csv.DictReader(open(path, encoding="utf-8"))}
    gold = {r["case_id"]: r for r in csv.DictReader(open(DATA / "sample_output.csv", encoding="utf-8"))} if a.gold else {}
    results = []
    for r in reqs:
        row = rows.get(r["case_id"])
        if row is None:
            results.append({"case_id": r["case_id"], "verdict": "FAIL", "issues": ["missing from output"], "warnings": [], "steps": []})
            continue
        tp = (Path(a.traces) if a.traces else ROOT / "runs" / "traces") / f"{r['case_id']}.json"
        if not tp.exists():  # shipped copy of the scored traces in code.zip
            tp = ROOT / "evaluation" / "traces" / f"{r['case_id']}.json"
        trace = json.loads(tp.read_text()) if tp.exists() else None
        res = evaluate_case(r, row, trace)
        if gold:
            g = gold[r["case_id"]]
            norm = lambda L: sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"])) for x in L)
            res["gold_allocation_match"] = norm(json.loads(row["allocations_json"])) == norm(json.loads(g["allocations_json"])) \
                and abs(float(row["unallocated_budget_usd"]) - float(g["unallocated_budget_usd"])) < .01
            res["gold_has_comparison"] = json.loads(g["comparisons_json"]) != []
            res["agent_has_comparison"] = json.loads(row["comparisons_json"]) != []
        results.append(res)

    cnt = Counter(x["verdict"] for x in results)
    lines = ["# Evaluation", "", f"Output evaluated: `{path.name}` ({len(results)} cases). Verdicts: "
             + ", ".join(f"{k} {v}" for k, v in sorted(cnt.items())), "",
             "Checks per case (independent SQL re-derivation, not the planner): evidence retrieval and citation validity at the "
             "`as_of` cutoff; metric values, comparison IDs/arms, single-element credit and proposed-test cost; budget sum, "
             "eligibility, secondary gate, scope/ad/shared caps (shared-cap amounts checked against their sources) and greedy "
             "optimality of the allocation; rationale text is a real explanation.", ""]
    if gold:
        m = sum(x.get("gold_allocation_match", False) for x in results)
        lines += [f"Gold allocation match on worked samples: {m}/{len(results)}. "
                  f"Comparison present when gold has one: {sum(x.get("agent_has_comparison") for x in results if x.get("gold_has_comparison"))}/"
                  f"{sum(bool(x.get("gold_has_comparison")) for x in results)}.", ""]
    lines += ["| case_id | verdict | reason | steps |", "|---|---|---|---|"]
    for x in results:
        reason = "; ".join(x["issues"] + x["warnings"]) or "All evidence, reasoning and decision checks passed."
        if gold:
            reason += f" Gold allocation match: {x.get("gold_allocation_match")}."
        lines.append(f"| {x['case_id']} | {x['verdict']} | {reason.replace('|', '/')} | {' / '.join(x['steps']).replace('|', '/')} |")
    out = Path(a.out) if a.out else (ROOT / "runs" / "sample" / "evaluation.md" if a.sample else ROOT / "evaluation" / "evaluation.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out}: {dict(cnt)}")
    for x in results:
        if x["verdict"] != "PASS":
            print(x["case_id"], x["verdict"], x["issues"] + x["warnings"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
