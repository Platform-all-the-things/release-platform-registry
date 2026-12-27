#!/usr/bin/env python3
"""Generate a single static, self-contained HTML inventory page (inventory/index.html).

No external stylesheets, scripts, fonts, or images. All dynamic values are HTML-escaped.
Output is deterministic (no timestamps).

Usage:
  gen-inventory-page.py [root] [--out inventory/index.html] [--check]
"""
import argparse
import difflib
import html
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate  # noqa: E402


def _e(value):
    return html.escape(str(value), quote=True)


def _badge(label, cls):
    return f'<span class="badge badge-{_e(cls)}">{_e(label)}</span>'


def _chip(label, is_write=False):
    cls = "chip chip-write" if is_write else "chip"
    suffix = " (write)" if is_write else ""
    return f'<span class="{cls}">{_e(label)}{_e(suffix)}</span>'


def _tool_chips(tool_names, write_tools):
    if not tool_names:
        return '<span class="muted">none</span>'
    return " ".join(_chip(t, t in write_tools) for t in tool_names)


def render_html(res):
    tools = res["tools"]
    stages = res["stages"]
    skills = res["skills"]
    agents = res["agents"]

    write_tools = {n for n, t in tools.items() if t.get("writes")}
    read_tools = {n for n in tools if n not in write_tools}

    agent_list = [agents[k] for k in sorted(agents)]
    skill_list = [skills[k] for k in sorted(skills)]

    active_agents = sum(1 for a in agent_list if a["status"] == "active")
    degraded_agents = sum(1 for a in agent_list if a["status"] == "degraded")
    disabled_agents = sum(1 for a in agent_list if a["status"] == "disabled")
    enabled_skills = sum(1 for s in skill_list if s["enabled"])
    disabled_skills = len(skill_list) - enabled_skills

    # Build reverse grant indexes
    agents_by_tool = {n: [] for n in tools}
    skills_by_tool = {n: [] for n in tools}
    agents_by_stage = {st["name"]: [] for st in stages}

    for a in agent_list:
        for t in a["toolGrants"]:
            agents_by_tool.setdefault(t, []).append(a["name"])
        linked_stages = set()
        if a.get("stage"):
            linked_stages.add(a["stage"])
        for sr in a["skills"]:
            if sr.get("stage"):
                linked_stages.add(sr["stage"])
        for st_name in linked_stages:
            agents_by_stage.setdefault(st_name, []).append(a["name"])

    for s in skill_list:
        for t in s["tools"]:
            skills_by_tool.setdefault(t, []).append(s["name"])

    writers = [a for a in agent_list if a["guardrails"]["writeTools"]]

    # Who can write to ERP section
    writer_rows = []
    for wt in sorted(write_tools):
        wt_agents = [a for a in agent_list if wt in a["toolGrants"] or wt in a["guardrails"]["writeTools"]]
        wt_skills = sorted(skills_by_tool.get(wt, []))
        if not wt_agents:
            writer_rows.append(
                "<tr>"
                f"<td>{_chip(wt, True)}</td>"
                '<td class="muted">No agents granted</td>'
                '<td class="muted">-</td>'
                '<td class="muted">-</td>'
                f"<td>{_tool_chips(wt_skills, write_tools)}</td>"
                '<td class="muted">-</td>'
                "</tr>"
            )
            continue
        for a in wt_agents:
            owner_cell = f'{_e(a["owner"]["team"])}<br><span class="muted">{_e(a["owner"]["contact"])}</span>'
            status_cls = "ok" if a["status"] == "active" else ("warn" if a["status"] == "degraded" else "off")
            guard_note = f'humanDecides={str(a["guardrails"]["humanDecides"]).lower()}, maxCalls={a["guardrails"]["maxToolCallsPerRun"]}'
            writer_rows.append(
                "<tr>"
                f"<td>{_chip(wt, True)}</td>"
                f"<td><strong>{_e(a['name'])}</strong> <span class=\"muted\">v{_e(a['version'])}</span></td>"
                f"<td>{owner_cell}</td>"
                f"<td>{_badge(a['status'], status_cls)}</td>"
                f"<td>{_tool_chips(wt_skills, write_tools)}</td>"
                f"<td>{_e(guard_note)}</td>"
                "</tr>"
            )

    if not writer_rows:
        writer_rows.append('<tr><td colspan="6" class="muted">No write-capable tools are declared in tools.yaml.</td></tr>')

    # Agents rows
    agent_rows = []
    for a in agent_list:
        status_cls = "ok" if a["status"] == "active" else ("warn" if a["status"] == "degraded" else "off")
        status_html = _badge(a["status"], status_cls)
        if a["degraded_reasons"]:
            status_html += '<div class="muted small">' + _e("; ".join(a["degraded_reasons"])) + "</div>"
        owner_html = f'{_e(a["owner"]["team"])}<div class="muted small">{_e(a["owner"]["contact"])}</div>'
        skill_stages = sorted({sr["stage"] for sr in a["skills"] if sr.get("stage")})
        stage_label = (
            a["stage"]
            if a.get("stage")
            else (", ".join(skill_stages) if skill_stages else ("orchestrator" if a["handoffTo"] else "-"))
        )
        skills_html = (
            "<br>".join(
                f'<span class="mono">{_e(sr["name"])}</span> '
                f'<span class="muted small">({_e(sr["range"])} &rarr; {_e(sr["version"])})</span>'
                + ("" if sr["enabled"] else " " + _badge("disabled", "warn"))
                for sr in a["skills"]
            )
            if a["skills"]
            else '<span class="muted">none</span>'
        )
        gr = a["guardrails"]
        guard_html = (
            f'humanDecides: <strong>{_e(str(gr["humanDecides"]).lower())}</strong><br>'
            f'maxToolCallsPerRun: <strong>{_e(gr["maxToolCallsPerRun"])}</strong><br>'
            f'writeTools: {_tool_chips(gr["writeTools"], write_tools)}'
        )
        handoff_html = (
            " ".join(_chip(h, False) for h in a["handoffTo"])
            if a["handoffTo"]
            else '<span class="muted">none</span>'
        )
        agent_rows.append(
            "<tr>"
            f'<td><strong>{_e(a["name"])}</strong><div class="muted small">v{_e(a["version"])}</div>'
            f'<div class="small desc">{_e(a["description"])}</div></td>'
            f"<td>{status_html}</td>"
            f"<td>{owner_html}</td>"
            f"<td>{_e(stage_label)}</td>"
            f'<td><span class="mono">{_e(a["modelRoute"])}</span></td>'
            f"<td>{skills_html}</td>"
            f"<td>{_tool_chips(a['toolGrants'], write_tools)}</td>"
            f"<td class=\"small\">{guard_html}</td>"
            f"<td>{handoff_html}</td>"
            "</tr>"
        )

    if not agent_rows:
        agent_rows.append('<tr><td colspan="9" class="muted">No agents declared.</td></tr>')

    # Skills rows
    skill_rows = []
    for s in skill_list:
        st_badge = _badge("enabled", "ok") if s["enabled"] else _badge("disabled", "off")
        skill_rows.append(
            "<tr>"
            f'<td><strong>{_e(s["name"])}</strong><div class="muted small">v{_e(s["version"])}</div>'
            f'<div class="small desc">{_e(s["description"])}</div></td>'
            f"<td>{_e(s['stage'] or '-')}</td>"
            f"<td>{st_badge}</td>"
            f"<td>{_e(s['owner'])}</td>"
            f'<td><span class="mono">{_e(s["model_route"])}</span></td>'
            f"<td>{_tool_chips(s['tools'], write_tools)}</td>"
            f"<td>{_e(len(s['context']))}</td>"
            f"<td>{_e(s['max_tool_calls'])}</td>"
            f"<td>{_e(str(s['human_approval_required']).lower())}</td>"
            f"<td>{_e(s['examples_count'])}</td>"
            "</tr>"
        )

    # Tools rows
    tool_rows = []
    for tname in sorted(tools):
        is_write = tname in write_tools
        mode_badge = _badge("WRITE", "write") if is_write else _badge("READ-ONLY", "read")
        g_skills = sorted(skills_by_tool.get(tname, []))
        g_agents = sorted(agents_by_tool.get(tname, []))
        tool_rows.append(
            "<tr>"
            f'<td><span class="mono"><strong>{_e(tname)}</strong></span></td>'
            f"<td>{mode_badge}</td>"
            f'<td>{", ".join(_e(x) for x in g_skills) if g_skills else "<span class=\"muted\">none</span>"}</td>'
            f'<td>{", ".join(_e(x) for x in g_agents) if g_agents else "<span class=\"muted\">none</span>"}</td>'
            "</tr>"
        )

    # Stages rows
    stage_rows = []
    for st in stages:
        st_name = st["name"]
        st_enabled = st.get("enabled") is True
        st_badge = _badge("enabled", "ok") if st_enabled else _badge("disabled", "off")
        dep_agents = sorted(agents_by_stage.get(st_name, []))
        stage_rows.append(
            "<tr>"
            f"<td><strong>{_e(st_name)}</strong></td>"
            f"<td>{st_badge}</td>"
            f'<td><span class="mono">{_e(st.get("skill") or "-")}</span></td>'
            f'<td>{", ".join(_e(x) for x in dep_agents) if dep_agents else "<span class=\"muted\">none</span>"}</td>'
            "</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Platform-all-the-things Agent Inventory</title>
<style>
  :root {{
    --bg: #f6f8fa;
    --surface: #ffffff;
    --border: #d0d7de;
    --text: #1f2328;
    --muted: #59636e;
    --accent: #0969da;
    --ok-bg: #dafbe1;
    --ok-fg: #116329;
    --warn-bg: #fff8c5;
    --warn-fg: #7d4e00;
    --off-bg: #eff1f3;
    --off-fg: #59636e;
    --write-bg: #ffebe9;
    --write-fg: #a40e26;
    --write-border: #ff8182;
    --read-bg: #ddf4ff;
    --read-fg: #0550ae;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  .page {{
    max-width: 1280px;
    margin: 0 auto;
    padding: 24px 20px 48px;
  }}
  header {{
    border-bottom: 1px solid var(--border);
    padding-bottom: 16px;
    margin-bottom: 20px;
  }}
  header h1 {{
    margin: 0 0 4px;
    font-size: 1.6rem;
    letter-spacing: -0.01em;
  }}
  header p {{
    margin: 0;
    color: var(--muted);
    font-size: 0.95rem;
  }}
  .kpis {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px;
    margin-bottom: 24px;
  }}
  .kpi {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 14px 16px;
  }}
  .kpi .label {{
    font-size: 0.78rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
  }}
  .kpi .value {{
    font-size: 1.75rem;
    font-weight: 700;
    margin: 4px 0 2px;
  }}
  .kpi .detail {{
    font-size: 0.82rem;
    color: var(--muted);
  }}
  section {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 20px;
    overflow: hidden;
  }}
  section h2 {{
    margin: 0;
    padding: 12px 16px;
    font-size: 1.05rem;
    border-bottom: 1px solid var(--border);
    background: #fcfdff;
  }}
  .section-note {{
    margin: 0;
    padding: 10px 16px;
    font-size: 0.86rem;
    color: var(--muted);
    border-bottom: 1px solid var(--border);
    background: #f9fafb;
  }}
  .table-wrap {{
    overflow-x: auto;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.88rem;
  }}
  th, td {{
    text-align: left;
    vertical-align: top;
    padding: 10px 12px;
    border-bottom: 1px solid #eaeef2;
  }}
  th {{
    font-weight: 600;
    font-size: 0.78rem;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    color: var(--muted);
    background: #f6f8fa;
    white-space: nowrap;
  }}
  tr:last-child td {{ border-bottom: none; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 600;
    letter-spacing: 0.02em;
  }}
  .badge-ok {{ background: var(--ok-bg); color: var(--ok-fg); }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .badge-off {{ background: var(--off-bg); color: var(--off-fg); }}
  .badge-write {{ background: var(--write-bg); color: var(--write-fg); }}
  .badge-read {{ background: var(--read-bg); color: var(--read-fg); }}
  .chip {{
    display: inline-block;
    margin: 1px 2px 1px 0;
    padding: 2px 6px;
    border-radius: 4px;
    background: #eff1f3;
    border: 1px solid #d8dee4;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.76rem;
    white-space: nowrap;
  }}
  .chip-write {{
    background: var(--write-bg);
    color: var(--write-fg);
    border-color: var(--write-border);
    font-weight: 600;
  }}
  .mono {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.82rem;
  }}
  .muted {{ color: var(--muted); }}
  .small {{ font-size: 0.8rem; }}
  .desc {{ margin-top: 4px; max-width: 280px; color: var(--muted); }}
  footer {{
    margin-top: 24px;
    font-size: 0.82rem;
    color: var(--muted);
    text-align: center;
  }}
