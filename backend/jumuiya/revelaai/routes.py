"""Authenticated RevelaAI automation endpoints."""
from __future__ import annotations

from flask import Blueprint, request

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.jumuiya.core.responses import ok, created

from .engine import automate, list_templates, set_preferences

revelaai_bp = Blueprint("jumuiya_revelaai_automation", __name__)


def _body() -> dict:
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise APIError("JSON object is required.", 400, "invalid_json")
    return value


def _module(value: object) -> str:
    module = str(value or "").strip().lower()
    aliases = {
        "schools": "elimu", "school": "elimu", "jumuiya_schools": "elimu",
        "jumuiya_biashara": "biashara", "jumuiya_shamba": "shamba",
        "jumuiya_communities": "community", "communities": "community",
        "revela_faith": "faith",
    }
    module = aliases.get(module, module)
    if module not in {"elimu", "biashara", "shamba", "community", "faith"}:
        raise APIError("Unsupported automation module.", 422, "unsupported_module")
    return module


@revelaai_bp.get("/templates")
@require_authenticated
def templates():
    module = request.args.get("module")
    if module:
        module = _module(module)
    return ok({"templates": list_templates(module)})


@revelaai_bp.post("/automate")
@require_authenticated
def run_automation():
    data = _body()
    module = _module(data.get("module"))
    event = str(data.get("event") or "").strip()
    context = data.get("context") or {}
    try:
        result = automate(module, event, user_id=current_user_id(), context=context)
    except ValueError as error:
        raise APIError(str(error), 422, "automation_validation_error")
    return created(result, "RevelaAI generated a message from the event.")


@revelaai_bp.put("/preferences")
@require_authenticated
def update_preferences():
    data = _body()
    module = _module(data.get("module"))
    try:
        result = set_preferences(current_user_id(), module, data)
    except ValueError as error:
        raise APIError(str(error), 422, "automation_validation_error")
    return ok(result, "Automation preferences updated.")
