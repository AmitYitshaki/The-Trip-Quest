"""Load local model configuration for the application."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parents[1]
INSTRUCTIONS_DIR = REPO_ROOT / "instructions_and_data"
DATA_DIR = INSTRUCTIONS_DIR / "data"
SCENARIOS_DIR = INSTRUCTIONS_DIR / "scenarios"
OUTPUT_FORMAT_DIR = INSTRUCTIONS_DIR / "output-format"
OUTPUT_DIR = REPO_ROOT / "your_solution" / "outputs"
BASELINE_RUNS_DIR = REPO_ROOT / "your_solution" / "stage1-single-agent" / "runs"
STAGE3_AGENTS_DIR = REPO_ROOT / "your_solution" / "stage3-agents"


@dataclass(frozen=True)
class Settings:
    aws_region: str
    model_id: str


def load_settings() -> Settings:
    """Load .env defaults, with existing process environment variables taking precedence."""
    load_dotenv(PROJECT_DIR / ".env")

    region = os.getenv("AWS_REGION", "").strip()
    model_id = os.getenv("BEDROCK_MODEL_ID", "").strip()
    token = os.getenv("AWS_BEARER_TOKEN_BEDROCK", "")
    missing = [
        name
        for name, value in (
            ("AWS_REGION", region),
            ("BEDROCK_MODEL_ID", model_id),
            ("AWS_BEARER_TOKEN_BEDROCK", token.strip()),
        )
        if not value
    ]
    if missing:
        raise ValueError("Missing configuration: " + ", ".join(missing))
    if token != token.strip():
        raise ValueError("AWS_BEARER_TOKEN_BEDROCK must not have leading or trailing whitespace")

    return Settings(aws_region=region, model_id=model_id)
