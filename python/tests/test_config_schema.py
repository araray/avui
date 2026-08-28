"""Shared generated-schema drift and publication tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from avui.config_schema import app_schema


ROOT = Path(__file__).resolve().parents[2]


def test_generated_schema_has_no_drift() -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/generate_config_schema.py"), "--check"],
        check=True,
    )


def test_python_publishes_the_same_valid_schema() -> None:
    published = json.loads(
        (ROOT / "schemas/avui.app.v1.schema.json").read_text(encoding="utf-8")
    )
    assert app_schema() == published
    assert published["x-avui-schema"] == "avui.app/v1"
    Draft202012Validator.check_schema(published)
