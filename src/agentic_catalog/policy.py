"""Column-level access decisions.

The agent never decides what it may read. It asks the catalog, which applies
the same rules a human analyst is subject to: each column has a sensitivity
class, each group may read some classes in clear text and some masked, and a
principal gets the most permissive grant among its groups.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from agentic_catalog.models import Catalog, Sensitivity


class Access(StrEnum):
    CLEAR = "clear"
    MASKED = "masked"
    DENIED = "denied"


@dataclass(frozen=True)
class ColumnDecision:
    table: str
    column: str
    sensitivity: Sensitivity
    access: Access


def column_access(catalog: Catalog, principal: str, table: str, column: str) -> ColumnDecision:
    groups = catalog.principals.get(principal)
    if groups is None:
        raise PermissionError(f"unknown principal: {principal}")
    col = catalog.table(table).columns.get(column.lower())
    if col is None:
        raise KeyError(f"unknown column: {table}.{column}")

    grants = [catalog.access[g] for g in groups if g in catalog.access]
    if any(col.sensitivity in g.clear for g in grants):
        decision = Access.CLEAR
    elif any(col.sensitivity in g.masked for g in grants):
        decision = Access.MASKED
    else:
        decision = Access.DENIED
    return ColumnDecision(table.lower(), col.name, col.sensitivity, decision)


def table_access(catalog: Catalog, principal: str, table: str) -> dict[str, Access]:
    return {
        name: column_access(catalog, principal, table, name).access for name in catalog.table(table).columns
    }
