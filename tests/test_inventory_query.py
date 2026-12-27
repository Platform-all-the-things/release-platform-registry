import importlib.util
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

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "impact")


def load_module(name, filename):
    path = os.path.join(SCRIPTS, filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


iq = load_module("inventory_query", "inventory-query.py")
rie = load_module("run_impact_evals", "run-impact-evals.py")


def serve_expected(expected_by_hold):
    called = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            hold_id = self.path.split("/")[3]
            called.append(hold_id)
            body = {"recommendation": expected_by_hold.get(hold_id, "escalate")}
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode("utf-8"))

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, called


def copy_registry_with_agents(test_case):
    d = tempfile.mkdtemp(prefix="reg-impact-")
    test_case.addCleanup(shutil.rmtree, d, True)
    for name in ("tools.yaml", "stages.yaml"):
        shutil.copy(os.path.join(ROOT, name), os.path.join(d, name))
    for stage in ("credit", "pricing"):
        shutil.copytree(os.path.join(ROOT, "skills", stage), os.path.join(d, "skills", stage))
    shutil.copytree(os.path.join(FIXTURES, "agents"), os.path.join(d, "agents"))
    return d


def load_seed_expectations():
    exp = {}
    for stage in ("credit", "pricing"):
        with open(os.path.join(ROOT, "skills", stage, "examples.yaml"), encoding="utf-8") as fh:
            for c in yaml.safe_load(fh)["cases"]:
                exp[c["hold"]] = c["expect"]
    return exp


class TestInventoryQuery(unittest.TestCase):
    def test_who_can_write_on_repo_root(self):
        inv = iq.load_inventory(ROOT)
        res = iq.query_who_can_write(inv)
        self.assertEqual(res["write_tools"], ["add_hold_note"])
        skill_names = [s["name"] for s in res["skills"]]
        self.assertTrue({"collections-dunning", "hold-desk-credit", "hold-desk-pricing"}.issubset(skill_names))
        agent_names = [a["name"] for a in res["agents"]]
        self.assertTrue({"collections-agent", "hold-desk-agent"}.issubset(agent_names))
        text = iq.format_text(res)
        self.assertIn("add_hold_note", text)
        self.assertIn("hold-desk-credit", text)
        self.assertIn("hold-desk-pricing", text)
        self.assertIn("hold-desk-agent", text)
        self.assertIn("collections-dunning", text)
        self.assertIn("collections-agent", text)

    def test_who_can_write_with_agents_fixture(self):
        d = copy_registry_with_agents(self)
        res = iq.query_who_can_write(iq.load_inventory(d))
        agent_names = [a["name"] for a in res["agents"]]
        # disabled-credit-agent has no write tool, so it must not appear here.
        self.assertEqual(agent_names, ["hold-desk-agent", "pricing-only-agent"])

    def test_who_uses_credit_tool(self):
        d = copy_registry_with_agents(self)
        res = iq.query_who_uses(iq.load_inventory(d), "get_customer_credit")
        self.assertTrue(res["in_catalogue"])
        self.assertFalse(res["writes"])
        self.assertEqual([s["name"] for s in res["skills"]], ["hold-desk-credit"])
        self.assertEqual([a["name"] for a in res["agents"]], ["disabled-credit-agent", "hold-desk-agent"])

    def test_who_uses_unknown_tool(self):
        res = iq.query_who_uses(iq.load_inventory(ROOT), "nonexistent_tool")
        self.assertFalse(res["in_catalogue"])
        self.assertEqual(res["skills"], [])
        self.assertEqual(res["agents"], [])

    def test_impact_includes_disabled_skills_and_agents(self):
        d = copy_registry_with_agents(self)
        stages_path = os.path.join(d, "stages.yaml")
        with open(stages_path, encoding="utf-8") as fh:
            stages_text = fh.read()
        with open(stages_path, "w", encoding="utf-8") as fh:
            fh.write(stages_text.replace("name: credit, enabled: true", "name: credit, enabled: false"))

        res = iq.query_impact(iq.load_inventory(d), ["get_customer_credit"])
        self.assertEqual(res["summary"]["affected_skills_total"], 1)
        self.assertEqual(res["summary"]["affected_skills_enabled"], 0)
        self.assertEqual(res["summary"]["affected_skills_disabled"], 1)
        self.assertEqual(res["affected_skills"][0]["name"], "hold-desk-credit")
        self.assertFalse(res["affected_skills"][0]["enabled"])
        self.assertEqual(res["summary"]["golden_cases_total"], 5)
        self.assertEqual(res["summary"]["golden_cases_runnable"], 0)

        by_agent = {a["name"]: a for a in res["affected_agents"]}
        self.assertEqual(set(by_agent), {"hold-desk-agent", "disabled-credit-agent"})
        # hold-desk-agent has stage: credit, so disabling credit makes it disabled.
        self.assertEqual(by_agent["hold-desk-agent"]["status"], "disabled")
        self.assertEqual(by_agent["disabled-credit-agent"]["status"], "disabled")

        # Also check degraded status when agent has stage: pricing (enabled) but depends on disabled credit skill.
        pricing_agent_path = os.path.join(d, "agents", "pricing-only-agent", "agent.yaml")
        with open(pricing_agent_path, encoding="utf-8") as fh:
            agent_doc = yaml.safe_load(fh)
        agent_doc["skills"].append({"name": "hold-desk-credit", "version": "0.x"})
        with open(pricing_agent_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(agent_doc, fh)

        res2 = iq.query_impact(iq.load_inventory(d), ["get_customer_credit"])
        by_agent2 = {a["name"]: a for a in res2["affected_agents"]}
        self.assertEqual(by_agent2["pricing-only-agent"]["status"], "degraded")

    def test_impact_get_order_covers_both_skills_and_all_cases(self):
        d = copy_registry_with_agents(self)
        res = iq.query_impact(iq.load_inventory(d), ["get_order"])
        self.assertEqual([s["name"] for s in res["affected_skills"]], ["hold-desk-credit", "hold-desk-pricing"])
        self.assertEqual(res["summary"]["affected_agents_total"], 3)
        self.assertEqual(res["summary"]["golden_cases_total"], 8)
        self.assertEqual(res["summary"]["golden_cases_runnable"], 8)

    def test_cli_json_and_text_modes(self):
        d = copy_registry_with_agents(self)
        proc = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "inventory-query.py"), "--root", d, "--json", "impact", "get_customer_credit"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["command"], "impact")
        self.assertEqual(data["summary"]["golden_cases_total"], 5)

        proc_txt = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "inventory-query.py"), "who-uses", "add_hold_note", "--root", d],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Tool: add_hold_note (in catalogue, writes=true)", proc_txt.stdout)
        self.assertIn("hold-desk-agent", proc_txt.stdout)


