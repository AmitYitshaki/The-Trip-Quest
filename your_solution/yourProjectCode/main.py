"""Command-line entry point for The Trip Quest."""

import argparse

from trip_quest.repository import TravelRepository


def main() -> int:
    parser = argparse.ArgumentParser(description="The Trip Quest")
    subcommands = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subcommands.add_parser("inspect", help="Inspect the supplied travel data")
    inspect_parser.add_argument("--scenario", choices=("s1", "s2", "s3", "s4"), default="s1")
    subcommands.add_parser("check-bedrock", help="Run the short Bedrock connection check")
    args = parser.parse_args()

    if args.command == "check-bedrock":
        from check_bedrock import main as check_connection

        return check_connection()

    repository = TravelRepository()
    scenario = repository.load_scenario(args.scenario)
    world = repository.load_world()
    print(scenario.title)
    print(f"Travelers: {len(scenario.travelers)}")
    print(f"Group budget: {scenario.group_budget_ils:,.0f} {scenario.currency}")
    print(f"Travel catalog: {len(world.transport)} transport options, "
          f"{len(world.hotels)} hotels, {len(world.activities)} activities")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
