"""Campaign budget agent: tools -> parse -> deterministic plan -> narrate -> validated output row.

Per request the agent makes two model calls (parse, narrate). Creative inspection is
amortised: one cached description per media file and one cached rubric per campaign.
Each case writes a trace (runs/traces/<case_id>.json) that the evaluator reviews.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import checks
import facts
import llm
import media
import planner
import prompts
import tools

TRACE_DIR = llm.ROOT / "runs" / "traces"
RUBRIC_DIR = llm.ROOT / "runs" / "creative_rubric"
_rubric_locks: dict[str, threading.Lock] = {}
_rubric_guard = threading.Lock()


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)


# ------------------------------------------------------------------ creative context (cached)
def media_paths(ad: dict) -> list[str]:
    return [p.strip() for p in (ad.get("media_path") or "").split("\n") if p.strip()]


def creative_card(ad: dict, full: bool = False) -> dict:
    descs = [media.describe(p) for p in media_paths(ad)]
    card = {"ad_id": ad["ad_id"], "source": ad["ad_source"], "brand": ad["brand"], "copy": ad["ad_copy"], "cta": ad["cta"],
            "format": "text-only" if not descs else ("carousel" if len(descs) > 1 else descs[0]["kind"])}
    if descs:
        card["media"] = [{"path": d["media_path"], "summary": d["summary"], "on_screen_text": d["on_screen_text"][:6],
                          **({"timeline": d["timeline"], "first_appearance": d["first_appearance"],
                              "market_or_language_cues": d["market_or_language_cues"]} if full else {})} for d in descs]
    return card


def campaign_rubric(campaign_id: str) -> dict:
    with _rubric_guard:
        lock = _rubric_locks.setdefault(campaign_id, threading.Lock())
    with lock:
        RUBRIC_DIR.mkdir(parents=True, exist_ok=True)
        out = RUBRIC_DIR / f"{campaign_id}.json"
        if out.exists():
            return json.loads(out.read_text())
        ads = [a for a in tools.get_campaign_ads(campaign_id) if a["ad_source"] == "campaign"]
        brief = tools.get_brief(campaign_id)["text"]
        cards = [creative_card(a, full=True) for a in ads]
        res = llm.call_json(purpose="creative_rubric", case_id=campaign_id, system=prompts.RUBRIC_SYSTEM,
                            content=f"Campaign brief:\n{brief}\n\nClient ads:\n{_j(cards)}", schema=prompts.RUBRIC_SCHEMA,
                            max_tokens=8000)
        scores = {a["ad_id"]: a for a in res["ads"]}
        out.write_text(json.dumps(scores, indent=1))
        return scores


# ------------------------------------------------------------------ step 1: parse
def parse_call(ev: tools.Evidence) -> dict:
    req = ev.request
    limits = [{k: l[k] for k in ("limit_id", "scope_id", "ad_id", "max_spend_usd", "remaining_capacity", "effective_on", "reported_on", "reason")}
              for l in ev.ad_limits if not l["after_cutoff"]]
    scopes = [{k: s[k] for k in ("scope_id", "region", "country", "language", "platform", "channel", "os", "age_band", "eligible", "max_spend_usd")}
              for s in ev.scopes]
    ads = [{"ad_id": a["ad_id"], "copy": a["ad_copy"], "cta": a["cta"],
            "media": [media.describe(p)["summary"] for p in media_paths(a)]} for a in ev.ads.values() if a]
    payload = {"request": {k: req[k] for k in req}, "scopes": scopes, "ad_limit_notes": limits, "ads": ads}
    return dict(purpose="parse", case_id=req["case_id"], system=prompts.PARSE_SYSTEM, content=_j(payload),
                schema=prompts.PARSE_SCHEMA, max_tokens=3000)


def to_params(p: dict) -> dict:
    return {
        "value_per_outcome_by_ad": {x["ad_id"]: x["value_usd"] for x in p["value_per_outcome_by_ad"]},
        "signed_block_price_by_ad": {x["ad_id"]: x["price_usd"] for x in p["signed_block_price_by_ad"]},
        "max_funded_options": p["max_funded_options"],
        "min_confirmed_outcomes": p["min_confirmed_outcomes"],
        "shared_caps": p["shared_caps"],
        "exclusions": p["exclusions"],
    }


# ------------------------------------------------------------------ step 3: narrate
def narrate_call(ev: tools.Evidence, plan: dict, metrics: list, comps: list, tmath: dict | None, parsed: dict,
            rubric: dict, valid_ids: set) -> dict:
    req = ev.request
    opts = [{"ad_id": o.ad_id, "scope_id": o.scope_id, "delivery_id": o.delivery_id, "not_funded_because": o.notes,
             "stress": facts.stress(o, req), "block_projection": o.projected_outcomes} for o in plan["options"]]
    case_ads = [a for a in ev.ads.values() if a]
    peer = [a for a in tools.get_campaign_ads(req["campaign_id"]) if a["ad_source"] == "peer"]
    payload = {
        "request": req,
        "brief": ev.brief["text"],
        "allocations": plan["allocations"], "unallocated_budget_usd": plan["unallocated"],
        "decision_metrics": metrics, "option_notes": opts,
        "scopes": [{k: s[k] for k in ("scope_id", "region", "country", "language", "platform", "channel", "os", "age_band", "eligible", "max_spend_usd")} for s in ev.scopes],
        "ad_limits_used": [{k: l[k] for k in ("limit_id", "scope_id", "ad_id", "max_spend_usd", "reason")} for l in plan["caps"].values()],
        "parsed_request": parsed,
        "completed_comparisons": comps,
        "proposed_test_cost_and_timing": tmath,
        "video_segments": facts.segment_table(ev),
        "creatives": [creative_card(a, full=True) for a in case_ads],
        "creative_rubric": {a["ad_id"]: rubric.get(a["ad_id"]) for a in case_ads if a["ad_source"] == "campaign"},
        "peer_ads": [creative_card(a) for a in peer],
        "valid_source_ids": sorted(valid_ids),
    }
    return dict(purpose="narrate", case_id=req["case_id"], system=prompts.NARRATE_SYSTEM, content=_j(payload),
                schema=prompts.NARRATE_SCHEMA, max_tokens=6000)


# ------------------------------------------------------------------ assemble
class Case:
    """State of one request across the agent's stages (lets the same code run sync or batched)."""

    def __init__(self, req: dict):
        self.req = req
        self.ev = tools.gather_evidence(req)                 # stage 0: tools
        self.rubric = campaign_rubric(req["campaign_id"])    # cached per campaign
        self.parse_kwargs = parse_call(self.ev)

    def plan(self, parsed: dict) -> dict:                    # stage 2: deterministic decision
        self.parsed = parsed
        self.params = to_params(parsed)
        self.plan_ = planner.allocate(self.ev, self.params)
        self.metrics = facts.decision_metrics(self.ev, self.plan_["options"])
        self.comps = facts.analyzed_comparisons(self.ev)
        self.tmath = facts.test_math(parsed.get("test_pricing"), self.plan_["unallocated"])
        peer_ids = {a["ad_id"] for a in tools.get_campaign_ads(self.req["campaign_id"])}
        self.valid = self.ev.source_ids() | peer_ids
        self.narrate_kwargs = narrate_call(self.ev, self.plan_, self.metrics, self.comps, self.tmath, parsed,
                                           self.rubric, self.valid)
        return self.narrate_kwargs

    def finish(self, text: dict) -> dict:                    # stage 4: validate + assemble
        return assemble(self, *validate_narration(self, text))


