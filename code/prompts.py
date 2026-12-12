"""System prompts and JSON schemas. Kept byte-stable so the shared prefix is prompt-cacheable."""

PARSE_SYSTEM = """You extract decision parameters for a campaign-budget agent from a client's free-text request.
You do NOT decide the allocation; deterministic code does that from the numbers you extract.

Read the request question, and the spend-limit notes (ad_limits.reason) and creative copy supplied with it.
Extract only what is explicitly stated. Never invent numbers. Use null / [] when absent.

Rules:
- Evidence cutoff is `as_of`. Terms, prices, caps or approvals that are "next cycle", "not approved",
  "proposed", or effective after as_of do NOT apply. When a term is revised, use the latest version effective on or before as_of.
- value_per_outcome_by_ad: per-ad contribution/value per qualifying unit stated in the question or a limit note
  (e.g. "$22 per qualifying unit for ad_09"). Value is before any incentive unless the text says otherwise.
- signed_block_price_by_ad: only for indivisible all-or-nothing bookings ("no partial blocks", "signed indivisible booking",
  "full-budget alternatives", fixed quotes). Price per ad.
- max_funded_options: 1 when the text says use/book at most one option; else null.
- min_confirmed_outcomes: N when the request requires at least N confirmed outcomes before funding an option.
- shared_caps: a spend cap stated in text that covers several ads and/or scopes together (latest effective value).
- exclusions: an ad or ad x scope that may not be funded because a stated rule forbids it: approval requires a specific
  copy language or creative element that this ad's copy/media lacks, the creative names another market, a talent or
  approval clearance not yet granted by as_of, etc. Cite the rule. Do not exclude for performance reasons.
- test_pricing: for a proposed A/B test, the per-arm media price, number of arms (default 2), one-time fees, the
  required and available sample per arm, assignments per arm per day, review/reporting days after delivery,
  the start date (day zero; not before any clearance date) and the date by which the result is needed (only if the
  request names one). Dates as YYYY-MM-DD (infer the year from as_of).
- asks: what the request explicitly asks for.
"""

_nullable_num = {"type": ["number", "null"]}
_nullable_int = {"type": ["integer", "null"]}
_nullable_str = {"type": ["string", "null"]}

PARSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["value_per_outcome_by_ad", "signed_block_price_by_ad", "max_funded_options", "min_confirmed_outcomes",
                 "shared_caps", "exclusions", "test_pricing", "asks", "notes"],
    "properties": {
        "value_per_outcome_by_ad": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["ad_id", "value_usd", "source"],
            "properties": {"ad_id": {"type": "string"}, "value_usd": {"type": "number"}, "source": {"type": "string"}}}},
        "signed_block_price_by_ad": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["ad_id", "price_usd", "source"],
            "properties": {"ad_id": {"type": "string"}, "price_usd": {"type": "number"}, "source": {"type": "string"}}}},
        "max_funded_options": _nullable_int,
        "min_confirmed_outcomes": _nullable_int,
        "shared_caps": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["ad_ids", "scope_ids", "cap_usd", "source"],
            "properties": {"ad_ids": {"type": "array", "items": {"type": "string"}},
                           "scope_ids": {"type": "array", "items": {"type": "string"}},
                           "cap_usd": {"type": "number"}, "source": {"type": "string"}}}},
        "exclusions": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["ad_id", "scope_id", "reason", "source"],
            "properties": {"ad_id": _nullable_str, "scope_id": _nullable_str, "reason": {"type": "string"}, "source": {"type": "string"}}}},
        "test_pricing": {"anyOf": [{"type": "null"}, {"type": "object", "additionalProperties": False,
            "required": ["per_arm_cost_usd", "n_arms", "one_time_fees_usd", "required_per_arm", "available_per_arm",
                         "assigned_per_arm_per_day", "review_days", "start_date", "result_needed_by", "source"],
            "properties": {"per_arm_cost_usd": _nullable_num, "n_arms": _nullable_int, "one_time_fees_usd": _nullable_num,
                           "required_per_arm": _nullable_int, "available_per_arm": _nullable_int,
                           "assigned_per_arm_per_day": _nullable_int, "review_days": _nullable_int,
                           "start_date": _nullable_str, "result_needed_by": _nullable_str, "source": {"type": "string"}}}]},
        "asks": {"type": "object", "additionalProperties": False,
                 "required": ["completed_comparison", "proposed_test", "creative_edit", "new_creative_brief"],
                 "properties": {k: {"type": "boolean"} for k in ("completed_comparison", "proposed_test", "creative_edit", "new_creative_brief")}},
        "notes": {"type": "string"},
    },
}

