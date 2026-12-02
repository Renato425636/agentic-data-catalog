"""Catalog data model, loaded from YAML."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any

import yaml


class Sensitivity(IntEnum):
    """Ordered from least to most restricted."""

    PUBLIC = 0
    INTERNAL = 1
    PII = 2
    RESTRICTED = 3

    @classmethod
    def parse(cls, value: str) -> Sensitivity:
        return cls[value.upper()]


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    description: str
    sensitivity: Sensitivity


@dataclass(frozen=True)
class Table:
    name: str
    domain: str
    owner: str
    layer: str
    description: str
    columns: dict[str, Column]
    freshness_minutes: int | None = None
    upstream: tuple[str, ...] = ()
    quality: tuple[dict[str, str], ...] = ()

    @property
    def max_sensitivity(self) -> Sensitivity:
        return max(c.sensitivity for c in self.columns.values())


@dataclass(frozen=True)
class GroupAccess:
    clear: frozenset[Sensitivity]
    masked: frozenset[Sensitivity] = frozenset()


@dataclass
class Catalog:
    tables: dict[str, Table]
    principals: dict[str, frozenset[str]] = field(default_factory=dict)
    access: dict[str, GroupAccess] = field(default_factory=dict)

    def table(self, name: str) -> Table:
        try:
            return self.tables[name.lower()]
        except KeyError:
            raise KeyError(f"unknown table: {name}") from None

    def downstream(self, name: str) -> list[str]:
        return sorted(t.name for t in self.tables.values() if name in t.upstream)

    @classmethod
    def from_yaml(cls, path: str | Path) -> Catalog:
        raw: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        tables = {
            name.lower(): Table(
                name=name.lower(),
                domain=spec["domain"],
                owner=spec["owner"],
                layer=spec["layer"],
                description=" ".join(spec["description"].split()),
                freshness_minutes=spec.get("freshness_minutes"),
                upstream=tuple(u.lower() for u in spec.get("upstream", [])),
                quality=tuple(spec.get("quality", [])),
                columns={
                    col.lower(): Column(
                        name=col.lower(),
                        type=c["type"],
                        description=c["description"],
                        sensitivity=Sensitivity.parse(c["sensitivity"]),
                    )
                    for col, c in spec["columns"].items()
                },
            )
            for name, spec in raw.get("tables", {}).items()
        }
        principals = {p: frozenset(spec.get("groups", [])) for p, spec in raw.get("principals", {}).items()}
        access = {
            g: GroupAccess(
                clear=frozenset(Sensitivity.parse(s) for s in spec.get("clear", [])),
                masked=frozenset(Sensitivity.parse(s) for s in spec.get("masked", [])),
            )
            for g, spec in raw.get("access", {}).items()
        }
        catalog = cls(tables=tables, principals=principals, access=access)
        catalog._check_lineage()
        return catalog

    def _check_lineage(self) -> None:
        for t in self.tables.values():
            for u in t.upstream:
                if u not in self.tables:
                    raise ValueError(f"{t.name} declares unknown upstream {u}")
