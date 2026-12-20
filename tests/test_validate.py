import os, shutil, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import validate  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")

class T(unittest.TestCase):
    def copy(self):
        d = tempfile.mkdtemp()
        for n in ["skills", "stages.yaml", "tools.yaml"]:
            s = os.path.join(ROOT, n)
            (shutil.copytree if os.path.isdir(s) else shutil.copy)(s, os.path.join(d, n))
        self.addCleanup(shutil.rmtree, d)
        return d

    def test_repo_is_valid(self):
        self.assertEqual(validate.validate(ROOT), [])

    def edit(self, d, rel, old, new):
        p = os.path.join(d, rel); t = open(p).read(); assert old in t
        open(p, "w").write(t.replace(old, new))

    def test_release_tool_is_refused(self):
        d = self.copy(); self.edit(d, "tools.yaml", "- { name: add_hold_note, writes: true }", "- { name: add_hold_note, writes: true }\n  - { name: release_hold, writes: true }")
        self.assertTrue(any("release tool" in e for e in validate.validate(d)))

    def test_ungranted_tool_in_prompt(self):
        d = self.copy(); self.edit(d, "skills/credit/skill.yaml", "    - list_customer_invoices\n", "")
        self.assertTrue(any("not granted" in e for e in validate.validate(d)))

    def test_context_tool_must_be_granted(self):
        d = self.copy(); self.edit(d, "skills/pricing/skill.yaml", "    - get_order\n    - add_hold_note\n", "    - add_hold_note\n")
        self.assertTrue(any("context tool get_order is not granted" in e for e in validate.validate(d)))

    def test_context_reference_must_exist(self):
        d = self.copy(); self.edit(d, "skills/credit/skill.yaml", '"$hold.customerId"', '"$nothing.customerId"')
        self.assertTrue(any("refers to nothing" in e for e in validate.validate(d)))

    def test_context_cannot_exceed_tool_call_budget(self):
        d = self.copy(); self.edit(d, "skills/pricing/skill.yaml", "maxToolCalls: 5", "maxToolCalls: 1")
        self.assertTrue(any("maxToolCalls" in e for e in validate.validate(d)))

    def test_human_approval_cannot_be_disabled(self):
        d = self.copy(); self.edit(d, "skills/credit/skill.yaml", "humanApprovalRequired: true", "humanApprovalRequired: false")
        self.assertTrue(any("humanApprovalRequired" in e for e in validate.validate(d)))

    def test_vendor_model_id_refused(self):
        d = self.copy(); self.edit(d, "skills/credit/skill.yaml", "route: default", "route: gpt-4o")
        self.assertTrue(any("route name" in e for e in validate.validate(d)))

    def test_enabled_stage_needs_skill(self):
        d = self.copy(); self.edit(d, "stages.yaml", "name: inventory, enabled: false", "name: inventory, enabled: true, skill: nope")
        self.assertTrue(any("inventory" in e for e in validate.validate(d)))

    def test_pricing_skill_cannot_use_credit_tools_without_grant(self):
        d = self.copy(); self.edit(d, "skills/pricing/prompt.md", "Call `get_order`", "Call `get_customer_credit`")
        self.assertTrue(any("not granted" in e for e in validate.validate(d)))

if __name__ == "__main__":
    unittest.main()
