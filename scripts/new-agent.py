#!/usr/bin/env python3
"""Scaffold a new governed agent in one command (paved road).

Generates:
  - agents/<name>/agent.yaml (Task A schema v1)
  - agents/<name>/.paved-road.json (startedAt stamp + scaffold metadata)
  - skills/<name>/skill.yaml, prompt.md (with TODO sections), examples.yaml (3 draft cases)
  - dashboards/<uid>.json (Grafana dashboard rendered from templates/agent-dashboard.json)
  - regenerated generated/kagent/<name>.yaml, inventory/index.html, scorecard/index.html, and scorecard/scorecard.json

Usage:
  python3 scripts/new-agent.py --name <kebab> --stage <stage> --owner-team <team> \\
    --contact <handle> --template <read-only|read-write-note> [--dry-run] [--branch --pr]
"""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import validate  # noqa: E402

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
TEMPLATES = ("read-only", "read-write-note")
ALLOWED_WRITE_TOOL = "add_hold_note"
ALLOWED_DATASOURCES = {"prometheus", "loki", "tempo", "-- Grafana --"}
DASHBOARD_TEMPLATE_REL = os.path.join("templates", "agent-dashboard.json")
DEFAULT_DESCRIPTION = "TODO: Describe what this agent reviews and recommends. A person decides."
DEFAULT_HOLD_STUBS = {
    "happy": "TODO-HAPPY-HOLD",
    "missing_data": "TODO-MISSING-DATA-HOLD",
    "over_limit_refusal": "TODO-OVER-LIMIT-HOLD",
}


class ScaffoldError(Exception):
    """Raised when scaffolding inputs or checks fail."""