def validate_narration(cs: "Case", text: dict) -> tuple[dict, dict]:
    """Check the model's rationale before it can reach the output row.

    A failing rationale gets one synchronous retry that tells the model what was wrong (a
    different payload, so it never replays the cached answer). If the retry fails too, the
    rationale is rebuilt from the planner's facts. Everything is recorded in the trace.
    """
    step = {"tool": "validate", "rationale_problems": checks.rationale_problems(text.get("rationale")),
            "retried": False, "fallback": False, "original_output": text}
    if step["rationale_problems"]:
        kw = dict(cs.narrate_kwargs, purpose="narrate_retry")
        kw["content"] = kw["content"] + (
            "\n\nYOUR PREVIOUS ANSWER WAS REJECTED: " + "; ".join(step["rationale_problems"])
            + ". Answer again in full. The rationale must be 2-4 complete, specific sentences as instructed.")
        retry = llm.call_json(**kw)
        step["retried"], step["retry_output"] = True, retry
        step["retry_problems"] = checks.rationale_problems(retry.get("rationale"))
        if step["retry_problems"]:
            retry = dict(retry, rationale=checks.fallback_rationale(cs.req, cs.plan_))
            step["fallback"] = True
        text = retry
    return text, step


def run_case(req: dict) -> dict:
    c = Case(req)
    narrate_kwargs = c.plan(llm.call_json(**c.parse_kwargs))
    return c.finish(llm.call_json(**narrate_kwargs))


