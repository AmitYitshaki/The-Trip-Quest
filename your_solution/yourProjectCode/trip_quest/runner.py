"""Run the planning team on one scenario, validate both products and save them."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trip_quest.agents.travel_agent import TravelAgent
from trip_quest.config import OUTPUT_DIR
from trip_quest.llm import LLMClient
from trip_quest.models import FeasiblePlan, InfeasiblePlan, Scenario
from trip_quest.output import save_outputs
from trip_quest.repository import TravelRepository
from trip_quest.services.validation import validate_alternatives, validate_output_schema, validate_plan
from trip_quest.trace import validate_trace


@dataclass(frozen=True)
class ScenarioRun:
    """One complete scenario run with the files that were written for it."""

    scenario_id: str
    plan: FeasiblePlan | InfeasiblePlan
    trace: list[dict[str, Any]]
    plan_path: Path | None = None
    trace_path: Path | None = None
    usage: dict[str, int] | None = None
    calls: int = 0
    by_agent: dict[str, int] | None = None


def usage_by_agent(client: LLMClient) -> dict[str, int]:
    """Total tokens per agent and round, taken from the recorded model calls."""
    totals: dict[str, int] = {}
    for record in client.call_records:
        context = record.context
        key = f"{context.agent if context else 'unknown'}:r{context.round if context else '?'}"
        totals[key] = totals.get(key, 0) + record.usage.get("totalTokens", 0)
    return totals


def check_products(
    plan: FeasiblePlan | InfeasiblePlan,
    trace: list[dict[str, Any]],
    scenario: Scenario,
    *,
    repository: TravelRepository | None = None,
) -> list[str]:
    """Check schema, constraints or alternatives and the trace before anything is written."""
    problems = [
        item.message for item in validate_output_schema(plan.model_dump(mode="json", exclude_none=True))
    ]
    if isinstance(plan, FeasiblePlan):
        problems += [item.message for item in validate_plan(plan, scenario, repository=repository)]
    else:
        problems += [item.message for item in validate_alternatives(plan.alternatives, scenario, repository=repository)]
    problems += validate_trace(trace, plan.status)
    return problems


def run_scenario(
    scenario_id: str,
    *,
    repository: TravelRepository | None = None,
    client: LLMClient | None = None,
    output_dir: Path = OUTPUT_DIR,
    save: bool = True,
) -> ScenarioRun:
    """Load the scenario, run the lead agent, verify the products and write the output pair."""
    catalog = repository if repository is not None else TravelRepository()
    llm = client if client is not None else LLMClient()
    scenario = catalog.load_scenario(scenario_id)
    plan, trace = TravelAgent(llm, catalog).run(scenario)
    problems = check_products(plan, trace, scenario, repository=catalog)
    if problems:
        raise ValueError(f"{scenario_id}: " + "; ".join(problems))
    plan_path = trace_path = None
    if save:
        plan_path, trace_path = save_outputs(plan, trace, scenario_id, output_dir)
    return ScenarioRun(
        scenario_id=scenario_id,
        plan=plan,
        trace=trace,
        plan_path=plan_path,
        trace_path=trace_path,
        usage=llm.reported_usage,
        calls=len(llm.call_records),
        by_agent=usage_by_agent(llm),
    )
