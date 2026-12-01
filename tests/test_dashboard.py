import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

if not importlib.util.find_spec("fastapi"):
    raise unittest.SkipTest("Install the web extra to test the dashboard")

import httpx
from fastapi.testclient import TestClient

from netdoctor.config import load_config
from netdoctor.dashboard import create_app
from netdoctor.llm import KimiBackend
from netdoctor.local_target import local_target


HEADERS = {"X-NetDoctor": "dashboard"}


def complete(client, mode):
    response = client.post("/api/measure", json={"mode": mode}, headers=HEADERS)
    if response.status_code != 202:
        raise AssertionError(response.text)
    path = "/api/runs/" + response.json()["run_id"]
    for _ in range(300):
        data = client.get(path).json()
        if data["status"] == "complete":
            return path, data["result"]
        if data["status"] == "failed":
            raise AssertionError(data)
        time.sleep(0.02)
    raise AssertionError("measurement did not complete")


class DashboardTests(unittest.TestCase):
    def test_local_measurement_and_persisted_history(self):
        with tempfile.TemporaryDirectory() as folder, local_target() as config:
            history = Path(folder) / "history.db"
            app = create_app(config, history, allow_measurement=True, measured_scope="loopback")
            with TestClient(app, base_url="http://localhost") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/dashboard.js").status_code, 200)
                path, result = complete(client, "measured")
                self.assertEqual(result["scope"], "loopback")
                statuses = {item["key"]: item["status"] for item in result["metrics"]}
                for key in ("tcp_ms", "ttfb_ms", "download_mbps"):
                    self.assertEqual(statuses[key], "success")
                self.assertEqual(statuses["tls_ms"], "unavailable")
            with TestClient(create_app(config, history), base_url="http://localhost") as client:
                self.assertEqual(client.get("/api/runs").json()[0]["run_id"], result["run_id"])
                self.assertEqual(client.get(path + "/analysis").json(), result["analysis"])
                self.assertEqual(client.post(path + "/explanation", json={}, headers=HEADERS)
                                 .json()["source"], "template")

    def test_kimi_transport_validation_and_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(load_config(), Path(folder) / "history.db",
                             backend=KimiBackend("fake-token", "k3.1-pro", "https://api.kimi.ai/coding/v1"))
            with TestClient(app, base_url="http://localhost") as client:
                path, _ = complete(client, "demo")
                with patch("netdoctor.llm.httpx.post") as post:
                    post.return_value.json.return_value = {"choices": [{
                        "finish_reason": "stop", "message": {
                            "content": '{"evidence_ids":["metric:rtt_ms"]}'}
                    }]}
                    reply = client.post(path + "/ask", json={"question": "RTT?"}, headers=HEADERS)
                    self.assertEqual(reply.json()["source"], "kimi")
                    self.assertEqual(reply.json()["evidence"][0]["id"], "metric:rtt_ms")
                    self.assertEqual(post.call_args.kwargs["timeout"], 30.0)
                    self.assertNotIn("example.com", str(post.call_args.kwargs["json"]))
                    post.return_value.json.return_value["choices"][0]["message"]["content"] = (
                        '{"evidence_ids":[]}'
                    )
                    summary = client.post(path + "/explanation", json={}, headers=HEADERS).json()
                    self.assertEqual(summary["source"], "template")
                    self.assertEqual(summary["fallback_reason"], "empty_evidence")
                    self.assertEqual(summary["evidence"][0]["id"], "overall")
                    summary_prompt = post.call_args.kwargs["json"]["messages"][0]["content"]
                    self.assertIn("Always select at least one", summary_prompt)
                    unanswered = client.post(
                        path + "/ask", json={"question": "RTT?"}, headers=HEADERS
                    ).json()
                    self.assertEqual(unanswered["source"], "kimi")
                    self.assertEqual(unanswered["evidence"], [])
                    self.assertIsNone(unanswered["fallback_reason"])
                    post.return_value.json.return_value["choices"][0]["message"]["content"] = (
                        '{"evidence_ids":["invented"]}'
                    )
                    invalid = client.post(path + "/explanation", json={}, headers=HEADERS).json()
                    self.assertEqual(invalid["fallback_reason"], "provider_error")
                    post.side_effect = httpx.ReadTimeout("simulated timeout")
                    timeout = client.post(path + "/explanation", json={}, headers=HEADERS).json()
                    self.assertEqual(timeout["source"], "template")

    def test_browser_cannot_supply_measurement_target(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(load_config(), Path(folder) / "history.db")
            with TestClient(app, base_url="http://localhost") as client:
                self.assertEqual(client.post("/api/measure", json={"mode": "demo"}).status_code, 422)
                self.assertEqual(client.post("/api/measure", headers=HEADERS,
                                             json={"mode": "measured"}).status_code, 400)
                self.assertEqual(client.post("/api/measure", headers=HEADERS,
                                             json={"mode": "demo", "target": "invalid"}).status_code, 422)