</style>
</head>
<body>
<div class="page">
  <header>
    <h1>Agent Inventory</h1>
    <p>Generated from <code>release-platform-registry</code> (agents, skills, tools, grants, owners, status, and ERP write access). Anything running without an <code>agents/&lt;name&gt;/agent.yaml</code> file is outside the inventory.</p>
  </header>

  <div class="kpis">
    <div class="kpi">
      <div class="label">Agents</div>
      <div class="value">{len(agent_list)}</div>
      <div class="detail">{active_agents} active &middot; {degraded_agents} degraded &middot; {disabled_agents} disabled</div>
    </div>
    <div class="kpi">
      <div class="label">Skills</div>
      <div class="value">{len(skill_list)}</div>
      <div class="detail">{enabled_skills} enabled &middot; {disabled_skills} disabled</div>
    </div>
    <div class="kpi">
      <div class="label">Tools</div>
      <div class="value">{len(tools)}</div>
      <div class="detail">{len(read_tools)} read-only &middot; {len(write_tools)} write</div>
    </div>
    <div class="kpi">
      <div class="label">Agents With ERP Write Access</div>
      <div class="value">{len(writers)}</div>
      <div class="detail">Note-only writes; no hold-release tool exists</div>
    </div>
  </div>

  <section id="erp-writers">
    <h2>Who Can Write to ERP</h2>
    <p class="section-note">Only tools marked <code>writes: true</code> in <code>tools.yaml</code> can mutate ERP state. Every agent must keep <code>humanDecides: true</code>; no hold-release tool is allowed in the catalogue.</p>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Write Tool</th>
            <th>Agent</th>
            <th>Owner</th>
            <th>Status</th>
            <th>Skills Granting Tool</th>
            <th>Guardrails</th>
          </tr>
        </thead>
        <tbody>
          {"".join(writer_rows)}
        </tbody>
      </table>
    </div>
  </section>

  <section id="agents">
    <h2>Agents</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Agent</th>
            <th>Status</th>
            <th>Owner</th>
            <th>Stage(s)</th>
            <th>Model Route</th>
            <th>Skills</th>
            <th>Tool Grants</th>
            <th>Guardrails</th>
            <th>Handoff To</th>
          </tr>
        </thead>
        <tbody>
          {"".join(agent_rows)}
        </tbody>
      </table>
    </div>
  </section>

  <section id="skills">
    <h2>Skills</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Skill</th>
            <th>Stage</th>
            <th>Status</th>
            <th>Owner</th>
            <th>Model Route</th>
            <th>Tool Grants</th>
            <th>Context Steps</th>
            <th>Max Calls</th>
            <th>Human Approval</th>
            <th>Golden Cases</th>
          </tr>
        </thead>
        <tbody>
          {"".join(skill_rows)}
        </tbody>
      </table>
    </div>
  </section>

  <section id="tools">
    <h2>Tools &amp; Grants</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Tool</th>
            <th>Access</th>
            <th>Granted To Skills</th>
            <th>Granted To Agents</th>
          </tr>
        </thead>
        <tbody>
          {"".join(tool_rows)}
        </tbody>
      </table>
    </div>
  </section>

  <section id="stages">
    <h2>Stages</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Stage</th>
            <th>Status</th>
            <th>Skill</th>
            <th>Dependent Agents</th>
          </tr>
        </thead>
        <tbody>
          {"".join(stage_rows)}
        </tbody>
      </table>
    </div>
  </section>

  <footer>
    Source of truth: <code>release-platform-registry</code> (agent as code). Regenerate with <code>python3 scripts/gen-inventory-page.py .</code>.
  </footer>
</div>
</body>
</html>
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--out", default=None)
    ap.add_argument("--check", action="store_true", help="Fail if committed inventory page differs from generated output")
    args = ap.parse_args(argv)

    out_path = args.out or os.path.join(args.root, "inventory", "index.html")
    res = validate.validate_registry(args.root)
    if res["errors"]:
        for e in res["errors"]:
            print(f"FAIL {e}")
        print("gen-inventory-page: FAIL (registry invalid)")
        return 1

    rendered = render_html(res)

    if args.check:
        if not os.path.isfile(out_path):
            print(f"DRIFT missing inventory page: {out_path}")
            print("gen-inventory-page-check: FAIL")
            return 1
        with open(out_path, encoding="utf-8") as fh:
            existing = fh.read()
        if existing != rendered:
            print(f"DRIFT content differs: {out_path}")
            diff = difflib.unified_diff(
                existing.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile="committed/inventory/index.html",
                tofile="generated/inventory/index.html",
            )
            sys.stdout.writelines(diff)
            print("gen-inventory-page-check: FAIL")
            return 1
        print("gen-inventory-page-check: ok")
        return 0

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(rendered)
    print(f"wrote {out_path}")
    print("gen-inventory-page: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
