#!/usr/bin/env python3
"""Golden-set eval gate: ask a running Hold Desk backend for a recommendation on every example hold
and compare it with the expected one. Exit 1 if the pass rate is below the threshold.
Usage: run_evals.py <backend-url> [root] [--threshold 1.0] [--groups approver]
The example holds come from the mock ERP seed data, so run it against the mock ERP only."""
import argparse, json, os, sys, urllib.parse, urllib.request, urllib.error
import yaml

def recommend(base, hold, groups):
    hold_seg = urllib.parse.quote(str(hold), safe="")
    req = urllib.request.Request(f"{base}/api/holds/{hold_seg}/recommend?refresh=true", method="POST", headers={"x-forwarded-groups": groups})
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- eval runner; the URL is the backend address given on the command line by the operator or CI, never request input
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)["recommendation"], None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return None, str(e)

def run(base, root=".", threshold=1.0, groups="approver"):
    stages = yaml.safe_load(open(f"{root}/stages.yaml"))["stages"]
    enabled = {s["skill"] for s in stages if s.get("enabled")}
    results = []
    for d in sorted(os.listdir(f"{root}/skills")):
        sk = yaml.safe_load(open(f"{root}/skills/{d}/skill.yaml"))
        if sk["metadata"]["name"] not in enabled: continue
        for c in yaml.safe_load(open(f"{root}/skills/{d}/examples.yaml"))["cases"]:
            got, err = recommend(base, c["hold"], groups)
            results.append({"skill": sk["metadata"]["name"], "hold": c["hold"], "expect": c["expect"], "got": got, "error": err, "pass": got == c["expect"]})
    passed = sum(r["pass"] for r in results)
    rate = passed / len(results) if results else 0.0
    return results, rate, rate >= threshold and bool(results)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("base"); ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--threshold", type=float, default=1.0); ap.add_argument("--groups", default="approver")
    ap.add_argument("--json", help="also write the results list to this file (used by gen-scorecard.py)")
    a = ap.parse_args()
    results, rate, ok = run(a.base.rstrip("/"), a.root, a.threshold, a.groups)
    for r in results:
        print(("ok   " if r["pass"] else "FAIL ") + f"{r['skill']} {r['hold']} expected {r['expect']} got {r['got'] or r['error']}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh: json.dump(results, fh, indent=2)
    print(f"eval-gate: pass rate {rate:.2f} (threshold {a.threshold}) {'ok' if ok else 'FAIL'}")
    sys.exit(0 if ok else 1)
