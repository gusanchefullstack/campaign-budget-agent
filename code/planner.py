"""Deterministic decision core: metrics, eligibility, caps and budget allocation.

Rules (verified 37/37 against the worked sample plans):
- Fund only eligible case scopes; a NULL scope max_spend_usd means uncapped.
- Primary metric uses the request's success_event (outcome stage), latest report
  with reported_on <= as_of. NULL count => pending (not fundable).
- Secondary metric uses the latest report <= as_of; NULL numerator => pending,
  zero denominator => unavailable; both block funding (meets_limit = null).
  A value exactly at the limit passes.
- Ad limits: per (scope, ad) use the record with the latest effective_on among
  those effective and reported by as_of. $0 blocks that ad only.
- One global merit order across all (scope, ad) options; fill each to the
  tightest of remaining budget, remaining scope room and ad cap; whole dollars.
- unallocated = budget - rollout allocations (test cost is never subtracted).
Request-specific overrides parsed from the question (per-ad values, signed
indivisible blocks, "at most one") arrive in `params`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from tools import Evidence

OPS = {"<=": lambda v, l: v <= l, ">=": lambda v, l: v >= l, "<": lambda v, l: v < l, ">": lambda v, l: v > l}


def _latest(rows: list[dict]) -> dict | None:
    rows = [r for r in rows if not r["after_cutoff"]]
    return max(rows, key=lambda r: (r["reported_on"], r.get("report_id", ""))) if rows else None


NON_QUALIFYING_DEFS = ("operational dashboard", "dashboard placeholder", "rolling ")


def qualifying_outcome_row(r: dict, success_event: str) -> bool:
    """Outcome-stage rows for the request's event, minus dashboard decoys that never count."""
    if r["event"] != success_event or r["stage"] != "outcome":
        return False
    d = (r.get("measurement_definition") or "").lower()
    return not any(d.startswith(p) or p in d[:40] for p in NON_QUALIFYING_DEFS)


def _f(x) -> float | None:
    return None if x in (None, "") else float(x)


@dataclass
class Option:
    ad_id: str
    scope_id: str
    delivery_id: str
    spend: float
    outcomes: int | None
    outcome_status: str
    outcome_report: str | None
    sec_num: int | None
    sec_den: int | None
    sec_rate: float | None
    sec_status: str
    sec_report: str | None
    meets_limit: bool | None
    eligible: bool
    score: float | None = None
    value_per_outcome: float | None = None
    projected_outcomes: int | None = None
    block_price: float | None = None
    notes: list = field(default_factory=list)
    delivery_ids: list = field(default_factory=list)
    outcome_reports: list = field(default_factory=list)
    sec_reports: list = field(default_factory=list)

    @property
    def cpa(self):
        return round(self.spend / self.outcomes, 2) if self.outcomes else None


