"""Evidence-retrieval tools.

Each tool is plain, deterministic Python over the supplied SQLite files and
briefs. The agent calls them to assemble a case's evidence bundle; nothing here
spends model tokens. Records are tagged with `after_cutoff` instead of being
dropped so the evaluator can verify that the planner ignored them.
"""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DATASET = Path(__file__).resolve().parent.parent / "dataset"


def _rows(db: str, sql: str, params: tuple = ()) -> list[dict]:
    con = sqlite3.connect(f"file:{DATASET / db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


def _in(n: int) -> str:
    return ",".join("?" * n)


# ---------------------------------------------------------------- requests
def load_requests(path: Path | str = DATASET / "marketing_requests.csv") -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@lru_cache(maxsize=None)
def get_brief(campaign_id: str) -> dict:
    """Return the campaign brief (markdown) whose front matter names campaign_id."""
    for p in sorted((DATASET / "campaign_briefs").glob("*.md")):
        text = p.read_text(encoding="utf-8")
        if f"**Campaign ID** `{campaign_id}`" in text:
            return {"source_id": f"brief:{p.stem}", "path": str(p.relative_to(DATASET)), "text": text}
    return {"source_id": None, "path": None, "text": ""}


# ---------------------------------------------------------------- scopes / limits
def get_case_scopes(case_id: str) -> list[dict]:
    return _rows("case_scopes.sqlite", "select * from case_scopes where case_id=? order by scope_id", (case_id,))


def get_scopes(scope_ids: list[str]) -> list[dict]:
    if not scope_ids:
        return []
    return _rows("case_scopes.sqlite", f"select * from case_scopes where scope_id in ({_in(len(scope_ids))})", tuple(scope_ids))


def get_ad_limits(scope_ids: list[str], as_of: str) -> list[dict]:
    if not scope_ids:
        return []
    rows = _rows("ad_limits.sqlite", f"select * from ad_limits where scope_id in ({_in(len(scope_ids))}) order by limit_id", tuple(scope_ids))
    for r in rows:
        r["after_cutoff"] = r["reported_on"] > as_of
        r["not_yet_effective"] = r["effective_on"] > as_of
    return rows


# ---------------------------------------------------------------- ads
@lru_cache(maxsize=None)
def get_ad(ad_id: str) -> dict | None:
    rows = _rows("ads.sqlite", "select * from ads where ad_id=?", (ad_id,))
    return rows[0] if rows else None


def get_campaign_ads(campaign_id: str) -> list[dict]:
    return _rows("ads.sqlite", "select * from ads where campaign_id=? order by ad_id", (campaign_id,))


# ---------------------------------------------------------------- performance
def get_deliveries(scope_ids: list[str], as_of: str) -> list[dict]:
    if not scope_ids:
        return []
    rows = _rows("delivery_report.sqlite",
                 f"select * from delivery_report where scope_id in ({_in(len(scope_ids))}) order by delivery_id",
                 tuple(scope_ids))
    for r in rows:
        r["after_cutoff"] = r["delivery_date"] > as_of
    return rows


def _by_delivery(db: str, table: str, delivery_ids: list[str], as_of: str, order: str) -> list[dict]:
    if not delivery_ids:
        return []
    rows = _rows(db, f"select * from {table} where delivery_id in ({_in(len(delivery_ids))}) order by {order}", tuple(delivery_ids))
    for r in rows:
        r["after_cutoff"] = r["reported_on"] > as_of
    return rows


def get_outcomes(delivery_ids: list[str], as_of: str) -> list[dict]:
    return _by_delivery("outcome_reports.sqlite", "outcome_reports", delivery_ids, as_of, "delivery_id, event, reported_on")


def get_secondary(delivery_ids: list[str], as_of: str) -> list[dict]:
    return _by_delivery("secondary_reports.sqlite", "secondary_reports", delivery_ids, as_of, "delivery_id, metric, reported_on")


def get_video_segments(delivery_ids: list[str], as_of: str) -> list[dict]:
    return _by_delivery("video_segment_metrics.sqlite", "video_segment_metrics", delivery_ids, as_of, "delivery_id, segment_start_ms")


def get_ab_tests(delivery_ids: list[str], as_of: str) -> list[dict]:
    """Every arm row of any comparison that touches one of the deliveries."""
    if not delivery_ids:
        return []
    ids = _rows("ab_tests.sqlite",
                f"select distinct comparison_id from ab_tests where delivery_id in ({_in(len(delivery_ids))})",
                tuple(delivery_ids))
    cids = [r["comparison_id"] for r in ids]
    if not cids:
        return []
    rows = _rows("ab_tests.sqlite",
                 f"select * from ab_tests where comparison_id in ({_in(len(cids))}) order by comparison_id, arm_id, delivery_id",
                 tuple(cids))
    for r in rows:
        r["after_cutoff"] = r["reported_on"] > as_of
    return rows


# ---------------------------------------------------------------- bundle
@dataclass
class Evidence:
    request: dict
    brief: dict
    scopes: list[dict]
    ad_limits: list[dict]
    deliveries: list[dict]
    outcomes: list[dict]
    secondary: list[dict]
    segments: list[dict]
    ab_tests: list[dict]
    ads: dict = field(default_factory=dict)
    peer_scopes: list[dict] = field(default_factory=list)

    def source_ids(self) -> set[str]:
        ids = {self.request["case_id"]}
        if self.brief.get("source_id"):
            ids.add(self.brief["source_id"])
        for coll, key in ((self.scopes, "scope_id"), (self.ad_limits, "limit_id"), (self.deliveries, "delivery_id"),
                          (self.outcomes, "report_id"), (self.secondary, "report_id"),
                          (self.segments, "segment_report_id"), (self.ab_tests, "comparison_id"),
                          (self.peer_scopes, "scope_id")):
            ids.update(r[key] for r in coll)
        ids.update(self.ads)
        return ids


def gather_evidence(req: dict) -> Evidence:
    """Tool pipeline: brief -> case scopes -> deliveries -> reports -> comparisons -> creatives.

    Comparisons can pull in deliveries outside the case's scopes (e.g. a test run
    in another city); those deliveries and their reports are fetched too.
    """
    as_of = req["as_of"]
    scopes = get_case_scopes(req["case_id"])
    scope_ids = [s["scope_id"] for s in scopes]
    deliveries = get_deliveries(scope_ids, as_of)
    ab = get_ab_tests([d["delivery_id"] for d in deliveries], as_of)

    extra = sorted({r["delivery_id"] for r in ab} - {d["delivery_id"] for d in deliveries})
    peer_scopes: list[dict] = []
    if extra:
        extra_rows = _rows("delivery_report.sqlite",
                           f"select * from delivery_report where delivery_id in ({_in(len(extra))})", tuple(extra))
        for r in extra_rows:
            r["after_cutoff"] = r["delivery_date"] > as_of
            r["via_comparison"] = True
        deliveries += extra_rows
        known = set(scope_ids)
        peer_scopes = [s for s in get_scopes(sorted({r["scope_id"] for r in extra_rows} - known))]

    dids = [d["delivery_id"] for d in deliveries]
    ad_ids = sorted({d["ad_id"] for d in deliveries})
    ads = {a: get_ad(a) for a in ad_ids}
    return Evidence(
        request=req,
        brief=get_brief(req["campaign_id"]),
        scopes=scopes,
        ad_limits=get_ad_limits(scope_ids, as_of),
        deliveries=deliveries,
        outcomes=get_outcomes(dids, as_of),
        secondary=get_secondary(dids, as_of),
        segments=get_video_segments(dids, as_of),
        ab_tests=ab,
        ads=ads,
        peer_scopes=peer_scopes,
    )