class TestRunImpactEvals(unittest.TestCase):
    def test_diff_tools_detects_schema_add_remove_and_ignores_comments(self):
        base = {"tools": [{"name": "a", "writes": False}, {"name": "b", "writes": False}]}
        same = {"tools": [{"name": "a", "writes": False}, {"name": "b", "writes": False}]}
        changed = {
            "tools": [
                {"name": "a", "writes": False, "schemaVersion": "2"},
                {"name": "c", "writes": True},
            ]
        }
        self.assertEqual(rie.diff_tools_data(base, same), [])
        self.assertEqual(rie.diff_tools_data(base, changed), ["a", "b", "c"])

        with open(os.path.join(ROOT, "tools.yaml"), encoding="utf-8") as fh:
            orig = yaml.safe_load(fh)
        with open(os.path.join(FIXTURES, "tools-changed-credit.yaml"), encoding="utf-8") as fh:
            mut = yaml.safe_load(fh)
        self.assertEqual(rie.diff_tools_data(orig, mut), ["get_customer_credit"])

    def test_positive_scoped_run_executes_only_affected_skill(self):
        d = copy_registry_with_agents(self)
        srv, called = serve_expected(load_seed_expectations())
        self.addCleanup(srv.shutdown)

        report = rie.run_impact_evals(d, ["get_customer_credit"], f"http://127.0.0.1:{srv.server_port}")
        self.assertTrue(report["ok"])
        self.assertEqual(report["executed_skills"], ["hold-desk-credit"])
        self.assertEqual(report["skipped_skills"], ["hold-desk-pricing"])
        self.assertEqual(report["failed_skills"], [])
        self.assertEqual(sorted(called), ["H-2001", "H-2002", "H-2003", "H-2004", "H-2005"])

    def test_deliberately_failing_fixture_fails_exact_affected_skill(self):
        d = copy_registry_with_agents(self)
        shutil.copy(os.path.join(FIXTURES, "failing-credit-examples.yaml"), os.path.join(d, "skills", "credit", "examples.yaml"))
        shutil.copy(os.path.join(FIXTURES, "failing-pricing-examples.yaml"), os.path.join(d, "skills", "pricing", "examples.yaml"))
        srv, called = serve_expected(load_seed_expectations())
        self.addCleanup(srv.shutdown)

        report = rie.run_impact_evals(d, ["get_customer_credit"], f"http://127.0.0.1:{srv.server_port}")
        self.assertFalse(report["ok"])
        self.assertEqual(report["executed_skills"], ["hold-desk-credit"])
        self.assertEqual(report["failed_skills"], ["hold-desk-credit"])
        self.assertEqual(report["skipped_skills"], ["hold-desk-pricing"])
        self.assertEqual(sorted(called), ["H-2001", "H-2002", "H-2003", "H-2004", "H-2005"])
        self.assertEqual(report["passed"], 4)
        self.assertEqual(report["total"], 5)

    def test_corrupted_unaffected_skill_does_not_fail_credit_impact(self):
        d = copy_registry_with_agents(self)
        shutil.copy(os.path.join(FIXTURES, "failing-pricing-examples.yaml"), os.path.join(d, "skills", "pricing", "examples.yaml"))
        srv, called = serve_expected(load_seed_expectations())
        self.addCleanup(srv.shutdown)

        report = rie.run_impact_evals(d, ["get_customer_credit"], f"http://127.0.0.1:{srv.server_port}")
        self.assertTrue(report["ok"])
        self.assertEqual(report["executed_skills"], ["hold-desk-credit"])
        self.assertEqual(report["passed"], 5)
        self.assertEqual(report["total"], 5)
        self.assertNotIn("H-3001", called)


if __name__ == "__main__":
    unittest.main()