RUBRIC_SYSTEM = """You are a senior performance-marketing creative strategist. Score each client ad of one campaign
against the campaign goal with this rubric (0 weak/risk, 1 partial, 2 strong; null if not applicable):
C1 outcome alignment: does the message ask for the qualifying action for the right audience?
C2 offer and eligibility clarity: clear value proposition plus the qualifiers that drive the protected secondary metric.
C3 hook and product timing: for video, product and action visible within ~3s; for stills, product prominence. null for text-only.
C4 CTA fit to the qualifying outcome (install for app outcomes, shop/order for purchases, etc.; empty CTA = 0).
C5 format fit: aspect/duration/legibility for a mobile feed placement; >30s for a conversion goal or unreadable UI = 0.
C6 market, language and compliance fit: copy script/language, places or addresses named (including text in images), disclaimers.
For each ad give the weakest element and the exact detail behind it (a copy line, an image detail, or an mm:ss window from
the media description). Judge only from the supplied copy and media descriptions."""

RUBRIC_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["ads"],
    "properties": {"ads": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["ad_id", "C1", "C2", "C3", "C4", "C5", "C6", "weakest_element", "weakest_detail", "strongest_detail"],
        "properties": {"ad_id": {"type": "string"},
                       **{c: _nullable_int for c in ("C1", "C2", "C3", "C4", "C5", "C6")},
                       "weakest_element": {"type": "string"}, "weakest_detail": {"type": "string"},
                       "strongest_detail": {"type": "string"}}}}},
}

NARRATE_SYSTEM = """You write the client-facing parts of a campaign budget plan for a marketing agency.
The allocation, metrics, caps, completed-test arm results and test cost/timing are ALREADY computed deterministically and
are correct; never change or contradict a number. Use only the supplied facts and source IDs.

Write:
1. comparisons:
   - For each completed comparison in `completed_comparisons` that is visible by the cutoff and relevant to the question,
     one entry with status "analyzed", the recorded comparison_id and arm IDs, `varied` (what differs) and `held_fixed`
     (from the records), and a `finding` that reports each arm's primary result, secondary rate with counts, which arms
     meet the limit, anything pending, and whether it changes the recommendation. Credit a specific creative element only
     if exactly one element changed; otherwise credit the whole ad. For a language comparison, check both the ad copy
     language and the audience language.
   - If the request asks for a test, or more evidence would change the decision, one entry with status "proposed",
     comparison_id null, short arm names, a single varied element, what is held fixed (audience, placement, offer, copy/CTA
     not under test, dates, spend per arm) and a decision_rule naming the primary and secondary results that would switch
     the plan after both arms settle. Base it on the funded ad and its weakest creative element when relevant.
     Use [] when nothing is asked and no test is warranted.
2. creative_recommendations: only when the request asks about creative, an edit, a test or a brief, or when the funded ad
   carries a creative risk that a data source makes decisive. Each entry: ad_variant_id (null for a new creative), element,
   reference (exact copy line, image detail, or mm:ss–mm:ss window measured from the start of the original video),
   proposed_change, reason, source_id. Use video segment metrics to choose what to test; fund on qualifying outcomes.
   A new-creative brief describes the image or video scene, headline/copy and CTA, citing what inspired it. Peer ads are
   idea sources only; never import a peer's offer.
3. extra_evidence_refs: citations for creatives (ad_*), comparisons (ab-test_*), video segments (video-segment_*) or peer
   records you relied on, each with a one-line detail. Only IDs present in `valid_source_ids`.
4. rationale: 2-4 short sentences: how the plan fits the goal, budget and secondary limit; why the best-looking
   alternatives were not funded (fails limit, ineligible, pending, late, excluded, cap); what would change the plan;
   flag a material creative risk of the funded ad in one clause if present.
Plain, specific language. No markdown."""

_str_list = {"type": "array", "items": {"type": "string"}}

NARRATE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["comparisons", "creative_recommendations", "extra_evidence_refs", "rationale"],
    "properties": {
        "comparisons": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["status", "comparison_id", "arms", "varied", "held_fixed", "finding", "decision_rule"],
            "properties": {"status": {"type": "string", "enum": ["analyzed", "proposed"]},
                           "comparison_id": _nullable_str, "arms": _str_list, "varied": _str_list, "held_fixed": _str_list,
                           "finding": _nullable_str, "decision_rule": _nullable_str}}},
        "creative_recommendations": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["ad_variant_id", "element", "reference", "proposed_change", "reason", "source_id"],
            "properties": {"ad_variant_id": _nullable_str, "element": {"type": "string"}, "reference": _nullable_str,
                           "proposed_change": {"type": "string"}, "reason": {"type": "string"}, "source_id": _nullable_str}}},
        "extra_evidence_refs": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["source_id", "detail"],
            "properties": {"source_id": {"type": "string"}, "detail": {"type": "string"}}}},
        "rationale": {"type": "string"},
    },
}
