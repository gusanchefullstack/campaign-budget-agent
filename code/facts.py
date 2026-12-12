"""Deterministic fact building: decision metrics, completed A/B arms, test math, evidence refs.

Everything the output can state as a number is computed here, so the model only
writes prose around verified figures and cannot invent metrics.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from planner import OPS, Option, _latest, qualifying_outcome_row
from tools import Evidence


def r2(x):
    return None if x is None else round(float(x), 2)


def _money(x):
    x = r2(x)
    return int(x) if x is not None and float(x).is_integer() else x


# ------------------------------------------------------------------ metrics
def decision_metrics(ev: Evidence, opts: list[Option]) -> list[dict]:
    req = ev.request
    lim = float(req["secondary_limit_pct"])
    rows = []
    for o in opts:
        if not o.eligible:
            continue
        rows.append({
            "ad_variant_id": o.ad_id,
            "scope": {"scope_id": o.scope_id},
            "spend_usd": _money(o.spend),
            "qualifying_outcomes": o.outcomes,
            "primary": {"name": req["objective"], "unit": "USD" if req["objective"] != "max_confirmed_outcomes" else "outcomes",
                        "value": _primary_value(o, req), "status": o.outcome_status if o.outcome_status != "confirmed" else "confirmed"},
            "secondary": {"name": req["secondary_metric"], "unit": "percent", "value": o.sec_rate,
                          "numerator": o.sec_num, "denominator": o.sec_den, "status": o.sec_status,
                          "limit": _money(lim), "operator": req["secondary_operator"], "meets_limit": o.meets_limit},
        })
    return rows


def _primary_value(o: Option, req: dict):
    if o.outcome_status != "confirmed":
        return None
    obj = req["objective"]
    if obj not in ("cost_per_outcome", "net_value", "max_confirmed_outcomes"):
        return None  # unknown objective: report no value rather than a net-value guess
    if obj == "cost_per_outcome":
        return o.cpa
    if obj == "max_confirmed_outcomes":
        return o.outcomes
    v = o.value_per_outcome if o.value_per_outcome is not None else float(req.get("outcome_value_usd") or 0)
    inc = float(req.get("incentive_cost_usd") or 0)
    return r2(o.outcomes * (v - inc) - o.spend)


def stress(o: Option, req: dict) -> dict | None:
    """Margin to the limit and the effect of one more bad event (or one fewer good one for >=)."""
    if o.sec_rate is None or not o.sec_den:
        return None
    lim, op = float(req["secondary_limit_pct"]), req["secondary_operator"]
    worse = (o.sec_num + 1) if op.startswith("<") else (o.sec_num - 1)
    worse_rate = round(100 * worse / o.sec_den, 2)
    return {"cushion_pp": round((lim - o.sec_rate) if op.startswith("<") else (o.sec_rate - lim), 2),
            "rate_after_one_more_adverse_event": worse_rate,
            "still_meets_limit": OPS[op](worse_rate, lim)}


# ------------------------------------------------------------------ completed comparisons
def analyzed_comparisons(ev: Evidence) -> list[dict]:
    req = ev.request
    lim, op = float(req["secondary_limit_pct"]), req["secondary_operator"]
    dels = {d["delivery_id"]: d for d in ev.deliveries}
    by_cmp: dict[str, list] = {}
    for r in ev.ab_tests:
        by_cmp.setdefault(r["comparison_id"], []).append(r)
    out = []
    for cid, rows in sorted(by_cmp.items()):
        visible = all(not r["after_cutoff"] for r in rows)
        arms = {}
        for r in rows:
            a = arms.setdefault(r["arm_id"], {"arm_id": r["arm_id"], "delivery_ids": [], "ad_ids": set(), "scope_ids": set(),
                                               "spend_usd": 0.0, "outcomes": 0, "outcome_pending": False,
                                               "sec_num": 0, "sec_den": 0, "sec_pending": False,
                                               "changed_element": r["changed_element"], "held_fixed": r["held_fixed"],
                                               "assignment_method": r["assignment_method"], "reported_on": r["reported_on"]})
            d = dels.get(r["delivery_id"])
            a["delivery_ids"].append(r["delivery_id"])
            if not d:
                continue
            a["ad_ids"].add(d["ad_id"]); a["scope_ids"].add(d["scope_id"])
            a["spend_usd"] += d["spend_usd"]
            o = _latest([x for x in ev.outcomes if x["delivery_id"] == d["delivery_id"] and qualifying_outcome_row(x, req["success_event"])])
            if o is None or o["count"] is None:
                a["outcome_pending"] = True
            else:
                a["outcomes"] += o["count"]
            s = _latest([x for x in ev.secondary if x["delivery_id"] == d["delivery_id"] and x["metric"] == req["secondary_metric"]])
            if s is None or s["numerator"] is None:
                a["sec_pending"] = True
            else:
                a["sec_num"] += s["numerator"]; a["sec_den"] += s["denominator"]
        arm_list = []
        for a in sorted(arms.values(), key=lambda x: x["arm_id"]):
            rate = None if a["sec_pending"] or not a["sec_den"] else round(100 * a["sec_num"] / a["sec_den"], 2)
            arm_list.append({
                "arm_id": a["arm_id"], "delivery_ids": a["delivery_ids"], "ad_ids": sorted(a["ad_ids"]),
                "scope_ids": sorted(a["scope_ids"]), "spend_usd": _money(a["spend_usd"]),
                "qualifying_outcomes": None if a["outcome_pending"] else a["outcomes"],
                "cost_per_outcome": None if a["outcome_pending"] or not a["outcomes"] else r2(a["spend_usd"] / a["outcomes"]),
                "secondary_rate_pct": rate, "secondary_counts": None if rate is None else f"{a['sec_num']}/{a['sec_den']}",
                "meets_limit": None if rate is None else OPS[op](100 * a["sec_num"] / a["sec_den"], lim),
                "changed_element": a["changed_element"], "held_fixed": a["held_fixed"],
            })
        out.append({"comparison_id": cid, "visible_by_cutoff": visible, "reported_on": rows[0]["reported_on"], "arms": arm_list})
    return out


# ------------------------------------------------------------------ proposed-test math
def test_math(pricing: dict | None, unallocated: float) -> dict | None:
    if not pricing or pricing.get("per_arm_cost_usd") is None:
        return None
    n_arms = pricing.get("n_arms") or 2
    cost = n_arms * float(pricing["per_arm_cost_usd"]) + float(pricing.get("one_time_fees_usd") or 0)
    res = {"estimated_cost_usd": _money(cost), "available_for_test_usd": _money(unallocated),
           "fits_budget": cost <= unallocated + 1e-9}
    if not res["fits_budget"]:
        res["shortfall_usd"] = _money(cost - unallocated)
    req_n, per_day = pricing.get("required_per_arm"), pricing.get("assigned_per_arm_per_day")
    if req_n and per_day:
        res["delivery_days"] = math.ceil(req_n / per_day)
        if pricing.get("available_per_arm") is not None:
            res["sample_available"] = pricing["available_per_arm"] >= req_n
    if pricing.get("start_date") and res.get("delivery_days") is not None:
        start = date.fromisoformat(pricing["start_date"])
        done = start + timedelta(days=res["delivery_days"] + int(pricing.get("review_days") or 0))
        res["result_date"] = done.isoformat()
        if pricing.get("result_needed_by"):
            res["fits_deadline"] = done <= date.fromisoformat(pricing["result_needed_by"])
    return res


# ------------------------------------------------------------------ video segments
def segment_table(ev: Evidence) -> list[dict]:
    rows = []
    for s in ev.segments:
        if s["after_cutoff"]:
            continue
        a, b = s["segment_start_ms"], s["segment_end_ms"]
        rows.append({"source_id": s["segment_report_id"], "delivery_id": s["delivery_id"],
                     "window": f"{a // 60000:02d}:{(a // 1000) % 60:02d}–{b // 60000:02d}:{(b // 1000) % 60:02d}",
                     "start_ms": a, "end_ms": b, "playbacks_at_start": s["playbacks_at_start"],
                     "retention_pct": r2(100 * s["playbacks_at_end"] / s["playbacks_at_start"]) if s["playbacks_at_start"] else None,
                     "cta_clicks": s["cta_clicks"],
                     "cta_per_100_playbacks": r2(100 * s["cta_clicks"] / s["playbacks_at_start"]) if s["cta_clicks"] is not None and s["playbacks_at_start"] else None})
    return rows


# ------------------------------------------------------------------ evidence refs
def _fmt_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return d.strftime("%b %-d")


def evidence_refs(ev: Evidence, plan: dict, opts: list[Option]) -> list[dict]:
    """Deterministic citations for the records the decision used, in the order the samples use."""
    req = ev.request
    refs = [{"source_id": req["case_id"],
             "detail": f"${_money(float(req['budget_usd']))} budget, evidence cutoff {req['as_of']}, "
                       f"{req['secondary_metric']} {req['secondary_operator']} {_money(float(req['secondary_limit_pct']))}%"}]
    for s in ev.scopes:
        cap = "no scope cap" if s["max_spend_usd"] is None else f"spend cap ${_money(s['max_spend_usd'])}"
        state = "Eligible" if s["eligible"] else "Ineligible"
        refs.append({"source_id": s["scope_id"],
                     "detail": f"{state} {s['region'] or s['country']} {s['platform']} {s['channel']} {s['os'] or ''} {s['language'] or ''} {s['age_band'] or ''}; {cap}".replace("  ", " ")})
    for o in opts:
        if not o.eligible:
            continue
        pooled = len(o.delivery_ids) > 1
        for did in o.delivery_ids:
            d = next(x for x in ev.deliveries if x["delivery_id"] == did)
            refs.append({"source_id": did, "detail": f"{o.ad_id} in {o.scope_id}: ${_money(d['spend_usd'])} spend"
                         + (f" (pooled with {len(o.delivery_ids) - 1} other delivery of the same ad and scope)" if pooled else "")})
        for rid in o.outcome_reports:
            r = next(x for x in ev.outcomes if x["report_id"] == rid)
            refs.append({"source_id": rid, "detail": f"{o.ad_id} {r['count']} qualifying {req['success_event']} ({r['delivery_id']})"
                         if r["count"] is not None else f"{o.ad_id} qualifying outcome pending at cutoff ({r['delivery_id']})"})
        for rid in o.sec_reports:
            sec = next(x for x in ev.secondary if x["report_id"] == rid)
            if sec["numerator"] is not None and sec["denominator"]:
                d = f"{o.ad_id} {req['secondary_metric']} {sec['numerator']} of {sec['denominator']} over {sec['window_days']} days"
            elif sec["numerator"] is None:
                d = f"{o.ad_id} {req['secondary_metric']} pending" + (f", expected {sec['settles_on']}" if sec.get("settles_on") else "")
            else:
                d = f"{o.ad_id} {req['secondary_metric']} unavailable (zero denominator)"
            refs.append({"source_id": rid, "detail": d + (f" ({sec['delivery_id']})" if pooled else "")})
    for (scope_id, ad_id), l in sorted(plan["caps"].items()):
        refs.append({"source_id": l["limit_id"],
                     "detail": f"{ad_id} in {scope_id}: max ${_money(l['max_spend_usd'])}" if l["max_spend_usd"] is not None
                     else f"{ad_id} in {scope_id}: remaining capacity {l['remaining_capacity']}"})
    return refs
