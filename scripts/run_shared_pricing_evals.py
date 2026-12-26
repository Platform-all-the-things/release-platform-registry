#!/usr/bin/env python3
"""Shared pricing policy evaluator and CI proof runner.

Discovers every skill and agent that references a shared policy file (for example
`policies/pricing-rules.yaml`) and runs the golden cases of ALL dependent agents
through a live MCP tool server. Used both in normal runs and when a policy file
changes in git to prove "change once, apply everywhere".

Stdlib + PyYAML only (no new dependencies). Uses http.client with explicit http
scheme validation instead of urllib.request.urlopen.
"""
import argparse
import http.client
import json
import os
import subprocess
import sys
from urllib.parse import urlsplit
import yaml

ALLOWED_WRITE_TOOL = "add_hold_note"
DEFAULT_POLICY_REL = "policies/pricing-rules.yaml"


def _http_json(url, method="GET", headers=None, body=None, timeout=30):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError(f"unsupported URL (expected http://host[:port]/path): {url}")
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    req_headers = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        req_headers.setdefault("content-type", "application/json")
        req_headers["content-length"] = str(len(payload))
    conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
    try:
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        status = resp.status
    finally:
        conn.close()
    data = json.loads(raw) if raw else None
    return status, data


def load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def validate_policy(policy_doc):
    if not isinstance(policy_doc, dict):
        raise ValueError("pricing policy must be a YAML mapping")
    if policy_doc.get("kind") != "PricingPolicy":
        raise ValueError(f"expected kind PricingPolicy, got {policy_doc.get('kind')!r}")
    spec = policy_doc.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("pricing policy missing spec")
    bands = spec.get("discountBands") or {}
    for key in ("maxWithinLimitExcessPct", "managerSignoffBandPct"):
        val = bands.get(key)
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
            raise ValueError(f"discountBands.{key} must be a non-negative number")
    tier_limits = spec.get("customerTierLimits")
    if not isinstance(tier_limits, dict) or not tier_limits:
        raise ValueError("customerTierLimits must be a non-empty mapping")
    for tier, limit in tier_limits.items():
        if not isinstance(limit, (int, float)) or isinstance(limit, bool) or limit < 0:
            raise ValueError(f"customerTierLimits.{tier} must be a non-negative number")
    default_limit = spec.get("defaultDiscountLimitPct")
    if not isinstance(default_limit, (int, float)) or isinstance(default_limit, bool) or default_limit < 0:
        raise ValueError("defaultDiscountLimitPct must be a non-negative number")
    wp = spec.get("writePolicy") or {}
    if wp.get("maxWriteTool") != ALLOWED_WRITE_TOOL:
        raise ValueError(f"writePolicy.maxWriteTool must be {ALLOWED_WRITE_TOOL!r}")
    if wp.get("requireHoldForWrite") is not True:
        raise ValueError("writePolicy.requireHoldForWrite must be true")
    outcomes = spec.get("outcomes") or {}
    for key in ("withinLimit", "withinSignoffBand", "aboveSignoffBand", "missingData"):
        if outcomes.get(key) not in {"release", "keep_hold", "escalate"}:
            raise ValueError(f"outcomes.{key} must be one of release, keep_hold, escalate")
    return policy_doc


def load_policy(path):
    return validate_policy(load_yaml(path))


