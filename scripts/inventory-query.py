#!/usr/bin/env python3
"""Blast-radius query tool for release-platform-registry.

Reads only the files in git (tools.yaml, stages.yaml, skills/*/skill.yaml,
skills/*/examples.yaml, skills/*/prompt.md, and optional agents/*/agent.yaml).

Commands:
  who-can-write              List write tools and every skill/agent that can use them.
  who-uses <tool>            List every skill and agent that references or grants <tool>.
  impact <tool> [<tool>...]  List every skill and agent depending on the tool(s),
                             enabled or not, and all of their golden cases.
"""
import argparse
import json
import os
import re
import sys
import yaml

PROMPT_REF_RE = re.compile(r"`([a-z_]+)`")


def _load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _owner_label(owner):
    if isinstance(owner, dict):
        team = owner.get("team", "")
        contact = owner.get("contact", "")
        if team and contact:
            return f"{team} ({contact})"
        return team or contact or "unknown"
    return str(owner) if owner else "unknown"


def _skill_ref_name(entry):
    if isinstance(entry, dict):
        return str(entry.get("name", "")).strip()
    return str(entry).strip()


def load_inventory(root="."):
    """Load tools, stages, skills, and optional agents from registry root."""
    tools_path = os.path.join(root, "tools.yaml")
    tools = {}
    if os.path.isfile(tools_path):
        for t in (_load_yaml(tools_path).get("tools") or []):
            if isinstance(t, dict) and t.get("name"):
                tools[t["name"]] = dict(t)

    stages_path = os.path.join(root, "stages.yaml")
    stages = {}
    skill_stage_enabled = {}
    if os.path.isfile(stages_path):
        for st in (_load_yaml(stages_path).get("stages") or []):
            if not isinstance(st, dict) or not st.get("name"):
                continue
            enabled = bool(st.get("enabled", False))
            stages[st["name"]] = {
                "name": st["name"],
                "enabled": enabled,
                "skill": st.get("skill"),
            }
            if st.get("skill"):
                skill_stage_enabled[st["skill"]] = enabled

    skills = {}
    skills_dir = os.path.join(root, "skills")
    if os.path.isdir(skills_dir):
        for d in sorted(os.listdir(skills_dir)):
            full = os.path.join(skills_dir, d)
            sy = os.path.join(full, "skill.yaml")
            if not os.path.isdir(full) or not os.path.isfile(sy):
                continue
            doc = _load_yaml(sy)
            meta = doc.get("metadata") or {}
            spec = doc.get("spec") or {}
            name = meta.get("name") or d
            stage = spec.get("stage") or d
            if name in skill_stage_enabled:
                enabled = skill_stage_enabled[name]
            elif stage in stages:
                enabled = stages[stage]["enabled"]
            else:
                enabled = False

            granted_tools = [str(t) for t in (spec.get("tools") or [])]
            context_tools = [
                str(c["tool"])
                for c in (spec.get("context") or [])
                if isinstance(c, dict) and c.get("tool")
            ]

            prompt_file = spec.get("prompt") or "prompt.md"
            prompt_path = os.path.join(full, prompt_file)
            prompt_tools = set()
            if os.path.isfile(prompt_path):
                with open(prompt_path, encoding="utf-8") as fh:
                    text = fh.read()
                for token in PROMPT_REF_RE.findall(text):
                    if token in tools or token in granted_tools:
                        prompt_tools.add(token)

            examples_rel = os.path.join("skills", d, "examples.yaml")
            examples_path = os.path.join(root, examples_rel)
            golden_cases = []
            if os.path.isfile(examples_path):
                ex_doc = _load_yaml(examples_path)
                for c in (ex_doc.get("cases") or []):
                    if isinstance(c, dict) and "hold" in c and "expect" in c:
                        golden_cases.append({"hold": c["hold"], "expect": c["expect"]})

            skills[name] = {
                "name": name,
                "dir": d,
                "path": os.path.join("skills", d, "skill.yaml"),
                "stage": stage,
                "enabled": enabled,
                "version": str(meta.get("version", "")),
                "owner": _owner_label(meta.get("owner")),
                "tools": granted_tools,
                "context_tools": sorted(set(context_tools)),
                "prompt_tools": sorted(prompt_tools),
                "examples_file": examples_rel if os.path.isfile(examples_path) else None,
                "golden_cases": golden_cases,
            }

    agents = {}
    agents_dir = os.path.join(root, "agents")
    if os.path.isdir(agents_dir):
        for d in sorted(os.listdir(agents_dir)):
            full = os.path.join(agents_dir, d)
            ay = os.path.join(full, "agent.yaml")
            if not os.path.isdir(full) or not os.path.isfile(ay):
                continue
            doc = _load_yaml(ay)
            name = doc.get("name") or d
            stage = doc.get("stage")
            enabled_flag = doc.get("enabled", True) is not False
            stage_ok = True if not stage else (stages.get(stage, {}).get("enabled", False))
            skill_names = [n for n in (_skill_ref_name(s) for s in (doc.get("skills") or [])) if n]
            tool_grants = [str(t) for t in (doc.get("toolGrants") or [])]
            guardrails = doc.get("guardrails") or {}
            write_tools = [str(t) for t in (guardrails.get("writeTools") or [])]

            missing_or_disabled = [
                sn for sn in skill_names
                if sn not in skills or not skills[sn]["enabled"]
            ]
            if not enabled_flag or not stage_ok:
                status = "disabled"
            elif missing_or_disabled:
                status = "degraded"
            else:
                status = "enabled"

            agents[name] = {
                "name": name,
                "dir": d,
                "path": os.path.join("agents", d, "agent.yaml"),
                "stage": stage,
                "enabled": enabled_flag and stage_ok,
                "status": status,
                "version": str(doc.get("version", "")),
                "owner": _owner_label(doc.get("owner")),
                "skills": skill_names,
                "tool_grants": tool_grants,
                "write_tools": write_tools,
                "handoff_to": [str(h) for h in (doc.get("handoffTo") or [])],
            }

    return {
        "root": root,
        "tools": tools,
        "stages": stages,
        "skills": skills,
        "agents": agents,
    }


