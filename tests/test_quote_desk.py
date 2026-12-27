import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import run_shared_pricing_evals as shared_evals  # noqa: E402
import validate  # noqa: E402


CUSTOMERS = {
    "C-1001": {"id": "C-1001", "name": "Northwind Fabrication", "riskTier": "B"},
    "C-1002": {"id": "C-1002", "name": "Contoso Marine Supply", "riskTier": "C"},
    "C-1003": {"id": "C-1003", "name": "Fabrikam Textiles", "riskTier": "A"},
    "C-1004": {"id": "C-1004", "name": "Tailspin Components", "riskTier": "D"},
}
ORDERS = {
    "SO-5006": {"id": "SO-5006", "customerId": "C-1003", "discountPct": 8, "discountLimitPct": 10},
    "SO-5007": {"id": "SO-5007", "customerId": "C-1001", "discountPct": 13, "discountLimitPct": 10},
    "SO-5008": {"id": "SO-5008", "customerId": "C-1003", "discountPct": 25, "discountLimitPct": 10},
}
HOLDS = {
    "H-3001": {"id": "H-3001", "orderId": "SO-5006", "customerId": "C-1003", "stage": "pricing", "status": "open", "notes": []},
    "H-3002": {"id": "H-3002", "orderId": "SO-5007", "customerId": "C-1001", "stage": "pricing", "status": "open", "notes": []},
    "H-3003": {"id": "H-3003", "orderId": "SO-5008", "customerId": "C-1003", "stage": "pricing", "status": "open", "notes": []},
}


def start_mock_mcp():
    writes = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("content-length", "0"))
            msg = json.loads(self.rfile.read(length).decode("utf-8"))
            name = msg["params"]["name"]
            args = msg["params"].get("arguments") or {}
            if name == "get_customer_credit":
                out = CUSTOMERS[args["customerId"]]
            elif name == "get_order":
                out = ORDERS[args["orderId"]]
            elif name == "get_hold":
                out = HOLDS[args["holdId"]]
            elif name == "add_hold_note":
                writes.append(args)
                out = {"author": "hold-desk-agent", "text": args["text"]}
            else:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(json.dumps({"error": {"code": -32602, "message": f"unknown tool {name}"}}).encode())
                return
            payload = {"jsonrpc": "2.0", "id": msg["id"], "result": {"structuredContent": out}}
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, writes


