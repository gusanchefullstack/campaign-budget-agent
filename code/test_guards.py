"""Zero-token tests for the guards added after submission. Run: code/.venv/bin/python code/test_guards.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402
import llm  # noqa: E402
import planner  # noqa: E402
import tools  # noqa: E402


def test_rationale_check():
    for bad in ("x", "PLACEHOLDER", "", "   ", "TODO", "n/a", "Funded ad_09.", None):
        assert checks.rationale_problems(bad), bad
    good = ("The full $125 block goes to ad_09 in scope_1379 because it delivers the highest confirmed net value, "
            "$4,819.36 versus $4,259.36 for ad_11, and its late rate of 3.61% is within the 6% limit.")
    assert checks.rationale_problems(good) == []
    assert checks.rationale_warnings(good, 0, 125) == []
    assert checks.rationale_warnings(good, 40, 85)  # $40 left and not explained


def test_unknown_objective_funds_nothing():
    req = next(r for r in tools.load_requests() if r["case_id"] == "case_36")
    for obj in ("", "maximize_vibes"):
        plan = planner.allocate(tools.gather_evidence(dict(req, objective=obj)))
        assert plan["allocations"] == [] and plan["unallocated"] == float(req["budget_usd"]), obj
        assert all(any("objective" in n for n in o.notes) for o in plan["options"])
    # With its real objective and the per-unit values parsed from the request, case_36 still funds ad_09.
    plan = planner.allocate(tools.gather_evidence(req), {"value_per_outcome_by_ad": {"ad_09": 22, "ad_11": 25}})
    assert [a["ad_variant_id"] for a in plan["allocations"]] == ["ad_09"]


def test_cache_hash_detects_edits():
    with tempfile.TemporaryDirectory() as d:
        old = llm.CACHE_DIR
        llm.CACHE_DIR = Path(d)
        try:
            res = {"rationale": "a real answer"}
            meta = {"result_sha256": llm._digest(res)}
            f = Path(d) / "k.json"
            f.write_text(json.dumps({"payload_key": "k", "result": res, "meta": meta}))
            assert llm._cached("k") == res
            f.write_text(json.dumps({"payload_key": "k", "result": {"rationale": "x"}, "meta": meta}))
            try:
                llm._cached("k")
                raise AssertionError("edited cache entry was accepted")
            except RuntimeError:
                pass
            f.write_text(json.dumps({"payload_key": "k", "result": res}))  # legacy entry without meta
            assert llm._cached("k") == res
        finally:
            llm.CACHE_DIR = old


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