def _skill_tool_usage(skill, tool_name):
    used_in = []
    if tool_name in skill["tools"]:
        used_in.append("grant")
    if tool_name in skill["context_tools"]:
        used_in.append("context")
    if tool_name in skill["prompt_tools"]:
        used_in.append("prompt")
    return used_in


def query_who_can_write(inv):
    write_tools = sorted(name for name, meta in inv["tools"].items() if meta.get("writes") is True)
    write_set = set(write_tools)

    skills_out = []
    for sname in sorted(inv["skills"]):
        sk = inv["skills"][sname]
        matched = sorted(t for t in sk["tools"] if t in write_set)
        if matched:
            skills_out.append({
                "name": sk["name"],
                "stage": sk["stage"],
                "enabled": sk["enabled"],
                "owner": sk["owner"],
                "path": sk["path"],
                "write_tools": matched,
            })

    skill_write_map = {s["name"]: set(s["write_tools"]) for s in skills_out}
    agents_out = []
    for aname in sorted(inv["agents"]):
        ag = inv["agents"][aname]
        direct = sorted((set(ag["tool_grants"]) | set(ag["write_tools"])) & write_set)
        via_skills = sorted({t for sn in ag["skills"] for t in skill_write_map.get(sn, set())})
        if direct:
            via = ["direct"]
            if via_skills:
                via.append("skill")
            agents_out.append({
                "name": ag["name"],
                "stage": ag["stage"],
                "enabled": ag["enabled"],
                "status": ag["status"],
                "owner": ag["owner"],
                "path": ag["path"],
                "write_tools": direct,
                "via": via,
            })

    return {
        "command": "who-can-write",
        "write_tools": write_tools,
        "skills": skills_out,
        "agents": agents_out,
    }


def query_who_uses(inv, tool_name):
    in_cat = tool_name in inv["tools"]
    writes = bool(inv["tools"].get(tool_name, {}).get("writes", False))

    skills_out = []
    for sname in sorted(inv["skills"]):
        sk = inv["skills"][sname]
        used_in = _skill_tool_usage(sk, tool_name)
        if used_in:
            skills_out.append({
                "name": sk["name"],
                "stage": sk["stage"],
                "enabled": sk["enabled"],
                "owner": sk["owner"],
                "path": sk["path"],
                "used_in": used_in,
            })

    affected_skill_names = {s["name"] for s in skills_out}
    agents_out = []
    for aname in sorted(inv["agents"]):
        ag = inv["agents"][aname]
        via = []
        if tool_name in ag["tool_grants"] or tool_name in ag["write_tools"]:
            via.append("direct")
        via_skills = sorted(sn for sn in ag["skills"] if sn in affected_skill_names)
        if via_skills:
            via.append("skill")
        if via:
            agents_out.append({
                "name": ag["name"],
                "stage": ag["stage"],
                "enabled": ag["enabled"],
                "status": ag["status"],
                "owner": ag["owner"],
                "path": ag["path"],
                "via": via,
                "skills": via_skills,
            })

    return {
        "command": "who-uses",
        "tool": tool_name,
        "in_catalogue": in_cat,
        "writes": writes,
        "skills": skills_out,
        "agents": agents_out,
    }


