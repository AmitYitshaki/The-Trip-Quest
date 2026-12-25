"""Write validated trip plans and traces to the submission output folder."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from trip_quest.config import OUTPUT_DIR
from trip_quest.models import FeasiblePlan, InfeasiblePlan
from trip_quest.services.validation import validate_output_schema

TripResult = FeasiblePlan | InfeasiblePlan


def plan_payload(plan: TripResult) -> dict[str, Any]:
    """The official JSON shape of a plan: decoded fields, no empty optional values."""
    return plan.model_dump(mode="json", exclude_none=True)


def _text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _atomic_write(path: Path, content: str) -> Path:
    """Write beside the target and replace it only after the full content exists."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path


def _validated_payload(plan: TripResult, scenario_id: str | None = None) -> dict[str, Any]:
    """Serialize a plan and reject it before any write when its schema or identity is wrong."""
    if scenario_id is not None and plan.scenario_id != scenario_id:
        raise ValueError(f"The plan belongs to {plan.scenario_id}, not {scenario_id}")
    payload = plan_payload(plan)
    issues = validate_output_schema(payload)
    if issues:
        raise ValueError("התוכנית אינה תואמת לסכמה: " + "; ".join(item.message for item in issues))
    return payload


def save_trip_plan(plan: TripResult, output_dir: Path = OUTPUT_DIR) -> Path:
    """Validate the schema and write trip_plan_<scenario>.json without touching old files on error."""
    payload = _validated_payload(plan)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    return _atomic_write(directory / f"trip_plan_{plan.scenario_id}.json", _text(payload))


def save_trace(
    trace: Sequence[Mapping[str, Any]], scenario_id: str, output_dir: Path = OUTPUT_DIR,
) -> Path:
    """Write trace_<scenario>.json as an ordered list of events."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    return _atomic_write(directory / f"trace_{scenario_id}.json", _text(list(trace)))


def save_outputs(
    plan: TripResult, trace: Sequence[Mapping[str, Any]], scenario_id: str, output_dir: Path = OUTPUT_DIR,
) -> tuple[Path, Path]:
    """Write the plan and trace of one run as a consistent pair.

    Both files are fully written as temporary files first and only then replace
    the previous pair, so a failure never leaves a half pair behind.
    """
    payload = _validated_payload(plan, scenario_id)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    plan_path = directory / f"trip_plan_{scenario_id}.json"
    trace_path = directory / f"trace_{scenario_id}.json"
    plan_temp = plan_path.with_suffix(plan_path.suffix + ".tmp")
    trace_temp = trace_path.with_suffix(trace_path.suffix + ".tmp")
    try:
        plan_temp.write_text(_text(payload), encoding="utf-8")
        trace_temp.write_text(_text(list(trace)), encoding="utf-8")
        plan_temp.replace(plan_path)
        trace_temp.replace(trace_path)
    finally:
        plan_temp.unlink(missing_ok=True)
        trace_temp.unlink(missing_ok=True)
    return plan_path, trace_path
