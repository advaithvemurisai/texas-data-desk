"""Per-city context for agents, computed by code: datasets, date coverage and category catalogs.

PLAN (agent architecture): each worker's prompt holds its city's schema, data dictionary and
full category catalog with counts, so agents don't spend tool calls exploring. The catalog lists
every category value of a table with its row count and the first and last year it appears
(type names change over time, e.g. the Dallas 311 department suffixes). Everything here comes
from data/registry.yaml and the warehouse the agent queries, never from eval material
(CLAUDE.md rule 3).
"""

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tdd_api.warehouse import Warehouse


@dataclass(frozen=True)
class TableSpec:
    city: str
    dataset_id: str  # data/registry.yaml id
    table: str
    date_column: str  # the analysis date (crime: occurrence, SA: report date; 311: creation)
    categories: tuple[tuple[str, ...], ...]  # column groups to catalog, one listing each


TABLES = (
    TableSpec("dallas", "dallas_311", "stg_dallas_311", "created_at", (("service_request_type",),)),
    TableSpec(
        "dallas",
        "dallas_police",
        "stg_dallas_police_offenses",
        "occurred_date",
        (("nibrs_group", "nibrs_code", "nibrs_crime"),),
    ),
    TableSpec(
        "dallas",
        "dallas_shelter",
        "stg_dallas_shelter",
        "intake_date",
        (("intake_type", "intake_subtype"), ("animal_type",), ("outcome_type",)),
    ),
    TableSpec("austin", "austin_311", "stg_austin_311", "created_at", (("sr_type_desc",),)),
    TableSpec(
        "austin",
        "austin_nibrs",
        "stg_austin_nibrs",
        "occurred_date",
        (("nibrs_code", "nibrs_desc"),),
    ),
    TableSpec("san_antonio", "sa_311", "stg_sa_311", "opened_at", (("category", "type_name"),)),
    TableSpec(
        "san_antonio",
        "sa_offenses",
        "stg_sa_offenses",
        "reported_date",
        (("nibrs_group", "nibrs_code_name"),),
    ),
    TableSpec(
        "houston",
        "houston_nibrs",
        "stg_houston_nibrs",
        "occurred_date",
        (("nibrs_class", "nibrs_description"),),
    ),
)

CITIES = ("dallas", "austin", "san_antonio", "houston")


def _registry(root: Path) -> dict[str, dict[str, Any]]:
    data = yaml.safe_load((root / "data" / "registry.yaml").read_text())
    return {d["id"]: d for d in data["datasets"]}


def _fmt(value: object) -> str:
    return "(blank)" if value is None or value == "" else str(value)


def table_section(warehouse: Warehouse, spec: TableSpec, entry: dict[str, Any] | None) -> str:
    d = spec.date_column
    first, last, rows = warehouse.query(
        f"select min({d})::date, max({d})::date, count(*) from {spec.table}"
    ).rows[0]
    lines = [f"### {spec.table}"]
    if entry:
        lines.append(f"{entry.get('title', '')}. Grain: {entry.get('grain', '')}.")
    lines.append(f"Date column `{d}`: {first} to {last}, {rows:,} rows.")
    for cols in spec.categories:
        col_list = ", ".join(cols)
        result = warehouse.query(  # catalogs exceed the agent's 100-row cap
            f"select {col_list}, count(*) as n, min(year({d})), max(year({d}))"
            f" from {spec.table} group by all order by {col_list}",
            max_rows=5_000,
        ).rows
        lines.append(f"\n{col_list} | rows | years ({len(result)} values):")
        for *labels, n, y0, y1 in result:
            years = f"{y0}" if y0 == y1 else f"{y0}-{y1}"
            lines.append(f"- {' | '.join(_fmt(v) for v in labels)} | {n:,} | {years}")
    return "\n".join(lines)


def city_catalog(warehouse: Warehouse, root: Path, city: str) -> str:
    """Datasets, date coverage and category catalogs for one city, as prompt text."""
    if city not in CITIES:
        raise ValueError(f"unknown city {city!r}")
    registry = _registry(root)
    sections = [
        table_section(warehouse, spec, registry.get(spec.dataset_id))
        for spec in TABLES
        if spec.city == city
    ]
    return f"## {city} datasets and category catalog\n\n" + "\n\n".join(sections)


def coverage_dates(warehouse: Warehouse) -> dict[str, tuple[dt.date, dt.date]]:
    """First and last analysis date per table."""
    out = {}
    for spec in TABLES:
        first, last = warehouse.query(
            f"select min({spec.date_column})::date, max({spec.date_column})::date from {spec.table}"
        ).rows[0]
        out[spec.table] = (first, last)
    return out


def coverage_text(warehouse: Warehouse) -> str:
    """One line per table: city, analysis date column and its range (for the system prompt)."""
    dates = coverage_dates(warehouse)
    return "\n".join(
        f"- {s.table} ({s.city}): `{s.date_column}` {dates[s.table][0]} to {dates[s.table][1]}"
        for s in TABLES
    )
