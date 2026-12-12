"""RQL schema validation: checks a query against the fields, operators and values of a schema.

The syntax service only checks that a query parses. This one also checks that every field
exists, that each operator suits the field's type, and that each literal is a value the
field can hold, so a typo becomes an error instead of an empty result.
"""

from __future__ import annotations

import difflib

from rql.abstractions.services import IRqlNormalizer
from rql.ast.nodes import AndNode, FieldConditionNode, NotNode, OrNode, RqlQuery
from rql.ast.visitor import IRqlAstVisitor
from rql.exceptions import RqlParseException
from rql.metadata.schema import RqlField, RqlMetadata
from rql.models.dtos import RqlValidationResult
from rql.parser.rql_parser import RqlParser
from rql.services.normalizer import RqlNormalizer
from rql.strategies.operators import is_null_or_empty_token, try_parse_datetime

_NUMBER_TYPES: frozenset[str] = frozenset({"number", "int", "integer", "float", "decimal"})
_DATE_TYPES: frozenset[str] = frozenset({"date", "datetime"})
_BOOLEAN_TYPES: frozenset[str] = frozenset({"boolean", "bool"})
_TEXT_TYPES: frozenset[str] = frozenset(
    {"text", "string", "str", "user", "lookup", "collection", "list"}
)
_CONTAINS_OPERATORS: frozenset[str] = frozenset({"~", "!~"})
_ORDERED_OPERATORS: frozenset[str] = frozenset({"<", "<=", ">", ">="})
_LIST_OPERATORS: frozenset[str] = frozenset({"in", "not in", "was in", "was not in"})
_EQUALITY_OPERATORS: frozenset[str] = frozenset(
    {"=", "!=", "is", "is not", "was", "was not"}
)
_VALUE_OPERATORS: frozenset[str] = _LIST_OPERATORS | _EQUALITY_OPERATORS
_FUNCTION_PREFIX = "__fn:"


def is_function_value(value: str) -> bool:
    """Whether the parser turned this value into a function call (`__fn:now()`)."""
    return value.startswith(_FUNCTION_PREFIX)


def function_name(value: str) -> str:
    """Name of a function value, lowercased, without its arguments."""
    name = value[len(_FUNCTION_PREFIX) :]
    return name.split("(", 1)[0].strip().lower()