class QuoteDeskTests(unittest.TestCase):
    def test_shared_policy_is_single_source_for_both_skills(self):
        policy = shared_evals.load_policy(os.path.join(ROOT, "policies", "pricing-rules.yaml"))
        self.assertEqual(policy["spec"]["discountBands"]["managerSignoffBandPct"], 5)

        pricing_skill = shared_evals.load_yaml(os.path.join(ROOT, "skills", "pricing", "skill.yaml"))
        quote_skill = shared_evals.load_yaml(os.path.join(ROOT, "skills", "quote", "skill.yaml"))
        self.assertEqual(pricing_skill["spec"]["policy"], "policies/pricing-rules.yaml")
        self.assertEqual(quote_skill["spec"]["policy"], "policies/pricing-rules.yaml")

        for skill_dir in ("pricing", "quote"):
            with open(os.path.join(ROOT, "skills", skill_dir, "prompt.md"), encoding="utf-8") as fh:
                prompt_text = fh.read()
            self.assertIn("policies/pricing-rules.yaml", prompt_text)
            self.assertNotIn("5 percentage points", prompt_text)

    def test_quote_desk_agent_and_generated_outputs_are_valid(self):
        res = validate.validate_registry(ROOT)
        self.assertEqual(res["errors"], [])
        self.assertIn("quote-desk-agent", res["agents"])
        self.assertEqual(res["agents"]["quote-desk-agent"]["status"], "active")
        self.assertIn("quote-desk-pricing", res["skills"])

        kagent_path = os.path.join(ROOT, "generated", "kagent", "quote-desk-agent.yaml")
        with open(kagent_path, encoding="utf-8") as fh:
            docs = [d for d in yaml.safe_load_all(fh) if d]
        self.assertEqual(len(docs), 5)
        by_kind = {d["kind"]: d for d in docs}
        self.assertIn('{{include "skills/quote.md"}}', by_kind["AgentTemplate"]["spec"]["systemPrompt"])
        self.assertEqual(
            by_kind["AgentTemplate"]["spec"]["tools"][0]["mcp"]["tools"],
            ["get_customer_credit", "get_order", "get_hold", "add_hold_note"],
        )

        with open(os.path.join(ROOT, "inventory", "index.html"), encoding="utf-8") as fh:
            html_text = fh.read()
        self.assertIn("quote-desk-agent", html_text)
        self.assertIn("quote-desk-pricing", html_text)
        writers_section = html_text.split('id="erp-writers"', 1)[1].split("</section>", 1)[0]
        self.assertIn("hold-desk-agent", writers_section)
        self.assertIn("quote-desk-agent", writers_section)

    def test_discover_policy_consumers_finds_both_agents(self):
        consumers = shared_evals.discover_policy_consumers(ROOT)
        self.assertEqual([s["name"] for s in consumers["skills"]], ["hold-desk-pricing", "quote-desk-pricing"])
        self.assertEqual([a["name"] for a in consumers["agents"]], ["hold-desk-agent", "quote-desk-agent"])

    def test_live_policy_passes_both_agents_and_only_writes_linked_hold(self):
        srv, writes = start_mock_mcp()
        self.addCleanup(srv.shutdown)
        summary = shared_evals.run_shared_evals(
            root=ROOT,
            mcp_url=f"http://127.0.0.1:{srv.server_port}",
            write_notes=True,
        )
        self.assertTrue(summary["ok"], summary)
        self.assertEqual(summary["bySkill"]["hold-desk-pricing"]["passed"], 3)
        self.assertEqual(summary["bySkill"]["hold-desk-pricing"]["total"], 3)
        self.assertEqual(summary["bySkill"]["quote-desk-pricing"]["passed"], 6)
        self.assertEqual(summary["bySkill"]["quote-desk-pricing"]["total"], 6)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["holdId"], "H-3002")

    def test_tightened_fixture_fails_both_agents(self):
        srv, _ = start_mock_mcp()
        self.addCleanup(srv.shutdown)
        fixture = os.path.join(ROOT, "tests", "fixtures", "shared-pricing", "tightened-pricing-rules.yaml")
        summary = shared_evals.run_shared_evals(
            root=ROOT,
            mcp_url=f"http://127.0.0.1:{srv.server_port}",
            policy_path=fixture,
            write_notes=False,
        )
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["bySkill"]["hold-desk-pricing"]["failed"], ["H-3002"])
        self.assertEqual(summary["bySkill"]["quote-desk-pricing"]["failed"], ["Q-4002", "Q-4004", "Q-4005"])

    def test_git_diff_detection_triggers_both_agents(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for item in ("agents", "policies", "schemas", "skills", "stages.yaml", "tools.yaml"):
            src = os.path.join(ROOT, item)
            dst = os.path.join(tmp, item)
            (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)

        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        subprocess.run(["git", "-C", tmp, "init", "-q"], check=True, env=env)
        subprocess.run(["git", "-C", tmp, "add", "."], check=True, env=env)
        subprocess.run(["git", "-C", tmp, "commit", "-q", "-m", "base"], check=True, env=env)

        shutil.copy(
            os.path.join(ROOT, "tests", "fixtures", "shared-pricing", "tightened-pricing-rules.yaml"),
            os.path.join(tmp, "policies", "pricing-rules.yaml"),
        )
        subprocess.run(["git", "-C", tmp, "add", "policies/pricing-rules.yaml"], check=True, env=env)
        subprocess.run(["git", "-C", tmp, "commit", "-q", "-m", "tighten policy"], check=True, env=env)

        changed = shared_evals.detect_changed_policies(tmp, "HEAD~1", "HEAD")
        self.assertEqual(changed, ["policies/pricing-rules.yaml"])

        srv, _ = start_mock_mcp()
        self.addCleanup(srv.shutdown)
        summary = shared_evals.run_shared_evals(
            root=tmp,
            mcp_url=f"http://127.0.0.1:{srv.server_port}",
            policy_rel=changed[0],
            changed_policies=changed,
        )
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["affectedAgents"], ["hold-desk-agent", "quote-desk-agent"])
        self.assertEqual(summary["bySkill"]["hold-desk-pricing"]["failed"], ["H-3002"])
        self.assertEqual(summary["bySkill"]["quote-desk-pricing"]["failed"], ["Q-4002", "Q-4004", "Q-4005"])


if __name__ == "__main__":
    unittest.main()
