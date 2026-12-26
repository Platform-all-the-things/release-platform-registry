import importlib.util
import os
import re
import shutil
import sys
import tempfile
import unittest
import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _load_script(name, filename):
    path = os.path.join(ROOT, "scripts", filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen_kagent = _load_script("gen_kagent", "gen-kagent.py")
gen_inventory = _load_script("gen_inventory_page", "gen-inventory-page.py")


class GeneratorTests(unittest.TestCase):
    def copy_repo(self):
        d = tempfile.mkdtemp()
        for n in ["agents", "schemas", "skills", "stages.yaml", "tools.yaml", "generated", "inventory"]:
            src = os.path.join(ROOT, n)
            dst = os.path.join(d, n)
            (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)
        self.addCleanup(shutil.rmtree, d)
        return d

    def test_kagent_check_passes_on_repo(self):
        self.assertEqual(gen_kagent.main([ROOT, "--check"]), 0)

    def test_kagent_manifest_matches_deployed_shape(self):
        manifest_path = os.path.join(ROOT, "generated", "kagent", "hold-desk-agent.yaml")
        with open(manifest_path, encoding="utf-8") as fh:
            docs = [d for d in yaml.safe_load_all(fh) if d]

        self.assertEqual(len(docs), 5)
        by_kind = {d["kind"]: d for d in docs}
        self.assertEqual(
            set(by_kind),
            {"ModelConfig", "RemoteMCPServer", "AgentTemplate", "Harness", "Agent"},
        )
        for doc in docs:
            self.assertEqual(doc["apiVersion"], "api.kagent.dev/v1alpha3")
            self.assertEqual(doc["metadata"]["namespace"], "release-hold-desk")

        self.assertEqual(by_kind["ModelConfig"]["metadata"]["name"], "hold-desk-model")
        self.assertEqual(by_kind["ModelConfig"]["spec"]["model"], "default")
        self.assertEqual(
            by_kind["RemoteMCPServer"]["spec"]["headersFrom"],
            [{"name": "x-agent-name", "value": "hold-desk-agent"}],
        )

        tmpl = by_kind["AgentTemplate"]
        self.assertEqual(tmpl["metadata"]["name"], "hold-desk-agent")
        self.assertIn('{{include "skills/credit.md"}}', tmpl["spec"]["systemPrompt"])
        self.assertIn('{{include "skills/pricing.md"}}', tmpl["spec"]["systemPrompt"])
        tools = tmpl["spec"]["tools"][0]["mcp"]["tools"]
        self.assertEqual(
            tools,
            ["get_hold", "get_customer_credit", "get_order", "list_customer_invoices", "add_hold_note"],
        )

        self.assertEqual(by_kind["Harness"]["metadata"]["name"], "hold-desk-harness")
        self.assertEqual(by_kind["Agent"]["spec"]["harnessRef"]["name"], "hold-desk-harness")
        self.assertEqual(by_kind["Agent"]["spec"]["template"]["ref"]["name"], "hold-desk-agent")

    def test_kagent_check_detects_drift(self):
        d = self.copy_repo()
        target = os.path.join(d, "generated", "kagent", "hold-desk-agent.yaml")
        with open(target, encoding="utf-8") as fh:
            text = fh.read()
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text.replace("model: default", "model: drifted"))
        self.assertEqual(gen_kagent.main([d, "--check"]), 1)

    def test_inventory_page_check_passes_on_repo(self):
        self.assertEqual(gen_inventory.main([ROOT, "--check"]), 0)

    def test_inventory_page_is_self_contained_and_complete(self):
        page_path = os.path.join(ROOT, "inventory", "index.html")
        with open(page_path, encoding="utf-8") as fh:
            html_text = fh.read()

        # Zero external assets
        self.assertIsNone(re.search(r"<link\b", html_text, re.I))
        self.assertIsNone(re.search(r"<script\b", html_text, re.I))
        self.assertIsNone(re.search(r"""(?:src|href)\s*=\s*["']https?://""", html_text, re.I))

        # Required sections and content
        for needle in [
            "Who Can Write to ERP",
            "hold-desk-agent",
            "hold-desk-credit",
            "hold-desk-pricing",
            "add_hold_note",
            "platform-foundation",
            "active",
        ]:
            self.assertIn(needle, html_text)

    def test_inventory_page_check_detects_drift(self):
        d = self.copy_repo()
        target = os.path.join(d, "inventory", "index.html")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("<!-- drifted -->\n")
        self.assertEqual(gen_inventory.main([d, "--check"]), 1)

    def test_inventory_page_shows_degraded_status_when_stage_disabled(self):
        d = self.copy_repo()
        stages_path = os.path.join(d, "stages.yaml")
        with open(stages_path, encoding="utf-8") as fh:
            text = fh.read()
        with open(stages_path, "w", encoding="utf-8") as fh:
            fh.write(
                text.replace(
                    "{ name: pricing, enabled: true, skill: hold-desk-pricing }",
                    "{ name: pricing, enabled: false, skill: hold-desk-pricing }",
                )
            )
        out = os.path.join(d, "inventory", "index.html")
        self.assertEqual(gen_inventory.main([d, "--out", out]), 0)
        with open(out, encoding="utf-8") as fh:
            html_text = fh.read()
        self.assertIn("badge-warn", html_text)
        self.assertIn("degraded", html_text)
        self.assertIn("disabled skill: hold-desk-pricing", html_text)


if __name__ == "__main__":
    unittest.main()