def _is_number(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


def _is_boolean(value: str) -> bool:
    return value.strip().lower() in ("true", "false", "0", "1")


class RqlSchemaValidationVisitor(IRqlAstVisitor[list[str]]):
    """Collects the schema errors of every condition in an RQL query."""

    def __init__(self, metadata: RqlMetadata) -> None:
        self._meta = metadata
        self._known_functions = sorted(f.name.lower() for f in metadata.functions)

    def visit_and(self, node: AndNode) -> list[str]:
        return node.left.accept(self) + node.right.accept(self)

    def visit_or(self, node: OrNode) -> list[str]:
        return node.left.accept(self) + node.right.accept(self)

    def visit_not(self, node: NotNode) -> list[str]:
        return node.operand.accept(self)

    def visit_field_condition(self, node: FieldConditionNode) -> list[str]:
        field = self._meta.get_field(node.field)
        if field is None:
            return [self.unknown_field(node.field)]

        errors: list[str] = []
        if not self._operator_allowed(node.operator):
            allowed = ", ".join(op.upper() if len(op) > 1 else op for op in self._meta.operators)
            errors.append(
                f'Operator "{node.operator}" is not allowed by the schema (allowed: {allowed})'
            )
        if node.operator in _CONTAINS_OPERATORS and field.type not in _TEXT_TYPES:
            errors.append(
                f'Operator "{node.operator}" needs a text field, '
                f'but "{field.name}" is a {field.type} field'
            )
        if node.operator in _ORDERED_OPERATORS and field.type in _BOOLEAN_TYPES:
            errors.append(
                f'Operator "{node.operator}" cannot compare the true/false field "{field.name}"'
            )
        if errors:
            return errors  # the operator decides how the value is read: one message is enough
        errors.extend(self._value_errors(field, node))
        return errors

    def unknown_field(self, name: str) -> str:
        """Message for a field the schema does not declare, with the closest name it has."""
        known = [f.name for f in self._meta.fields]
        close = difflib.get_close_matches(name, known, n=1, cutoff=0.6)
        if close:
            return f'Unknown field "{name}"; did you mean "{close[0]}"?'
        listed = ", ".join(known[:8])
        more = ", …" if len(known) > 8 else ""
        return f'Unknown field "{name}"; the schema has {listed}{more}'

    def _operator_allowed(self, operator: str) -> bool:
        allowed = {op.lower() for op in self._meta.operators}
        return operator.lower() in allowed

    def _value_errors(self, field: RqlField, node: FieldConditionNode) -> list[str]:
        errors: list[str] = []
        for value in node.values:
            if is_function_value(value):
                name = function_name(value)
                if self._known_functions and name not in self._known_functions:
                    errors.append(
                        f'Unknown function "{name}" '
                        f"(known: {', '.join(self._known_functions)})"
                    )
                continue
            if is_null_or_empty_token(value):
                if node.operator not in ("is", "is not", "=", "!="):
                    errors.append(
                        f'EMPTY and NULL need "is" or "is not", not "{node.operator}"'
                    )
                continue
            if field.allowed_values and node.operator in _VALUE_OPERATORS:
                allowed = {v.lower() for v in field.allowed_values}
                if value.lower() not in allowed:
                    errors.append(
                        f'"{value}" is not a value of "{field.name}" '
                        f"({self._listed(field.allowed_values)})"
                    )
                continue
            if field.type in _NUMBER_TYPES and not _is_number(value):
                errors.append(
                    f'"{value}" is not a number, but "{field.name}" is a {field.type} field'
                )
            elif field.type in _DATE_TYPES and try_parse_datetime(value) is None:
                errors.append(
                    f'"{value}" is not an ISO date or a date function, '
                    f'but "{field.name}" is a {field.type} field'
                )
            elif field.type in _BOOLEAN_TYPES and not _is_boolean(value):
                errors.append(
                    f'"{value}" is not true or false, '
                    f'but "{field.name}" is a {field.type} field'
                )
        return errors

    @staticmethod
    def _listed(values: list[str]) -> str:
        listed = ", ".join(values[:6])
        return f"{listed}, …" if len(values) > 6 else listed


class RqlSchemaValidationService:
    """Validates an RQL string against schema metadata, on top of the syntax checks."""

    def __init__(
        self,
        metadata: RqlMetadata,
        normalizer: IRqlNormalizer | None = None,
    ) -> None:
        if metadata is None:
            raise ValueError("metadata must not be None")
        self._meta = metadata
        self._normalizer = normalizer or RqlNormalizer()

    def validate(self, rql: str | None) -> RqlValidationResult:
        if rql is None or not rql.strip():
            return RqlValidationResult(valid=True)
        try:
            query = RqlParser.parse(rql)
        except RqlParseException as ex:
            return RqlValidationResult(valid=False, errors=[str(ex)])

        errors = self.schema_errors(query)
        return RqlValidationResult(
            valid=not errors,
            errors=errors,
            normalized_rql=None if errors else self._normalizer.normalize(query),
        )

    def schema_errors(self, query: RqlQuery) -> list[str]:
        """Schema errors of a parsed query, each message once, in the query's field order."""
        if not self._meta.fields:
            return []  # no schema to check against: the syntax checks are all there is
        visitor = RqlSchemaValidationVisitor(self._meta)
        errors: list[str] = []
        if query.where is not None:
            errors.extend(query.where.accept(visitor))
        if query.order_by is not None:
            for sort_field in query.order_by.fields:
                if self._meta.get_field(sort_field.field) is None:
                    errors.append(visitor.unknown_field(sort_field.field))
        # one bad value under two branches is one error
        return list(dict.fromkeys(errors))
