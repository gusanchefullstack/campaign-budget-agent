"""output.csv writer and contract checks. The header is read from the kickoff template."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from tools import DATASET

with open(DATASET / "output.csv", newline="", encoding="utf-8") as _fh:
    HEADER = next(csv.reader(_fh))

JSON_COLS = [c for c in HEADER if c.endswith("_json")]


def _compact(v) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _num(x):
    if isinstance(x, float) and x.is_integer():
        return int(x)
    return x


def to_row(plan: dict) -> dict:
    row = {}
    for c in HEADER:
        v = plan.get(c)
        if c in JSON_COLS:
            row[c] = _compact(v if v is not None else [])
        elif c == "unallocated_budget_usd":
            row[c] = _num(round(v, 2)) if v is not None else ""
        else:
            row[c] = "" if v is None else str(v)
    return row


def write_csv(plans: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=HEADER, lineterminator="\n")
        w.writeheader()
        for p in plans:
            w.writerow(to_row(p))


def check_file(path: Path, expected_ids: list[str]) -> list[str]:
    """Contract checks from SUBMISSION.md. Returns a list of problems (empty == pass)."""
    problems = []
    raw = path.read_bytes()
    if b"\r\n" in raw:
        problems.append("CRLF line endings")
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if rows[0] != HEADER:
        problems.append(f"header mismatch: {rows[0]}")
    recs = [dict(zip(rows[0], r)) for r in rows[1:]]
    ids = [r["case_id"] for r in recs]
    if len(ids) != len(set(ids)):
        problems.append("duplicate case_id")
    missing = set(expected_ids) - set(ids)
    extra = set(ids) - set(expected_ids)
    if missing:
        problems.append(f"missing {len(missing)} case_ids e.g. {sorted(missing)[:3]}")
    if extra:
        problems.append(f"unexpected case_ids {sorted(extra)[:3]}")
    for r in recs:
        for c in JSON_COLS:
            try:
                v = json.loads(r[c])
            except Exception:
                problems.append(f"{r['case_id']}.{c}: invalid JSON")
                continue
            if not isinstance(v, list) or not all(isinstance(o, dict) for o in v):
                problems.append(f"{r['case_id']}.{c}: not an array of objects")
            if "\n" in r[c]:
                problems.append(f"{r['case_id']}.{c}: multi-line JSON")
        try:
            float(r["unallocated_budget_usd"])
        except ValueError:
            problems.append(f"{r['case_id']}: unallocated_budget_usd not numeric")
    return problems
