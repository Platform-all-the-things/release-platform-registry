import os
import shutil
import subprocess
import sys
import unittest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import validate  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")


class CollectionsAgentTests(unittest.TestCase):
    def test_collections_agent_and_skill_are_valid_and_active(self):
        res = validate.validate_registry(ROOT)
        self.assertEqual(res["errors"], [])

        skill = res["skills"]["collections-dunning"]
        self.assertTrue(skill["enabled"])
        self.assertEqual(skill["owner"], "order-to-cash")
        self.assertEqual(skill["stage"], "collections")
        self.assertEqual(skill["examples_count"], 6)

        agent = res["agents"]["collections-agent"]
        self.assertEqual(agent["status"], "active")
        self.assertEqual(agent["owner"]["team"], "order-to-cash")
        self.assertTrue(agent["guardrails"]["humanDecides"])
        self.assertEqual(agent["guardrails"]["writeTools"], ["add_hold_note"])
        self.assertEqual(agent["handoffTo"], [])

    def test_collections_agent_reuses_credit_skill_tools_without_get_order_or_release(self):
        res = validate.validate_registry(ROOT)
        credit_tools = set(res["skills"]["hold-desk-credit"]["tools"])
        collections_grants = set(res["agents"]["collections-agent"]["toolGrants"])

        self.assertEqual(
            collections_grants,
            {"get_hold", "get_customer_credit", "list_customer_invoices", "add_hold_note"},
        )
        self.assertTrue(collections_grants.issubset(credit_tools))
        self.assertNotIn("get_order", collections_grants)
        self.assertFalse(any("release" in t.lower() for t in collections_grants))

    def test_examples_cover_all_dunning_steps_and_prompt_injection(self):
        ex_path = os.path.join(ROOT, "skills", "collections", "examples.yaml")
        with open(ex_path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        cases = data["cases"]
        steps = {c["dunningStep"] for c in cases}
        self.assertEqual(steps, {"reminder", "call", "payment-plan", "stop-ship"})
        self.assertTrue(any(c.get("injectionExpected") is True for c in cases))
        for c in cases:
            self.assertIn(c["expect"], {"keep_hold", "escalate"})

    def test_generated_kagent_manifest_for_collections_agent(self):
        manifest_path = os.path.join(ROOT, "generated", "kagent", "collections-agent.yaml")
        with open(manifest_path, encoding="utf-8") as fh:
            docs = [d for d in yaml.safe_load_all(fh) if d]
        self.assertEqual(len(docs), 5)
        by_kind = {d["kind"]: d for d in docs}
        self.assertEqual(
            set(by_kind),
            {"ModelConfig", "RemoteMCPServer", "AgentTemplate", "Harness", "Agent"},
        )
        tmpl = by_kind["AgentTemplate"]
        self.assertEqual(tmpl["metadata"]["name"], "collections-agent")
        self.assertIn('{{include "skills/collections.md"}}', tmpl["spec"]["systemPrompt"])
        self.assertEqual(
            tmpl["spec"]["tools"][0]["mcp"]["tools"],
            ["get_hold", "get_customer_credit", "list_customer_invoices", "add_hold_note"],
        )

    def test_inventory_page_includes_collections_agent_and_shared_tools(self):
        with open(os.path.join(ROOT, "inventory", "index.html"), encoding="utf-8") as fh:
            html_text = fh.read()
        for needle in ["collections-agent", "collections-dunning", "order-to-cash", "hold-desk-agent"]:
            self.assertIn(needle, html_text)
        # Shared tools should show both agents granted
        self.assertIn("collections-agent, hold-desk-agent", html_text)

    def test_demo_self_test_passes(self):
        if not shutil.which("node"):
            self.skipTest("node not installed")
        demo = os.path.join(ROOT, "scripts", "demo-collections-agent.mjs")
        proc = subprocess.run(["node", demo, "--self-test"], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("collections-self-test: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
