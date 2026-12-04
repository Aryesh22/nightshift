"""The structured domain: the model states documented restrictions, the controller writes precondition and strategy."""

import json
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, seed, settings, strategies as st

from nightshift.contracts import domain as domains
from nightshift.contracts.domain import DomainError
from nightshift.pipeline.contracts_stage import (
    domain_samples, precondition_results, predicate_over_x, validate_predicate,
)

TOYCODEC = Path(__file__).resolve().parents[1] / "benchmarks/tasks/toycodec/repo"
LINE_BREAKS = domains.LINE_BREAKS

INI = {"type": "dict",
       "keys": {"type": "str", "rules": ["non_empty", "no_surrounding_whitespace", "no_line_breaks", {"excludes": "[]"}]},
       "values": {"type": "dict",
                  "keys": {"type": "str", "rules": ["non_empty", {"excludes": "="}, {"not_startswith": [";", "#", "["]}]},
                  "values": {"type": "str", "rules": ["no_line_breaks"]}}}
VERSION = {"type": "str", "rules": [{"pattern": r"v?[0-9]+(\.[0-9]+)*(rc|a|b)?[0-9]*", "ignore_case": True}]}


def test_loose_spellings_normalize_to_the_vocabulary():
    parsed = domains.parse_domain({"type": "String", "rules": [
        "no line breaks", "Non-Empty", {"rule": "excludes", "value": "=="}, {"regex": "[a-z]+", "ignore_case": True},
        "isidentifier", {"max_len": 5}, "non_empty"]})
    assert parsed == {"type": "str", "rules": sorted(
        ["no_line_breaks", "non_empty", {"excludes": "="}, {"pattern": "[a-z]+", "ignore_case": True}, "identifier",
         {"max_length": 5}], key=lambda r: domains.dumps(r) if isinstance(r, dict) else '"' + r + '"')}
    assert domains.parse_domain({"type": "mapping", "keys": "str", "values": {"type": "integer", "minimum": 0},
                                 "rules": ["non_empty"]}) == {
        "type": "dict", "min_size": 1, "keys": {"type": "str", "rules": []}, "values": {"type": "int", "min": 0}}


@pytest.mark.parametrize("raw, message", [
    ({"type": "str", "rules": ["sorted"]}, "domain: unknown str rule 'sorted'"),
    ({"type": "dict", "keys": {"type": "str"}}, "domain: a dict domain needs \"keys\" and \"values\""),
    ({"type": "dict", "keys": {"type": "list", "items": {"type": "str"}}, "values": {"type": "str"}}, "hashable"),
    ({"type": "list", "items": {"type": "str", "rules": [{"pattern": "("}]}}, "domain.items: pattern '(' is not a valid"),
    ({"type": "tuple"}, "type must be one of"),
    ({"type": "str", "rules": [{"min_length": 3}, {"max_length": 2}]}, "min_length is larger than max_length"),
    ({"type": "str", "rules": [{"excludes": ""}]}, "excludes needs the characters"),
])
def test_malformed_domains_are_refused_with_the_place_and_the_fix(raw, message):
    with pytest.raises(DomainError, match=message.replace("(", r"\(").replace("'", "'")):
        domains.parse_domain(raw)


@pytest.mark.parametrize("raw, inside, outside", [
    ({"type": "str", "rules": ["no_line_breaks", "non_empty"]}, ["a b", " ", "x=y"], ["", "a\rb", "\x85", "a "]),
    ({"type": "str", "rules": ["identifier"]}, ["A", "_x1", "é"], ["0", "", " a", "a-b"]),
    ({"type": "str", "rules": ["no_surrounding_whitespace", {"not_startswith": ["#", ";"]}]}, ["a b", ""], [" a", "#c", ";d"]),
    (VERSION, ["1.0", "V2.3RC1", "1.2.0b"], ["1.0-", "x1", "1٠"]),
    (INI, [{"s": {"k": " v "}}, {}], [{" s": {}}, {"s]": {}}, {"s": {"#k": "v"}}, {"s": {"k": "a\nb"}}, {"": {}}]),
    ({"type": "list", "items": {"type": "int", "min": 0, "max": 9}, "max_size": 2}, [[], [0, 9]], [[-1], [10], [1, 2, 3], [True]]),
    ({"type": "float", "min": 0}, [0.0, 1.5], [-1.0, 1]),  # nan and inf are never literals, so never inputs
])
def test_the_compiled_precondition_is_a_safe_predicate_that_states_the_domain(raw, inside, outside):
    precondition = domains.compile_precondition(domains.parse_domain(raw))
    validate_predicate(precondition)
    assert predicate_over_x(precondition) == precondition  # already over x, regexes already ASCII-only
    results = precondition_results(precondition, [repr(v) for v in inside + outside])
    assert results == [True] * len(inside) + [False] * len(outside), precondition


@pytest.mark.parametrize("raw", [
    {"type": "dict", "keys": {"type": "str", "rules": [{"excludes": "="}, "no_line_breaks"]},
     "values": {"type": "str", "rules": ["no_line_breaks"]}},
    {"type": "dict", "keys": {"type": "str", "rules": ["identifier"]}, "values": {"type": "str"}},
    VERSION,
    {"type": "list", "items": {"type": "str", "rules": ["non_empty", {"excludes": ","}]}, "min_size": 1},
])
def test_the_compiled_strategy_generates_inside_the_domain(raw):
    domain = domains.parse_domain(raw)
    samples = domain_samples(domain, count=30)
    assert samples
    results = precondition_results(domains.compile_precondition(domain), samples)
    assert sum(r is True for r in results) >= 0.8 * len(samples)


