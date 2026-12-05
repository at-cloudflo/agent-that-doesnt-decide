"""Smoke test for a running local demo. Standard library only.

    python scripts/smoke_test.py [http://localhost:8080]

Validates an order, runs the reference planner on one request, replays the decision and checks
the audit chain. Does not change the policy.
"""
import json
import sys
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/") + "/console/api"
REQUEST = ("We are opening three new offices. We need 150 laptops, 150 monitors and 50 docking stations. Our maximum budget is "
           "$150,000. Everything must be delivered within two weeks. Alternative brands are acceptable if the technical "
           "specifications are equivalent.")
failed = 0


def call(path, body=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def check(name, ok, detail=""):
    global failed
    failed += 0 if ok else 1
    print(("PASS  " if ok else "FAIL  ") + name + (f"  ({detail})" if detail else ""))


import time
for attempt in range(40):          # the services take a few seconds to start
    try:
        meta = call("/meta")
        break
    except OSError:
        time.sleep(2)
else:
    sys.exit(f"Nothing is answering at {BASE}. Start the demo first (docker compose up, or ./scripts/run_local.sh).")
check("console reachable, policy model loaded", bool(meta["model"]["version"]), "v" + meta["model"]["version"])
runner = meta["agent_runner"]
check("agent runner reachable", runner.get("reachable", False))
print("      LLM configured:", runner.get("llm_configured"), "| model:", runner.get("model"))

model = call("/model")
check("policy has 9 decision tables with no overlaps or gaps", len(model["model"]["decisions"]) == 9 and not model["problems"])

pick = lambda cat: next(p["sku"] for p in meta["catalog"] if p["category"] == cat and p["tier"] == "alternative")
order = call("/orders/validate", {"customer_id": "CRM-87329", "requested_discount_percent": 8,
                                  "items": [{"sku": pick("laptop"), "quantity": 150}, {"sku": pick("monitor"), "quantity": 150},
                                            {"sku": pick("docking_station"), "quantity": 50}]})
check("order validation returns a decision with a 9-step rule trace", order.get("ok") and len(order["steps"]) == 9,
      f"{order['decision']['label']}, margin {order['decision']['margin_percent']}%")

run = call("/agent/run", {"customer_id": "CRM-87329", "request_text": REQUEST, "mode": "reference"})
check("agent seat (reference planner) works the case to an outcome", run.get("ok") and run["outcome"] == "FINALIZED",
      f"{run.get('outcome')}, {len(run.get('run', {}).get('trace', []))} tool calls")
blob = json.dumps(run.get("run", {}))
check("nothing sensitive in what the agent received", not any(x in blob for x in ("CRM-87329", "Example Industries", "INTERNAL-SKU", "supplier_cost")))

case = call("/cases/" + run["case_id"])
final = next(p for p in case["proposals"] if p["state"] == "FINALIZED")
ev = call("/evaluations/" + final["evaluation_id"])
check("recorded decision replays identically", ev["replay"]["identical"], f"model v{ev['model_version']}")
check("audit chain intact", call("/audit/verify")["chain_valid"])

if runner.get("llm_configured"):
    llm = call("/agent/run", {"customer_id": "CRM-87329", "request_text": REQUEST, "mode": "llm"})
    check("LLM agent run completes", llm.get("ok") and llm["outcome"] not in ("ERROR", "NO_TERMINAL_ACTION"),
          f"{llm.get('outcome')}, {(llm.get('run', {}).get('usage') or {}).get('total_tokens')} tokens, error={llm.get('run', {}).get('error')}")
else:
    print("SKIP  LLM agent run (no model key configured)")

print("\n" + ("All checks passed." if not failed else f"{failed} check(s) failed."))
sys.exit(1 if failed else 0)
