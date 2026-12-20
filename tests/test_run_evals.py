import json, os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import run_evals  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")

def serve(answer):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            code, body = answer(self.path.split("/")[3])
            self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(body).encode())
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

class T(unittest.TestCase):
    def run_with(self, answer, threshold=1.0):
        srv = serve(answer)
        self.addCleanup(srv.shutdown)
        return run_evals.run(f"http://127.0.0.1:{srv.server_port}", ROOT, threshold)

    def test_all_correct_passes(self):
        import yaml
        exp = {}
        for d in ("credit", "pricing"):
            for c in yaml.safe_load(open(f"{ROOT}/skills/{d}/examples.yaml"))["cases"]: exp[c["hold"]] = c["expect"]
        _, rate, ok = self.run_with(lambda h: (200, {"recommendation": exp[h]}))
        self.assertTrue(ok); self.assertEqual(rate, 1.0)

    def test_one_wrong_answer_fails_the_gate(self):
        _, rate, ok = self.run_with(lambda h: (200, {"recommendation": "release"}))
        self.assertFalse(ok); self.assertLess(rate, 1.0)

    def test_backend_errors_fail_the_gate(self):
        _, rate, ok = self.run_with(lambda h: (502, {"error": "tool failed"}))
        self.assertFalse(ok); self.assertEqual(rate, 0.0)

    def test_lower_threshold_is_respected(self):
        _, rate, ok = self.run_with(lambda h: (200, {"recommendation": "release"}), threshold=0.1)
        self.assertTrue(ok)

if __name__ == "__main__":
    unittest.main()
