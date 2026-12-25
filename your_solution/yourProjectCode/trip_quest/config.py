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
    """Load .env defaults, with existing process environment variables taking precedence.

    A Bedrock bearer token is the primary credential, but standard AWS access keys
    or a named ``AWS_PROFILE`` are accepted as an alternative for other accounts.
    """
    load_dotenv(PROJECT_DIR / ".env")

    region = os.getenv("AWS_REGION", "").strip()
    model_id = os.getenv("BEDROCK_MODEL_ID", "").strip()
    token = os.getenv("AWS_BEARER_TOKEN_BEDROCK", "")
    if token != token.strip():
        raise ValueError("AWS_BEARER_TOKEN_BEDROCK must not have leading or trailing whitespace")
    access_keys = bool(
        os.getenv("AWS_ACCESS_KEY_ID", "").strip() and os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    )
    credential = token.strip() or (bool(access_keys)) or os.getenv("AWS_PROFILE", "").strip()
    missing = [
        name
        for name, value in (
            ("AWS_REGION", region),
            ("BEDROCK_MODEL_ID", model_id),
            ("AWS_BEARER_TOKEN_BEDROCK", credential),
        )
        if not value
    ]
    if missing:
        raise ValueError("Missing configuration: " + ", ".join(missing))

    return Settings(aws_region=region, model_id=model_id)
