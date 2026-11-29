from __future__ import annotations

import unittest
from unittest.mock import patch

from flask import Flask

from backend.security.rate_limit import (
    _local_increment,
    _route_limit,
    register_api_rate_limiting,
)


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        register_api_rate_limiting(self.app)
        self.client = self.app.test_client()

        @self.app.get("/api/test")
        def get_test():
            return {"success": True}

        @self.app.post("/api/test")
        def post_test():
            return {"success": True}

        @self.app.post("/api/jumuiya/sync/batch")
        def sync_batch():
            return {"success": True}

    def test_route_classes_have_explicit_limits(self):
        self.assertEqual(_route_limit("/api/login", "POST"), 12)
        self.assertEqual(_route_limit("/api/jumuiya/sync/batch", "POST"), 60)
        self.assertEqual(_route_limit("/api/jumuiya/revelaai/automate", "POST"), 90)
        self.assertEqual(_route_limit("/api/test", "GET"), 600)
        self.assertEqual(_route_limit("/api/test", "POST"), 180)

    def test_local_fallback_counter_increments_within_window(self):
        key = "rate-test-local-counter"
        self.assertEqual(_local_increment(key, 1000.0, 60), 1)
        self.assertEqual(_local_increment(key, 1001.0, 60), 2)
        self.assertEqual(_local_increment(key, 1061.0, 60), 1)

    def test_returns_429_when_route_limit_is_exceeded(self):
        with patch("backend.security.rate_limit._increment", return_value=(601, True)):
            response = self.client.get("/api/test")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["error"]["code"], "rate_limit_exceeded")
        self.assertIn("Retry-After", response.headers)

    def test_write_route_excess_is_rejected(self):
        with patch("backend.security.rate_limit._increment", return_value=(181, True)):
            response = self.client.post("/api/test", json={"safe": True})
        self.assertEqual(response.status_code, 429)

    def test_required_redis_failure_fails_closed(self):
        with patch("backend.security.rate_limit._truthy", return_value=True), patch(
            "backend.security.rate_limit._increment",
            side_effect=RuntimeError("redis unavailable"),
        ):
            response = self.client.post("/api/jumuiya/sync/batch", json={"items": []})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"]["code"], "rate_limit_store_unavailable")

    def test_preflight_is_not_rate_limited(self):
        with patch("backend.security.rate_limit._increment", side_effect=AssertionError("must not run")):
            response = self.client.options("/api/test")
        self.assertNotEqual(response.status_code, 429)


if __name__ == "__main__":
    unittest.main()
