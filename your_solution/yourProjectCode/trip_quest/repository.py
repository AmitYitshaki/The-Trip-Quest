"""Read and index the supplied travel catalog and scenarios."""

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TypeVar

from pydantic import TypeAdapter, ValidationError

from trip_quest.config import DATA_DIR, SCENARIOS_DIR
from trip_quest.models import (
    Activity,
    Destination,
    DestinationRules,
    Direction,
    DocumentRule,
    Hotel,
    RoomType,
    Scenario,
    TransportOption,
    WorldRules,
)


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CatalogItem = TypeVar("CatalogItem", TransportOption, Hotel, Activity)
DataType = TypeVar("DataType")


@dataclass(frozen=True)
class WorldData:
    transport: dict[str, TransportOption]
    hotels: dict[str, Hotel]
    activities: dict[str, Activity]
    rules: WorldRules


def read_json(path: Path, data_type: TypeAdapter[DataType]) -> DataType:
    try:
        return data_type.validate_json(path.read_bytes())
    except FileNotFoundError as error:
        raise FileNotFoundError(f"Missing travel data file: {path}") from error
    except ValidationError as error:
        raise ValueError(f"Invalid travel data in {path}: {error}") from error


def index_catalog(items: list[CatalogItem], path: Path) -> dict[str, CatalogItem]:
    result = {}
    for item in items:
        if item.id in result:
            raise ValueError(f"Duplicate ID {item.id!r} in {path}")
        result[item.id] = item
    return result


class TravelRepository:
    def __init__(self, data_dir: Path = DATA_DIR, scenarios_dir: Path = SCENARIOS_DIR):
        self.data_dir = Path(data_dir)
        self.scenarios_dir = Path(scenarios_dir)
        self._world: WorldData | None = None

    def load_scenario(self, scenario_id: str) -> Scenario:
        if not re.fullmatch(r"s[0-9]+", scenario_id):
            raise ValueError(f"Invalid scenario ID: {scenario_id!r}")
        path = self.scenarios_dir / f"{scenario_id}.json"
        scenario = read_json(path, TypeAdapter(Scenario))
        if scenario.scenario_id != scenario_id:
            raise ValueError(f"Scenario ID in {path} does not match {scenario_id!r}")
        return scenario

    def _load_world(self) -> WorldData:
        if self._world is None:
            transport_path = self.data_dir / "transport.json"
            hotels_path = self.data_dir / "hotels.json"
            activities_path = self.data_dir / "activities.json"
            transport = read_json(transport_path, TypeAdapter(list[TransportOption]))
            hotels = read_json(hotels_path, TypeAdapter(list[Hotel]))
            activities = read_json(activities_path, TypeAdapter(list[Activity]))
            rules = read_json(self.data_dir / "rules.json", TypeAdapter(WorldRules))
            for catalog in (transport, hotels, activities):
                for item in catalog:
                    if item.city not in rules.destinations:
                        raise ValueError(f"Catalog item {item.id!r} refers to unknown destination {item.city!r}")
            self._world = WorldData(
                transport=index_catalog(transport, transport_path),
                hotels=index_catalog(hotels, hotels_path),
                activities=index_catalog(activities, activities_path),
                rules=rules,
            )
        return self._world

    def load_world(self) -> WorldData:
        """Return a snapshot; callers cannot mutate the shared catalog cache."""
        return deepcopy(self._load_world())

    def get_transport(self, transport_id: str) -> TransportOption:
        return self._load_world().transport[transport_id].model_copy(deep=True)

    def get_hotel(self, hotel_id: str) -> Hotel:
        return self._load_world().hotels[hotel_id].model_copy(deep=True)

    def get_room_capacity(self, room_type: RoomType) -> int:
        return self._load_world().rules.room_types[room_type]

    def get_activity(self, activity_id: str) -> Activity:
        return self._load_world().activities[activity_id].model_copy(deep=True)

    def get_destination_rules(self, destination: Destination) -> DestinationRules:
        return self._load_world().rules.destinations[destination].model_copy(deep=True)

    def get_world_rules(self) -> WorldRules:
        """Read timing and destination rules without copying the entire travel catalog."""
        return self._load_world().rules.model_copy(deep=True)

    def get_document_rule(self, doc_id: str) -> DocumentRule:
        return self._load_world().rules.documents[doc_id].model_copy(deep=True)

    def list_transport(
        self, destination: Destination, direction: Direction, travel_date: date
    ) -> list[TransportOption]:
        weekday = WEEKDAYS[travel_date.weekday()]
        return [
            item.model_copy(deep=True) for item in self._load_world().transport.values()
            if item.city == destination and item.direction == direction and weekday in item.days
        ]

    def list_hotels(self, destination: Destination) -> list[Hotel]:
        return [
            hotel.model_copy(deep=True) for hotel in self._load_world().hotels.values()
            if hotel.city == destination
        ]

    def list_activities(self, destination: Destination, travel_date: date) -> list[Activity]:
        weekday = WEEKDAYS[travel_date.weekday()]
        return [
            activity.model_copy(deep=True) for activity in self._load_world().activities.values()
            if activity.city == destination and weekday in activity.days
        ]
