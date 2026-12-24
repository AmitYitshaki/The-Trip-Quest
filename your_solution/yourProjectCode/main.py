"""Command-line entry point for The Trip Quest."""

import argparse
import json
from pathlib import Path

from trip_quest.config import BASELINE_RUNS_DIR
from trip_quest.llm import DEFAULT_MAX_TOKENS, BedrockRequestError
from trip_quest.repository import TravelRepository


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a positive integer") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description="The Trip Quest")
    subcommands = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subcommands.add_parser("inspect", help="Inspect the supplied travel data")
    inspect_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), default="s1")
    subcommands.add_parser("check-bedrock", help="Run the short Bedrock connection check")
    baseline_parser = subcommands.add_parser("baseline", help="Run the single-agent experiment")
    baseline_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), required=True)
    baseline_parser.add_argument("--max-tokens", type=positive_int, default=DEFAULT_MAX_TOKENS)
    validation_parser = subcommands.add_parser("baseline-validate", help="Check saved baseline responses offline")
    validation_parser.add_argument("--run-dir", type=Path, help="Check one run directory instead of all saved runs")
    args = parser.parse_args()

    if args.command == "check-bedrock":
        from check_bedrock import main as check_connection

        return check_connection()

    try:
        if args.command == "baseline-validate":
            from trip_quest.baseline_validation import validate_saved_runs

            run_dirs = [args.run_dir] if args.run_dir else sorted(
                path.parent for path in BASELINE_RUNS_DIR.glob("*/response.txt")
            )
            if not run_dirs:
                raise ValueError(f"No saved responses in {BASELINE_RUNS_DIR}")
            reports = validate_saved_runs(run_dirs)
            output = [{"run": path.name, "report": report} for path, report in zip(run_dirs, reports, strict=True)]
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0

        repository = TravelRepository()
        scenario = repository.load_scenario(args.scenario)
        if args.command == "baseline":
            from trip_quest.baseline import SingleTravelAgent
            from trip_quest.llm import LLMClient

            result = SingleTravelAgent(LLMClient(), repository, max_tokens=args.max_tokens).run(scenario)
            print(f"Raw response: {result.raw_response_path}")
            print(f"Run details: {result.run_details_path}")
            print(f"Stop reason: {result.response.stop_reason}")
            print(f"Token usage: {result.response.usage}")
            return 0

        world = repository.load_world()
    except (BedrockRequestError, ValueError, OSError) as error:
        print(f"{args.command} failed: {error}")
        return 1

    print(scenario.title)
    print(f"Travelers: {len(scenario.travelers)}")
    print(f"Group budget: {scenario.group_budget_ils:,.0f} {scenario.currency}")
    print(f"Travel catalog: {len(world.transport)} transport options, "
          f"{len(world.hotels)} hotels, {len(world.activities)} activities")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
