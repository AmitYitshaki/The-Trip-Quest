"""Command-line entry point for The Trip Quest."""

import argparse

from trip_quest.llm import DEFAULT_MAX_TOKENS
from trip_quest.repository import TravelRepository


def main() -> int:
    parser = argparse.ArgumentParser(description="The Trip Quest")
    subcommands = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subcommands.add_parser("inspect", help="Inspect the supplied travel data")
    inspect_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), default="s1")
    subcommands.add_parser("check-bedrock", help="Run the short Bedrock connection check")
    baseline_parser = subcommands.add_parser("baseline", help="Run the single-agent experiment")
    baseline_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), required=True)
    baseline_parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    args = parser.parse_args()

    if args.command == "check-bedrock":
        from check_bedrock import main as check_connection

        return check_connection()

    repository = TravelRepository()
    scenario = repository.load_scenario(args.scenario)
    if args.command == "baseline":
        from trip_quest.baseline import SingleTravelAgent
        from trip_quest.llm import BedrockRequestError, LLMClient

        try:
            result = SingleTravelAgent(LLMClient(), repository, max_tokens=args.max_tokens).run(scenario)
        except (BedrockRequestError, ValueError, OSError) as error:
            print(f"Baseline run failed: {error}")
            return 1
        print(f"Raw response: {result.raw_response_path}")
        print(f"Run details: {result.run_details_path}")
        print(f"Stop reason: {result.response.stop_reason}")
        print(f"Token usage: {result.response.usage}")
        return 0

    world = repository.load_world()
    print(scenario.title)
    print(f"Travelers: {len(scenario.travelers)}")
    print(f"Group budget: {scenario.group_budget_ils:,.0f} {scenario.currency}")
    print(f"Travel catalog: {len(world.transport)} transport options, "
          f"{len(world.hotels)} hotels, {len(world.activities)} activities")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
