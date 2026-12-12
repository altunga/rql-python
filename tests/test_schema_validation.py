"""Unit tests for RqlSchemaValidationService: fields, operators, values and functions."""

from __future__ import annotations

from rql.metadata.schema import RqlField, RqlMetadata
from rql.models.dtos import RqlValidationResult
from rql.services.schema_validation_service import (
    RqlSchemaValidationService,
    function_name,
    is_function_value,
)


def metadata() -> RqlMetadata:
    return RqlMetadata(
        fields=[
            RqlField("status", "text", ["Open", "In Progress", "Closed"]),
            RqlField("summary", "text", []),
            RqlField("votes", "number", []),
            RqlField("created", "date", []),
            RqlField("active", "boolean", []),
        ]
    )


def service() -> RqlSchemaValidationService:
    return RqlSchemaValidationService(metadata())


def check(rql: str) -> RqlValidationResult:
    return service().validate(rql)


def test_empty_and_whitespace_queries_are_valid() -> None:
    for empty in (None, "", "   "):
        result = check(empty) if empty is not None else service().validate(None)
        assert result.valid is True
        assert result.errors == []


def test_syntax_errors_come_from_the_syntax_service() -> None:
    result = check("status =")
    assert result.valid is False
    assert len(result.errors) == 1
    assert "Expected value" in result.errors[0]
    assert result.normalized_rql is None


def test_a_valid_query_is_normalized() -> None:
    result = check("status = 'Open' and votes > 3 order by created desc")
    assert result.valid is True
    assert result.errors == []
    # the normalizer quotes every value, numbers included
    assert result.normalized_rql == '(status = "Open" AND votes > "3") ORDER BY created DESC'


def test_unknown_field_suggests_the_closest_name() -> None:
    result = check('statuz = "Open"')
    assert result.valid is False
    assert result.errors == ['Unknown field "statuz"; did you mean "status"?']


def test_unknown_field_lists_the_schema_when_nothing_is_close() -> None:
    result = check('nmae = "Open"')
    assert result.valid is False
    assert result.errors == [
        'Unknown field "nmae"; the schema has status, summary, votes, created, active'
    ]


def test_unknown_order_by_field_is_reported() -> None:
    result = check("status = 'Open' order by votes desc, nmae asc")
    assert result.valid is False
    assert result.errors == ['Unknown field "nmae"; the schema has status, summary, votes, created, active']


def test_operator_outside_the_schema_is_reported() -> None:
    meta = RqlMetadata(
        fields=[RqlField("status", "text", [])],
        operators=["=", "!=", "~"],
    )
    result = RqlSchemaValidationService(meta).validate("status in ('Open')")
    assert result.valid is False
    assert result.errors[0].startswith('Operator "in" is not allowed by the schema')


def test_contains_needs_a_text_field() -> None:
    assert check('votes ~ "1"').errors == [
        'Operator "~" needs a text field, but "votes" is a number field'
    ]
    assert check('created !~ "2026"').errors == [
        'Operator "!~" needs a text field, but "created" is a date field'
    ]
    assert check('summary ~ "bug"').valid is True


def test_ordered_comparison_needs_a_field_that_can_be_ordered() -> None:
    assert check("active > true").errors == [
        'Operator ">" cannot compare the true/false field "active"'
    ]


def test_values_must_fit_the_field_type() -> None:
    assert check('votes = "many"').errors == [
        '"many" is not a number, but "votes" is a number field'
    ]
    assert check("votes > 3").valid is True
    assert check('created = "yesterday"').errors == [
        '"yesterday" is not an ISO date or a date function, but "created" is a date field'
    ]
    assert check('created >= "2026-01-01"').valid is True
    assert check('active = maybe').errors == [
        '"maybe" is not true or false, but "active" is a boolean field'
    ]
    assert check("active = false").valid is True


def test_values_must_be_declared_by_the_field() -> None:
    assert check('status = "Urgent"').errors == [
        '"Urgent" is not a value of "status" (Open, In Progress, Closed)'
    ]
    assert check('status in ("Open", "Urgent")').errors == [
        '"Urgent" is not a value of "status" (Open, In Progress, Closed)'
    ]
    # a field without allowed values takes any text
    assert check('summary = "anything"').valid is True


def test_empty_and_null_need_is_or_equals() -> None:
    assert check("status is empty").valid is True
    assert check("status is not null").valid is True
    assert check('status in ("Open", EMPTY)').errors == [
        'EMPTY and NULL need "is" or "is not", not "in"'
    ]


def test_unknown_functions_are_reported() -> None:
    assert check("created >= now()").valid is True
    result = check("created >= noww()")
    assert result.valid is False
    assert result.errors[0].startswith('Unknown function "noww" (known: ')
    assert check('summary ~ membersOf("team")').valid is True


def test_function_values_are_recognised() -> None:
    assert is_function_value("__fn:startOfDay(-7)")
    assert not is_function_value("startOfDay(-7)")
    assert function_name("__fn:startOfDay(-7)") == "startofday"


def test_one_bad_field_in_two_branches_is_one_error() -> None:
    result = check('statuz = "Open" or (statuz = "Closed" and votes > 1)')
    assert result.errors == ['Unknown field "statuz"; did you mean "status"?']


def test_an_empty_schema_only_checks_syntax() -> None:
    result = RqlSchemaValidationService(RqlMetadata()).validate("anything = 1")
    assert result.valid is True


def test_metadata_is_required() -> None:
    with __import__("pytest").raises(ValueError):
        RqlSchemaValidationService(None)  # type: ignore[arg-type]
