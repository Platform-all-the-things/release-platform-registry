#!/usr/bin/env python3
"""Generate kagent v1alpha3 manifests from agents/*/agent.yaml declarations.

Usage:
  gen-kagent.py [root] [--out-dir generated/kagent] [--namespace release-hold-desk] [--check]
"""
import argparse
import difflib
import os
import sys
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate  # noqa: E402


class _Literal(str):
    pass


class _KagentDumper(yaml.SafeDumper):
    pass


_KagentDumper.add_representer(
    _Literal,
    lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style="|"),
)


def _agent_prefix(name):
    return name[: -len("-agent")] if name.endswith("-agent") else name


def _format_stage_list(stages):
    if not stages:
        return "configured"
    if len(stages) == 1:
        return stages[0]
    if len(stages) == 2:
        return f"{stages[0]} or {stages[1]}"
    return ", ".join(stages[:-1]) + f", or {stages[-1]}"


def _build_system_prompt(agent, skills_info):
    if not agent["skills"] and agent["handoffTo"]:
        targets = ", ".join(agent["handoffTo"])
        lines = [
            f"You are the Order-to-Cash orchestrator ({agent['name']}).",
            f"You have no ERP tools of your own. Plan enabled checks from the registry and hand off to: {targets}.",
            "Report any disabled stage, skill, or agent as not checked with the reason.",
            "Return one combined recommendation. The order clerk decides; never auto-approve or release a hold.",
        ]
        return _Literal("\n".join(lines) + "\n")

    stages = []
    for sref in agent["skills"]:
        sinfo = skills_info[sref["name"]]
        stage = sinfo["stage"] or sref["name"]
        stages.append(stage)

    stage_text = _format_stage_list(stages)
    lines = [
        f"You are the Hold Desk reviewer ({agent['name']}). Each request names one hold and one stage ({stage_text}).",
        "Follow the instructions for that stage exactly. You only recommend; you never release a hold.",
    ]
    for stage in stages:
        lines.extend([
            "",
            f"## Stage: {stage}",
            f'{{{{include "skills/{stage}.md"}}}}',
        ])
    return _Literal("\n".join(lines) + "\n")


def build_manifests(agent, skills_info, namespace="release-hold-desk"):
    name = agent["name"]
    prefix = _agent_prefix(name)
    model_name = f"{prefix}-model"
    harness_name = f"{prefix}-harness"
    mcp_name = f"{prefix}-mcp"
    has_tools = bool(agent["toolGrants"])

    model_config = {
        "apiVersion": "api.kagent.dev/v1alpha3",
        "kind": "ModelConfig",
        "metadata": {
            "name": model_name,
            "namespace": namespace,
        },
        "spec": {
            "provider": "OpenAI",
            "model": agent["modelRoute"],
            "apiKeySecret": f"litellm-{prefix}-virtual-key",
            "apiKeySecretKey": "api-key",
            "openAI": {
                "baseUrl": f"http://litellm.{namespace}.svc/v1",
            },
        },
    }

    template_metadata = {
        "name": name,
        "namespace": namespace,
    }
    if not has_tools and agent["handoffTo"]:
        template_metadata["annotations"] = {
            "platform-all-the-things.org/handoff-to": ",".join(agent["handoffTo"]),
        }

    template_spec = {
        "description": agent["description"],
        "modelConfig": {
            "name": model_name,
        },
    }
    if agent["skills"]:
        template_spec["promptTemplate"] = {
            "dataSources": [
                {
                    "name": "hold-desk-skills",
                    "alias": "skills",
                }
            ],
        }
    template_spec["systemPrompt"] = _build_system_prompt(agent, skills_info)
    if has_tools:
        template_spec["tools"] = [
            {
                "mcp": {
                    "server": {
                        "kind": "RemoteMCPServer",
                        "name": mcp_name,
                    },
                    "tools": list(agent["toolGrants"]),
                }
            }
        ]
    else:
        template_spec["tools"] = []

    agent_template = {
        "apiVersion": "api.kagent.dev/v1alpha3",
        "kind": "AgentTemplate",
        "metadata": template_metadata,
        "spec": template_spec,
    }

    harness = {
        "apiVersion": "api.kagent.dev/v1alpha3",
        "kind": "Harness",
        "metadata": {
            "name": harness_name,
            "namespace": namespace,
        },
        "spec": {
            "kagent": {},
            "substrate": {
                "workerPoolRef": {
                    "name": "kagent-workers",
                    "namespace": "tooling-agents",
                },
                "snapshotPolicy": {
                    "location": f"s3://hold-desk-snapshots-placeholder/{prefix}/",
                },
            },
        },
    }

    agent_cr = {
        "apiVersion": "api.kagent.dev/v1alpha3",
        "kind": "Agent",
        "metadata": {
            "name": name,
            "namespace": namespace,
        },
        "spec": {
            "harnessRef": {
                "name": harness_name,
            },
            "template": {
                "ref": {
                    "name": name,
                },
            },
        },
    }

    if not has_tools:
        return [model_config, agent_template, harness, agent_cr]

    remote_mcp = {
        "apiVersion": "api.kagent.dev/v1alpha3",
        "kind": "RemoteMCPServer",
        "metadata": {
            "name": mcp_name,
            "namespace": namespace,
        },
        "spec": {
            "description": "Hold Desk read tools over the mock ERP, plus add_hold_note. It has no release tool by design.",
            "url": f"http://hold-desk-mcp.{namespace}.svc/mcp",
            "protocol": "STREAMABLE_HTTP",
            "headersFrom": [
                {
                    "name": "x-agent-name",
                    "value": name,
                }
            ],
        },
    }

    return [model_config, remote_mcp, agent_template, harness, agent_cr]