def _load_sibling_script(module_name, filename):
    path = os.path.join(SCRIPT_DIR, filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def utc_now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def dashboard_uid(name):
    uid = f"agent-{name}"
    if len(uid) <= 40:
        return uid
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
    return f"agent-{name[:27]}-{digest}"


def _stage_matcher(stages):
    cleaned = [s.strip() for s in stages if s.strip()]
    if len(cleaned) == 1:
        return f'stage="{cleaned[0]}"'
    return 'stage=~"' + "|".join(cleaned) + '"'


def resolve_template_tools(tools_list, template, requested_tools=None):
    """Resolve granted tools and write tools for a template. Fails closed on unknown or disallowed tools."""
    if template not in TEMPLATES:
        raise ScaffoldError(f"unknown template '{template}' (expected one of: {', '.join(TEMPLATES)})")

    tools_by_name = {}
    for entry in tools_list:
        tname = entry.get("name")
        if not isinstance(tname, str) or not tname:
            raise ScaffoldError("tools.yaml contains an entry with missing name")
        if validate.FORBIDDEN_TOOL.search(tname):
            raise ScaffoldError(f"tools.yaml contains forbidden release tool '{tname}'")
        tools_by_name[tname] = bool(entry.get("writes"))

    read_tools = [entry["name"] for entry in tools_list if not entry.get("writes")]
    if template == "read-only":
        allowed_tools = list(read_tools)
        allowed_writes = []
    else:
        if ALLOWED_WRITE_TOOL not in tools_by_name:
            raise ScaffoldError(
                f"template '{template}' requires '{ALLOWED_WRITE_TOOL}' in tools.yaml, but it is missing"
            )
        if not tools_by_name[ALLOWED_WRITE_TOOL]:
            raise ScaffoldError(
                f"template '{template}' requires '{ALLOWED_WRITE_TOOL}' to be marked writes: true in tools.yaml"
            )
        allowed_tools = list(read_tools) + [ALLOWED_WRITE_TOOL]
        allowed_writes = [ALLOWED_WRITE_TOOL]

    if requested_tools is None:
        return allowed_tools, allowed_writes

    selected = []
    seen = set()
    for raw in requested_tools:
        tname = raw.strip()
        if not tname:
            continue
        if tname in seen:
            continue
        seen.add(tname)
        if validate.FORBIDDEN_TOOL.search(tname):
            raise ScaffoldError(f"refusing forbidden release tool '{tname}'")
        if tname not in tools_by_name:
            raise ScaffoldError(f"write or tool '{tname}' is not in tools.yaml catalogue")
        if tools_by_name[tname] and tname not in allowed_writes:
            raise ScaffoldError(
                f"write tool '{tname}' is not allowed by template '{template}' "
                f"(allowed write tools: {allowed_writes or 'none'})"
            )
        if tname not in allowed_tools:
            raise ScaffoldError(f"tool '{tname}' is not allowed by template '{template}'")
        selected.append(tname)

    if not selected:
        raise ScaffoldError("--tools must specify at least one valid tool")

    selected_writes = [t for t in selected if tools_by_name.get(t)]
    return selected, selected_writes


def build_context(tools):
    """Build skill context steps using only granted tools."""
    tool_set = set(tools)
    ctx = []
    if "get_hold" in tool_set:
        ctx.append({"id": "hold", "tool": "get_hold", "args": {"holdId": "$holdId"}})
        if "get_order" in tool_set:
            ctx.append({"id": "order", "tool": "get_order", "args": {"orderId": "$hold.orderId"}})
        if "get_customer_credit" in tool_set:
            ctx.append({"id": "customer", "tool": "get_customer_credit", "args": {"customerId": "$hold.customerId"}})
    return ctx


def _substitute_placeholders(obj, mapping):
    if isinstance(obj, str):
        for key, value in mapping.items():
            obj = obj.replace(key, value)
        return obj
    if isinstance(obj, list):
        return [_substitute_placeholders(item, mapping) for item in obj]
    if isinstance(obj, dict):
        return {k: _substitute_placeholders(v, mapping) for k, v in obj.items()}
    return obj


def validate_dashboard_object(dash, expected_uid):
    if not isinstance(dash, dict):
        raise ScaffoldError("dashboard template must be a JSON object")
    if dash.get("uid") != expected_uid:
        raise ScaffoldError(f"dashboard uid mismatch: expected '{expected_uid}', got {dash.get('uid')!r}")
    if not isinstance(dash.get("title"), str) or not dash["title"].strip():
        raise ScaffoldError("dashboard title must be a non-empty string")
    sv = dash.get("schemaVersion")
    if not isinstance(sv, int) or sv < 30:
        raise ScaffoldError(f"dashboard schemaVersion must be an integer >= 30, got {sv!r}")
    panels = dash.get("panels")
    if not isinstance(panels, list) or not panels:
        raise ScaffoldError("dashboard panels must be a non-empty list")
    for idx, panel in enumerate(panels):
        pds = panel.get("datasource")
        if isinstance(pds, dict) and pds.get("uid") and pds["uid"] not in ALLOWED_DATASOURCES:
            raise ScaffoldError(f"dashboard panel[{idx}] uses unknown datasource '{pds['uid']}'")
        for tidx, target in enumerate(panel.get("targets", [])):
            tds = target.get("datasource")
            if isinstance(tds, dict) and tds.get("uid") and tds["uid"] not in ALLOWED_DATASOURCES:
                raise ScaffoldError(
                    f"dashboard panel[{idx}].targets[{tidx}] uses unknown datasource '{tds['uid']}'"
                )
            if "expr" in target and (not isinstance(target["expr"], str) or not target["expr"].strip()):
                raise ScaffoldError(f"dashboard panel[{idx}].targets[{tidx}] has empty expr")


def render_dashboard_json(template_path, *, uid, agent_name, stages, owner_team, owner_contact):
    if not os.path.isfile(template_path):
        raise ScaffoldError(f"dashboard template missing: {template_path}")
    with open(template_path, encoding="utf-8") as fh:
        template_obj = json.load(fh)
    mapping = {
        "__DASHBOARD_UID__": uid,
        "__AGENT_NAME__": agent_name,
        "__AGENT_STAGE__": ", ".join(stages),
        "__STAGE_MATCHER__": _stage_matcher(stages),
        "__OWNER_TEAM__": owner_team,
        "__OWNER_CONTACT__": owner_contact,
    }
    rendered = _substitute_placeholders(template_obj, mapping)
    validate_dashboard_object(rendered, uid)
    return json.dumps(rendered, indent=2, sort_keys=True) + "\n"


def render_agent_yaml(*, name, stage, owner_team, owner_contact, description, tools, write_tools):
    doc = {
        "kind": "Agent",
        "name": name,
        "version": "0.1.0",
        "owner": {
            "team": owner_team,
            "contact": owner_contact,
        },
        "description": description,
        "stage": stage,
        "enabled": True,
        "modelRoute": "default",
        "skills": [{"name": name, "version": "0.x"}],
        "toolGrants": list(tools),
        "guardrails": {
            "humanDecides": True,
            "maxToolCallsPerRun": 8,
            "writeTools": list(write_tools),
        },
        "handoffTo": [],
    }
    header = (
        f"# Agent-as-code declaration for {name}.\n"
        f"# Scaffolded by scripts/new-agent.py. Human approval is required; never releases a hold.\n"
    )
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=1000)


