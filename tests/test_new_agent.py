import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)
import validate  # noqa: E402


def _load_script(name, filename):
    path = os.path.join(SCRIPTS, filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


new_agent = _load_script("new_agent", "new-agent.py")
gen_kagent = _load_script("gen_kagent", "gen-kagent.py")
gen_inventory = _load_script("gen_inventory_page", "gen-inventory-page.py")
gen_scorecard = _load_script("gen_scorecard", "gen-scorecard.py")
paved_timing = _load_script("paved_road_timing", "paved-road-timing.py")

VERIFIED_METRICS = {
    "traces_spanmetrics_calls_total",
    "traces_spanmetrics_latency_bucket",
    "holddesk_recommendations_total",
    "holddesk_agent_decisions_total",
    "holddesk_approval_wait_seconds_bucket",
    "holddesk_model_cost_usd_total",
    "holddesk_model_calls_total",
    "holddesk_model_tokens_total",
}
METRIC_TOKEN_RE = re.compile(r"\b(?:holddesk|traces_spanmetrics|litellm)_[a-z0-9_]+\b")


def _snapshot(root):
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for fname in sorted(filenames):
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, root)
            with open(full, "rb") as fh:
                snap[rel] = fh.read()
    return snap


class NewAgentTests(unittest.TestCase):
    def copy_repo(self):
        d = tempfile.mkdtemp()
        for item in [
            "agents",
            "schemas",
            "skills",
            "stages.yaml",
            "tools.yaml",
            "generated",
            "inventory",
            "templates",
            "dashboards",
            "scorecard.yaml",
            "scorecard",
        ]:
            src = os.path.join(ROOT, item)
            dst = os.path.join(d, item)
            (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, dst)
        self.addCleanup(shutil.rmtree, d)
        return d

    def _edit(self, root, rel, old, new):
        p = os.path.join(root, rel)
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(old, text)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new, 1))

    def _assert_dashboard_valid_and_real_metrics(self, path, expected_uid):
        with open(path, encoding="utf-8") as fh:
            dash = json.load(fh)
        self.assertEqual(dash["uid"], expected_uid)
        self.assertGreaterEqual(dash["schemaVersion"], 30)
        self.assertTrue(dash["panels"])
        found_metrics = set()
        for panel in dash["panels"]:
            pds = panel.get("datasource")
            if isinstance(pds, dict) and pds.get("uid"):
                self.assertIn(pds["uid"], {"prometheus", "loki", "tempo"})
            for target in panel.get("targets", []):
                tds = target.get("datasource")
                if isinstance(tds, dict) and tds.get("uid"):
                    self.assertIn(tds["uid"], {"prometheus", "loki", "tempo"})
                expr = target.get("expr", "")
                self.assertTrue(expr.strip())
                found_metrics.update(METRIC_TOKEN_RE.findall(expr))
        self.assertTrue(found_metrics, f"no metrics found in {path}")
        self.assertEqual(
            found_metrics - VERIFIED_METRICS,
            set(),
            f"unexpected/invented metrics in {path}: {sorted(found_metrics - VERIFIED_METRICS)}",
        )

    def test_generate_read_only_agent_is_valid_and_drift_free(self):
        d = self.copy_repo()
        res = new_agent.scaffold_agent(
            d,
            name="credit-watch-agent",
            stage="credit",
            owner_team="order-to-cash",
            contact="@otc-owners",
            template="read-only",
            started_at="2026-12-26T16:00:00Z",
        )
        self.assertFalse(res["idempotent_rerun"])
        self.assertEqual(validate.validate(d), [])
        self.assertEqual(gen_kagent.main([d, "--check"]), 0)
        self.assertEqual(gen_inventory.main([d, "--check"]), 0)
        self.assertEqual(gen_scorecard.main([d, "--check"]), 0)
        for sc_rel in ("scorecard/index.html", "scorecard/scorecard.json"):
            self.assertIn(sc_rel, res["files"])
            self.assertIn(sc_rel, res["changed"])
            self.assertIn(sc_rel, res["pr_body"])

        agent = validate.load(os.path.join(d, "agents", "credit-watch-agent", "agent.yaml"))
        self.assertEqual(agent["kind"], "Agent")
        self.assertEqual(agent["modelRoute"], "default")
        self.assertTrue(agent["guardrails"]["humanDecides"])
        self.assertEqual(agent["guardrails"]["maxToolCallsPerRun"], 8)
        self.assertEqual(agent["guardrails"]["writeTools"], [])
        self.assertNotIn("add_hold_note", agent["toolGrants"])

        with open(os.path.join(d, "skills", "credit-watch-agent", "prompt.md"), encoding="utf-8") as fh:
            prompt = fh.read()
        self.assertIn("TODO:", prompt)
        self.assertNotIn("add_hold_note", prompt)

        examples = validate.load(os.path.join(d, "skills", "credit-watch-agent", "examples.yaml"))
        self.assertEqual(examples["status"], "draft")
        self.assertGreaterEqual(len(examples["cases"]), 3)
        self.assertEqual(
            {c["scenario"] for c in examples["cases"]},
            {"happy", "missing_data", "over_limit_refusal"},
        )
        self.assertTrue(all(c["status"] == "draft" for c in examples["cases"]))

        dash_path = os.path.join(d, "dashboards", "agent-credit-watch-agent.json")
        self._assert_dashboard_valid_and_real_metrics(dash_path, "agent-credit-watch-agent")

        with open(os.path.join(d, "agents", "credit-watch-agent", ".paved-road.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(meta["startedAt"], "2026-12-26T16:00:00Z")

        self.assertIn("2026-12-26T16:00:00Z", res["pr_body"])
        self.assertIn("credit-watch-agent", res["pr_body"])
        self.assertIn("Time to governed", res["pr_body"])

    def test_generate_read_write_note_agent_only_grants_add_hold_note(self):
        d = self.copy_repo()
        # Plant an extra non-note write tool in tools.yaml to prove it is never auto-granted.
        self._edit(
            d,
            "tools.yaml",
            "- { name: add_hold_note, writes: true }",
            "- { name: add_hold_note, writes: true }\n  - { name: update_erp_flag, writes: true }",
        )
        from unittest import mock
        with mock.patch.object(validate, "ALLOWED_WRITE_TOOLS", {"add_hold_note", "update_erp_flag"}):
            new_agent.scaffold_agent(
                d,
                name="pricing-helper-agent",
                stage="pricing",
                owner_team="pricing-ops",
                contact="@pricing-owners",
                template="read-write-note",
            )
            self.assertEqual(validate.validate(d), [])
            self.assertEqual(gen_kagent.main([d, "--check"]), 0)
            self.assertEqual(gen_inventory.main([d, "--check"]), 0)
            self.assertEqual(gen_scorecard.main([d, "--check"]), 0)

        agent = validate.load(os.path.join(d, "agents", "pricing-helper-agent", "agent.yaml"))
        self.assertIn("add_hold_note", agent["toolGrants"])
        self.assertEqual(agent["guardrails"]["writeTools"], ["add_hold_note"])
        self.assertNotIn("update_erp_flag", agent["toolGrants"])

        dash_path = os.path.join(d, "dashboards", "agent-pricing-helper-agent.json")
        self._assert_dashboard_valid_and_real_metrics(dash_path, "agent-pricing-helper-agent")

    def test_disabled_stage_reports_degraded_without_error(self):
        d = self.copy_repo()
        res = new_agent.scaffold_agent(
            d,
            name="inventory-scout-agent",
            stage="inventory",
            owner_team="supply-chain",
            contact="@sc-owners",
            template="read-only",
        )
        val = validate.validate_registry(d)
        self.assertEqual(val["errors"], [])
        self.assertEqual(val["agents"]["inventory-scout-agent"]["status"], "degraded")
        self.assertTrue(any("degraded" in w for w in res["warnings"]))
        self.assertEqual(gen_kagent.main([d, "--check"]), 0)
        self.assertEqual(gen_inventory.main([d, "--check"]), 0)
        self.assertEqual(gen_scorecard.main([d, "--check"]), 0)

    def test_dry_run_leaves_repo_untouched(self):
        import io
        from contextlib import redirect_stdout

        d = self.copy_repo()
        before = _snapshot(d)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = new_agent.main([
                "--root", d,
                "--name", "dry-run-agent",
                "--stage", "credit",
                "--owner-team", "otc",
                "--contact", "@otc",
                "--template", "read-only",
                "--dry-run",
            ])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("plan scorecard/index.html", out)
        self.assertIn("plan scorecard/scorecard.json", out)
        self.assertIn("scorecard/index.html", out)
        self.assertIn("scorecard/scorecard.json", out)
        self.assertEqual(before, _snapshot(d))

    def test_idempotent_rerun_changes_nothing(self):
        d = self.copy_repo()
        first = new_agent.scaffold_agent(
            d,
            name="repeat-agent",
            stage="credit",
            owner_team="otc",
            contact="@otc",
            template="read-only",
            started_at="2026-12-26T16:01:00Z",
        )
        self.assertTrue(first["changed"])
        snap = _snapshot(d)

        second = new_agent.scaffold_agent(
            d,
            name="repeat-agent",
            stage="credit",
            owner_team="otc",
            contact="@otc",
            template="read-only",
            started_at="2026-12-26T16:59:00Z",
        )
        self.assertTrue(second["idempotent_rerun"])
        self.assertEqual(second["changed"], [])
        self.assertEqual(second["startedAt"], "2026-12-26T16:01:00Z")
        self.assertEqual(snap, _snapshot(d))

    def test_refuses_existing_names_and_invalid_names(self):
        d = self.copy_repo()
        # Existing agent without .paved-road.json
        with self.assertRaisesRegex(new_agent.ScaffoldError, "already exists"):
            new_agent.scaffold_agent(
                d, name="hold-desk-agent", stage="credit", owner_team="otc", contact="@otc", template="read-only"
            )
        # Existing skill directory collision
        with self.assertRaisesRegex(new_agent.ScaffoldError, "skill directory"):
            new_agent.scaffold_agent(
                d, name="credit", stage="credit", owner_team="otc", contact="@otc", template="read-only"
            )
        # Re-run scaffolded agent with different args
        new_agent.scaffold_agent(
            d, name="unique-agent", stage="credit", owner_team="otc", contact="@otc", template="read-only"
        )
        with self.assertRaisesRegex(new_agent.ScaffoldError, "different scaffold arguments"):
            new_agent.scaffold_agent(
                d, name="unique-agent", stage="pricing", owner_team="otc", contact="@otc", template="read-only"
            )
        # Invalid kebab names
        for bad in ("Bad_Name", "1bad", "has spaces"):
            with self.assertRaisesRegex(new_agent.ScaffoldError, "invalid agent name"):
                new_agent.scaffold_agent(
                    d, name=bad, stage="credit", owner_team="otc", contact="@otc", template="read-only"
                )

    def test_refuses_unknown_stage(self):
        d = self.copy_repo()
        with self.assertRaisesRegex(new_agent.ScaffoldError, "unknown stage"):
            new_agent.scaffold_agent(
                d, name="bad-stage-agent", stage="billing", owner_team="otc", contact="@otc", template="read-only"
            )

    def test_refuses_write_tools_outside_catalogue_or_template(self):
        d = self.copy_repo()
        # Unknown tool requested
        with self.assertRaisesRegex(new_agent.ScaffoldError, "not in tools.yaml"):
            new_agent.scaffold_agent(
                d,
                name="bad-tool-agent",
                stage="credit",
                owner_team="otc",
                contact="@otc",
                template="read-write-note",
                requested_tools=["get_hold", "delete_invoice"],
            )
        # Write tool requested on read-only template
        with self.assertRaisesRegex(new_agent.ScaffoldError, "not allowed by template 'read-only'"):
            new_agent.scaffold_agent(
                d,
                name="bad-ro-agent",
                stage="credit",
                owner_team="otc",
                contact="@otc",
                template="read-only",
                requested_tools=["get_hold", "add_hold_note"],
            )
        # Extra catalogue write tool requested on read-write-note template
        d2 = self.copy_repo()
        self._edit(
            d2,
            "tools.yaml",
            "- { name: add_hold_note, writes: true }",
            "- { name: add_hold_note, writes: true }\n  - { name: modify_credit_limit, writes: true }",
        )
        with self.assertRaisesRegex(new_agent.ScaffoldError, "not allowed by template 'read-write-note'"):
            new_agent.scaffold_agent(
                d2,
                name="bad-rw-agent",
                stage="credit",
                owner_team="otc",
                contact="@otc",
                template="read-write-note",
                requested_tools=["get_hold", "modify_credit_limit"],
            )
        # Missing add_hold_note in catalogue
        d3 = self.copy_repo()
        self._edit(d3, "tools.yaml", "  - { name: add_hold_note, writes: true }\n", "")
        with self.assertRaisesRegex(new_agent.ScaffoldError, "requires 'add_hold_note'"):
            new_agent.scaffold_agent(
                d3, name="no-note-agent", stage="credit", owner_team="otc", contact="@otc", template="read-write-note"
            )
        # Forbidden release tool in catalogue
        d4 = self.copy_repo()
        self._edit(
            d4,
            "tools.yaml",
            "- { name: add_hold_note, writes: true }",
            "- { name: add_hold_note, writes: true }\n  - { name: release_hold, writes: true }",
        )
        with self.assertRaisesRegex(new_agent.ScaffoldError, "forbidden release tool"):
            new_agent.scaffold_agent(
                d4, name="release-bad-agent", stage="credit", owner_team="otc", contact="@otc", template="read-only"
            )

    def test_negative_variants_on_scaffolded_output_caught_by_validator_and_drift(self):
        base_variants = [
            ("agents/neg-agent/agent.yaml", "humanDecides: true", "humanDecides: false", "humanDecides"),
            ("agents/neg-agent/agent.yaml", "modelRoute: default", "modelRoute: gpt-4o", "route name"),
            ("agents/neg-agent/agent.yaml", "team: otc", 'team: ""', "owner.team"),
            ("agents/neg-agent/agent.yaml", "writeTools: []", "writeTools:\n  - ghost_write", "not in tools.yaml"),
            ("skills/neg-agent/examples.yaml", "expect: release", "expect: auto_approve", "bad expect"),
        ]
        for rel, old, new, needle in base_variants:
            d = self.copy_repo()
            new_agent.scaffold_agent(
                d, name="neg-agent", stage="credit", owner_team="otc", contact="@otc", template="read-only"
            )
            self._edit(d, rel, old, new)
            errs = validate.validate(d)
            self.assertTrue(any(needle in e for e in errs), f"expected '{needle}' in {errs}")

        # Drift check catches tampered generated kagent manifest
        d = self.copy_repo()
        new_agent.scaffold_agent(
            d, name="neg-agent", stage="credit", owner_team="otc", contact="@otc", template="read-only"
        )
        self._edit(d, "generated/kagent/neg-agent.yaml", "model: default", "model: tampered")
        self.assertEqual(gen_kagent.main([d, "--check"]), 1)

    def test_committed_hold_desk_dashboard_is_valid_with_real_metrics(self):
        dash_path = os.path.join(ROOT, "dashboards", "agent-hold-desk-agent.json")
        self.assertTrue(os.path.isfile(dash_path))
        self._assert_dashboard_valid_and_real_metrics(dash_path, "agent-hold-desk-agent")

    def test_paved_road_timing_tracks_stages_and_governed_checks(self):
        d = self.copy_repo()
        new_agent.scaffold_agent(
            d,
            name="timed-agent",
            stage="credit",
            owner_team="otc",
            contact="@otc",
            template="read-only",
            started_at="2026-12-26T16:00:00Z",
        )
        timing = paved_timing.build_timing(
            d,
            validated_at="2026-12-26T16:02:30Z",
            merged_at="2026-12-26T16:05:00Z",
            pr_number="42",
            commit_sha="abc123",
            ref="feat/agent-timed-agent",
        )
        self.assertTrue(timing["registryValid"])
        self.assertEqual(timing["prNumber"], 42)
        a = timing["agents"]["timed-agent"]
        self.assertTrue(a["governed"])
        self.assertEqual(a["startedAt"], "2026-12-26T16:00:00Z")
        self.assertEqual(a["firstGreenCiAt"], "2026-12-26T16:02:30Z")
        self.assertEqual(a["mergedAt"], "2026-12-26T16:05:00Z")
        self.assertEqual(a["elapsedToFirstGreenSeconds"], 150.0)
        self.assertEqual(a["elapsedToMergeSeconds"], 300.0)
        self.assertTrue(a["stages"]["scaffolded"]["done"])
        self.assertTrue(a["stages"]["validated"]["done"])
        self.assertTrue(a["stages"]["tests_drafted"]["done"])
        self.assertFalse(a["stages"]["tests_reviewed"]["done"])
        self.assertFalse(a["stages"]["deployed"]["done"])

        # Marking examples reviewed flips tests_reviewed to True
        self._edit(d, "skills/timed-agent/examples.yaml", "status: draft\ncases:", "status: reviewed\ncases:")
        ex_path = os.path.join(d, "skills", "timed-agent", "examples.yaml")
        with open(ex_path, encoding="utf-8") as fh:
            text = fh.read()
        with open(ex_path, "w", encoding="utf-8") as fh:
            fh.write(text.replace("status: draft", "status: reviewed"))
        timing2 = paved_timing.build_timing(d, validated_at="2026-12-26T16:03:00Z")
        self.assertTrue(timing2["agents"]["timed-agent"]["stages"]["tests_reviewed"]["done"])

        # Removing dashboard makes governed False
        os.remove(os.path.join(d, "dashboards", "agent-timed-agent.json"))
        timing3 = paved_timing.build_timing(d, validated_at="2026-12-26T16:03:00Z")
        self.assertFalse(timing3["agents"]["timed-agent"]["governed"])
        self.assertFalse(timing3["agents"]["timed-agent"]["governedChecks"]["dashboardExists"])

    def test_branch_and_pr_command_assembly(self):
        calls = []

        def fake_run(cmd, cwd=None, capture_output=False, text=False, check=False):
            calls.append(cmd)
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
            if cmd[:3] == ["git", "diff", "--cached"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/org/repo/pull/99\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(new_agent.subprocess, "run", side_effect=fake_run):
            pr_url = new_agent.handle_git_and_pr(
                "/tmp/fake-repo",
                name="demo-agent",
                template="read-only",
                files=["agents/demo-agent/agent.yaml"],
                pr_body="body",
                create_branch=True,
                create_pr=True,
            )
        self.assertEqual(pr_url, "https://github.com/org/repo/pull/99")
        self.assertIn(["git", "checkout", "-b", "feat/agent-demo-agent"], calls)
        self.assertIn(["git", "commit", "-m", "feat: scaffold agent demo-agent (read-only)"], calls)
        self.assertIn(["git", "push", "-u", "origin", "feat/agent-demo-agent"], calls)
        pr_cmd = next(c for c in calls if c[:3] == ["gh", "pr", "create"])
        self.assertIn("--head", pr_cmd)
        self.assertIn("feat/agent-demo-agent", pr_cmd)

    def test_scaffold_into_temp_copy_updates_scorecard_and_passes_checks(self):
        d = self.copy_repo()
        proc = subprocess.run(
            [
                sys.executable,
                os.path.join(SCRIPTS, "new-agent.py"),
                "--name", "alpha-scorecard-agent",
                "--stage", "credit",
                "--owner-team", "order-to-cash",
                "--contact", "@otc-owners",
                "--template", "read-only",
                "--root", d,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("wrote scorecard/index.html", proc.stdout)
        self.assertIn("wrote scorecard/scorecard.json", proc.stdout)

        for cmd in (
            [sys.executable, os.path.join(SCRIPTS, "validate.py"), d],
            [sys.executable, os.path.join(SCRIPTS, "gen-scorecard.py"), d, "--check"],
            [sys.executable, os.path.join(SCRIPTS, "gen-kagent.py"), d, "--check"],
            [sys.executable, os.path.join(SCRIPTS, "gen-inventory-page.py"), d, "--check"],
        ):
            chk = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, f"{cmd} failed: {chk.stdout}{chk.stderr}")

        with open(os.path.join(d, "scorecard", "scorecard.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        names = [a["name"] for a in data["agents"]]
        self.assertIn("alpha-scorecard-agent", names)
        self.assertIn("hold-desk-agent", names)
        self.assertLess(names.index("alpha-scorecard-agent"), names.index("hold-desk-agent"))

        alpha = next(a for a in data["agents"] if a["name"] == "alpha-scorecard-agent")
        self.assertEqual(alpha["verdict"], "unproven")
        self.assertEqual(
            alpha["measures"]["owner"],
            {"status": "pass", "team": "order-to-cash", "contact": "@otc-owners"},
        )
        self.assertEqual(alpha["measures"]["tests"]["status"], "nodata")
        self.assertIsNone(alpha["measures"]["tests"]["passed"])
        self.assertIsNone(alpha["measures"]["tests"]["total"])
        self.assertIsNone(alpha["measures"]["tests"]["rate"])
        self.assertEqual(alpha["measures"]["cost"]["status"], "nodata")
        self.assertIsNone(alpha["measures"]["cost"]["perRecommendationUsd"])
        self.assertIsNone(alpha["measures"]["cost"]["calls"])
        self.assertEqual(alpha["measures"]["acceptance"]["status"], "nodata")
        self.assertIsNone(alpha["measures"]["acceptance"]["rate"])
        self.assertIsNone(alpha["measures"]["acceptance"]["decisions"])

        self._edit(d, "scorecard/scorecard.json", '"unproven"', '"ready"')
        self.assertEqual(gen_scorecard.main([d, "--check"]), 1)

    def test_branch_and_pr_stages_scorecard_files(self):
        d = self.copy_repo()
        calls = []

        def fake_run(cmd, cwd=None, capture_output=False, text=False, check=False):
            calls.append(cmd)
            if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
            if cmd[:3] == ["git", "diff", "--cached"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/org/repo/pull/100\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(new_agent.subprocess, "run", side_effect=fake_run):
            rc = new_agent.main([
                "--root", d,
                "--name", "pr-scorecard-agent",
                "--stage", "credit",
                "--owner-team", "otc",
                "--contact", "@otc",
                "--template", "read-only",
                "--branch",
                "--pr",
            ])
        self.assertEqual(rc, 0)
        add_cmd = next(c for c in calls if c[:2] == ["git", "add"])
        self.assertIn("scorecard/index.html", add_cmd)
        self.assertIn("scorecard/scorecard.json", add_cmd)
        self.assertIn("generated/kagent/pr-scorecard-agent.yaml", add_cmd)
        self.assertIn("inventory/index.html", add_cmd)


if __name__ == "__main__":
    unittest.main()
