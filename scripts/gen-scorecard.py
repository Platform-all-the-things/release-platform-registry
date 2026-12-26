#!/usr/bin/env python3
"""Generate the per-agent readiness scorecard (scorecard/index.html and scorecard/scorecard.json).

Four measures per agent: owner, golden tests passing, model cost per recommendation, and how often
people accept the agent's advice. Missing data is shown as "no data": nothing is estimated or invented.

Inputs (all optional):
  --evals FILE          JSON written by `run_evals.py --json FILE` (golden-case results)
  --metrics FILE        Prometheus text scraped from a Hold Desk backend /metrics
  --metrics-agent NAME  the agent the metrics belong to (the backend does not label metrics by agent)

Usage:
  gen-scorecard.py [root] [--out-dir scorecard] [--check] [--evals F] [--metrics F --metrics-agent NAME]
"""
import argparse
import html
import json
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate  # noqa: E402

DEFAULTS = {"testsPass": 1.0, "minDecisions": 20, "minAcceptance": 0.7, "maxCostPerRecommendationUsd": None}
NO_DATA = "no data"


def load_thresholds(root):
    path = os.path.join(root, "scorecard.yaml")
    t = dict(DEFAULTS)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            t.update(yaml.safe_load(fh) or {})
    return t


def parse_metrics(text):
    """Return {metric_name: [(labels_dict, value), ...]} from Prometheus text format."""
    out = {}
    line_re = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+(\S+)\s*$')
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = line_re.match(line)
        if not m:
            continue
        labels = dict(re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', m.group(2) or ""))
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        out.setdefault(m.group(1), []).append((labels, value))
    return out


def _sum(metrics, name, **want):
    return sum(v for labels, v in metrics.get(name, []) if all(labels.get(k) == w for k, w in want.items()))


def measure_owner(agent):
    o = agent["owner"]
    ok = bool(o.get("team")) and bool(o.get("contact"))
    return {"status": "pass" if ok else "fail", "team": o.get("team", ""), "contact": o.get("contact", "")}


def measure_tests(agent, evals, t):
    names = {s["name"] for s in agent["skills"]}
    rows = [r for r in (evals or []) if r.get("skill") in names]
    if not rows:
        return {"status": "nodata", "passed": None, "total": None, "rate": None}
    passed = sum(1 for r in rows if r.get("pass"))
    rate = passed / len(rows)
    return {"status": "pass" if rate >= t["testsPass"] else "fail", "passed": passed, "total": len(rows), "rate": rate}


def measure_cost(metrics, t):
    if metrics is None:
        return {"status": "nodata", "reason": NO_DATA, "perRecommendationUsd": None, "calls": None}
    calls = _sum(metrics, "holddesk_model_calls_total")
    cost = _sum(metrics, "holddesk_model_cost_usd_total")
    if calls <= 0:
        return {"status": "nodata", "reason": NO_DATA, "perRecommendationUsd": None, "calls": 0}
    if cost <= 0:
        return {"status": "nodata", "reason": "price not configured", "perRecommendationUsd": None, "calls": int(calls)}
    per = cost / calls
    limit = t.get("maxCostPerRecommendationUsd")
    status = "pass" if limit is None or per <= limit else "fail"
    return {"status": status, "reason": "", "perRecommendationUsd": per, "calls": int(calls)}


def measure_acceptance(metrics, t):
    if metrics is None:
        return {"status": "nodata", "reason": NO_DATA, "rate": None, "decisions": None}
    agreed = _sum(metrics, "holddesk_agent_decisions_total", recommendation="release", decision="approved")
    agreed += _sum(metrics, "holddesk_agent_decisions_total", recommendation="keep_hold", decision="rejected")
    total = _sum(metrics, "holddesk_agent_decisions_total")   # expired decisions are never recorded here
    if total < t["minDecisions"]:
        return {"status": "nodata", "reason": f"not enough decisions yet ({int(total)} of {t['minDecisions']})", "rate": None, "decisions": int(total)}
    rate = agreed / total
    return {"status": "pass" if rate >= t["minAcceptance"] else "fail", "reason": "", "rate": rate, "decisions": int(total)}


def build(root, evals=None, metrics=None, metrics_agent=None):
    res = validate.validate_registry(root)
    if res["errors"]:
        return None, res["errors"]
    t = load_thresholds(root)
    cards = []
    for name in sorted(res["agents"]):
        a = res["agents"][name]
        m = metrics if (metrics is not None and name == metrics_agent) else None
        meas = {
            "owner": measure_owner(a),
            "tests": measure_tests(a, evals, t),
            "cost": measure_cost(m, t),
            "acceptance": measure_acceptance(m, t),
        }
        states = [v["status"] for v in meas.values()]
        if a["status"] == "disabled":
            verdict = "disabled"
        elif "fail" in states:
            verdict = "not ready"
        elif "nodata" in states or a["status"] == "degraded":
            verdict = "unproven"
        else:
            verdict = "ready"
        cards.append({"name": name, "version": a["version"], "agentStatus": a["status"], "verdict": verdict, "measures": meas})
    return {"thresholds": {k: v for k, v in t.items() if v is not None}, "agents": cards}, []


def _e(v):
    return html.escape(str(v), quote=True)


def _cell(kind, m):
    if kind == "owner":
        if m["status"] == "fail":
            return '<span class="badge badge-bad">missing</span>'
        return f'{_e(m["team"])}<div class="muted small">{_e(m["contact"])}</div>'
    if kind == "tests":
        if m["status"] == "nodata":
            return '<span class="muted">no data</span>'
        cls = "ok" if m["status"] == "pass" else "bad"
        return f'<span class="badge badge-{cls}">{m["passed"]} / {m["total"]}</span>'
    if kind == "cost":
        if m["perRecommendationUsd"] is None:
            return f'<span class="muted">{_e(m["reason"])}</span>'
        cls = "ok" if m["status"] == "pass" else "bad"
        return f'<span class="badge badge-{cls}">${m["perRecommendationUsd"]:.4f}</span><div class="muted small">{m["calls"]} model calls</div>'
    if m["rate"] is None:
        return f'<span class="muted">{_e(m["reason"])}</span>'
    cls = "ok" if m["status"] == "pass" else "bad"
    return f'<span class="badge badge-{cls}">{m["rate"] * 100:.0f}%</span><div class="muted small">of {m["decisions"]} decisions</div>'


CSS = """
:root{--bg:#f6f8fa;--surface:#fff;--border:#d0d7de;--text:#1f2328;--muted:#59636e;--ok-bg:#dafbe1;--ok-fg:#116329;--warn-bg:#fff8c5;--warn-fg:#7d4e00;--bad-bg:#ffebe9;--bad-fg:#a40e26;--off-bg:#eff1f3}
*{box-sizing:border-box}body{margin:0;font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--text);line-height:1.45}
.page{max-width:1100px;margin:0 auto;padding:24px 20px 48px}header{border-bottom:1px solid var(--border);padding-bottom:16px;margin-bottom:20px}
h1{margin:0 0 4px;font-size:1.6rem}header p{margin:0;color:var(--muted);font-size:.95rem}
section{background:var(--surface);border:1px solid var(--border);border-radius:8px;margin-bottom:20px;overflow:hidden}
section h2{margin:0;padding:12px 16px;font-size:1.05rem;border-bottom:1px solid var(--border)}
.note{margin:0;padding:10px 16px;font-size:.86rem;color:var(--muted);border-bottom:1px solid var(--border);background:#f9fafb}
.wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:.88rem}
th,td{text-align:left;vertical-align:top;padding:10px 12px;border-bottom:1px solid #eaeef2}
th{font-weight:600;font-size:.78rem;text-transform:uppercase;color:var(--muted);background:#f6f8fa;white-space:nowrap}tr:last-child td{border-bottom:none}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.75rem;font-weight:600}
.badge-ok{background:var(--ok-bg);color:var(--ok-fg)}.badge-warn{background:var(--warn-bg);color:var(--warn-fg)}.badge-bad{background:var(--bad-bg);color:var(--bad-fg)}.badge-off{background:var(--off-bg);color:var(--muted)}
.muted{color:var(--muted)}.small{font-size:.8rem}
"""

VERDICT_CLS = {"ready": "ok", "unproven": "warn", "not ready": "bad", "disabled": "off"}


def render_html(card_set):
    t = card_set["thresholds"]
    rows = []
    for c in card_set["agents"]:
        m = c["measures"]
        rows.append(
            "<tr>"
            f'<td><strong>{_e(c["name"])}</strong><div class="muted small">v{_e(c["version"])} &middot; {_e(c["agentStatus"])}</div></td>'
            f'<td><span class="badge badge-{VERDICT_CLS[c["verdict"]]}">{_e(c["verdict"])}</span></td>'
            f'<td>{_cell("owner", m["owner"])}</td><td>{_cell("tests", m["tests"])}</td>'
            f'<td>{_cell("cost", m["cost"])}</td><td>{_cell("acceptance", m["acceptance"])}</td>'
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="6" class="muted">No agents declared.</td></tr>')
    limit = f", cost at most ${t['maxCostPerRecommendationUsd']} per recommendation" if "maxCostPerRecommendationUsd" in t else ""
    rule = (f"Ready needs: owner present, golden tests at {t['testsPass'] * 100:.0f}%, a known cost, and at least "
            f"{t['minDecisions']} decisions with {t['minAcceptance'] * 100:.0f}% agreeing with the agent{limit}.")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Platform-all-the-things Agent Readiness Scorecard</title>
<style>{CSS}</style>
</head>
<body>
<div class="page">
  <header>
    <h1>Agent readiness scorecard</h1>
    <p>One row per agent in <code>release-platform-registry</code>. Missing data is shown as "no data", never estimated.</p>
  </header>
  <section>
    <h2>Agents</h2>
    <p class="note">{_e(rule)} Verdicts: ready, not ready (a measure fails), unproven (a measure has no data yet).</p>
    <div class="wrap"><table>
      <thead><tr><th>Agent</th><th>Verdict</th><th>Owner</th><th>Golden tests</th><th>Cost / recommendation</th><th>Advice accepted</th></tr></thead>
      <tbody>
{chr(10).join(rows)}
      </tbody>
    </table></div>
  </section>
</div>
</body>
</html>
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--check", action="store_true", help="Fail if the committed scorecard differs from generated output")
    ap.add_argument("--evals")
    ap.add_argument("--metrics")
    ap.add_argument("--metrics-agent")
    args = ap.parse_args(argv)

    if args.metrics and not args.metrics_agent:
        print("FAIL --metrics needs --metrics-agent (the backend does not label metrics by agent)")
        return 1
    evals = None
    if args.evals:
        with open(args.evals, encoding="utf-8") as fh:
            evals = json.load(fh)
    metrics = None
    if args.metrics:
        with open(args.metrics, encoding="utf-8") as fh:
            metrics = parse_metrics(fh.read())

    card_set, errs = build(args.root, evals, metrics, args.metrics_agent)
    if errs:
        for e in errs:
            print(f"FAIL {e}")
        print("gen-scorecard: FAIL (registry invalid)")
        return 1

    out_dir = args.out_dir or os.path.join(args.root, "scorecard")
    outputs = {
        os.path.join(out_dir, "index.html"): render_html(card_set),
        os.path.join(out_dir, "scorecard.json"): json.dumps(card_set, indent=2, sort_keys=True) + "\n",
    }
    if args.check:
        bad = False
        for path, text in outputs.items():
            existing = open(path, encoding="utf-8").read() if os.path.isfile(path) else None
            if existing != text:
                print(f"DRIFT {path}")
                bad = True
        print("gen-scorecard-check:", "FAIL" if bad else "ok")
        return 1 if bad else 0
    os.makedirs(out_dir, exist_ok=True)
    for path, text in outputs.items():
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
