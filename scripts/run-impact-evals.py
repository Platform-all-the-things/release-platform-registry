#!/usr/bin/env python3
"""Impact-scoped golden-set eval runner for PRs that change tool schemas.

Compares tools.yaml between two git refs or files (or accepts --tools), computes
the affected skills and agents using scripts/inventory-query.py, and runs only
the golden cases for affected enabled skills via scripts/run_evals.py.
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import yaml

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_evals  # noqa: E402


def _load_inventory_query():
    path = os.path.join(SCRIPT_DIR, "inventory-query.py")
    spec = importlib.util.spec_from_file_location("inventory_query", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


iq = _load_inventory_query()


def diff_tools_data(old_data, new_data):
    old_map = {
        t["name"]: t
        for t in ((old_data or {}).get("tools") or [])
        if isinstance(t, dict) and t.get("name")
    }
    new_map = {
        t["name"]: t
        for t in ((new_data or {}).get("tools") or [])
        if isinstance(t, dict) and t.get("name")
    }
    changed = []
    for name in sorted(set(old_map) | set(new_map)):
        if old_map.get(name) != new_map.get(name):
            changed.append(name)
    return changed


def _read_yaml_file(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _git_show_yaml(root, ref, rel_path="tools.yaml"):
    proc = subprocess.run(
        ["git", "-C", root, "show", f"{ref}:{rel_path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    return yaml.safe_load(proc.stdout) or {}


def diff_tools_git(root, base_ref, head_ref):
    old_data = _git_show_yaml(root, base_ref)
    new_data = _git_show_yaml(root, head_ref)
    return diff_tools_data(old_data, new_data)


def run_impact_evals(root, changed_tools, backend_url=None, threshold=1.0, groups="approver"):
    inv = iq.load_inventory(root)
    impact = iq.query_impact(inv, changed_tools) if changed_tools else {
        "command": "impact",
        "tools": [],
        "affected_skills": [],
        "affected_agents": [],
        "golden_cases": [],
        "summary": {
            "affected_skills_total": 0,
            "affected_skills_enabled": 0,
            "affected_skills_disabled": 0,
            "affected_agents_total": 0,
            "affected_agents_enabled": 0,
            "affected_agents_disabled": 0,
            "affected_agents_degraded": 0,
            "golden_cases_total": 0,
            "golden_cases_runnable": 0,
        },
    }

    affected_enabled = sorted(s["name"] for s in impact["affected_skills"] if s["enabled"])
    affected_disabled = sorted(s["name"] for s in impact["affected_skills"] if not s["enabled"])
    skipped_skills = sorted(name for name in inv["skills"] if name not in affected_enabled)

    results = []
    executed_skills = []
    failed_skills = []
    if backend_url and affected_enabled:
        base = backend_url.rstrip("/")
        for sk in impact["affected_skills"]:
            if not sk["enabled"]:
                continue
            executed_skills.append(sk["name"])
            for case in sk["golden_cases"]:
                got, err = run_evals.recommend(base, case["hold"], groups)
                passed = got == case["expect"]
                results.append({
                    "skill": sk["name"],
                    "hold": case["hold"],
                    "expect": case["expect"],
                    "got": got,
                    "error": err,
                    "pass": passed,
                })
                if not passed and sk["name"] not in failed_skills:
                    failed_skills.append(sk["name"])
        passed_count = sum(1 for r in results if r["pass"])
        total = len(results)
        pass_rate = passed_count / total if total else 0.0
        ok = total > 0 and pass_rate >= threshold
    else:
        passed_count = 0
        total = 0
        pass_rate = 1.0
        ok = True

    return {
        "changed_tools": sorted(set(changed_tools)),
        "impact": impact,
        "affected_enabled_skills": affected_enabled,
        "affected_disabled_skills": affected_disabled,
        "executed_skills": sorted(executed_skills),
        "skipped_skills": skipped_skills,
        "failed_skills": sorted(failed_skills),
        "results": results,
        "passed": passed_count,
        "total": total,
        "pass_rate": pass_rate,
        "threshold": threshold,
        "evals_executed": bool(backend_url and affected_enabled),
        "ok": ok,
    }


def format_report(report):
    lines = []
    tools = report["changed_tools"]
    lines.append(f"Changed tools ({len(tools)}): {', '.join(tools) or '(none)'}")
    lines.append(f"Affected enabled skills: {', '.join(report['affected_enabled_skills']) or '(none)'}")
    if report["affected_disabled_skills"]:
        lines.append(f"Affected disabled skills: {', '.join(report['affected_disabled_skills'])}")
    lines.append(f"Skipped skills: {', '.join(report['skipped_skills']) or '(none)'}")
    agents = report["impact"]["affected_agents"]
    if agents:
        agent_desc = ", ".join(f"{a['name']} ({a['status']})" for a in agents)
        lines.append(f"Affected agents: {agent_desc}")
    else:
        lines.append("Affected agents: (none)")

    if not report["evals_executed"]:
        reason = "no tool schema changes" if not tools else "no affected enabled skills or no backend URL"
        lines.append(f"impact-evals: SKIP ({reason})")
        return "\n".join(lines)

    lines.append("")
    for r in report["results"]:
        tag = "ok  " if r["pass"] else "FAIL"
        lines.append(f"{tag} {r['skill']} {r['hold']} expected {r['expect']} got {r['got'] or r['error']}")
    lines.append(
        f"impact-evals: {report['passed']}/{report['total']} passed "
        f"(rate {report['pass_rate']:.2f}, threshold {report['threshold']}) "
        f"{'ok' if report['ok'] else 'FAIL'}"
    )
    if report["failed_skills"]:
        lines.append(f"Failed skills: {', '.join(report['failed_skills'])}")
    return "\n".join(lines)


def format_markdown_summary(report):
    lines = ["## Impact Check", ""]
    lines.append(f"- **Changed tools:** `{', '.join(report['changed_tools']) or 'none'}`")
    lines.append(f"- **Executed skills:** `{', '.join(report['executed_skills']) or 'none'}`")
    lines.append(f"- **Skipped skills:** `{', '.join(report['skipped_skills']) or 'none'}`")
    if report["failed_skills"]:
        lines.append(f"- **Failed skills:** `{', '.join(report['failed_skills'])}`")
    if report["evals_executed"]:
        lines.append(
            f"- **Pass rate:** `{report['passed']}/{report['total']}` "
            f"({report['pass_rate']:.2f}, threshold {report['threshold']}) — "
            f"**{'PASS' if report['ok'] else 'FAIL'}**"
        )
    else:
        lines.append("- **Result:** No affected enabled skill evals required.")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".", help="Registry root directory")
    ap.add_argument("--base", help="Base git ref for tools.yaml diff")
    ap.add_argument("--head", default="HEAD", help="Head git ref for tools.yaml diff")
    ap.add_argument("--old-tools", help="Old tools.yaml path")
    ap.add_argument("--new-tools", help="New tools.yaml path")
    ap.add_argument("--tools", help="Comma-separated list of changed tool names")
    ap.add_argument("--backend-url", help="Running Hold Desk backend URL")
    ap.add_argument("--groups", default="approver", help="x-forwarded-groups header value")
    ap.add_argument("--threshold", type=float, default=1.0, help="Required pass rate (default: 1.0)")
    ap.add_argument("--format", choices=["text", "json"], default=None)
    ap.add_argument("--json", action="store_true", help="Output JSON")
    ap.add_argument("--summary-file", help="Optional path to append markdown summary")
    args = ap.parse_args(argv)

    if args.tools is not None:
        changed = [t.strip() for t in args.tools.split(",") if t.strip()]
    elif args.old_tools and args.new_tools:
        changed = diff_tools_data(_read_yaml_file(args.old_tools), _read_yaml_file(args.new_tools))
    elif args.base:
        changed = diff_tools_git(args.root, args.base, args.head)
    else:
        ap.error("provide one of --base, (--old-tools and --new-tools), or --tools")

    report = run_impact_evals(args.root, changed, args.backend_url, args.threshold, args.groups)
    if args.summary_file:
        with open(args.summary_file, "a", encoding="utf-8") as fh:
            fh.write(format_markdown_summary(report))

    fmt = "json" if (args.json or args.format == "json") else "text"
    if fmt == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