def assemble(cs: "Case", text: dict, check: dict | None = None) -> dict:
    req, ev, plan, metrics, comps, tmath = cs.req, cs.ev, cs.plan_, cs.metrics, cs.comps, cs.tmath
    valid, parsed, params, rubric = cs.valid, cs.parsed, cs.params, cs.rubric
    # Deterministic post-processing: attach test math, drop unknown citations, keep numbers authoritative.
    comparisons = []
    for c in text["comparisons"]:
        c = {k: v for k, v in c.items() if v is not None or k == "comparison_id"}
        if c["status"] == "proposed":
            c["comparison_id"] = None
            c.pop("finding", None)
            if tmath:
                for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "shortfall_usd",
                          "delivery_days", "result_date", "fits_deadline"):
                    if k in tmath:
                        c[k] = tmath[k]
        else:
            c.pop("decision_rule", None)
            if c.get("comparison_id") not in valid:
                continue
            rec = next((x for x in comps if x["comparison_id"] == c["comparison_id"]), None)
            if rec:  # recorded arm IDs are authoritative
                c["arms"] = [a["arm_id"] for a in rec["arms"]]
        comparisons.append(c)
    creative = [{k: v for k, v in c.items()} for c in text["creative_recommendations"]
                if c.get("source_id") in (None, *valid)]
    refs = facts.evidence_refs(ev, plan, plan["options"])
    seen = {r["source_id"] for r in refs}
    dropped = []
    for r in text["extra_evidence_refs"]:
        if r["source_id"] in valid and r["source_id"] not in seen:
            refs.append(r); seen.add(r["source_id"])
        else:  # reported in the trace instead of vanishing silently
            dropped.append({**r, "why": "already cited" if r["source_id"] in seen else "not a valid source_id for this case"})

    row = {"case_id": req["case_id"], "allocations_json": plan["allocations"],
           "unallocated_budget_usd": plan["unallocated"], "decision_metrics_json": metrics,
           "creative_recommendations_json": creative, "comparisons_json": comparisons,
           "evidence_refs_json": refs, "rationale": text["rationale"]}

    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    trace = {"case_id": req["case_id"], "request": req,
             "steps": [
                 {"tool": "gather_evidence", "retrieved": sorted(ev.source_ids()),
                  "after_cutoff_ignored": sorted({r.get("report_id") or r.get("limit_id") or r.get("delivery_id")
                                                  for coll in (ev.outcomes, ev.secondary, ev.ad_limits, ev.deliveries)
                                                  for r in coll if r.get("after_cutoff")} - {None})},
                 {"tool": "campaign_rubric", "ads": {k: rubric.get(k) for k in ev.ads}},
                 {"llm": "parse", "output": parsed},
                 {"tool": "planner.allocate", "params": params,
                  "options": [vars(o) for o in plan["options"]], "allocations": plan["allocations"],
                  "unallocated": plan["unallocated"],
                  "caps": {f"{k[0]}|{k[1]}": v for k, v in plan["caps"].items()}},
                 {"tool": "facts", "completed_comparisons": comps, "test_math": tmath},
                 {"llm": "narrate", "output": text if not (check or {}).get("retried") else check.get("original_output")},
                 {**{k: v for k, v in (check or {"tool": "validate", "rationale_problems": [], "retried": False,
                                                 "fallback": False}).items() if k != "original_output"},
                  "rationale_warnings": checks.rationale_warnings(row["rationale"], plan["unallocated"],
                                                                  sum(a["allocation_usd"] for a in plan["allocations"])),
                  "dropped_evidence_refs": dropped},
             ],
             "output": row}
    (TRACE_DIR / f"{req['case_id']}.json").write_text(json.dumps(trace, indent=1, default=str))
    return row