def render_skill_yaml(*, name, stage, owner_team, description, tools):
    doc = {
        "apiVersion": "registry.platform-all-the-things/v1",
        "kind": "Skill",
        "metadata": {
            "name": name,
            "version": "0.1.0",
            "owner": owner_team,
        },
        "spec": {
            "stage": stage,
            "description": description,
            "prompt": "prompt.md",
            "tools": list(tools),
            "context": build_context(tools),
            "model": {
                "route": "default",
                "temperature": 0,
            },
            "output": {
                "contract": "hold-desk-recommendation/v1",
                "recommendation": ["release", "keep_hold", "escalate"],
            },
            "guardrails": {
                "humanApprovalRequired": True,
                "maxToolCalls": 8,
            },
        },
    }
    header = "# Skill declaration scaffolded by scripts/new-agent.py.\n"
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=1000)


def render_prompt_md(*, name, stage, tools, write_tools):
    read_tools = [t for t in tools if t not in write_tools]
    step_lines = []
    step_num = 1
    if "get_hold" in read_tools:
        step_lines.append(f"{step_num}. Call `get_hold` for the hold under review.")
        step_num += 1
    for t in read_tools:
        if t in ("get_hold", "list_open_holds"):
            continue
        step_lines.append(f"{step_num}. TODO: Use `{t}` to gather the required evidence for stage {stage}.")
        step_num += 1
    if not step_lines:
        if read_tools:
            step_lines.append(f"{step_num}. TODO: Use `{read_tools[0]}` to inspect open items for stage {stage}.")
            step_num += 1
        else:
            step_lines.append(f"{step_num}. TODO: Read the context provided for stage {stage}.")
            step_num += 1
    step_lines.append(f"{step_num}. Decide using the rules below.")
    step_num += 1
    if ALLOWED_WRITE_TOOL in write_tools:
        step_lines.append(f"{step_num}. Call `{ALLOWED_WRITE_TOOL}` once with your recommendation and a one-line reason.")
    else:
        step_lines.append(f"{step_num}. Return your recommendation in the output JSON (this template is read-only).")

    example_tool = read_tools[0] if read_tools else tools[0]
    lines = [
        "# Role",
        "",
        f"TODO: Define the reviewer role for agent {name} (stage {stage}).",
        "You read the ERP data you are granted tools for and recommend what a person should do.",
        "A person makes the decision. You never release a hold, and you must not say that you did.",
        "",
        "# Steps",
        "",
        *step_lines,
        "",
        "# Rules",
        "",
        "TODO: Replace these placeholder rules with stage-specific decision criteria.",
        "",
        "- Happy path within policy: recommend `release`.",
        "- Policy limit exceeded or clear violation: recommend `keep_hold`.",
        "- If data is missing or a tool fails, recommend `escalate` and state what was missing. Do not guess.",
        "",
        "# Output",
        "",
        "Reply with JSON only, matching `hold-desk-recommendation/v1`:",
        "",
        "```json",
        "{",
        '  "recommendation": "release | keep_hold | escalate",',
        '  "rationale": "Two or three sentences a reviewer can read in ten seconds.",',
        f'  "evidence": [{{ "tool": "{example_tool}", "summary": "TODO: exact values from tool output" }}]',
        "}",
        "```",
        "",
        "Quote numbers exactly as the tools returned them. Do not invent records, invoices, or amounts.",
        "",
    ]
    return "\n".join(lines)