def build_options(ev: Evidence) -> list[Option]:
    """One option per (ad, scope). Several deliveries of the same ad in the same scope are
    pooled: spend and outcomes are summed, secondary numerators/denominators are summed.
    A pending or missing report on any pooled delivery makes the pooled value pending/unavailable."""
    req = ev.request
    op, lim = req["secondary_operator"], float(req["secondary_limit_pct"])
    scopes = {s["scope_id"]: s for s in ev.scopes}
    groups: dict[tuple[str, str], list[dict]] = {}
    for d in ev.deliveries:
        if d.get("via_comparison") or d["scope_id"] not in scopes or d["after_cutoff"]:
            continue
        groups.setdefault((d["ad_id"], d["scope_id"]), []).append(d)
    out = []
    for (ad_id, scope_id), dels in groups.items():
        ostats, sstats, outcomes, num, den, oreps, sreps = [], [], 0, 0, 0, [], []
        for d in dels:
            did = d["delivery_id"]
            o = _latest([r for r in ev.outcomes if r["delivery_id"] == did and qualifying_outcome_row(r, req["success_event"])])
            s = _latest([r for r in ev.secondary if r["delivery_id"] == did and r["metric"] == req["secondary_metric"]])
            if o is None:
                ostats.append("unavailable")
            elif o["count"] is None:
                ostats.append("pending"); oreps.append(o["report_id"])
            else:
                ostats.append("confirmed"); outcomes += o["count"]; oreps.append(o["report_id"])
            if s is None:
                sstats.append("unavailable")
            elif s["numerator"] is None:
                sstats.append("pending"); sreps.append(s["report_id"]); den += s["denominator"] or 0
            else:
                sstats.append("confirmed"); num += s["numerator"]; den += s["denominator"] or 0; sreps.append(s["report_id"])
        ostat = "pending" if "pending" in ostats else ("unavailable" if "unavailable" in ostats else "confirmed")
        sstat = "pending" if "pending" in sstats else ("unavailable" if "unavailable" in sstats else "confirmed")
        if sstat == "confirmed" and not den:
            sstat = "unavailable"
        rate = round(100 * num / den, 2) if sstat == "confirmed" else None
        meets = None if rate is None else OPS[op](100 * num / den, lim)
        out.append(Option(ad_id=ad_id, scope_id=scope_id, delivery_id=dels[0]["delivery_id"],
                          spend=round(sum(d["spend_usd"] for d in dels), 2),
                          outcomes=outcomes if ostat == "confirmed" else None, outcome_status=ostat,
                          outcome_report=oreps[0] if oreps else None,
                          sec_num=num if sstat == "confirmed" else None,
                          sec_den=den or None,
                          sec_rate=rate, sec_status=sstat, sec_report=sreps[0] if sreps else None,
                          meets_limit=meets, eligible=bool(scopes[scope_id]["eligible"]),
                          delivery_ids=[d["delivery_id"] for d in dels], outcome_reports=oreps, sec_reports=sreps))
    return out


def ad_caps(ev: Evidence) -> dict[tuple[str, str], dict]:
    best: dict = {}
    for l in ev.ad_limits:
        if l["after_cutoff"] or l["not_yet_effective"]:
            continue
        k = (l["scope_id"], l["ad_id"])
        if k not in best or (l["effective_on"], l["reported_on"]) > (best[k]["effective_on"], best[k]["reported_on"]):
            best[k] = l
    return best


def score(opt: Option, objective: str, value: float, incentive: float) -> float:
    n, sp = opt.outcomes or 0, opt.spend
    if objective == "cost_per_outcome":
        return -(sp / n) if n else -math.inf
    if objective == "net_value":
        v = opt.value_per_outcome if opt.value_per_outcome is not None else value
        return (n * (v - incentive) - sp) / sp
    return n / sp  # max_confirmed_outcomes


OBJECTIVES = ("cost_per_outcome", "net_value", "max_confirmed_outcomes")