def render_agent_file(agent, skills_info, namespace="release-hold-desk"):
    name = agent["name"]
    header = (
        f"# Generated by scripts/gen-kagent.py from agents/{agent['dir']}/agent.yaml. Do not edit by hand.\n"
        f"# Target shape: kagent 1.1.0 (api.kagent.dev/v1alpha3), namespace {namespace}.\n"
    )
    docs = build_manifests(agent, skills_info, namespace=namespace)
    body = yaml.dump_all(
        docs,
        Dumper=_KagentDumper,
        sort_keys=False,
        allow_unicode=True,
        width=1000,
    )
    return header + body


def render_all(root, namespace="release-hold-desk"):
    res = validate.validate_registry(root)
    if res["errors"]:
        return None, res["errors"]
    expected = {}
    for name in sorted(res["agents"]):
        agent = res["agents"][name]
        if not agent["enabled"]:
            continue
        expected[f"{name}.yaml"] = render_agent_file(agent, res["skills"], namespace=namespace)
    return expected, []


def check_drift(out_dir, expected):
    drifted = False
    existing = {}
    if os.path.isdir(out_dir):
        for fname in sorted(os.listdir(out_dir)):
            fpath = os.path.join(out_dir, fname)
            if os.path.isfile(fpath) and fname.endswith(".yaml"):
                with open(fpath, encoding="utf-8") as fh:
                    existing[fname] = fh.read()

    for fname in sorted(set(expected) | set(existing)):
        if fname not in existing:
            print(f"DRIFT missing generated file: {os.path.join(out_dir, fname)}")
            drifted = True
        elif fname not in expected:
            print(f"DRIFT stale generated file: {os.path.join(out_dir, fname)}")
            drifted = True
        elif existing[fname] != expected[fname]:
            print(f"DRIFT content differs: {os.path.join(out_dir, fname)}")
            diff = difflib.unified_diff(
                existing[fname].splitlines(keepends=True),
                expected[fname].splitlines(keepends=True),
                fromfile=f"committed/{fname}",
                tofile=f"generated/{fname}",
            )
            sys.stdout.writelines(diff)
            drifted = True
    return drifted


def write_all(out_dir, expected):
    os.makedirs(out_dir, exist_ok=True)
    for fname in sorted(os.listdir(out_dir)):
        fpath = os.path.join(out_dir, fname)
        if os.path.isfile(fpath) and fname.endswith(".yaml") and fname not in expected:
            os.remove(fpath)
    for fname, content in sorted(expected.items()):
        fpath = os.path.join(out_dir, fname)
        with open(fpath, "w", encoding="utf-8") as fh:
            fh.write(content)
        print(f"wrote {fpath}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--namespace", default="release-hold-desk")
    ap.add_argument("--check", action="store_true", help="Fail if committed manifests differ from generated output")
    args = ap.parse_args(argv)

    out_dir = args.out_dir or os.path.join(args.root, "generated", "kagent")
    expected, errors = render_all(args.root, namespace=args.namespace)
    if errors:
        for e in errors:
            print(f"FAIL {e}")
        print("gen-kagent: FAIL (registry invalid)")
        return 1

    if args.check:
        drifted = check_drift(out_dir, expected)
        print("gen-kagent-check:", "FAIL" if drifted else "ok")
        return 1 if drifted else 0

    write_all(out_dir, expected)
    print(f"gen-kagent: ok ({len(expected)} file(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