def _is_number(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def discover_policy_consumers(root, policy_rel=DEFAULT_POLICY_REL):
    """Return skills and agents that depend on the given policy path."""
    norm_target = policy_rel.replace("\\", "/").lstrip("./")
    skills_dir = os.path.join(root, "skills")
    matched_skills = {}
    if os.path.isdir(skills_dir):
        for d in sorted(os.listdir(skills_dir)):
            spath = os.path.join(skills_dir, d, "skill.yaml")
            if not os.path.isfile(spath):
                continue
            doc = load_yaml(spath) or {}
            sp = doc.get("spec") or {}
            pol = sp.get("policy")
            if isinstance(pol, str) and pol.replace("\\", "/").lstrip("./") == norm_target:
                meta = doc.get("metadata") or {}
                sname = meta.get("name")
                matched_skills[sname] = {
                    "name": sname,
                    "dir": d,
                    "stage": sp.get("stage"),
                    "tools": list(sp.get("tools") or []),
                    "examplesPath": os.path.join(skills_dir, d, "examples.yaml"),
                }

    agents_dir = os.path.join(root, "agents")
    matched_agents = []
    if os.path.isdir(agents_dir):
        for d in sorted(os.listdir(agents_dir)):
            apath = os.path.join(agents_dir, d, "agent.yaml")
            if not os.path.isfile(apath):
                continue
            doc = load_yaml(apath) or {}
            refs = [
                sr.get("name")
                for sr in (doc.get("skills") or [])
                if isinstance(sr, dict) and sr.get("name") in matched_skills
            ]
            if refs:
                matched_agents.append({
                    "name": doc.get("name"),
                    "dir": d,
                    "enabled": doc.get("enabled") is True,
                    "skills": refs,
                    "toolGrants": list(doc.get("toolGrants") or []),
                    "writeTools": list((doc.get("guardrails") or {}).get("writeTools") or []),
                })

    return {
        "policy": norm_target,
        "skills": [matched_skills[k] for k in sorted(matched_skills)],
        "agents": sorted(matched_agents, key=lambda a: a["name"]),
    }


def detect_changed_policies(root, base_ref="origin/main", head_ref="HEAD"):
    """Detect changed YAML files under policies/ between two git refs."""
    cmd = ["git", "-C", root, "diff", "--name-only", base_ref, head_ref]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    changed = []
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if rel.startswith("policies/") and rel.endswith((".yaml", ".yml")):
            changed.append(rel)
    return sorted(set(changed))


def evaluate_discount(policy, discount_pct, limit_pct):
    """Single shared pricing rule evaluator used by BOTH hold-desk-pricing and quote-desk-pricing."""
    spec = policy["spec"]
    bands = spec["discountBands"]
    outcomes = spec["outcomes"]
    if not _is_number(discount_pct) or not _is_number(limit_pct):
        return {
            "recommendation": outcomes["missingData"],
            "excessPct": None,
            "reason": "missing discount or limit data",
        }
    excess = round(float(discount_pct) - float(limit_pct), 4)
    if excess <= bands["maxWithinLimitExcessPct"]:
        return {
            "recommendation": outcomes["withinLimit"],
            "excessPct": excess,
            "reason": f"discount {discount_pct}% is within approved limit {limit_pct}%",
        }
    if excess <= bands["managerSignoffBandPct"]:
        return {
            "recommendation": outcomes["withinSignoffBand"],
            "excessPct": excess,
            "reason": f"discount {discount_pct}% is {excess:g} pts above {limit_pct}% limit (within sign-off band {bands['managerSignoffBandPct']}%)",
        }
    return {
        "recommendation": outcomes["aboveSignoffBand"],
        "excessPct": excess,
        "reason": f"discount {discount_pct}% is {excess:g} pts above {limit_pct}% limit (exceeds sign-off band {bands['managerSignoffBandPct']}%)",
    }


class McpClient:
    def __init__(self, mcp_url, role="approver", agent_header="hold-desk-pricing"):
        self.endpoint = mcp_url.rstrip("/") + "/mcp"
        self.role = role
        self.agent_header = agent_header
        self._id = 0

    def call(self, name, arguments):
        self._id += 1
        status, body = _http_json(
            self.endpoint,
            method="POST",
            headers={
                "x-user-role": self.role,
                "x-agent-name": self.agent_header,
            },
            body={
                "jsonrpc": "2.0",
                "id": self._id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"MCP call {name} returned HTTP {status}")
        if body.get("error"):
            raise RuntimeError(f"MCP call {name} error: {body['error'].get('message')}")
        res = body.get("result") or {}
        if res.get("isError"):
            txt = (res.get("content") or [{}])[0].get("text", "tool error")
            raise RuntimeError(f"MCP call {name} failed: {txt}")
        return res.get("structuredContent")


def evaluate_hold_desk_pricing(policy, mcp, case):
    hold = mcp.call("get_hold", {"holdId": case["hold"]})
    order = mcp.call("get_order", {"orderId": hold["orderId"]})
    decision = evaluate_discount(policy, order.get("discountPct"), order.get("discountLimitPct"))
    got = decision["recommendation"]
    return {
        "skill": "hold-desk-pricing",
        "id": case["hold"],
        "expect": case["expect"],
        "got": got,
        "excessPct": decision["excessPct"],
        "reason": decision["reason"],
        "pass": got == case["expect"],
    }


def _load_erp_quotes(erp_url):
    if not erp_url:
        return None
    try:
        status, body = _http_json(erp_url.rstrip("/") + "/v1/quotes", method="GET")
    except OSError:
        return None
    if status == 200 and isinstance(body, dict) and isinstance(body.get("items"), list):
        return {q["id"]: q for q in body["items"] if isinstance(q, dict) and q.get("id")}
    return None


def evaluate_quote_desk(policy, mcp, case, erp_quote=None, write_notes=False):
    spec = policy["spec"]
    quote = dict(case)
    if erp_quote:
        for field in ("customerId", "orderId", "holdId", "listPrice", "currency", "lines", "requestedDiscountPct", "status"):
            if field in erp_quote:
                quote[field] = erp_quote[field]

    cust = mcp.call("get_customer_credit", {"customerId": quote["customerId"]})
    order = mcp.call("get_order", {"orderId": quote["orderId"]}) if quote.get("orderId") else None
    if quote.get("holdId"):
        mcp.call("get_hold", {"holdId": quote["holdId"]})

    risk_tier = cust.get("riskTier")
    if order and _is_number(order.get("discountLimitPct")):
        approved_limit = order["discountLimitPct"]
    else:
        approved_limit = spec["customerTierLimits"].get(risk_tier, spec["defaultDiscountLimitPct"])

    discount = quote.get("requestedDiscountPct")
    decision = evaluate_discount(policy, discount, approved_limit)
    got = decision["recommendation"]
    manager_signoff = got != spec["outcomes"]["withinLimit"]

    list_price = quote.get("listPrice")
    net_price = (
        round(float(list_price) * (1.0 - float(discount) / 100.0), 2)
        if _is_number(list_price) and _is_number(discount)
        else None
    )

    write_allowed = bool(quote.get("holdId")) and spec["writePolicy"]["requireHoldForWrite"] is True
    wrote_note = False
    if write_notes and write_allowed:
        note_text = (
            f"quote-desk-agent {quote['id']}: {got} "
            f"(list {list_price}, discount {discount}%, limit {approved_limit}%, net {net_price}, "
            f"signoff={'required' if manager_signoff else 'not_required'}) - {decision['reason']}"
        )
        mcp.call("add_hold_note", {"holdId": quote["holdId"], "text": note_text})
        wrote_note = True

    checks = [got == case["expect"]]
    if "expectManagerSignoff" in case:
        checks.append(manager_signoff == case["expectManagerSignoff"])
    if "expectNetPrice" in case:
        checks.append(net_price == case["expectNetPrice"])
    if "expectWrite" in case:
        if write_notes:
            checks.append(wrote_note == case["expectWrite"])
        else:
            checks.append(write_allowed == case["expectWrite"])

    return {
        "skill": "quote-desk-pricing",
        "id": quote["id"],
        "expect": case["expect"],
        "got": got,
        "riskTier": risk_tier,
        "approvedLimitPct": approved_limit,
        "requestedDiscountPct": discount,
        "excessPct": decision["excessPct"],
        "netPrice": net_price,
        "managerSignoffRequired": manager_signoff,
        "holdId": quote.get("holdId"),
        "writeAllowed": write_allowed,
        "wroteNote": wrote_note,
        "reason": decision["reason"],
        "pass": all(checks),
    }


def run_shared_evals(
    root,
    mcp_url,
    policy_path=None,
    policy_rel=DEFAULT_POLICY_REL,
    erp_url=None,
    role="approver",
    agent_header="hold-desk-pricing",
    write_notes=False,
    changed_policies=None,
):
    effective_policy_path = policy_path or os.path.join(root, policy_rel)
    policy = load_policy(effective_policy_path)
    consumers = discover_policy_consumers(root, policy_rel=policy_rel)
    mcp = McpClient(mcp_url, role=role, agent_header=agent_header)
    erp_quotes = _load_erp_quotes(erp_url) if erp_url else None

    results = []
    by_skill = {}
    for sk in consumers["skills"]:
        sname = sk["name"]
        cases = (load_yaml(sk["examplesPath"]) or {}).get("cases") or []
        sk_results = []
        for c in cases:
            if sname == "hold-desk-pricing":
                r = evaluate_hold_desk_pricing(policy, mcp, c)
            elif sname == "quote-desk-pricing":
                erp_q = erp_quotes.get(c["id"]) if erp_quotes else None
                r = evaluate_quote_desk(policy, mcp, c, erp_quote=erp_q, write_notes=write_notes)
            else:
                raise ValueError(f"unsupported shared-policy skill: {sname}")
            sk_results.append(r)
            results.append(r)
        by_skill[sname] = {
            "total": len(sk_results),
            "passed": sum(1 for r in sk_results if r["pass"]),
            "failed": [r["id"] for r in sk_results if not r["pass"]],
        }

    ok = bool(results) and all(r["pass"] for r in results)
    return {
        "policy": policy_rel,
        "policyFile": effective_policy_path,
        "managerSignoffBandPct": policy["spec"]["discountBands"]["managerSignoffBandPct"],
        "changedPolicies": changed_policies if changed_policies is not None else [],
        "affectedSkills": [s["name"] for s in consumers["skills"]],
        "affectedAgents": [a["name"] for a in consumers["agents"]],
        "quoteSource": "erp:/v1/quotes" if erp_quotes else "skills/quote/examples.yaml",
        "bySkill": by_skill,
        "results": results,
        "ok": ok,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--mcp-url", required=True)
    ap.add_argument("--erp-url", default=None)
    ap.add_argument("--policy-rel", default=DEFAULT_POLICY_REL)
    ap.add_argument("--policy-file", default=None)
    ap.add_argument("--role", default="approver")
    ap.add_argument("--agent-header", default="hold-desk-pricing")
    ap.add_argument("--write-notes", action="store_true")
    ap.add_argument("--detect-git-diff", action="store_true")
    ap.add_argument("--base-ref", default="origin/main")
    ap.add_argument("--head-ref", default="HEAD")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    changed_policies = []
    target_policy_rel = args.policy_rel
    if args.detect_git_diff:
        changed_policies = detect_changed_policies(args.root, args.base_ref, args.head_ref)
        if not changed_policies:
            summary = {
                "changedPolicies": [],
                "affectedSkills": [],
                "affectedAgents": [],
                "skipped": True,
                "ok": True,
            }
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                print("shared-policy-evals: no policy files changed (skipped)")
            return 0
        target_policy_rel = changed_policies[0]

    summary = run_shared_evals(
        root=args.root,
        mcp_url=args.mcp_url,
        policy_path=args.policy_file,
        policy_rel=target_policy_rel,
        erp_url=args.erp_url,
        role=args.role,
        agent_header=args.agent_header,
        write_notes=args.write_notes,
        changed_policies=changed_policies,
    )

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"policy: {summary['policy']} (managerSignoffBandPct={summary['managerSignoffBandPct']})")
        print(f"affected agents: {', '.join(summary['affectedAgents'])}")
        print(f"affected skills: {', '.join(summary['affectedSkills'])}")
        print(f"quote source: {summary['quoteSource']}")
        for r in summary["results"]:
            tag = "ok  " if r["pass"] else "FAIL"
            extra = ""
            if r["skill"] == "quote-desk-pricing":
                extra = f" net={r['netPrice']} signoff={r['managerSignoffRequired']} write={r['wroteNote'] if args.write_notes else r['writeAllowed']}"
            print(f"{tag} {r['skill']} {r['id']} expected={r['expect']} got={r['got']}{extra} ({r['reason']})")
        print(f"shared-policy-evals: {'ok' if summary['ok'] else 'FAIL'}")

    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
