"""Quick regression: planner allocations vs the 37 worked sample plans."""
import csv, json
import planner, tools

reqs = tools.load_requests(tools.DATASET / "sample_marketing_requests.csv")
gold = {r["case_id"]: r for r in csv.DictReader(open(tools.DATASET / "sample_output.csv"))}
norm = lambda L: sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"])) for x in L)
ok = 0
for r in reqs:
    p = planner.allocate(tools.gather_evidence(r))
    g = gold[r["case_id"]]
    m = norm(p["allocations"]) == norm(json.loads(g["allocations_json"])) and abs(p["unallocated"] - float(g["unallocated_budget_usd"])) < .01
    ok += m
    if not m:
        print("MISS", r["case_id"], norm(p["allocations"]), p["unallocated"], "gold", g["unallocated_budget_usd"])
print(f"sample allocation match {ok}/{len(reqs)}")
