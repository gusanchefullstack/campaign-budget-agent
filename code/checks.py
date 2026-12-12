"""Content checks on model-written text, shared by the agent (before a row is written)
and the evaluator (after the run). Zero tokens.

Hard problems (rationale_problems) block the row: the agent retries the narrate call
once and then falls back to a rationale built from the planner's facts. Keep them
narrow: only text that cannot be a real explanation. Softer signals belong in
rationale_warnings, which never trigger a paid retry.
"""
from __future__ import annotations

import re

PLACEHOLDERS = re.compile(r"^\s*(x+|placeholder|todo|tbd|n/?a|none|null|lorem ipsum.*|\.+|-+|\?+)\s*$", re.I)
PLACEHOLDER_WORDS = re.compile(r"\b(PLACEHOLDER|TODO|TBD|lorem ipsum|insert (rationale|text) here)\b", re.I)
MIN_CHARS = 80
MIN_WORDS = 12


def rationale_problems(text) -> list[str]:
    """Reasons this rationale cannot be shipped; [] when it is acceptable."""
    if not isinstance(text, str) or not text.strip():
        return ["rationale is empty"]
    t = text.strip()
    if PLACEHOLDERS.match(t):
        return [f"rationale is a placeholder ({t[:20]!r})"]
    out = []
    if PLACEHOLDER_WORDS.search(t):
        out.append("rationale contains placeholder text")
    if len(t) < MIN_CHARS or len(re.findall(r"[A-Za-z]{2,}", t)) < MIN_WORDS:
        out.append(f"rationale is too short ({len(t)} chars)")
    return out


def rationale_warnings(text: str, unallocated: float, allocated: float) -> list[str]:
    """Advisory only: phrasing varies too much to block on these."""
    w = []
    if not isinstance(text, str):
        return w
    if unallocated >= 1 and not re.search(
            r"unallocated|unspent|not (?:be )?(?:allocated|spent|committed|funded)|is allocated|held back|hold|reserve|"
            r"remain|left (?:over|unfunded|idle)|idle|no (?:ad|option|placement|current)", text, re.I):
        w.append(f"rationale does not clearly explain the ${unallocated:g} left unallocated")
    return w


def fallback_rationale(req: dict, plan: dict) -> str:
    """Plain rationale from the planner's own facts, used only when the model's text fails twice."""
    budget = float(req["budget_usd"] or 0)
    allocs, unalloc = plan["allocations"], plan["unallocated"]
    sec = f"{req['secondary_metric'].replace('_', ' ')} {req['secondary_operator']} {req['secondary_limit_pct']}%"
    if allocs:
        funded = "; ".join(f"${a['allocation_usd']:g} to {a['ad_variant_id']} in {a['scope']['scope_id']}" for a in allocs)
        s = [f"The plan funds {funded}, ranked by {req['objective'].replace('_', ' ')} among options that are eligible, "
             f"confirmed by the cutoff and within the limit ({sec})."]
    else:
        s = [f"None of the ${budget:g} is allocated, because no option passed the eligibility, confirmation and limit checks ({sec})."]
    blocked = [f"{o.ad_id} in {o.scope_id}: {'; '.join(o.notes)}" for o in plan["options"] if o.notes]
    if blocked:
        s.append("Not funded: " + " | ".join(blocked[:4]) + ".")
    if allocs and unalloc >= 1:
        s.append(f"${unalloc:g} stays unallocated because the funded options reached their budget, scope or ad caps.")
    s.append("This rationale was generated from the planner's facts because the model's explanation failed validation.")
    return " ".join(s)
