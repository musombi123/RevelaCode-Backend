"""Redis-backed API rate limiting with a bounded local development fallback.

Production operators should set REDIS_URL and
REVELACODE_REQUIRE_REDIS_RATE_LIMIT=1. With that setting, a Redis outage
returns 503 instead of silently switching a multi-worker deployment to
per-process counters.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from typing import Any

from flask import Flask, jsonify, request

logger = logging.getLogger("revelacode.rate_limit")

_WINDOW_SECONDS = 60
_LOCAL_MAX_KEYS = 12000
_local_lock = threading.Lock()
_local_counters: "OrderedDict[str, tuple[int, float]]" = OrderedDict()
_redis_client: Any = None
_redis_configured = False
_redis_lock = threading.Lock()


def _truthy(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().casefold() in {"1", "true", "yes", "on"}


def _redis():
    global _redis_client, _redis_configured
    if _redis_configured:
        return _redis_client
    with _redis_lock:
        if _redis_configured:
            return _redis_client
        uri = os.getenv("REDIS_URL", "").strip()
        if uri:
            try:
                import redis
                _redis_client = redis.Redis.from_url(
                    uri,
                    decode_responses=True,
                    socket_connect_timeout=0.35,
                    socket_timeout=0.5,
                    health_check_interval=30,
                )
            except Exception:
                logger.exception("Redis rate limiter client could not be initialized.")
                _redis_client = None
        _redis_configured = True
        return _redis_client


def _local_increment(key: str, now: float, window: int) -> int:
    expires = now + window
    with _local_lock:
        current = _local_counters.get(key)
        if current and current[1] > now:
            count = current[0] + 1
            _local_counters[key] = (count, current[1])
        else:
            count = 1
            _local_counters[key] = (count, expires)
        _local_counters.move_to_end(key)
        # Bounded memory; discard expired keys before evicting active ones.
        if len(_local_counters) > _LOCAL_MAX_KEYS:
            for candidate, (_, until) in list(_local_counters.items()):
                if until <= now:
                    _local_counters.pop(candidate, None)
                if len(_local_counters) <= _LOCAL_MAX_KEYS:
                    break
            while len(_local_counters) > _LOCAL_MAX_KEYS:
                _local_counters.popitem(last=False)
        return count


def _increment(key: str, now: float, window: int) -> tuple[int, bool]:
    client = _redis()
    if client is not None:
        try:
            bucket = int(now // window)
            redis_key = f"revelacode:rate:{bucket}:{key}"
            script = (
                "local n = redis.call('INCR', KEYS[1]); "
                "if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]); end; "
                "return n"
            )
            count = int(client.eval(script, 1, redis_key, window + 2))
            return count, True
        except Exception as error:
            logger.warning("Redis rate limiter unavailable | error_type=%s", type(error).__name__)
            if _truthy("REVELACODE_REQUIRE_REDIS_RATE_LIMIT", "0"):
                raise
    elif _truthy("REVELACODE_REQUIRE_REDIS_RATE_LIMIT", "0"):
        raise RuntimeError("Redis rate limiting is required but REDIS_URL is not configured.")
    return _local_increment(key, now, window), False


def _route_limit(path: str, method: str) -> int:
    normalized = path.casefold()
    if normalized in {"/api/login", "/api/auth/login", "/api/auth/mfa/login-verify"}:
        return 12
    if normalized in {"/api/auth/trust-device", "/api/auth/trusted-devices", "/api/auth/mfa/devices"} or normalized.startswith(("/api/auth/trusted-devices/", "/api/auth/mfa/devices/")):
        return 12
    if normalized.startswith("/api/jumuiya/sync/"):
        return 60
    if normalized.startswith("/api/jumuiya/revelaai/"):
        return 90
    if method in {"POST", "PUT", "PATCH", "DELETE"}:
        return 180
    return 600


def register_api_rate_limiting(app: Flask) -> None:
    """Apply per-source-IP/per-route fixed-window limits to API routes."""
    @app.before_request
    def rate_limit_api_request():
        if request.method == "OPTIONS":
            return None
        path = request.path or "/"
        if not path.startswith("/api/"):
            return None

        route = request.url_rule.rule if request.url_rule else path
        source_ip = (
            request.environ.get("revelacode.client_ip")
            or request.remote_addr
            or "unknown"
        )
        limit = _route_limit(path, request.method)
        key = f"{source_ip}:{request.method}:{route}"
        now = time.time()
        try:
            count, distributed = _increment(key, now, _WINDOW_SECONDS)
        except Exception:
            response = jsonify({
                "success": False,
                "error": {
                    "code": "rate_limit_store_unavailable",
                    "message": "Request protection is temporarily unavailable. Please retry shortly.",
                },
            })
            response.status_code = 503
            response.headers["Retry-After"] = str(_WINDOW_SECONDS)
            return response

        request.environ["revelacode.rate_limit"] = {
            "limit": limit,
            "remaining": max(0, limit - count),
            "distributed": distributed,
        }
        if count > limit:
            retry_after = max(1, _WINDOW_SECONDS - int(now % _WINDOW_SECONDS))
            response = jsonify({
                "success": False,
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": "Too many requests. Please wait before trying again.",
                },
            })
            response.status_code = 429
            response.headers["Retry-After"] = str(retry_after)
            response.headers["X-RateLimit-Limit"] = str(limit)
            response.headers["X-RateLimit-Remaining"] = "0"
            return response
        return None

    @app.after_request
    def attach_rate_limit_headers(response):
        state = request.environ.get("revelacode.rate_limit")
        if state:
            response.headers["X-RateLimit-Limit"] = str(state["limit"])
            response.headers["X-RateLimit-Remaining"] = str(state["remaining"])
            response.headers["X-RateLimit-Policy"] = (
                "redis" if state["distributed"] else "local-development-fallback"
            )
        return response
