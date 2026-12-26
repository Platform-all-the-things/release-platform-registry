#!/usr/bin/env python3
"""Generate paved-road-timing.json measuring time-to-governed for agents in the registry.

Measures per agent:
  - startedAt (from agents/<name>/.paved-road.json, if scaffolded via scripts/new-agent.py)
  - firstGreenCiAt (when validation passes)
  - mergedAt (when provided by CI on merge/push to main)
  - elapsedToFirstGreenSeconds / elapsedToMergeSeconds
  - governedChecks: validFile, ownerPresent, grantsChecked, testsPresent, dashboardExists, onInventoryPage
  - stages: scaffolded, validated, tests_drafted, tests_reviewed, deployed

Usage:
  python3 scripts/paved-road-timing.py [root] [--out paved-road-timing.json] \\
    [--validated-at ISO] [--merged-at ISO] [--pr-number N] [--commit-sha SHA] [--ref REF]
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import validate  # noqa: E402

ALLOWED_DATASOURCES = {"prometheus", "loki", "tempo", "-- Grafana --"}


def utc_now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts):
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def elapsed_seconds(start_iso, end_iso):
    start = parse_iso(start_iso)
    end = parse_iso(end_iso)
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 2)


def dashboard_uid(name):
    uid = f"agent-{name}"
    if len(uid) <= 40:
        return uid
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
    return f"agent-{name[:27]}-{digest}"


def _is_valid_dashboard(path, expected_uid=None):
    if not os.path.isfile(path):
        return False
    try:
        with open(path, encoding="utf-8") as fh:
            dash = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(dash, dict):
        return False
    uid = dash.get("uid")
    if not isinstance(uid, str) or not uid.strip():
        return False
    if expected_uid is not None and uid != expected_uid:
        return False
    if os.path.basename(path) != f"{uid}.json":
        return False
    if not isinstance(dash.get("title"), str) or not dash["title"].strip():
        return False
    sv = dash.get("schemaVersion")
    if not isinstance(sv, int) or sv < 30:
        return False
    panels = dash.get("panels")
    if not isinstance(panels, list) or not panels:
        return False
    for panel in panels:
        if not isinstance(panel, dict):
            return False
        pds = panel.get("datasource")
        if isinstance(pds, dict) and pds.get("uid") and pds["uid"] not in ALLOWED_DATASOURCES:
            return False
        for target in panel.get("targets", []):
            if not isinstance(target, dict):
                return False
            tds = target.get("datasource")
            if isinstance(tds, dict) and tds.get("uid") and tds["uid"] not in ALLOWED_DATASOURCES:
                return False
    return True


def _check_skill_tests(root, skill_refs, skills_info):
    """Return (tests_present, tests_drafted, tests_reviewed) across an agent's referenced skills."""
    if not skill_refs:
        return False, False, False
    any_cases = False
    has_draft = False
    for sref in skill_refs:
        sname = sref.get("name")
        sinfo = skills_info.get(sname)
        if not sinfo:
            continue
        ex_path = os.path.join(root, "skills", sinfo["dir"], "examples.yaml")
        if not os.path.isfile(ex_path):
            continue
        try:
            ex_doc = validate.load(ex_path) or {}
        except Exception:  # noqa: BLE001
            continue
        cases = ex_doc.get("cases") or []
        if cases:
            any_cases = True
        if str(ex_doc.get("status", "")).lower() == "draft":
            has_draft = True
        for c in cases:
            if isinstance(c, dict) and str(c.get("status", "")).lower() == "draft":
                has_draft = True
    return any_cases, any_cases, (any_cases and not has_draft)