def query_impact(inv, tool_names):
    requested = []
    seen = set()
    for t in tool_names:
        if t and t not in seen:
            requested.append(t)
            seen.add(t)

    tools_info = [
        {
            "name": t,
            "in_catalogue": t in inv["tools"],
            "writes": bool(inv["tools"].get(t, {}).get("writes", False)),
        }
        for t in requested
    ]

    affected_skills = []
    golden_cases = []
    for sname in sorted(inv["skills"]):
        sk = inv["skills"][sname]
        matched_tools = []
        used_in_set = set()
        for t in requested:
            where = _skill_tool_usage(sk, t)
            if where:
                matched_tools.append(t)
                used_in_set.update(where)
        if not matched_tools:
            continue
        affected_skills.append({
            "name": sk["name"],
            "stage": sk["stage"],
            "enabled": sk["enabled"],
            "owner": sk["owner"],
            "path": sk["path"],
            "matched_tools": sorted(matched_tools),
            "used_in": sorted(used_in_set),
            "examples_file": sk["examples_file"],
            "golden_cases": list(sk["golden_cases"]),
        })
        for case in sk["golden_cases"]:
            golden_cases.append({
                "skill": sk["name"],
                "stage": sk["stage"],
                "enabled": sk["enabled"],
                "hold": case["hold"],
                "expect": case["expect"],
            })

    affected_skill_names = {s["name"] for s in affected_skills}
    affected_agents = []
    for aname in sorted(inv["agents"]):
        ag = inv["agents"][aname]
        direct_tools = sorted(t for t in requested if t in ag["tool_grants"] or t in ag["write_tools"])
        linked_skills = sorted(sn for sn in ag["skills"] if sn in affected_skill_names)
        if not direct_tools and not linked_skills:
            continue
        via = []
        matched = set(direct_tools)
        if direct_tools:
            via.append("direct")
        if linked_skills:
            via.append("skill")
            for sn in linked_skills:
                for sk_entry in affected_skills:
                    if sk_entry["name"] == sn:
                        matched.update(sk_entry["matched_tools"])
        affected_agents.append({
            "name": ag["name"],
            "stage": ag["stage"],
            "enabled": ag["enabled"],
            "status": ag["status"],
            "owner": ag["owner"],
            "path": ag["path"],
            "matched_tools": sorted(matched),
            "via": via,
            "affected_skills": linked_skills,
        })

    summary = {
        "affected_skills_total": len(affected_skills),
        "affected_skills_enabled": sum(1 for s in affected_skills if s["enabled"]),
        "affected_skills_disabled": sum(1 for s in affected_skills if not s["enabled"]),
        "affected_agents_total": len(affected_agents),
        "affected_agents_enabled": sum(1 for a in affected_agents if a["status"] == "enabled"),
        "affected_agents_disabled": sum(1 for a in affected_agents if a["status"] == "disabled"),
        "affected_agents_degraded": sum(1 for a in affected_agents if a["status"] == "degraded"),
        "golden_cases_total": len(golden_cases),
        "golden_cases_runnable": sum(1 for c in golden_cases if c["enabled"]),
    }

    return {
        "command": "impact",
        "tools": tools_info,
        "affected_skills": affected_skills,
        "affected_agents": affected_agents,
        "golden_cases": golden_cases,
        "summary": summary,
    }


