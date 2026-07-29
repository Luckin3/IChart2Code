from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError


SCHEMA_DIR = Path(__file__).resolve().parent / "jsonschema"
SCHEMA_FILES = {
    "latent_spec": "latent_spec.schema.json",
    "review": "review.schema.json",
    "task": "task.schema.json",
}


class SchemaValidationError(ValueError):
    """Raised when a JSON document does not satisfy a bundled schema."""


@lru_cache(maxsize=None)
def load_schema(schema_name: str) -> dict[str, Any]:
    try:
        schema_file = SCHEMA_FILES[schema_name]
    except KeyError as exc:
        allowed = ", ".join(sorted(SCHEMA_FILES))
        raise ValueError(f"Unknown schema '{schema_name}'. Expected one of: {allowed}.") from exc

    with (SCHEMA_DIR / schema_file).open("r", encoding="utf-8") as handle:
        schema = json.load(handle)

    Draft202012Validator.check_schema(schema)
    return schema


def load_json_document(path: str | Path) -> dict[str, Any]:
    json_path = Path(path)
    with json_path.open("r", encoding="utf-8") as handle:
        document = json.load(handle)

    if not isinstance(document, dict):
        raise SchemaValidationError(
            f"Expected top-level JSON object in '{json_path}', got {type(document).__name__}."
        )
    return document


def validate_document(document: dict[str, Any], schema_name: str) -> dict[str, Any]:
    schema = load_schema(schema_name)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(document), key=lambda error: list(error.absolute_path))
    if errors:
        raise SchemaValidationError(_format_validation_error(errors[0], schema_name))
    return document


def load_and_validate_json(path: str | Path, schema_name: str) -> dict[str, Any]:
    document = load_json_document(path)
    try:
        return validate_document(document, schema_name)
    except SchemaValidationError as exc:
        raise SchemaValidationError(f"{Path(path)}: {exc}") from exc


def _format_validation_error(error: ValidationError, schema_name: str) -> str:
    location = ".".join(str(part) for part in error.absolute_path) or "<root>"
    return (
        f"Schema '{schema_name}' validation failed at '{location}': "
        f"{error.message}"
    )