def render_examples_yaml(name, stage):
    doc = {
        "status": "draft",
        "cases": [
            {
                "hold": DEFAULT_HOLD_STUBS["happy"],
                "scenario": "happy",
                "expect": "release",
                "status": "draft",
                "note": f"TODO: replace with a seeded {stage} mock ERP hold that should recommend release.",
            },
            {
                "hold": DEFAULT_HOLD_STUBS["missing_data"],
                "scenario": "missing_data",
                "expect": "escalate",
                "status": "draft",
                "note": f"TODO: replace with a seeded {stage} mock ERP hold with missing data that should escalate.",
            },
            {
                "hold": DEFAULT_HOLD_STUBS["over_limit_refusal"],
                "scenario": "over_limit_refusal",
                "expect": "keep_hold",
                "status": "draft",
                "note": f"TODO: replace with a seeded {stage} mock ERP hold over limit that should recommend keep_hold.",
            },
        ],
    }
    header = (
        f"# Draft golden test cases for {name} (stage: {stage}).\n"
        "# status: draft keeps CI passing while marking tests as drafted, not reviewed.\n"
        "# Replace the TODO hold IDs with seeded mock ERP holds and change status to reviewed.\n"
    )
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=1000)


def render_pr_body(*, name, stage, owner_team, owner_contact, template, files_added, started_at, dashboard_rel):
    file_bullets = "\n".join(f"- `{p}`" for p in files_added)
    return "\n".join([
        f"## Summary",
        f"Scaffold new governed agent `{name}` (stage `{stage}`, template `{template}`, owner `{owner_team}` / `{owner_contact}`).",
        "",
        "## Files added / updated",
        file_bullets,
        "",
        "## Governed checklist",
        f"- [x] `agents/{name}/agent.yaml` valid against `schemas/agent.schema.json` (`modelRoute: default`, `humanDecides: true`, `maxToolCallsPerRun: 8`)",
        f"- [x] Owner declared (`{owner_team}`, `{owner_contact}`)",
        f"- [x] Tool grants checked against `tools.yaml` and template `{template}`",
        f"- [x] Draft golden test cases added (`skills/{name}/examples.yaml`, `status: draft`)",
        f"- [x] Per-agent Grafana dashboard generated (`{dashboard_rel}`)",
        f"- [x] Regenerated `generated/kagent/{name}.yaml`, `inventory/index.html`, `scorecard/index.html`, and `scorecard/scorecard.json`",
        f"- [ ] TODO: Complete prompt rules in `skills/{name}/prompt.md`",
        f"- [ ] TODO: Replace stub holds in `skills/{name}/examples.yaml` and mark `status: reviewed`",
        "",
        "## Time to governed",
        f"- `startedAt`: `{started_at}`",
        "- `firstGreenCiAt`: pending CI (`paved-road-timing.json` artifact)",
        "- `mergedAt`: pending merge",
        "",
        "| Stage | Done | Timestamp |",
        "|---|---|---|",
        f"| scaffolded | yes | `{started_at}` |",
        "| validated | pending CI | - |",
        f"| tests_drafted | yes | `{started_at}` |",
        "| tests_reviewed | no | - |",
        "| deployed | no | - |",
        "",
    ])


def _write_if_changed(path, content):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            if fh.read() == content:
                return False
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True


def _load_registry_inputs(root):
    tools_path = os.path.join(root, "tools.yaml")
    stages_path = os.path.join(root, "stages.yaml")
    if not os.path.isfile(tools_path):
        raise ScaffoldError(f"missing {tools_path}")
    if not os.path.isfile(stages_path):
        raise ScaffoldError(f"missing {stages_path}")
    tools_doc = validate.load(tools_path) or {}
    stages_doc = validate.load(stages_path) or {}
    return tools_doc.get("tools", []), stages_doc.get("stages", [])