def format_text(result):
    cmd = result["command"]
    lines = []
    if cmd == "who-can-write":
        lines.append(f"Write tools ({len(result['write_tools'])}): {', '.join(result['write_tools']) or '(none)'}")
        lines.append("")
        lines.append(f"Skills with write access ({len(result['skills'])}):")
        if not result["skills"]:
            lines.append("  (none)")
        for s in result["skills"]:
            st = "enabled" if s["enabled"] else "disabled"
            lines.append(f"  - {s['name']} [stage={s['stage']}, {st}, owner={s['owner']}] tools: {', '.join(s['write_tools'])}")
        lines.append("")
        lines.append(f"Agents with write access ({len(result['agents'])}):")
        if not result["agents"]:
            lines.append("  (none defined in agents/)")
        for a in result["agents"]:
            lines.append(f"  - {a['name']} [status={a['status']}, owner={a['owner']}, via={','.join(a['via'])}] tools: {', '.join(a['write_tools'])}")
        return "\n".join(lines)

    if cmd == "who-uses":
        status = "writes=true" if result["writes"] else "writes=false"
        cat = "in catalogue" if result["in_catalogue"] else "NOT in catalogue"
        lines.append(f"Tool: {result['tool']} ({cat}, {status})")
        lines.append("")
        lines.append(f"Skills ({len(result['skills'])}):")
        if not result["skills"]:
            lines.append("  (none)")
        for s in result["skills"]:
            st = "enabled" if s["enabled"] else "disabled"
            lines.append(f"  - {s['name']} [stage={s['stage']}, {st}, owner={s['owner']}] via: {', '.join(s['used_in'])}")
        lines.append("")
        lines.append(f"Agents ({len(result['agents'])}):")
        if not result["agents"]:
            lines.append("  (none)")
        for a in result["agents"]:
            extra = f" skills: {', '.join(a['skills'])}" if a["skills"] else ""
            lines.append(f"  - {a['name']} [status={a['status']}, owner={a['owner']}, via={','.join(a['via'])}]{extra}")
        return "\n".join(lines)

    if cmd == "impact":
        tlist = ", ".join(
            f"{t['name']}{' (NOT in catalogue)' if not t['in_catalogue'] else (' [write]' if t['writes'] else ' [read]')}"
            for t in result["tools"]
        )
        lines.append(f"Impact for tools: {tlist or '(none)'}")
        sm = result["summary"]
        lines.append(
            f"Summary: {sm['affected_skills_total']} skill(s) "
            f"({sm['affected_skills_enabled']} enabled, {sm['affected_skills_disabled']} disabled), "
            f"{sm['affected_agents_total']} agent(s) "
            f"({sm['affected_agents_enabled']} enabled, {sm['affected_agents_degraded']} degraded, {sm['affected_agents_disabled']} disabled), "
            f"{sm['golden_cases_total']} golden case(s) ({sm['golden_cases_runnable']} runnable)"
        )
        lines.append("")
        lines.append("Affected skills:")
        if not result["affected_skills"]:
            lines.append("  (none)")
        for s in result["affected_skills"]:
            st = "enabled" if s["enabled"] else "disabled"
            lines.append(
                f"  - {s['name']} [stage={s['stage']}, {st}, owner={s['owner']}] "
                f"tools={','.join(s['matched_tools'])} via={','.join(s['used_in'])} "
                f"golden_cases={len(s['golden_cases'])}"
            )
        lines.append("")
        lines.append("Affected agents:")
        if not result["affected_agents"]:
            lines.append("  (none)")
        for a in result["affected_agents"]:
            lines.append(
                f"  - {a['name']} [status={a['status']}, owner={a['owner']}, via={','.join(a['via'])}] "
                f"tools={','.join(a['matched_tools'])}"
            )
        lines.append("")
        lines.append("Golden cases:")
        if not result["golden_cases"]:
            lines.append("  (none)")
        for c in result["golden_cases"]:
            st = "enabled" if c["enabled"] else "disabled"
            lines.append(f"  - {c['skill']} ({st}) {c['hold']} expect={c['expect']}")
        return "\n".join(lines)

    return json.dumps(result, indent=2, sort_keys=True)


def _add_common_flags(p, suppress=False):
    default_kw = {"default": argparse.SUPPRESS} if suppress else {}
    p.add_argument("--root", **({} if suppress else {"default": "."}), **default_kw, help="Registry root directory (default: .)")
    p.add_argument("--format", choices=["text", "json"], **({} if suppress else {"default": None}), **default_kw, help="Output format")
    p.add_argument("--json", action="store_true", **default_kw, help="Alias for --format json")


def main(argv=None):
    # Allow common flags both before and after the subcommand without subparsers overwriting earlier values.
    top_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(top_common, suppress=False)
    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, suppress=True)

    ap = argparse.ArgumentParser(description=__doc__, parents=[top_common])
    sub = ap.add_subparsers(dest="command", required=True)

    p_write = sub.add_parser("who-can-write", parents=[sub_common], help="List skills and agents that can write to ERP")
    p_write.set_defaults(command="who-can-write")

    p_uses = sub.add_parser("who-uses", parents=[sub_common], help="List skills and agents using a tool")
    p_uses.add_argument("tool", help="Tool name from tools.yaml")

    p_imp = sub.add_parser("impact", parents=[sub_common], help="Full blast radius and golden cases for one or more tools")
    p_imp.add_argument("tools", nargs="+", help="One or more tool names")

    args = ap.parse_args(argv)
    root = getattr(args, "root", ".")
    fmt = "json" if (getattr(args, "json", False) or getattr(args, "format", None) == "json") else "text"

    inv = load_inventory(root)
    if args.command == "who-can-write":
        res = query_who_can_write(inv)
    elif args.command == "who-uses":
        res = query_who_uses(inv, args.tool)
    else:
        res = query_impact(inv, args.tools)

    if fmt == "json":
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print(format_text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