def build_timing(root, *, validated_at=None, merged_at=None, pr_number=None, commit_sha=None, ref=None):
    validated_at = (validated_at or utc_now_iso()).strip() or None
    merged_at = (merged_at or "").strip() or None
    res = validate.validate_registry(root)
    registry_valid = len(res["errors"]) == 0
    first_green = validated_at if registry_valid else None

    inventory_path = os.path.join(root, "inventory", "index.html")
    inventory_html = ""
    if os.path.isfile(inventory_path):
        with open(inventory_path, encoding="utf-8") as fh:
            inventory_html = fh.read()

    agents_report = {}
    for name in sorted(res["agents"]):
        agent = res["agents"][name]
        agent_dir = os.path.join(root, "agents", agent["dir"])
        meta_path = os.path.join(agent_dir, ".paved-road.json")
        meta = None
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, json.JSONDecodeError):
                meta = None

        started_at = meta.get("startedAt") if isinstance(meta, dict) else None
        uid = dashboard_uid(name)
        dashboard_rel = (
            meta.get("dashboard")
            if isinstance(meta, dict) and isinstance(meta.get("dashboard"), str) and meta.get("dashboard").strip()
            else f"dashboards/{uid}.json"
        )
        dashboard_path = os.path.join(root, dashboard_rel)
        dashboard_ok = _is_valid_dashboard(dashboard_path, expected_uid=os.path.splitext(os.path.basename(dashboard_rel))[0])

        tests_present, tests_drafted, tests_reviewed = _check_skill_tests(root, agent["skills"], res["skills"])
        owner = agent.get("owner") or {}
        owner_ok = bool(str(owner.get("team", "")).strip()) and bool(str(owner.get("contact", "")).strip())
        agent_prefix = f"agents/{agent['dir']}"
        grants_ok = not any(e.startswith(agent_prefix) and ("toolGrant" in e or "writeTool" in e) for e in res["errors"])
        valid_file = not any(e.startswith(agent_prefix) for e in res["errors"])
        on_inventory = bool(inventory_html) and (name in inventory_html)

        governed_checks = {
            "validFile": valid_file,
            "ownerPresent": owner_ok,
            "grantsChecked": grants_ok,
            "testsPresent": tests_present,
            "dashboardExists": dashboard_ok,
            "onInventoryPage": on_inventory,
        }
        governed = all(governed_checks.values())

        agents_report[name] = {
            "name": name,
            "stage": agent.get("stage"),
            "status": agent.get("status"),
            "scaffoldedViaPavedRoad": meta is not None,
            "dashboard": dashboard_rel,
            "startedAt": started_at,
            "firstGreenCiAt": first_green,
            "mergedAt": merged_at,
            "elapsedToFirstGreenSeconds": elapsed_seconds(started_at, first_green),
            "elapsedToMergeSeconds": elapsed_seconds(started_at, merged_at),
            "governed": governed,
            "governedChecks": governed_checks,
            "stages": {
                "scaffolded": {"done": meta is not None, "at": started_at},
                "validated": {"done": registry_valid and valid_file, "at": first_green if valid_file else None},
                "tests_drafted": {"done": tests_drafted, "at": started_at if tests_drafted and meta else None},
                "tests_reviewed": {"done": tests_reviewed, "at": None},
                "deployed": {"done": False, "at": None},
            },
        }

    return {
        "schemaVersion": 1,
        "generatedAt": validated_at,
        "commitSha": (commit_sha or "").strip() or None,
        "ref": (ref or "").strip() or None,
        "prNumber": int(pr_number) if str(pr_number or "").strip().isdigit() else None,
        "registryValid": registry_valid,
        "validationErrors": res["errors"],
        "validationWarnings": res["warnings"],
        "mergedAt": merged_at,
        "agents": agents_report,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--out", default="paved-road-timing.json", help="Output JSON path")
    ap.add_argument("--validated-at", default=None, help="ISO-8601 timestamp for validation completion")
    ap.add_argument("--merged-at", default=None, help="ISO-8601 timestamp for merge commit, if available")
    ap.add_argument("--pr-number", default=None, help="Optional PR number")
    ap.add_argument("--commit-sha", default=None, help="Optional commit SHA")
    ap.add_argument("--ref", default=None, help="Optional git ref")
    args = ap.parse_args(argv)

    payload = build_timing(
        args.root,
        validated_at=args.validated_at,
        merged_at=args.merged_at,
        pr_number=args.pr_number,
        commit_sha=args.commit_sha,
        ref=args.ref,
    )
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"wrote {args.out} ({len(payload['agents'])} agent(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
