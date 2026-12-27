"""Strict validation for runtime values stored as JSON."""

from __future__ import annotations

import math
from typing import cast

from agentreplay.exceptions import SerializationError
from agentreplay.types import JsonObject, JsonValue


def _validate_value(value: object, path: str, depth: int) -> None:
    if depth > 64:
        raise SerializationError(f"JSON value exceeds maximum nesting depth at {path}")
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SerializationError(f"Non-finite float at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_value(item, f"{path}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise SerializationError(f"JSON object key at {path} is not a string")
            _validate_value(item, f"{path}.{key}", depth + 1)
        return
    raise SerializationError(f"Unsupported JSON value {type(value).__name__} at {path}")


def validate_json_object(value: object) -> JsonObject:
    """Validate a plain JSON object without coercing tuples or custom objects."""
    if not isinstance(value, dict):
        raise SerializationError("Workflow inputs and step outputs must be JSON objects")
    _validate_value(value, "$", 0)
    return cast(JsonObject, value)


def validate_json_value(value: object) -> JsonValue:
    """Validate one JSON value without coercing unsupported Python values."""
    _validate_value(value, "$", 0)
    return cast(JsonValue, value)
