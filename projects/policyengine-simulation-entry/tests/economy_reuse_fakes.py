"""An in-memory session for sequential keyed economy submissions."""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from economy_service_fakes import FakeStore
from policyengine_simulation_persistence import EconomyRunStore
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.sql import Select, operators
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    Grouping,
)

_SQL_CONSTANTS = {"false": False, "true": True, "null": None}


def _matches(clause, row):
    if isinstance(clause, Grouping):
        return _matches(clause.element, row)
    if isinstance(clause, BooleanClauseList):
        matches = (_matches(part, row) for part in clause.clauses)
        if clause.operator is operators.and_:
            return all(matches)
        if clause.operator is operators.or_:
            return any(matches)
    elif isinstance(clause, BinaryExpression):
        left = row[clause.left.key]
        right = (
            clause.right.value
            if isinstance(clause.right, BindParameter)
            else _SQL_CONSTANTS[str(clause.right).lower()]
        )
        if clause.operator is operators.is_:
            return left is right
        if clause.operator in (operators.eq, operators.ne):
            return clause.operator(left, right)
        if clause.operator is operators.in_op:
            return left in right
    msg = f"Unsupported test selection: {clause}"
    raise NotImplementedError(msg)


class _ReuseSession:
    """Run the INSERT conflict and SELECT predicates for sequential pending rows.

    Concurrency, failed runs and database constraints belong to the marked
    PostgreSQL tests.
    """

    def __init__(self):
        self.rows = defaultdict(list)

    def begin_nested(self):
        snapshot = {name: rows.copy() for name, rows in self.rows.items()}
        return Mock(rollback=lambda: self._restore(snapshot))

    def _restore(self, snapshot):
        self.rows.clear()
        self.rows.update(snapshot)

    def execute(self, statement):
        if isinstance(statement, Insert):
            rows = self.rows[statement.table.name]
            columns = statement._post_values_clause.inferred_target_elements
            values = {"forced": False, **statement.compile().params}
            matched = any(
                all(row[column] == values[column] for column in columns) for row in rows
            )
            if matched:
                return Mock(one_or_none=lambda: None)
            rows.append(values)
            return Mock(one_or_none=lambda: SimpleNamespace(**values))
        if isinstance(statement, Select):
            (table,) = statement.get_final_froms()
            matched = [
                SimpleNamespace(**row)
                for row in self.rows[table.name]
                if _matches(statement.whereclause, row)
            ]
            if len(matched) <= 1:
                return Mock(one_or_none=lambda: next(iter(matched), None))
        msg = f"Unsupported test query or result: {statement}"
        raise NotImplementedError(msg)


class ReusingEconomyStore(FakeStore):
    """Use the real persistence lookups for writes, with catalog and Modal faked."""

    def __init__(self):
        super().__init__()
        session = _ReuseSession()
        self.persistence = EconomyRunStore(lambda: nullcontext(session))

    def find_or_create_report(self, report):
        return self.persistence.find_or_create_report(report)
