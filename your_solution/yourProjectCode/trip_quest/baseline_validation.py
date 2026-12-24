"""Reproduce fact-check reports for saved baseline runs using the supplied checker."""

import hashlib
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

from trip_quest.config import DATA_DIR, INSTRUCTIONS_DIR, SCENARIOS_DIR


def validate_saved_runs(run_dirs: list[Path]) -> list[dict[str, Any]]:
    validator_path = INSTRUCTIONS_DIR / "selfValidationTool" / "validate.py"
    spec = importlib.util.spec_from_file_location("quest_official_validator", validator_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not load the official checker at {validator_path}")
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    world = validator.World(DATA_DIR)

    reports = []
    for run_dir in run_dirs:
        record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or not re.fullmatch(r"s[0-9]+", str(record.get("scenario_id", ""))):
            raise ValueError(f"Invalid scenario ID in {run_dir / 'run.json'}")
        if record.get("status", "completed") != "completed" or not isinstance(record.get("stop_reason"), str):
            raise ValueError(f"Incomplete run metadata in {run_dir / 'run.json'}")

        scenario_id = record["scenario_id"]
        raw_bytes = (run_dir / "response.txt").read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if record.get("raw_response_sha256", sha256) != sha256:
            raise ValueError(f"Raw response hash does not match the metadata in {run_dir}")
        raw = raw_bytes.decode("utf-8")
        report = {
            "scenario_id": scenario_id,
            "stop_reason": record["stop_reason"],
            "raw_response_sha256": sha256,
            "raw_json_valid": False,
            "raw_json_error": None,
            "parse_method": "raw",
            "parse_error": None,
            "decoded": False,
            "plan_status": None,
            "official_fact_check": {"status": "not_run", "failures": [], "warnings": []},
        }
        try:
            plan = json.loads(raw)
            report["raw_json_valid"] = True
        except json.JSONDecodeError as error:
            plan = None
            report["raw_json_error"] = str(error)
            body, fence_count = re.subn(r"^\s*```json\s*\r?\n", "", raw, count=1, flags=re.IGNORECASE)
            if fence_count:
                body = re.sub(r"\r?\n```\s*$", "", body, count=1)
                report["parse_method"] = "removed_markdown_fence"
                try:
                    plan = json.loads(body)
                except json.JSONDecodeError as fenced_error:
                    report["parse_error"] = str(fenced_error)
            else:
                report["parse_error"] = str(error)

        if isinstance(plan, dict):
            report["decoded"] = True
            report["plan_status"] = plan.get("status")
            scenario = validator.load(SCENARIOS_DIR / f"{scenario_id}.json")
            try:
                failures, warnings = validator.check_trip_plan(world, scenario, plan)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                failures = [f"Checker could not evaluate the plan structure ({type(error).__name__})"]
                warnings = []
            report["official_fact_check"] = {
                "status": "failed" if failures else "passed",
                "failures": failures,
                "warnings": warnings,
            }
        elif report["parse_error"] is None:
            report["parse_error"] = "Expected one JSON object"
        reports.append(report)
    return reports
