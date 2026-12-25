"""Command-line entry point for The Trip Quest."""

import argparse
import json
import sys
from pathlib import Path

from trip_quest.config import BASELINE_RUNS_DIR
from trip_quest.llm import DEFAULT_MAX_TOKENS, BedrockRequestError, InvalidModelResponse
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
    # Hebrew output on a Windows console whose code page is not UTF-8 should not crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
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
    agent_parser = subcommands.add_parser("agent-check", help="Run one isolated stage-3 agent check")
    agent_parser.add_argument("--agent", choices=("logistics", "itinerary", "budget", "travel"), required=True)
    agent_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"))
    agent_parser.add_argument(
        "--dry-run", action="store_true", help="Write test_input.json without calling the model",
    )
    run_parser = subcommands.add_parser("run", help="Run the agent team and save the output files")
    run_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), help="One scenario (default s1)")
    run_parser.add_argument("--all", action="store_true", help="Run all four scenarios")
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

        if args.command == "agent-check":
            from trip_quest.agent_checks import DEFAULT_SCENARIOS, check_directory, prepare_check, save_check
            from trip_quest.llm import LLMClient

            repository = TravelRepository()
            scenario_id = args.scenario or DEFAULT_SCENARIOS[args.agent]
            scenario = repository.load_scenario(scenario_id)
            context, run = prepare_check(args.agent, scenario, repository)
            client = None if args.dry_run else LLMClient()
            decision = None if client is None else run(client)
            input_path, output_path = save_check(args.agent, context, decision, check_directory(args.agent))
            print(f"Scenario: {scenario_id}")
            print(f"Agent: {args.agent}")
            print(f"Input: {input_path}")
            if decision is None:
                return 0
            print(f"Output: {output_path}")
            print(f"Action: {decision.action}")
            print(f"Summary: {decision.summary}")
            print(f"Token usage: {client.reported_usage}")
            print(f"Model calls: {len(client.call_records)}")
            return 0

        if args.command == "run":
            from trip_quest.models import InfeasiblePlan
            from trip_quest.runner import run_scenario

            scenario_ids = ("s1", "s2", "s3", "s4") if args.all else (args.scenario or "s1",)
            failed = False
            for scenario_id in scenario_ids:
                try:
                    result = run_scenario(scenario_id)
                except (BedrockRequestError, InvalidModelResponse, ValueError, OSError) as error:
                    print(f"{scenario_id}: failed: {error}")
                    failed = True
                    continue
                usage = result.usage or {}
                print(
                    f"{scenario_id}: {result.plan.status} | {result.plan_path.name} | "
                    f"{result.trace_path.name} | tokens {usage.get('totalTokens', 0)} | calls {result.calls}"
                )
                if result.by_agent:
                    print(f"  tokens by agent/round: {result.by_agent}")
                if isinstance(result.plan, InfeasiblePlan):
                    print(f"  question: {result.plan.question_for_human}")
            return 1 if failed else 0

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
    except (BedrockRequestError, InvalidModelResponse, ValueError, OSError) as error:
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
