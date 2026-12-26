import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import validate  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")


class T(unittest.TestCase):
    def copy(self):
        d = tempfile.mkdtemp()
        for n in ["agents", "schemas", "skills", "stages.yaml", "tools.yaml"]:
            s = os.path.join(ROOT, n)
            (shutil.copytree if os.path.isdir(s) else shutil.copy)(s, os.path.join(d, n))
        self.addCleanup(shutil.rmtree, d)
        return d

    def test_repo_is_valid(self):
        self.assertEqual(validate.validate(ROOT), [])

    def edit(self, d, rel, old, new):
        p = os.path.join(d, rel)
        with open(p, encoding="utf-8") as fh:
            t = fh.read()
        assert old in t
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(t.replace(old, new))

    def test_release_tool_is_refused(self):
        d = self.copy()
        self.edit(
            d,
            "tools.yaml",
            "- { name: add_hold_note, writes: true }",
            "- { name: add_hold_note, writes: true }\n  - { name: release_hold, writes: true }",
        )
        self.assertTrue(any("release tool" in e for e in validate.validate(d)))

    def test_ungranted_tool_in_prompt(self):
        d = self.copy()
        self.edit(d, "skills/credit/skill.yaml", "    - list_customer_invoices\n", "")
        self.assertTrue(any("not granted" in e for e in validate.validate(d)))

    def test_context_tool_must_be_granted(self):
        d = self.copy()
        self.edit(d, "skills/pricing/skill.yaml", "    - get_order\n    - add_hold_note\n", "    - add_hold_note\n")
        self.assertTrue(any("context tool get_order is not granted" in e for e in validate.validate(d)))

    def test_context_reference_must_exist(self):
        d = self.copy()
        self.edit(d, "skills/credit/skill.yaml", '"$hold.customerId"', '"$nothing.customerId"')
        self.assertTrue(any("refers to nothing" in e for e in validate.validate(d)))

    def test_context_cannot_exceed_tool_call_budget(self):
        d = self.copy()
        self.edit(d, "skills/pricing/skill.yaml", "maxToolCalls: 5", "maxToolCalls: 1")
        self.assertTrue(any("maxToolCalls" in e for e in validate.validate(d)))

    def test_human_approval_cannot_be_disabled(self):
        d = self.copy()
        self.edit(d, "skills/credit/skill.yaml", "humanApprovalRequired: true", "humanApprovalRequired: false")
        self.assertTrue(any("humanApprovalRequired" in e for e in validate.validate(d)))

    def test_vendor_model_id_refused(self):
        d = self.copy()
        self.edit(d, "skills/credit/skill.yaml", "route: default", "route: gpt-4o")
        self.assertTrue(any("route name" in e for e in validate.validate(d)))

    def test_enabled_stage_needs_skill(self):
        d = self.copy()
        self.edit(d, "stages.yaml", "name: inventory, enabled: false", "name: inventory, enabled: true, skill: nope")
        self.assertTrue(any("inventory" in e for e in validate.validate(d)))

    def test_pricing_skill_cannot_use_credit_tools_without_grant(self):
        d = self.copy()
        self.edit(d, "skills/pricing/prompt.md", "Call `get_order`", "Call `get_customer_credit`")
        self.assertTrue(any("not granted" in e for e in validate.validate(d)))

    # Agent-as-code negative and behavioral tests

    def test_agent_tool_outside_skills_grants(self):
        d = self.copy()
        # Drop hold-desk-credit so only hold-desk-pricing (get_hold, get_order, add_hold_note) remains,
        # while toolGrants still includes get_customer_credit and list_customer_invoices.
        self.edit(d, "agents/hold-desk-agent/agent.yaml", '  - { name: hold-desk-credit, version: "0.x" }\n', "")
        errs = validate.validate(d)
        self.assertTrue(any("toolGrant 'get_customer_credit' is outside its skills' tool grants" in e for e in errs), errs)

    def test_agent_unknown_skill(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "hold-desk-pricing", "hold-desk-unknown")
        errs = validate.validate(d)
        self.assertTrue(any("unknown skill 'hold-desk-unknown'" in e for e in errs), errs)

    def test_agent_missing_owner(self):
        d = self.copy()
        self.edit(
            d,
            "agents/hold-desk-agent/agent.yaml",
            'owner:\n  team: platform-foundation\n  contact: "@Platform-all-the-things/platform-foundation"\n',
            "",
        )
        errs = validate.validate(d)
        self.assertTrue(any("owner" in e and "missing required field" in e for e in errs), errs)

        d2 = self.copy()
        self.edit(d2, "agents/hold-desk-agent/agent.yaml", "team: platform-foundation", 'team: ""')
        errs2 = validate.validate(d2)
        self.assertTrue(any("owner.team" in e for e in errs2), errs2)

    def test_agent_duplicate_name(self):
        d = self.copy()
        shutil.copytree(
            os.path.join(d, "agents", "hold-desk-agent"),
            os.path.join(d, "agents", "hold-desk-agent-dup"),
        )
        errs = validate.validate(d)
        self.assertTrue(any("duplicate agent name 'hold-desk-agent'" in e for e in errs), errs)

    def test_agent_disabled_skill_reports_degraded_not_fail(self):
        d = self.copy()
        self.edit(
            d,
            "stages.yaml",
            "{ name: pricing, enabled: true, skill: hold-desk-pricing }",
            "{ name: pricing, enabled: false, skill: hold-desk-pricing }",
        )
        res = validate.validate_registry(d)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["agents"]["hold-desk-agent"]["status"], "degraded")
        self.assertIn("disabled skill: hold-desk-pricing", res["agents"]["hold-desk-agent"]["degraded_reasons"])
        self.assertTrue(any("degraded" in w for w in res["warnings"]), res["warnings"])

    def test_agent_write_tool_not_in_catalogue_write_list(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "    - add_hold_note\n", "    - add_hold_note\n    - get_hold\n")
        errs = validate.validate(d)
        self.assertTrue(any("writeTool 'get_hold' is not in the catalogue's write list" in e for e in errs), errs)

    def test_agent_undeclared_write_tool_in_grants(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "  writeTools:\n    - add_hold_note\n", "  writeTools: []\n")
        errs = validate.validate(d)
        self.assertTrue(any("write-capable toolGrant 'add_hold_note' must be listed in guardrails.writeTools" in e for e in errs), errs)

    def test_agent_human_decides_cannot_be_false(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "humanDecides: true", "humanDecides: false")
        errs = validate.validate(d)
        self.assertTrue(any("guardrails.humanDecides" in e for e in errs), errs)

    def test_agent_vendor_model_route_refused(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "modelRoute: default", "modelRoute: gpt-4o")
        errs = validate.validate(d)
        self.assertTrue(any("modelRoute" in e and "route name" in e for e in errs), errs)

    def test_agent_unknown_handoff_target(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "handoffTo: []", "handoffTo:\n  - ghost-agent")
        errs = validate.validate(d)
        self.assertTrue(any("handoffTo target 'ghost-agent' does not exist" in e for e in errs), errs)

    def test_agent_skill_version_range_mismatch(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", 'version: "0.x"', 'version: "2.x"')
        errs = validate.validate(d)
        self.assertTrue(any("does not match range '2.x'" in e for e in errs), errs)

    def test_agent_schema_rejects_unknown_field(self):
        d = self.copy()
        self.edit(d, "agents/hold-desk-agent/agent.yaml", "handoffTo: []\n", "handoffTo: []\nunexpectedKey: true\n")
        errs = validate.validate(d)
        self.assertTrue(any("unexpected field 'unexpectedKey'" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
