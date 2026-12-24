"""Single-agent travel planning experiment with raw response capture."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from trip_quest.config import BASELINE_RUNS_DIR, OUTPUT_FORMAT_DIR
from trip_quest.llm import DEFAULT_MAX_TOKENS, BedrockRequestError, CallContext, LLMClient, TextResponse
from trip_quest.models import Scenario
from trip_quest.repository import TravelRepository


BASELINE_INSTRUCTIONS = """אתה סוכן נסיעות שאחראי לתכנן טיול שלם עבור קבוצת המטיילים.
הקלט כולל את התרחיש, כללי העולם, מאגר התחבורה, המלונות והפעילויות וסכמת הפלט הרשמית.
השתמש רק בנתונים, במזהים ובמחירים המופיעים בקלט. בחר יעד מתוך היעדים המותרים.

תכנן את הטיול לכל המשתתפים מהיום הראשון עד היום האחרון, כולל תחבורה הלוך וחזור,
לינה וחלוקת חדרים, פעילויות יומיות, מסמכים ותקציב. אפשר לפצל משתתפים בין פעילויות.
עמוד באילוצי התרחיש ובכללי העולם, כולל דרכונים, נגישות, תזונה, שבת ושעות פתיחה,
זמני נסיעה ותקציב קבוצתי ואישי. חשב את כל העלויות לפי מחירי החבילה.
נסה לענות על רצונות המטיילים ותעד ב-tradeoffs כל העדפה שלא ניתן למלא ואת הנימוק.

כאשר קיימת תוכנית שעומדת בכל האילוצים, החזר status: feasible עם התוכנית המלאה.
כאשר אין תוכנית כזאת, החזר status: infeasible, פרט את האילוצים שהופרו בעברית,
שאל את נועה שאלה אחת ברורה והצע לפחות שתי חלופות מלאות. לכל חלופה ציין ב-relaxes
את האילוצים שהיא משחררת מתוך budget, passport, abroad_only, everyone_travels.
כאשר חלופה כוללת רק חלק מהמטיילים, ציין במפורש את traveler_ids שלה.
כל שאר האילוצים נשארים בתוקף גם בחלופות.

החזר אובייקט JSON אחד בהתאם ל-trip_plan_schema שבקלט, עם התאריכים, השעות,
המזהים ושמות השדות הנדרשים. השתמש בעברית לשדות ההסבר, ללא Markdown או טקסט מסביב."""


def build_baseline_context(
    scenario: Scenario, repository: TravelRepository
) -> dict[str, Any]:
    """Assemble the full supplied data and official schema for one scenario."""
    world = repository.load_world()
    schema = json.loads(
        (OUTPUT_FORMAT_DIR / "trip_plan.schema.json").read_text(encoding="utf-8")
    )
    return {
        "scenario": scenario.model_dump(mode="json", exclude_unset=True),
        "rules": world.rules.model_dump(mode="json", exclude_unset=True),
        "transport": [item.model_dump(mode="json") for item in world.transport.values()],
        "hotels": [item.model_dump(mode="json") for item in world.hotels.values()],
        "activities": [item.model_dump(mode="json") for item in world.activities.values()],
        "trip_plan_schema": schema,
    }


@dataclass(frozen=True)
class BaselineRun:
    response: TextResponse
    raw_response_path: Path
    run_details_path: Path


def write_atomically(path: Path, content: bytes) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_run_details(path: Path, details: dict[str, Any]) -> None:
    content = json.dumps(details, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    write_atomically(path, content.encode("utf-8"))


def mark_run_failed(path: Path, details: dict[str, Any], status: str, error: Exception) -> None:
    details.update(status=status, finished_at=datetime.now(UTC).isoformat())
    try:
        write_run_details(path, details)
    except OSError:
        error.add_note(f"Could not update the run status in {path}")


class SingleTravelAgent:
    def __init__(
        self,
        client: LLMClient,
        repository: TravelRepository,
        runs_dir: Path = BASELINE_RUNS_DIR,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ):
        self.client = client
        self.repository = repository
        self.runs_dir = Path(runs_dir)
        self.max_tokens = max_tokens

    def run(self, scenario: Scenario) -> BaselineRun:
        if not re.fullmatch(r"s[0-9]+", scenario.scenario_id):
            raise ValueError(f"Invalid scenario ID: {scenario.scenario_id!r}")

        if type(self.max_tokens) is not int or self.max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")

        context = build_baseline_context(scenario, self.repository)
        run_dir = self.runs_dir / f"{scenario.scenario_id}-{uuid4().hex}"
        run_dir.mkdir(parents=True)
        raw_path = run_dir / "response.txt"
        details_path = run_dir / "run.json"
        details = {
            "scenario_id": scenario.scenario_id,
            "started_at": datetime.now(UTC).isoformat(),
            "status": "pending",
            "model_id": self.client.settings.model_id,
            "aws_region": self.client.settings.aws_region,
            "max_tokens": self.max_tokens,
            "instructions": BASELINE_INSTRUCTIONS,
            "context": context,
            "raw_response_file": raw_path.name,
        }
        write_run_details(details_path, details)
        try:
            response = self.client.generate_text(
                instructions=BASELINE_INSTRUCTIONS,
                context=context,
                max_tokens=self.max_tokens,
                call_context=CallContext(scenario_id=scenario.scenario_id, agent="baseline", request_id=run_dir.name),
            )
        except BedrockRequestError as error:
            mark_run_failed(details_path, details, "model_failed", error)
            raise

        raw_bytes = response.text.encode("utf-8")
        details.update(
            model_id=response.model_id,
            stop_reason=response.stop_reason,
            usage=response.usage,
            call_id=response.call_id,
        )
        try:
            write_atomically(raw_path, raw_bytes)
        except OSError as error:
            mark_run_failed(details_path, details, "write_failed", error)
            raise
        details.update(
            status="completed",
            finished_at=datetime.now(UTC).isoformat(),
            raw_response_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        )
        write_run_details(details_path, details)
        return BaselineRun(response, raw_path, details_path)
