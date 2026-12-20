#!/usr/bin/env python3
"""Validate the registry: skill files, tool grants, stages, and golden cases.
Usage: validate.py [root]"""
import os, re, sys
import yaml

SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
RECS = {"release", "keep_hold", "escalate"}
FORBIDDEN_TOOL = re.compile(r"release", re.I)

def load(p):
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)

def validate(root):
    errs = []
    tools = {t["name"]: t for t in load(f"{root}/tools.yaml")["tools"]}
    for n in tools:
        if FORBIDDEN_TOOL.search(n):
            errs.append(f"tools.yaml: {n} looks like a release tool; agents must not release holds")
    stages = load(f"{root}/stages.yaml")["stages"]
    skills = {}
    sd = f"{root}/skills"
    for d in sorted(os.listdir(sd)):
        p = f"{sd}/{d}/skill.yaml"
        if not os.path.isfile(p):
            errs.append(f"skills/{d}: missing skill.yaml"); continue
        s = load(p)
        where = f"skills/{d}"
        if s.get("kind") != "Skill": errs.append(f"{where}: kind must be Skill")
        m, sp = s.get("metadata", {}), s.get("spec", {})
        if not SEMVER.match(str(m.get("version", ""))): errs.append(f"{where}: version must be x.y.z")
        if not m.get("owner"): errs.append(f"{where}: owner required")
        if not os.path.isfile(f"{sd}/{d}/{sp.get('prompt', '')}"): errs.append(f"{where}: prompt file missing")
        for t in sp.get("tools", []):
            if t not in tools: errs.append(f"{where}: tool {t} is not in tools.yaml")
        seen = set()
        ctx = sp.get("context", [])
        if len(ctx) > sp.get("guardrails", {}).get("maxToolCalls", 0): errs.append(f"{where}: context has more steps than guardrails.maxToolCalls")
        for c in ctx:
            if c.get("tool") not in sp.get("tools", []): errs.append(f"{where}: context tool {c.get('tool')} is not granted")
            if c.get("id") in seen: errs.append(f"{where}: context id {c.get('id')} is repeated")
            for v in (c.get("args") or {}).values():
                m2 = re.match(r"^\$([a-zA-Z]+)(?:\.([a-zA-Z]+))?$", str(v))
                if not m2 or (m2.group(1) != "holdId" and m2.group(1) not in seen): errs.append(f"{where}: context arg {v} refers to nothing available yet")
            seen.add(c.get("id"))
        if set(sp.get("output", {}).get("recommendation", [])) != RECS: errs.append(f"{where}: output.recommendation must be {sorted(RECS)}")
        if sp.get("guardrails", {}).get("humanApprovalRequired") is not True: errs.append(f"{where}: humanApprovalRequired must be true")
        if re.search(r"(gpt|claude|gemini|llama)", str(sp.get("model", {}).get("route", "")), re.I): errs.append(f"{where}: model.route must be a route name, not a vendor model id")
        prompt_path = f"{sd}/{d}/{sp.get('prompt', '')}"
        if os.path.isfile(prompt_path):
            text = open(prompt_path, encoding="utf-8").read()
            for used in re.findall(r"`([a-z_]+)`", text):
                if "_" in used and used not in tools and used not in {"keep_hold"}:
                    errs.append(f"{where}: prompt mentions unknown tool {used}")
                if used in tools and used not in sp.get("tools", []):
                    errs.append(f"{where}: prompt uses {used} but it is not granted")
        skills[m.get("name")] = (d, sp)
    for st in stages:
        if st.get("enabled"):
            if st.get("skill") not in skills: errs.append(f"stages.yaml: enabled stage {st['name']} has no skill {st.get('skill')}")
            elif skills[st["skill"]][1].get("stage") != st["name"]: errs.append(f"stages.yaml: skill {st['skill']} is for stage {skills[st['skill']][1].get('stage')}")
    for d, sp in skills.values():
        ex = f"{sd}/{d}/examples.yaml"
        if os.path.isfile(ex):
            for c in load(ex)["cases"]:
                if c["expect"] not in RECS: errs.append(f"skills/{d}/examples.yaml: bad expect {c['expect']}")
    return errs

if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    errs = validate(root)
    for e in errs: print("FAIL", e)
    print("registry-validate:", "FAIL" if errs else "ok")
    sys.exit(1 if errs else 0)