def test_refinement_adds_one_rule_to_one_part():
    domain = domains.parse_domain(INI)
    assert domains.parts(domain) == ["x", "keys", "values", "values.keys", "values.values"]
    revised = domains.add_rule(domain, ["values", "keys"], "no_surrounding_whitespace")
    assert "no_surrounding_whitespace" in revised["values"]["keys"]["rules"] and domain == domains.parse_domain(INI)
    with pytest.raises(DomainError, match="already has the rule"):
        domains.add_rule(domain, ["keys"], "non_empty")
    with pytest.raises(DomainError, match="part items does not exist"):
        domains.add_rule(domain, ["items"], "non_empty")
    assert domains.add_rule(domain, [], "non_empty")["min_size"] == 1
    assert not domains.is_unrestricted(domain)
    assert domains.is_unrestricted(domains.parse_domain({"type": "dict", "keys": "str", "values": "str"}))


def test_a_compiled_domain_never_shrinks_outside_itself():
    # toycodec, 2026-12-04: with the model's precondition (keys restricted, values not) Hypothesis shrank to
    # the out-of-domain value '\r' in 16 of 30 seeds, and review rightly rejected it; the real bug (values lose
    # their surrounding spaces) was lost. Compiled from the documented domain, every minimal failure is inside it.
    sys.path.insert(0, str(TOYCODEC))
    try:
        from toycodec import decode, encode
    finally:
        sys.path.remove(str(TOYCODEC))
    domain = domains.parse_domain({"type": "dict", "keys": {"type": "str", "rules": [{"excludes": "="}, "no_line_breaks"]},
                                   "values": {"type": "str", "rules": ["no_line_breaks"]}})
    namespace = {"st": st}
    exec(domains.compile_strategy(domain), namespace)
    inside = eval("lambda x: " + domains.compile_precondition(domain), {"re": __import__("re")})
    minimal = []
    for s in range(8):
        found = {}

        @seed(s)
        @settings(max_examples=200, deadline=None, database=None, suppress_health_check=list(HealthCheck))
        @given(namespace["inputs"]())
        def roundtrip(x):
            assume(inside(x))
            if decode(encode(x)) != x:
                found["x"] = x
                raise AssertionError

        with pytest.raises(AssertionError):
            roundtrip()
        minimal.append(found["x"])
    assert all(not any(c in LINE_BREAKS for c in v) for x in minimal for v in x.values())
    assert all(v != v.strip() for x in minimal for v in x.values() if decode(encode(x)) != x)


def test_a_grammar_is_one_pattern_and_excluded_characters_may_be_listed():
    # Seen live: a grammar split into several "pattern" rules written as prose, and "excludes": ["[", "]"].
    with pytest.raises(DomainError, match="at most one pattern rule"):
        domains.parse_domain({"type": "str", "rules": [{"pattern": "v|V optional prefix"}, {"pattern": "[0-9]+"}]})
    assert domains.parse_domain({"type": "str", "rules": [{"excludes": ["[", "]"]}]})["rules"] == [{"excludes": "[]"}]


def test_excludes_takes_characters_not_words():
    with pytest.raises(DomainError, match="reads as words"):
        domains.parse_domain({"type": "str", "rules": [{"excludes": "lone surrogates"}]})
    assert domains.parse_domain({"type": "str", "rules": [{"excludes": " \t=#"}]})["rules"] == [{"excludes": " \t=#"}]


def test_words_for_unsupported_forms_point_to_the_grammar_pattern():
    # vercanon: told only to "list characters", the model squeezed the unsupported forms into ".post1devch!".
    with pytest.raises(DomainError, match=r'already outside a "pattern".*never turn words into characters'):
        domains.parse_domain({"type": "str", "rules": [
            {"excludes": "post-releases (.post1), dev releases (.dev1), epochs (1!2.0)"}]})


def test_a_rule_a_documented_input_contradicts_is_dropped(tmp_path):
    # vercanon: {"excludes": ".post1devch!"} banned the '.' of every version, so the domain accepted no input and
    # the contract was lost. The rule contradicts the documentation's own inputs, so it goes, not the domain.
    from tests.test_core_v11 import versions_bundle, versions_contract
    from nightshift.pipeline.contracts_stage import parse_contracts

    grammar = {"pattern": r"v?[0-9]+(\.[0-9]+)+(rc|a|b)?[0-9]*", "ignore_case": True}
    payload = versions_contract(None)
    payload["contracts"][0].pop("precondition")
    payload["contracts"][0]["domain"] = {"type": "str", "rules": [{"excludes": ".post1devch!"}, grammar]}
    [contract] = parse_contracts(payload, versions_bundle(tmp_path), "verlib", 1)
    assert json.loads(contract.domain)["rules"] == [grammar]
    assert any("{'excludes': '.post1devch!'} on part x rejects the documented input" in e for e in contract.exclusions)


def test_a_rejected_documented_input_is_explained_by_part_and_rule():
    domain = domains.parse_domain({"type": "dict", "keys": {"type": "str", "rules": ["non_empty"]},
                                   "values": {"type": "dict", "keys": {"type": "str"},
                                              "values": {"type": "str", "rules": ["no_surrounding_whitespace"]}}})
    assert domains.explain_rejection(domain, {"server": {"motd": "  welcome  "}}) == (
        "the rule 'no_surrounding_whitespace' on part values.values rejects '  welcome  '")
    assert domains.explain_rejection(domain, {"server": {"host": "example.org"}}) is None
    assert domains.parse_domain({"type": "str", "rules": [
        {"excludes": "any line-boundary character (anything str.splitlines() splits on)"}]})["rules"] == ["no_line_breaks"]
