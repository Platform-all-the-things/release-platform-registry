import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import validate  # noqa: E402


class O2COrchestratorTests(unittest.TestCase):
    def copy_repo(self):
        d = tempfile.mkdtemp()
        for n in ["agents", "schemas", "skills", "stages.yaml", "tools.yaml"]:
            s = os.path.join(ROOT, n)
            (shutil.copytree if os.path.isdir(s) else shutil.copy)(s, os.path.join(d, n))
        self.addCleanup(shutil.rmtree, d)
        return d

    def edit(self, d, rel, old, new):
        p = os.path.join(d, rel)
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(old, text)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new, 1))

    def test_orchestrator_declaration_is_valid_and_toolless(self):
        res = validate.validate_registry(ROOT)
        self.assertEqual(res["errors"], [])
        orch = res["agents"]["o2c-orchestrator"]
        self.assertEqual(orch["status"], "active")
        self.assertEqual(orch["owner"]["team"], "order-to-cash")
        self.assertEqual(orch["skills"], [])
        self.assertEqual(orch["toolGrants"], [])
        self.assertEqual(orch["guardrails"]["writeTools"], [])
        self.assertEqual(orch["guardrails"]["maxToolCallsPerRun"], 0)
        self.assertTrue(orch["guardrails"]["humanDecides"])
        self.assertEqual(orch["handoffTo"], ["hold-desk-agent"])

    def test_validator_refuses_empty_skills_without_handoff(self):
        d = self.copy_repo()
        self.edit(d, "agents/o2c-orchestrator/agent.yaml", "handoffTo:\n  - hold-desk-agent\n", "handoffTo: []\n")
        errs = validate.validate(d)
        self.assertTrue(any("at least one skill or at least one handoffTo target" in e for e in errs), errs)

    def test_validator_refuses_toolgrants_without_skills(self):
        d = self.copy_repo()
        self.edit(d, "agents/o2c-orchestrator/agent.yaml", "toolGrants: []\n", "toolGrants:\n  - get_order\n")
        errs = validate.validate(d)
        self.assertTrue(any("toolGrant 'get_order' is outside its skills' tool grants" in e for e in errs), errs)

    def test_validator_refuses_zero_max_calls_when_toolgrants_present(self):
        d = self.copy_repo()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "maxToolCallsPerRun: 8", "maxToolCallsPerRun: 0")
        errs = validate.validate(d)
        self.assertTrue(any("maxToolCallsPerRun must be >= 1" in e for e in errs), errs)

    def test_validator_marks_orchestrator_degraded_when_handoff_target_disabled(self):
        d = self.copy_repo()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "enabled: true", "enabled: false")
        res = validate.validate_registry(d)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["agents"]["o2c-orchestrator"]["status"], "degraded")
        self.assertIn("disabled handoff target: hold-desk-agent", res["agents"]["o2c-orchestrator"]["degraded_reasons"])

    def test_validator_refuses_self_or_unknown_handoff(self):
        d1 = self.copy_repo()
        self.edit(d1, "agents/o2c-orchestrator/agent.yaml", "  - hold-desk-agent\n", "  - o2c-orchestrator\n")
        self.assertTrue(any("cannot reference itself" in e for e in validate.validate(d1)))

        d2 = self.copy_repo()
        self.edit(d2, "agents/o2c-orchestrator/agent.yaml", "  - hold-desk-agent\n", "  - missing-agent\n")
        self.assertTrue(any("does not exist" in e for e in validate.validate(d2)))

    def test_generated_kagent_inventory_scorecard_and_who_can_write(self):
        kagent_path = os.path.join(ROOT, "generated", "kagent", "o2c-orchestrator.yaml")
        with open(kagent_path, encoding="utf-8") as fh:
            docs = [d for d in yaml.safe_load_all(fh) if d]
        kinds = [d["kind"] for d in docs]
        self.assertEqual(kinds, ["ModelConfig", "AgentTemplate", "Harness", "Agent"])
        tmpl = next(d for d in docs if d["kind"] == "AgentTemplate")
        self.assertEqual(tmpl["spec"]["tools"], [])
        self.assertNotIn("promptTemplate", tmpl["spec"])
        self.assertEqual(
            tmpl["metadata"]["annotations"]["platform-all-the-things.org/handoff-to"],
            "hold-desk-agent",
        )

        with open(os.path.join(ROOT, "inventory", "index.html"), encoding="utf-8") as fh:
            html_text = fh.read()
        self.assertIn("o2c-orchestrator", html_text)
        self.assertIn("orchestrator", html_text)
        writers_section = html_text.split('id="erp-writers"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("o2c-orchestrator", writers_section)

        with open(os.path.join(ROOT, "scorecard", "scorecard.json"), encoding="utf-8") as fh:
            sc = json.load(fh)
        by_name = {a["name"]: a for a in sc["agents"]}
        self.assertIn("o2c-orchestrator", by_name)
        self.assertEqual(by_name["o2c-orchestrator"]["verdict"], "unproven")

        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "inventory-query.py"), "--root", ROOT, "--json", "who-can-write"],
            capture_output=True,
            text=True,
            check=True,
        )
        wcw = json.loads(proc.stdout)
        self.assertNotIn("o2c-orchestrator", [a["name"] for a in wcw["agents"]])

    def test_demo_self_test_passes(self):
        if not shutil.which("node"):
            self.skipTest("node not installed")
        proc = subprocess.run(
            ["node", os.path.join(ROOT, "scripts", "demo-o2c-orchestrator.mjs"), "--self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("o2c-orchestrator-self-test: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
