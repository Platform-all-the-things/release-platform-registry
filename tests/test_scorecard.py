import importlib.util
import os
import shutil
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sc = _load("gen_scorecard", "gen-scorecard.py")
T = {"testsPass": 1.0, "minDecisions": 20, "minAcceptance": 0.7, "maxCostPerRecommendationUsd": None}


def metrics(text):
    return sc.parse_metrics(text)


def decisions(rel_appr, keep_rej, rel_rej=0, keep_appr=0):
    return metrics(
        f'holddesk_agent_decisions_total{{recommendation="release",decision="approved"}} {rel_appr}\n'
        f'holddesk_agent_decisions_total{{recommendation="keep_hold",decision="rejected"}} {keep_rej}\n'
        f'holddesk_agent_decisions_total{{recommendation="release",decision="rejected"}} {rel_rej}\n'
        f'holddesk_agent_decisions_total{{recommendation="keep_hold",decision="approved"}} {keep_appr}\n'
    )


class ScorecardTests(unittest.TestCase):
    def copy_repo(self):
        d = tempfile.mkdtemp()
        for n in ["agents", "schemas", "skills", "stages.yaml", "tools.yaml", "scorecard.yaml"]:
            s = os.path.join(ROOT, n)
            (shutil.copytree if os.path.isdir(s) else shutil.copy)(s, os.path.join(d, n))
        self.addCleanup(shutil.rmtree, d)
        return d

    def test_acceptance_math(self):
        a = sc.measure_acceptance(decisions(10, 8, rel_rej=2, keep_appr=2), T)   # 18 of 22 agree
        self.assertEqual(a["decisions"], 22)
        self.assertAlmostEqual(a["rate"], 18 / 22)
        self.assertEqual(a["status"], "pass")

    def test_acceptance_below_threshold_fails(self):
        a = sc.measure_acceptance(decisions(5, 5, rel_rej=10, keep_appr=5), T)   # 10 of 25
        self.assertEqual(a["status"], "fail")

    def test_expired_is_not_counted(self):
        m = decisions(20, 0)
        m.update(metrics('holddesk_approval_decisions_total{decision="expired"} 99\n'))
        a = sc.measure_acceptance(m, T)
        self.assertEqual(a["decisions"], 20)
        self.assertEqual(a["rate"], 1.0)

    def test_minimum_sample_shows_no_percentage(self):
        a = sc.measure_acceptance(decisions(5, 5), T)
        self.assertEqual(a["status"], "nodata")
        self.assertIsNone(a["rate"])
        self.assertIn("not enough decisions yet", a["reason"])

    def test_no_metrics_is_no_data(self):
        self.assertEqual(sc.measure_acceptance(None, T)["reason"], "no data")
        self.assertEqual(sc.measure_cost(None, T)["reason"], "no data")

    def test_cost_no_data_vs_price_not_configured(self):
        zero_calls = metrics("holddesk_model_calls_total 0\nholddesk_model_cost_usd_total 0\n")
        self.assertEqual(sc.measure_cost(zero_calls, T)["reason"], "no data")
        unpriced = metrics("holddesk_model_calls_total 4\nholddesk_model_cost_usd_total 0\n")
        c = sc.measure_cost(unpriced, T)
        self.assertEqual(c["reason"], "price not configured")
        self.assertIsNone(c["perRecommendationUsd"])

    def test_cost_per_recommendation_and_limit(self):
        m = metrics("holddesk_model_calls_total 4\nholddesk_model_cost_usd_total 0.2\n")
        c = sc.measure_cost(m, T)
        self.assertAlmostEqual(c["perRecommendationUsd"], 0.05)
        self.assertEqual(c["status"], "pass")
        self.assertEqual(sc.measure_cost(m, dict(T, maxCostPerRecommendationUsd=0.01))["status"], "fail")

    def test_tests_measure(self):
        agent = {"skills": [{"name": "hold-desk-credit"}]}
        rows = [{"skill": "hold-desk-credit", "pass": True}, {"skill": "other", "pass": False}]
        self.assertEqual(sc.measure_tests(agent, rows, T)["total"], 1)
        self.assertEqual(sc.measure_tests(agent, rows, T)["status"], "pass")
        rows.append({"skill": "hold-desk-credit", "pass": False})
        self.assertEqual(sc.measure_tests(agent, rows, T)["status"], "fail")
        self.assertEqual(sc.measure_tests(agent, None, T)["status"], "nodata")

    def test_repo_without_inputs_is_unproven_and_never_ready(self):
        cards, errs = sc.build(ROOT)
        self.assertEqual(errs, [])
        for c in cards["agents"]:
            self.assertEqual(c["verdict"], "unproven")
            self.assertIsNone(c["measures"]["acceptance"]["rate"])

    def agent_card(self, cards, name):
        by_name = {c["name"]: c for c in cards["agents"]}
        if name not in by_name:
            raise AssertionError(f"agent {name!r} not found in scorecard ({sorted(by_name)})")
        return by_name[name]

    def test_ready_needs_every_measure(self):
        evals = [{"skill": s, "pass": True} for s in ("hold-desk-credit", "hold-desk-pricing")]
        m = metrics("holddesk_model_calls_total 10\nholddesk_model_cost_usd_total 0.1\n")
        m.update(decisions(20, 10))
        cards, _ = sc.build(ROOT, evals, m, "hold-desk-agent")
        self.assertEqual(self.agent_card(cards, "hold-desk-agent")["verdict"], "ready")
        cards, _ = sc.build(ROOT, evals, None, None)
        self.assertEqual(self.agent_card(cards, "hold-desk-agent")["verdict"], "unproven")
        bad = [dict(e, **{"pass": False}) for e in evals]
        cards, _ = sc.build(ROOT, bad, m, "hold-desk-agent")
        self.assertEqual(self.agent_card(cards, "hold-desk-agent")["verdict"], "not ready")

    def test_missing_owner_is_not_ready(self):
        self.assertEqual(sc.measure_owner({"owner": {"team": "t", "contact": ""}})["status"], "fail")
        self.assertEqual(sc.measure_owner({"owner": {"team": "t", "contact": "c"}})["status"], "pass")

    def test_metrics_are_not_attributed_without_agent_name(self):
        m = decisions(20, 10)
        cards, _ = sc.build(ROOT, None, m, None)
        self.assertTrue(cards["agents"])
        for card in cards["agents"]:
            self.assertEqual(card["measures"]["acceptance"]["reason"], "no data")

    def test_check_passes_on_repo(self):
        self.assertEqual(sc.main([ROOT, "--check"]), 0)

    def test_check_detects_drift(self):
        d = self.copy_repo()
        self.assertEqual(sc.main([d]), 0)
        self.assertEqual(sc.main([d, "--check"]), 0)
        p = os.path.join(d, "scorecard", "index.html")
        with open(p, "a", encoding="utf-8") as fh:
            fh.write("<!-- edited -->")
        self.assertEqual(sc.main([d, "--check"]), 1)

    def test_page_has_no_external_assets(self):
        page = sc.render_html(sc.build(ROOT)[0])
        for bad in ("http://", "https://", "<script", "<link"):
            self.assertNotIn(bad, page)


if __name__ == "__main__":
    unittest.main()