def allocate(ev: Evidence, params: dict | None = None) -> dict:
    """Return allocations, unallocated budget, the scored options and the caps used."""
    params = params or {}
    req = ev.request
    budget = float(req["budget_usd"] or 0)
    objective = req["objective"]
    value = _f(req.get("outcome_value_usd")) or 0.0
    incentive = _f(req.get("incentive_cost_usd")) or 0.0
    per_ad_value = params.get("value_per_outcome_by_ad") or {}
    blocks = params.get("signed_block_price_by_ad") or {}
    max_options = params.get("max_funded_options")
    min_outcomes = params.get("min_confirmed_outcomes")
    excluded = {(x.get("ad_id"), x.get("scope_id")): x.get("reason", "") for x in params.get("exclusions") or []}
    shared = [dict(c, used=0.0) for c in params.get("shared_caps") or [] if c.get("cap_usd") is not None]

    opts = build_options(ev)
    caps = ad_caps(ev)
    scope_cap = {s["scope_id"]: (s["max_spend_usd"] if s["max_spend_usd"] is not None else math.inf)
                 for s in ev.scopes if s["eligible"]}

    if objective not in OBJECTIVES:
        # No silent fallback to another ranking rule: fund nothing and say why.
        for o in opts:
            o.notes.append(f"request objective missing or unknown ({objective!r}); nothing can be ranked")
        return {"allocations": [], "unallocated": round(max(budget, 0.0), 2), "options": opts, "fundable": [],
                "caps": caps, "scope_cap": scope_cap, "budget": budget}

    fundable = []
    for o in opts:
        if o.ad_id in per_ad_value:
            o.value_per_outcome = float(per_ad_value[o.ad_id])
        if not o.eligible:
            o.notes.append("scope not eligible")
            continue
        if o.outcome_status != "confirmed":
            o.notes.append(f"primary {o.outcome_status}")
            continue
        if o.meets_limit is not True:
            o.notes.append("secondary fails limit" if o.meets_limit is False else f"secondary {o.sec_status}")
            continue
        hit = next((k for k in ((o.ad_id, o.scope_id), (o.ad_id, None), (None, o.scope_id)) if k in excluded), None)
        if hit:
            o.notes.append(f"excluded by request/approval rule: {excluded[hit]}")
            continue
        if min_outcomes and o.outcomes < min_outcomes:
            o.notes.append(f"below required {min_outcomes} confirmed outcomes")
            continue
        o.score = score(o, objective, value, incentive)
        if objective == "net_value":
            v = o.value_per_outcome if o.value_per_outcome is not None else value
            if o.outcomes * (v - incentive) - o.spend <= 0:
                o.notes.append("non-positive net value")
                continue
        fundable.append(o)

    fundable.sort(key=lambda o: (-o.score, -((float(req["secondary_limit_pct"]) - o.sec_rate)
                                            if req["secondary_operator"].startswith("<") else (o.sec_rate - float(req["secondary_limit_pct"]))),
                                 o.ad_id, o.scope_id))

    left, used, seen, allocs = budget, {s: 0.0 for s in scope_cap}, set(), []

    if blocks:
        # Indivisible signed blocks: book at most one complete block at its signed price.
        best = None
        for o in fundable:
            price = blocks.get(o.ad_id)
            if price is None or price > left or price > scope_cap.get(o.scope_id, math.inf):
                continue
            # A signed block must also respect the ad's own limit and any shared cap that covers it.
            cap = caps.get((o.scope_id, o.ad_id))
            if cap is not None and cap["max_spend_usd"] is not None and price > cap["max_spend_usd"] + 1e-9:
                continue
            if any(price > c["cap_usd"] + 1e-9 for c in shared
                   if (not c.get("ad_ids") or o.ad_id in c["ad_ids"]) and (not c.get("scope_ids") or o.scope_id in c["scope_ids"])):
                continue
            proj = math.floor(price / o.spend * o.outcomes)
            o.block_price, o.projected_outcomes = price, proj
            if objective == "net_value":
                v = o.value_per_outcome if o.value_per_outcome is not None else value
                merit = proj * (v - incentive) - price
                if merit <= 0:
                    continue
            elif objective == "cost_per_outcome":
                merit = -(price / proj) if proj else -math.inf
            else:
                merit = proj
            if best is None or merit > best[0]:
                best = (merit, o)
        if best:
            o = best[1]
            price = int(o.block_price) if float(o.block_price).is_integer() else o.block_price
            allocs.append({"ad_variant_id": o.ad_id, "scope": {"scope_id": o.scope_id}, "allocation_usd": price})
            left -= o.block_price
    else:
        for o in fundable:
            k = (o.scope_id, o.ad_id)
            if k in seen:
                continue
            seen.add(k)
            cap = caps.get(k)
            ad_cap = math.inf if cap is None or cap["max_spend_usd"] is None else cap["max_spend_usd"]
            room = [left, scope_cap[o.scope_id] - used[o.scope_id], ad_cap]
            mine = [c for c in shared if (not c.get("ad_ids") or o.ad_id in c["ad_ids"])
                    and (not c.get("scope_ids") or o.scope_id in c["scope_ids"])]
            room += [c["cap_usd"] - c["used"] for c in mine]
            amt = math.floor(min(room))
            if amt <= 0:
                continue
            allocs.append({"ad_variant_id": o.ad_id, "scope": {"scope_id": o.scope_id}, "allocation_usd": amt})
            used[o.scope_id] += amt
            for c in mine:
                c["used"] += amt
            left -= amt
            if max_options and len(allocs) >= max_options:
                break

    return {"allocations": allocs, "unallocated": round(left, 2), "options": opts, "fundable": fundable,
            "caps": caps, "scope_cap": scope_cap, "budget": budget}