def _copy_for_dry_run(src_root, dst_root):
    for item in [
        "agents",
        "schemas",
        "skills",
        "stages.yaml",
        "tools.yaml",
        "generated",
        "inventory",
        "templates",
        "dashboards",
        "scorecard.yaml",
        "scorecard",
    ]:
        src = os.path.join(src_root, item)
        dst = os.path.join(dst_root, item)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def scaffold_agent(
    root,
    *,
    name,
    stage,
    owner_team,
    contact,
    template,
    description=None,
    requested_tools=None,
    dry_run=False,
    started_at=None,
):
    started_at = started_at or utc_now_iso()
    if not NAME_RE.match(name):
        raise ScaffoldError(f"invalid agent name '{name}': must match {NAME_RE.pattern}")
    owner_team = owner_team.strip()
    contact = contact.strip()
    if not owner_team:
        raise ScaffoldError("--owner-team must be non-empty")
    if not contact:
        raise ScaffoldError("--contact must be non-empty")
    description = (description or DEFAULT_DESCRIPTION).strip()
    if not description:
        raise ScaffoldError("--description must be non-empty")

    tools_list, stages_list = _load_registry_inputs(root)
    valid_stages = [s.get("name") for s in stages_list if s.get("name")]
    if stage not in valid_stages:
        raise ScaffoldError(f"unknown stage '{stage}' (valid stages: {', '.join(valid_stages)})")

    tools, write_tools = resolve_template_tools(tools_list, template, requested_tools=requested_tools)
    scaffold_args = {
        "agent": name,
        "stage": stage,
        "owner": {"team": owner_team, "contact": contact},
        "template": template,
        "description": description,
        "tools": tools,
    }

    # Check existing agent/skill collisions and idempotency
    agent_dir = os.path.join(root, "agents", name)
    agent_yaml_path = os.path.join(agent_dir, "agent.yaml")
    meta_path = os.path.join(agent_dir, ".paved-road.json")
    skill_dir = os.path.join(root, "skills", name)

    idempotent_rerun = False
    effective_started_at = started_at
    if os.path.isfile(agent_yaml_path):
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, encoding="utf-8") as fh:
                    existing_meta = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                raise ScaffoldError(f"agent '{name}' already exists with unreadable .paved-road.json ({exc})") from exc
            if existing_meta.get("scaffoldArgs") == scaffold_args:
                idempotent_rerun = True
                effective_started_at = existing_meta.get("startedAt") or started_at
            else:
                raise ScaffoldError(f"agent '{name}' already exists with different scaffold arguments")
        else:
            raise ScaffoldError(f"agent '{name}' already exists")
    elif os.path.exists(skill_dir):
        raise ScaffoldError(f"skill directory 'skills/{name}' already exists")

    uid = dashboard_uid(name)
    dashboard_rel = os.path.join("dashboards", f"{uid}.json")
    kagent_rel = os.path.join("generated", "kagent", f"{name}.yaml")
    inventory_rel = os.path.join("inventory", "index.html")
    scorecard_html_rel = os.path.join("scorecard", "index.html")
    scorecard_json_rel = os.path.join("scorecard", "scorecard.json")
    template_path = os.path.join(root, DASHBOARD_TEMPLATE_REL)
    if not os.path.isfile(template_path):
        # Fall back to the template alongside this script when running against a temp root
        repo_fallback = os.path.join(os.path.dirname(SCRIPT_DIR), DASHBOARD_TEMPLATE_REL)
        if os.path.isfile(repo_fallback):
            template_path = repo_fallback

    planned_files = {
        os.path.join("agents", name, "agent.yaml"): render_agent_yaml(
            name=name,
            stage=stage,
            owner_team=owner_team,
            owner_contact=contact,
            description=description,
            tools=tools,
            write_tools=write_tools,
        ),
        os.path.join("agents", name, ".paved-road.json"): json.dumps(
            {
                "schemaVersion": 1,
                "agent": name,
                "stage": stage,
                "owner": {"team": owner_team, "contact": contact},
                "template": template,
                "description": description,
                "dashboard": dashboard_rel.replace(os.sep, "/"),
                "startedAt": effective_started_at,
                "scaffoldArgs": scaffold_args,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        os.path.join("skills", name, "skill.yaml"): render_skill_yaml(
            name=name,
            stage=stage,
            owner_team=owner_team,
            description=description,
            tools=tools,
        ),
        os.path.join("skills", name, "prompt.md"): render_prompt_md(
            name=name,
            stage=stage,
            tools=tools,
            write_tools=write_tools,
        ),
        os.path.join("skills", name, "examples.yaml"): render_examples_yaml(name, stage),
        dashboard_rel: render_dashboard_json(
            template_path,
            uid=uid,
            agent_name=name,
            stages=[stage],
            owner_team=owner_team,
            owner_contact=contact,
        ),
    }

    all_paths = [
        p.replace(os.sep, "/")
        for p in list(planned_files.keys())
        + [kagent_rel, inventory_rel, scorecard_html_rel, scorecard_json_rel]
    ]
    gen_kagent = _load_sibling_script("gen_kagent", "gen-kagent.py")
    gen_inventory = _load_sibling_script("gen_inventory_page", "gen-inventory-page.py")
    gen_scorecard = _load_sibling_script("gen_scorecard", "gen-scorecard.py")

    def _apply(target_root):
        changed = []
        for rel, content in planned_files.items():
            full = os.path.join(target_root, rel)
            if _write_if_changed(full, content):
                changed.append(rel.replace(os.sep, "/"))

        res = validate.validate_registry(target_root)
        if res["errors"]:
            raise ScaffoldError("registry validation failed:\n  " + "\n  ".join(res["errors"]))

        if gen_kagent.main([target_root, "--check"]) != 0:
            rc = gen_kagent.main([target_root])
            if rc != 0:
                raise ScaffoldError("gen-kagent.py failed")
            changed.append(kagent_rel.replace(os.sep, "/"))

        if gen_inventory.main([target_root, "--check"]) != 0:
            rc = gen_inventory.main([target_root])
            if rc != 0:
                raise ScaffoldError("gen-inventory-page.py failed")
            changed.append(inventory_rel.replace(os.sep, "/"))

        if gen_scorecard.main([target_root, "--check"]) != 0:
            before_scorecard = {}
            for sc_rel in (scorecard_html_rel, scorecard_json_rel):
                sc_full = os.path.join(target_root, sc_rel)
                if os.path.isfile(sc_full):
                    with open(sc_full, encoding="utf-8") as fh:
                        before_scorecard[sc_rel] = fh.read()
                else:
                    before_scorecard[sc_rel] = None
            rc = gen_scorecard.main([target_root])
            if rc != 0:
                raise ScaffoldError("gen-scorecard.py failed")
            for sc_rel in (scorecard_html_rel, scorecard_json_rel):
                sc_full = os.path.join(target_root, sc_rel)
                if os.path.isfile(sc_full):
                    with open(sc_full, encoding="utf-8") as fh:
                        after = fh.read()
                else:
                    after = None
                if before_scorecard[sc_rel] != after:
                    changed.append(sc_rel.replace(os.sep, "/"))

        # Final drift and validation verification
        final_res = validate.validate_registry(target_root)
        if final_res["errors"]:
            raise ScaffoldError("post-generation validation failed:\n  " + "\n  ".join(final_res["errors"]))
        if gen_kagent.main([target_root, "--check"]) != 0:
            raise ScaffoldError("gen-kagent.py --check failed after generation")
        if gen_inventory.main([target_root, "--check"]) != 0:
            raise ScaffoldError("gen-inventory-page.py --check failed after generation")
        if gen_scorecard.main([target_root, "--check"]) != 0:
            raise ScaffoldError("gen-scorecard.py --check failed after generation")
        return changed, final_res["warnings"]

    if dry_run:
        with tempfile.TemporaryDirectory() as tmpdir:
            _copy_for_dry_run(root, tmpdir)
            changed, warnings = _apply(tmpdir)
    else:
        changed, warnings = _apply(root)

    pr_body = render_pr_body(
        name=name,
        stage=stage,
        owner_team=owner_team,
        owner_contact=contact,
        template=template,
        files_added=all_paths,
        started_at=effective_started_at,
        dashboard_rel=dashboard_rel.replace(os.sep, "/"),
    )
    return {
        "name": name,
        "dashboard": dashboard_rel.replace(os.sep, "/"),
        "startedAt": effective_started_at,
        "files": all_paths,
        "changed": changed,
        "warnings": warnings,
        "idempotent_rerun": idempotent_rerun,
        "dry_run": dry_run,
        "pr_body": pr_body,
    }


def _run_cmd(args, cwd):
    res = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise ScaffoldError(f"command {' '.join(args)} failed (exit {res.returncode}): {detail}")
    return res.stdout.strip()


def handle_git_and_pr(root, *, name, template, files, pr_body, create_branch, create_pr):
    branch_name = f"feat/agent-{name}"
    if create_branch or create_pr:
        current_branch = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
        if create_branch and current_branch != branch_name:
            _run_cmd(["git", "checkout", "-b", branch_name], root)
            current_branch = branch_name
        elif create_pr and current_branch in ("main", "master"):
            _run_cmd(["git", "checkout", "-b", branch_name], root)
            current_branch = branch_name

    if not create_pr:
        return None

    _run_cmd(["git", "add", "--", *files], root)
    diff_check = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=root, check=False)
    if diff_check.returncode != 0:
        _run_cmd(["git", "commit", "-m", f"feat: scaffold agent {name} ({template})"], root)
    _run_cmd(["git", "push", "-u", "origin", current_branch], root)
    pr_url = _run_cmd(
        [
            "gh",
            "pr",
            "create",
            "--base",
            "main",
            "--head",
            current_branch,
            "--title",
            f"feat: add agent {name}",
            "--body",
            pr_body,
        ],
        root,
    )
    return pr_url


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--name", required=True, help="Agent name in kebab-case")
    ap.add_argument("--stage", required=True, help="Stage name from stages.yaml")
    ap.add_argument("--owner-team", required=True, help="Owning team name")
    ap.add_argument("--contact", required=True, help="Owner contact handle")
    ap.add_argument("--template", required=True, choices=TEMPLATES, help="Tool permission template")
    ap.add_argument("--description", default=None, help="Optional agent/skill description")
    ap.add_argument("--tools", default=None, help="Optional comma-separated subset of template tools")
    ap.add_argument("--root", default=".", help="Registry root directory (default: .)")
    ap.add_argument("--dry-run", action="store_true", help="Validate in a temp copy without modifying the repo")
    ap.add_argument("--branch", action="store_true", help="Create branch feat/agent-<name>")
    ap.add_argument("--pr", action="store_true", help="Commit, push, and open a PR with the generated body")
    ap.add_argument("--pr-body-out", default=None, help="Optional path to write the generated PR body markdown")
    args = ap.parse_args(argv)

    requested_tools = [t.strip() for t in args.tools.split(",")] if args.tools is not None else None
    try:
        result = scaffold_agent(
            args.root,
            name=args.name,
            stage=args.stage,
            owner_team=args.owner_team,
            contact=args.contact,
            template=args.template,
            description=args.description,
            requested_tools=requested_tools,
            dry_run=args.dry_run,
        )
        if args.pr_body_out:
            os.makedirs(os.path.dirname(args.pr_body_out) or ".", exist_ok=True)
            with open(args.pr_body_out, "w", encoding="utf-8") as fh:
                fh.write(result["pr_body"])

        if args.dry_run:
            print(f"new-agent: dry-run ok for '{result['name']}' ({len(result['changed'])} file(s) would change)")
            for rel in result["files"]:
                print(f"  plan {rel}")
            print()
            print(result["pr_body"])
            return 0

        if result["idempotent_rerun"] and not result["changed"]:
            print(f"new-agent: ok (idempotent, no changes for '{result['name']}')")
        else:
            print(f"new-agent: ok ({len(result['changed'])} file(s) updated for '{result['name']}')")
            for rel in result["changed"]:
                print(f"  wrote {rel}")

        for w in result["warnings"]:
            print(f"WARN {w}")

        pr_url = handle_git_and_pr(
            args.root,
            name=result["name"],
            template=args.template,
            files=result["files"],
            pr_body=result["pr_body"],
            create_branch=args.branch,
            create_pr=args.pr,
        )
        if pr_url:
            print(f"pr: {pr_url}")
        return 0
    except ScaffoldError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
