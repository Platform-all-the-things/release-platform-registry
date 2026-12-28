#!/usr/bin/env python3
"""Validate the registry: skill files, agent declarations, tool grants, stages, and golden cases.
Usage: validate.py [root]"""
import json
import os
import re
import sys
import yaml

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)\Z")
RECS = {"release", "keep_hold", "escalate"}
FORBIDDEN_TOOL = re.compile(r"release", re.I)
ALLOWED_WRITE_TOOLS = {"add_hold_note"}
VENDOR_MODEL = re.compile(r"(gpt|claude|gemini|llama)", re.I)


def load(p):
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _check_type(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def validate_schema(instance, schema, path=""):
    """Lightweight JSON Schema validator (stdlib only) covering keywords used by agent.schema.json."""
    errs = []
    label = path or "<root>"

    expected_type = schema.get("type")
    if expected_type is not None and not _check_type(instance, expected_type):
        errs.append(f"{label}: expected {expected_type}, got {type(instance).__name__}")
        return errs

    if "const" in schema:
        expected_const = schema["const"]
        if instance != expected_const or type(instance) is not type(expected_const):
            errs.append(f"{label}: must be {expected_const!r}, got {instance!r}")
            return errs

    if isinstance(instance, str):
        if "minLength" in schema and len(instance.strip()) < schema["minLength"]:
            errs.append(f"{label}: must be a non-empty string (minLength {schema['minLength']})")
        if "pattern" in schema and not re.fullmatch(schema["pattern"].removeprefix("^").removesuffix("$"), instance):
            errs.append(f"{label}: value {instance!r} does not match pattern {schema['pattern']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append(f"{label}: must be >= {schema['minimum']}, got {instance}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errs.append(f"{label}: must contain at least {schema['minItems']} item(s)")
        if schema.get("uniqueItems"):
            seen = set()
            for idx, item in enumerate(instance):
                key = json.dumps(item, sort_keys=True)
                if key in seen:
                    errs.append(f"{label}[{idx}]: duplicate item {item!r}")
                seen.add(key)
        item_schema = schema.get("items")
        if item_schema:
            for idx, item in enumerate(instance):
                errs.extend(validate_schema(item, item_schema, f"{label}[{idx}]"))

    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in instance or instance[req] is None:
                where = f"{path}.{req}" if path else req
                errs.append(f"{where}: missing required field '{req}'")
        if schema.get("additionalProperties") is False:
            for k in instance:
                if k not in props:
                    where = f"{path}.{k}" if path else k
                    errs.append(f"{where}: unexpected field '{k}'")
        for k, prop_schema in props.items():
            if k in instance and instance[k] is not None:
                where = f"{path}.{k}" if path else k
                errs.extend(validate_schema(instance[k], prop_schema, where))

    return errs


def version_matches(version_str, range_str):
    """Match an x.y.z semver against *, X.x/X.*, X.Y.x/X.Y.*, exact, ^X.Y.Z, or ~X.Y.Z."""
    vm = SEMVER.match(str(version_str))
    if not vm:
        return False
    major, minor, patch = (int(vm.group(1)), int(vm.group(2)), int(vm.group(3)))
    r = str(range_str).strip()
    if r == "*":
        return True
    m = re.match(r"^(\d+)\.(?:x|\*)\Z", r)
    if m:
        return major == int(m.group(1))
    m = re.match(r"^(\d+)\.(\d+)\.(?:x|\*)\Z", r)
    if m:
        return major == int(m.group(1)) and minor == int(m.group(2))
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)\Z", r)
    if m:
        return (major, minor, patch) == (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^\^(\d+)\.(\d+)\.(\d+)\Z", r)
    if m:
        rmaj, rmin, rpat = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if (major, minor, patch) < (rmaj, rmin, rpat):
            return False
        if rmaj > 0:
            return major == rmaj
        if rmin > 0:
            return major == 0 and minor == rmin
        return (major, minor, patch) == (0, 0, rpat)
    m = re.match(r"^~(\d+)\.(\d+)\.(\d+)\Z", r)
    if m:
        rmaj, rmin, rpat = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return major == rmaj and minor == rmin and patch >= rpat
    return False


def validate_registry(root):
    errs = []
    warnings = []
    tools = {t["name"]: t for t in load(f"{root}/tools.yaml")["tools"]}
    catalogue_write_tools = {n for n, t in tools.items() if t.get("writes")}
    for n in tools:
        if FORBIDDEN_TOOL.search(n):
            errs.append(f"tools.yaml: {n} looks like a release tool; agents must not release holds")
    for n in sorted(catalogue_write_tools - ALLOWED_WRITE_TOOLS):
        errs.append(f"tools.yaml: write tool {n} is not in ALLOWED_WRITE_TOOLS {sorted(ALLOWED_WRITE_TOOLS)}")

    stages = load(f"{root}/stages.yaml")["stages"]
    stages_by_name = {st["name"]: st for st in stages}

    skills = {}
    skills_info = {}
    sd = f"{root}/skills"
    for d in sorted(os.listdir(sd)):
        p = f"{sd}/{d}/skill.yaml"
        if not os.path.isfile(p):
            errs.append(f"skills/{d}: missing skill.yaml")
            continue
        s = load(p)
        where = f"skills/{d}"
        if s.get("kind") != "Skill":
            errs.append(f"{where}: kind must be Skill")
        m, sp = s.get("metadata", {}), s.get("spec", {})
        if not SEMVER.match(str(m.get("version", ""))):
            errs.append(f"{where}: version must be x.y.z")
        if not m.get("owner"):
            errs.append(f"{where}: owner required")
        skill_root = os.path.realpath(f"{sd}/{d}")
        prompt_rel = str(sp.get("prompt", ""))
        prompt_path = os.path.realpath(os.path.join(skill_root, prompt_rel))
        prompt_contained = bool(prompt_rel) and os.path.commonpath([skill_root, prompt_path]) == skill_root
        if not prompt_contained:
            errs.append(f"{where}: prompt path escapes skill directory: {prompt_rel!r}")
        elif not os.path.isfile(prompt_path):
            errs.append(f"{where}: prompt file missing")
        for t in sp.get("tools", []):
            if t not in tools:
                errs.append(f"{where}: tool {t} is not in tools.yaml")
        seen = set()
        ctx = sp.get("context", [])
        if len(ctx) > sp.get("guardrails", {}).get("maxToolCalls", 0):
            errs.append(f"{where}: context has more steps than guardrails.maxToolCalls")
        for c in ctx:
            if c.get("tool") not in sp.get("tools", []):
                errs.append(f"{where}: context tool {c.get('tool')} is not granted")
            if c.get("id") in seen:
                errs.append(f"{where}: context id {c.get('id')} is repeated")
            for v in (c.get("args") or {}).values():
                m2 = re.match(r"^\$([a-zA-Z]+)(?:\.([a-zA-Z]+))?\Z", str(v))
                if not m2 or (m2.group(1) != "holdId" and m2.group(1) not in seen):
                    errs.append(f"{where}: context arg {v} refers to nothing available yet")
            seen.add(c.get("id"))
        if set(sp.get("output", {}).get("recommendation", [])) != RECS:
            errs.append(f"{where}: output.recommendation must be {sorted(RECS)}")
        if sp.get("guardrails", {}).get("humanApprovalRequired") is not True:
            errs.append(f"{where}: humanApprovalRequired must be true")
        if VENDOR_MODEL.search(str(sp.get("model", {}).get("route", ""))):
            errs.append(f"{where}: model.route must be a route name, not a vendor model id")
        if prompt_contained and os.path.isfile(prompt_path):
            with open(prompt_path, encoding="utf-8") as fh:
                text = fh.read()
            for used in re.findall(r"`([a-z_]+)`", text):
                if "_" in used and used not in tools and used not in {"keep_hold"}:
                    errs.append(f"{where}: prompt mentions unknown tool {used}")
                if used in tools and used not in sp.get("tools", []):
                    errs.append(f"{where}: prompt uses {used} but it is not granted")

        sname = m.get("name")
        stage_name = sp.get("stage")
        stage_entry = stages_by_name.get(stage_name)
        if stage_name and stage_entry is None:
            warnings.append(f"{where}: stage {stage_name!r} is not registered in stages.yaml")
        skill_enabled = sp.get("enabled") is not False and (stage_entry is None or stage_entry.get("enabled") is not False)
        skills[sname] = (d, sp)
        skills_info[sname] = {
            "dir": d,
            "name": sname,
            "version": str(m.get("version", "")),
            "owner": m.get("owner", ""),
            "stage": stage_name,
            "enabled": skill_enabled,
            "description": sp.get("description", ""),
            "tools": list(sp.get("tools", [])),
            "context": list(ctx),
            "model_route": sp.get("model", {}).get("route", ""),
            "max_tool_calls": sp.get("guardrails", {}).get("maxToolCalls", 0),
            "human_approval_required": sp.get("guardrails", {}).get("humanApprovalRequired") is True,
            "examples_count": 0,
            "spec": sp,
        }

    for st in stages:
        if st.get("enabled"):
            if st.get("skill") not in skills:
                errs.append(f"stages.yaml: enabled stage {st['name']} has no skill {st.get('skill')}")
            elif skills[st["skill"]][1].get("stage") != st["name"]:
                errs.append(f"stages.yaml: skill {st['skill']} is for stage {skills[st['skill']][1].get('stage')}")

    for sname, (d, sp) in skills.items():
        ex = f"{sd}/{d}/examples.yaml"
        if os.path.isfile(ex):
            cases = load(ex)["cases"]
            skills_info[sname]["examples_count"] = len(cases)
            for c in cases:
                if c["expect"] not in RECS:
                    errs.append(f"skills/{d}/examples.yaml: bad expect {c['expect']}")

    # Agent validation
    schema_path = f"{root}/schemas/agent.schema.json"
    agent_schema = None
    if not os.path.isfile(schema_path):
        errs.append("schemas/agent.schema.json: missing agent schema")
    else:
        try:
            agent_schema = load_json(schema_path)
        except (OSError, json.JSONDecodeError) as e:
            errs.append(f"schemas/agent.schema.json: invalid JSON ({e})")

    agents_dir = f"{root}/agents"
    agents_info = {}
    seen_agent_names = {}
    loaded_agents = []

    if not os.path.isdir(agents_dir):
        errs.append("agents/: directory missing")
    else:
        for d in sorted(os.listdir(agents_dir)):
            entry_path = f"{agents_dir}/{d}"
            if not os.path.isdir(entry_path):
                continue
            where = f"agents/{d}"
            agent_path = f"{entry_path}/agent.yaml"
            if not os.path.isfile(agent_path):
                errs.append(f"{where}: missing agent.yaml")
                continue
            try:
                doc = load(agent_path)
            except (OSError, yaml.YAMLError) as e:
                errs.append(f"{where}: invalid YAML ({e})")
                continue

            if agent_schema is not None:
                for se in validate_schema(doc, agent_schema):
                    errs.append(f"{where}: {se}")

            if not isinstance(doc, dict):
                continue

            name = doc.get("name")
            is_dup = False
            if isinstance(name, str) and name:
                if name in seen_agent_names:
                    errs.append(f"{where}: duplicate agent name '{name}' (already declared in agents/{seen_agent_names[name]})")
                    is_dup = True
                else:
                    seen_agent_names[name] = d
                    if name != d:
                        errs.append(f"{where}: agent name '{name}' must match directory name '{d}'")

            # Explicit model route check (vendor model IDs refused; route names like kimi-k2.6 allowed)
            model_route = doc.get("modelRoute")
            if isinstance(model_route, str) and VENDOR_MODEL.search(model_route):
                errs.append(f"{where}: modelRoute '{model_route}' must be a route name, not a vendor model id")

            enabled = doc.get("enabled") is True
            degraded_reasons = []

            # Optional stage link
            stage_ref = doc.get("stage")
            if isinstance(stage_ref, str) and stage_ref:
                if stage_ref not in stages_by_name:
                    errs.append(f"{where}: stage '{stage_ref}' is not in stages.yaml")
                elif enabled and stages_by_name[stage_ref].get("enabled") is False:
                    degraded_reasons.append(f"disabled stage: {stage_ref}")

            # Skills exist, version range matches, enabled-compatible
            allowed_by_skills = set()
            seen_skill_refs = set()
            resolved_skills = []
            skill_refs = doc.get("skills") if isinstance(doc.get("skills"), list) else []
            for idx, sref in enumerate(skill_refs):
                if not isinstance(sref, dict):
                    continue
                sname = sref.get("name")
                sversion = sref.get("version")
                if not isinstance(sname, str) or not sname:
                    continue
                if sname in seen_skill_refs:
                    errs.append(f"{where}: skills[{idx}] duplicates skill '{sname}'")
                    continue
                seen_skill_refs.add(sname)
                if sname not in skills_info:
                    errs.append(f"{where}: unknown skill '{sname}'")
                    continue
                sinfo = skills_info[sname]
                if isinstance(sversion, str) and sversion and not version_matches(sinfo["version"], sversion):
                    errs.append(f"{where}: skill '{sname}' version {sinfo['version']} does not match range '{sversion}'")
                if enabled and not sinfo["enabled"]:
                    reason = f"disabled skill: {sname}"
                    if reason not in degraded_reasons:
                        degraded_reasons.append(reason)
                allowed_by_skills.update(sinfo["tools"])
                resolved_skills.append({
                    "name": sname,
                    "range": sversion,
                    "version": sinfo["version"],
                    "stage": sinfo["stage"],
                    "enabled": sinfo["enabled"],
                })

            # toolGrants subset of skills' grants
            tool_grants = doc.get("toolGrants") if isinstance(doc.get("toolGrants"), list) else []
            grant_set = set()
            for t in tool_grants:
                if not isinstance(t, str):
                    continue
                grant_set.add(t)
                if FORBIDDEN_TOOL.search(t):
                    errs.append(f"{where}: toolGrant '{t}' looks like a release tool; agents must not release holds")
                if t not in tools:
                    errs.append(f"{where}: toolGrant '{t}' is not in tools.yaml")
                elif t not in allowed_by_skills:
                    errs.append(
                        f"{where}: toolGrant '{t}' is outside its skills' tool grants "
                        f"({sorted(allowed_by_skills)})"
                    )

            # guardrails.writeTools
            guardrails = doc.get("guardrails") if isinstance(doc.get("guardrails"), dict) else {}
            max_calls = guardrails.get("maxToolCallsPerRun")
            if tool_grants and isinstance(max_calls, int) and not isinstance(max_calls, bool) and max_calls < 1:
                errs.append(f"{where}: guardrails.maxToolCallsPerRun must be >= 1 when toolGrants is non-empty")
            write_tools = guardrails.get("writeTools") if isinstance(guardrails.get("writeTools"), list) else []
            write_tool_set = set()
            for wt in write_tools:
                if not isinstance(wt, str):
                    continue
                write_tool_set.add(wt)
                if wt not in tools:
                    errs.append(f"{where}: writeTool '{wt}' is not in tools.yaml")
                elif wt not in catalogue_write_tools:
                    errs.append(f"{where}: writeTool '{wt}' is not in the catalogue's write list")
                if wt not in grant_set:
                    errs.append(f"{where}: writeTool '{wt}' is not in toolGrants")
            for t in sorted(grant_set & catalogue_write_tools):
                if t not in write_tool_set:
                    errs.append(f"{where}: write-capable toolGrant '{t}' must be listed in guardrails.writeTools")

            loaded_agents.append((d, where, doc, is_dup, resolved_skills, degraded_reasons))

    # Second pass: handoffTo targets must exist, not self-reference, and at least one skill or handoffTo must exist
    agent_enabled_by_name = {
        doc.get("name"): (doc.get("enabled") is True)
        for _, _, doc, is_dup, _, _ in loaded_agents
        if isinstance(doc.get("name"), str) and doc.get("name") and not is_dup
    }
    for d, where, doc, is_dup, resolved_skills, degraded_reasons in loaded_agents:
        name = doc.get("name")
        handoff_to = doc.get("handoffTo") if isinstance(doc.get("handoffTo"), list) else []
        if not resolved_skills and not handoff_to:
            errs.append(f"{where}: agent must declare at least one skill or at least one handoffTo target")
        for target in handoff_to:
            if not isinstance(target, str):
                continue
            if target == name:
                errs.append(f"{where}: handoffTo target '{target}' cannot reference itself")
            elif target not in seen_agent_names:
                errs.append(f"{where}: handoffTo target '{target}' does not exist")
            elif doc.get("enabled") is True and agent_enabled_by_name.get(target) is False:
                reason = f"disabled handoff target: {target}"
                if reason not in degraded_reasons:
                    degraded_reasons.append(reason)

        if isinstance(name, str) and name and not is_dup:
            if doc.get("enabled") is not True:
                status = "disabled"
            elif degraded_reasons:
                status = "degraded"
                warnings.append(f"{where}: degraded ({', '.join(degraded_reasons)})")
            else:
                status = "active"
            owner = doc.get("owner") if isinstance(doc.get("owner"), dict) else {}
            guardrails = doc.get("guardrails") if isinstance(doc.get("guardrails"), dict) else {}
            agents_info[name] = {
                "dir": d,
                "name": name,
                "version": str(doc.get("version", "")),
                "owner": {
                    "team": owner.get("team", ""),
                    "contact": owner.get("contact", ""),
                },
                "description": doc.get("description", ""),
                "stage": doc.get("stage"),
                "enabled": doc.get("enabled") is True,
                "status": status,
                "degraded_reasons": degraded_reasons,
                "modelRoute": doc.get("modelRoute", ""),
                "skills": resolved_skills,
                "toolGrants": list(doc.get("toolGrants", [])) if isinstance(doc.get("toolGrants"), list) else [],
                "guardrails": {
                    "humanDecides": guardrails.get("humanDecides") is True,
                    "maxToolCallsPerRun": guardrails.get("maxToolCallsPerRun", 0),
                    "writeTools": list(guardrails.get("writeTools", [])) if isinstance(guardrails.get("writeTools"), list) else [],
                },
                "handoffTo": list(handoff_to),
            }

    return {
        "errors": errs,
        "warnings": warnings,
        "tools": tools,
        "stages": stages,
        "skills": skills_info,
        "agents": agents_info,
    }


def validate(root):
    return validate_registry(root)["errors"]


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    res = validate_registry(root)
    for w in res["warnings"]:
        print("WARN", w)
    for e in res["errors"]:
        print("FAIL", e)
    print("registry-validate:", "FAIL" if res["errors"] else "ok")
    sys.exit(1 if res["errors"] else 0)
