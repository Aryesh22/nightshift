"""A documented input domain as data: the model chooses restrictions, the controller writes the code.

Contract extraction used to ask the model for a Python precondition. Across the benchmark's runs that one
step caused every recall miss (analysis of 2026-12-04): a predicate missing a documented restriction let
Hypothesis shrink to an input outside the domain, which review then rightly rejected while the real bug was
lost; a predicate that did not parse, or accepted no input, dropped the contract or left no passing control.

A domain is a small JSON tree over the input x: its type and, per part (a dict's keys, its values, a list's
items), the documented restrictions from a fixed vocabulary. This module compiles one domain into both the
precondition and the Hypothesis strategy, so the two always agree, neither can be malformed, and inputs are
generated inside the domain instead of being filtered into it. Refinement adds one rule to one part.
"""

from __future__ import annotations

import copy
import json
import re

# Everything str.splitlines() splits on.
LINE_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85  "

TYPES = ("str", "int", "float", "bool", "none", "dict", "list")
_TYPE_ALIASES = {"string": "str", "text": "str", "integer": "int", "boolean": "bool", "null": "none", "nonetype": "none",
                 "dictionary": "dict", "mapping": "dict", "map": "dict", "object": "dict", "array": "list",
                 "sequence": "list"}

# str restrictions without a parameter, and the spellings a model may use for them.
FLAG_RULES = ("non_empty", "no_line_breaks", "no_surrounding_whitespace", "identifier", "ascii")
_FLAG_ALIASES = {
    "nonempty": "non_empty", "not_empty": "non_empty",
    "no_line_boundaries": "no_line_breaks", "no_line_boundary_characters": "no_line_breaks", "no_newlines": "no_line_breaks",
    "single_line": "no_line_breaks", "no_linebreaks": "no_line_breaks",
    "no_leading_or_trailing_whitespace": "no_surrounding_whitespace", "no_leading_trailing_whitespace": "no_surrounding_whitespace",
    "stripped": "no_surrounding_whitespace", "isidentifier": "identifier", "python_identifier": "identifier",
    "is_identifier": "identifier", "ascii_only": "ascii", "isascii": "ascii",
}
# str restrictions with a parameter: rule name -> the type of its value.
PARAM_RULES = {"excludes": str, "not_startswith": list, "pattern": str, "min_length": int, "max_length": int}
_PARAM_ALIASES = {"exclude": "excludes", "excluded_characters": "excludes", "must_not_contain": "excludes",
                  "not_contains": "excludes", "excludes_characters": "excludes", "does_not_start_with": "not_startswith",
                  "not_starting_with": "not_startswith", "regex": "pattern", "grammar": "pattern", "fullmatch": "pattern",
                  "min_len": "min_length", "max_len": "max_length"}
_PARAM_VALUE_KEYS = ("value", "chars", "characters", "prefixes", "regex", "n")

VOCABULARY = """A domain is JSON over x, the first API's input, never Python:
{"type": "str", "rules": [...]} | {"type": "dict", "keys": <domain>, "values": <domain>} |
{"type": "list", "items": <domain>} | {"type": "int", "min": 0, "max": 9} | {"type": "float"} | {"type": "bool"} |
{"type": "none"}. A dict or list may also have "min_size"/"max_size".
str rules: "non_empty"; "no_line_breaks" (none of the characters str.splitlines() splits on);
"no_surrounding_whitespace" (s == s.strip()); "identifier" (s.isidentifier()); "ascii";
{"excludes": "chars that must not appear"}; {"not_startswith": ["#", ";"]};
{"pattern": "one regular expression the whole string must match (re.fullmatch), for a documented grammar,
written as a regex, never as a description", "ignore_case": true};
{"min_length": 1}; {"max_length": 10}.
Put each documented restriction on the part it restricts: a dict's keys, its values, a nested dict's keys."""


class DomainError(ValueError):
    pass


def _rule_name(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", name.strip().lower())


def _normalize_rule(raw) -> dict | str:
    if isinstance(raw, str):
        name = _rule_name(raw)
        name = _FLAG_ALIASES.get(name, name)
        if name in FLAG_RULES:
            return name
        raise DomainError(f"unknown str rule {raw!r}; flag rules are {', '.join(FLAG_RULES)}, and "
                          f"{', '.join(PARAM_RULES)} take a value, e.g. {{\"excludes\": \"=\"}}")
    if not isinstance(raw, dict) or not raw:
        raise DomainError(f"a rule is a name such as \"non_empty\" or an object such as {{\"excludes\": \"=\"}}, not {raw!r}")
    entries = {_rule_name(k): v for k, v in raw.items() if isinstance(k, str)}
    ignore_case = bool(entries.pop("ignore_case", False))
    if "rule" in entries:  # {"rule": "excludes", "value": "="}
        name = _rule_name(str(entries.pop("rule")))
        name = _FLAG_ALIASES.get(name, _PARAM_ALIASES.get(name, name))
        if name in FLAG_RULES and not any(k in entries for k in _PARAM_VALUE_KEYS):
            return name
        value = next((entries[k] for k in _PARAM_VALUE_KEYS if k in entries), entries.get(name))
        entries = {name: value}
    if len(entries) != 1:
        raise DomainError(f"a rule object names one rule, e.g. {{\"excludes\": \"=\"}}, not {raw!r}")
    [(name, value)] = entries.items()
    name = _FLAG_ALIASES.get(name, _PARAM_ALIASES.get(name, name))
    if name in FLAG_RULES and value in (True, None):
        return name
    if name not in PARAM_RULES:
        raise DomainError(f"unknown str rule {name!r}; rules with a value are {', '.join(PARAM_RULES)}")
    expected = PARAM_RULES[name]
    if expected is list and isinstance(value, str):
        value = [value]
    if name == "excludes" and isinstance(value, list) and all(isinstance(c, str) for c in value):
        value = "".join(value)  # ["[", "]"] for "[]"
    if expected is int and type(value) is not int or expected is str and not isinstance(value, str) or (
            expected is list and not (isinstance(value, list) and value and all(isinstance(p, str) and p for p in value))):
        raise DomainError(f"rule {name!r} takes {'a non-empty list of strings' if expected is list else expected.__name__}, "
                          f"not {value!r}")
    if name in ("min_length", "max_length") and value < 0:
        raise DomainError(f"{name} cannot be negative")
    if name == "excludes":
        if not value:
            raise DomainError("excludes needs the characters that must not appear")
        if len(re.findall(r"[^\W\d_]{3,}", value)) >= 2 and re.search(r"\s", value):
            # "any line-boundary character (anything str.splitlines() splits on)" has one reading.
            if re.search(r"line[- ]?(?:break|boundar|ending|separator)|newline|splitlines", value, re.IGNORECASE):
                return "no_line_breaks"
            # "lone surrogates" would exclude the letters l, o, n, e, s, u, r, g, a, t. Told only to list
            # characters, the model squeezed "post-releases (.post1), dev releases (.dev1)" into ".post1devch!",
            # which banned the '.' in every version (vercanon, 2026-12-04).
            raise DomainError(f"excludes lists single characters that never appear, but {value!r} reads as words. Forms "
                              "the documentation calls unsupported are already outside a \"pattern\" for the "
                              "supported grammar, so drop this rule; never turn words into characters to exclude. A "
                              "restriction no rule can express goes in \"unmodeled\"")
        value = "".join(dict.fromkeys(value))
    if name == "pattern":
        try:
            re.compile(value, _regex_flags(ignore_case))
        except re.error as exc:
            raise DomainError(f"pattern {value!r} is not a valid regular expression: {exc}") from exc
        return {"pattern": value, "ignore_case": ignore_case}
    return {name: value}


def _regex_flags(ignore_case: bool) -> int:
    return re.ASCII | (re.IGNORECASE if ignore_case else 0)


def _size(node: dict, raw: dict, where: str):
    for key in ("min_size", "max_size"):
        if key in raw:
            value = raw[key]
            if type(value) is not int or value < 0:
                raise DomainError(f"{where}: {key} must be a non-negative integer")
            node[key] = value


def _bound(value, kind: str, where: str):
    if kind == "int" and type(value) is not int or kind == "float" and type(value) not in (int, float):
        raise DomainError(f"{where}: bounds of an {kind} must be numbers of that type")
    return value


def parse_domain(raw, where: str = "domain") -> dict:
    """The normalized domain, or DomainError naming what is wrong and where."""
    if isinstance(raw, str):
        name = _TYPE_ALIASES.get(raw.strip().lower(), raw.strip().lower())
        if name in TYPES and name not in ("dict", "list"):
            raw = {"type": name}
        else:
            raise DomainError(f"{where}: write a domain object such as {{\"type\": \"str\", \"rules\": []}}, not {raw!r}")
    if not isinstance(raw, dict):
        raise DomainError(f"{where}: a domain is an object with a \"type\", not {type(raw).__name__}")
    kind = raw.get("type")
    kind = _TYPE_ALIASES.get(str(kind).strip().lower(), str(kind).strip().lower()) if kind is not None else None
    if kind not in TYPES:
        raise DomainError(f"{where}: type must be one of {', '.join(TYPES)}, not {raw.get('type')!r}")
    node: dict = {"type": kind}
    rules = raw.get("rules", [])
    if not isinstance(rules, list):
        rules = [rules]
    if kind == "str":
        normalized = []
        for rule in rules:
            try:
                rule = _normalize_rule(rule)
            except DomainError as exc:
                raise DomainError(f"{where}: {exc}") from None
            if rule not in normalized:
                normalized.append(rule)
        if sum(isinstance(r, dict) and "pattern" in r for r in normalized) > 1:
            raise DomainError(f"{where}: a str part has at most one pattern rule; write the whole documented grammar as "
                              "one regular expression that the entire string matches, e.g. "
                              "\"[0-9]{4}-[0-9]{2}-[0-9]{2}\" for dates such as 2024-01-31")
        node["rules"] = sorted(normalized, key=lambda r: json.dumps(r, sort_keys=True))
        lengths = {next(iter(r)): r[next(iter(r))] for r in normalized if isinstance(r, dict) and "pattern" not in r}
        if lengths.get("min_length", 0) > lengths.get("max_length", lengths.get("min_length", 0)):
            raise DomainError(f"{where}: min_length is larger than max_length")
        return node
    flags = [_rule_name(r) for r in rules if isinstance(r, str)]
    if kind in ("dict", "list"):
        _size(node, raw, where)
        if any(_FLAG_ALIASES.get(f, f) == "non_empty" for f in flags):
            node["min_size"] = max(1, node.get("min_size", 0))
        if node.get("min_size", 0) > node.get("max_size", node.get("min_size", 0)):
            raise DomainError(f"{where}: min_size is larger than max_size")
        if kind == "dict":
            for part in ("keys", "values"):
                if part not in raw:
                    raise DomainError(f"{where}: a dict domain needs \"keys\" and \"values\" domains")
                node[part] = parse_domain(raw[part], f"{where}.{part}")
            if node["keys"]["type"] not in ("str", "int", "bool", "none", "float"):
                raise DomainError(f"{where}.keys: dict keys must be a hashable scalar type")
        else:
            if "items" not in raw:
                raise DomainError(f"{where}: a list domain needs an \"items\" domain")
            node["items"] = parse_domain(raw["items"], f"{where}.items")
        return node
    if kind in ("int", "float"):
        for key, aliases in (("min", ("min", "minimum", "min_value")), ("max", ("max", "maximum", "max_value"))):
            value = next((raw[a] for a in aliases if a in raw and raw[a] is not None), None)
            if value is not None:
                node[key] = _bound(value, kind, where)
        if "min" in node and "max" in node and node["min"] > node["max"]:
            raise DomainError(f"{where}: min is larger than max")
        if kind == "float":
            node["finite"] = raw.get("finite", True) is not False
    return node


def dumps(domain: dict) -> str:
    """Canonical text, as stored on a contract (and therefore part of its hash)."""
    return json.dumps(domain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def loads(text: str) -> dict:
    return parse_domain(json.loads(text))


def is_unrestricted(domain: dict) -> bool:
    """True when the domain states only types: no rule, bound or size anywhere."""
    if domain.get("rules") or any(k in domain for k in ("min", "max", "min_size", "max_size")):
        return False
    return all(is_unrestricted(domain[part]) for part in ("keys", "values", "items") if part in domain)


def node_at(domain: dict, path: list[str]) -> dict:
    node = domain
    for step in path:
        if step not in ("keys", "values", "items") or step not in node:
            parts = [p for p in ("keys", "values", "items") if p in node]
            raise DomainError(f"part {'.'.join(path) or 'x'} does not exist: at {step!r} the {node['type']} domain has "
                              + (f"the parts {', '.join(parts)}" if parts else "no parts"))
        node = node[step]
    return node


def parts(domain: dict, path: tuple[str, ...] = ()) -> list[str]:
    """Every part's path, written as refinement expects it: "x", "keys", "values.keys", ..."""
    names = [".".join(path) or "x"]
    for step in ("keys", "values", "items"):
        if step in domain:
            names += parts(domain[step], (*path, step))
    return names


def add_rule(domain: dict, path: list[str], rule) -> dict:
    """A copy of `domain` with one more restriction on one part (a str rule, or a bound/size)."""
    revised = copy.deepcopy(domain)
    node = node_at(revised, path)
    where = ".".join(path) or "x"
    if node["type"] == "str":
        normalized = _normalize_rule(rule)
        if normalized in node["rules"]:
            raise DomainError(f"part {where} already has the rule {normalized!r}, so it excludes nothing new")
        node["rules"] = sorted([*node["rules"], normalized], key=lambda r: json.dumps(r, sort_keys=True))
        return parse_domain(revised)
    if not isinstance(rule, dict):
        if node["type"] in ("dict", "list") and _rule_name(str(rule)) in ("non_empty", "nonempty", "not_empty"):
            node["min_size"] = max(1, node.get("min_size", 0))
            return parse_domain(revised)
        raise DomainError(f"part {where} is a {node['type']}: its restrictions are "
                          + ("min/max" if node["type"] in ("int", "float") else "min_size/max_size" if node["type"] in ("dict", "list")
                             else "none") + ", given as an object such as {\"min\": 0}")
    for key, value in rule.items():
        node[key] = value
    return parse_domain(revised)


# --- compilation -------------------------------------------------------------------------------------------

def _str_condition(rule, var: str, fresh) -> str:
    if rule == "non_empty":
        return f"{var} != ''"
    if rule == "no_line_breaks":
        return f"({var} == '' or {var}.splitlines() == [{var}])"
    if rule == "no_surrounding_whitespace":
        return f"{var} == {var}.strip()"
    if rule == "identifier":
        return f"{var}.isidentifier()"
    if rule == "ascii":
        return f"{var}.isascii()"
    [(name, value)] = [(k, v) for k, v in rule.items() if k != "ignore_case"]
    if name == "excludes":
        c = fresh("c")
        return f"not any({c} in {var} for {c} in {value!r})"
    if name == "not_startswith":
        return f"not {var}.startswith({tuple(value)!r})"
    if name == "pattern":
        flags = "re.ASCII | re.IGNORECASE" if rule.get("ignore_case") else "re.ASCII"
        return f"re.fullmatch({value!r}, {var}, flags={flags}) is not None"
    if name == "min_length":
        return f"len({var}) >= {value}"
    return f"len({var}) <= {value}"


def compile_precondition(domain: dict) -> str:
    """A Python expression over x that is True exactly for inputs in the domain."""
    counter = iter(range(1, 10_000))

    def fresh(prefix: str) -> str:
        return f"{prefix}{next(counter)}"

    def condition(node: dict, var: str) -> str:
        kind = node["type"]
        if kind == "str":
            parts = [f"isinstance({var}, str)", *(_str_condition(r, var, fresh) for r in node["rules"])]
        elif kind == "int":
            parts = [f"isinstance({var}, int)", f"not isinstance({var}, bool)"]
        elif kind == "float":
            parts = [f"isinstance({var}, float)"] + ([f"abs({var}) <= 1.7976931348623157e+308"] if node.get("finite", True) else [])
        elif kind == "bool":
            parts = [f"isinstance({var}, bool)"]
        elif kind == "none":
            parts = [f"{var} is None"]
        elif kind == "dict":
            k, v = fresh("k"), fresh("v")
            parts = [f"isinstance({var}, dict)",
                     f"all({condition(node['keys'], k)} and {condition(node['values'], v)} for {k}, {v} in {var}.items())"]
        else:
            i = fresh("i")
            parts = [f"isinstance({var}, list)", f"all({condition(node['items'], i)} for {i} in {var})"]
        if "min" in node:
            parts.append(f"{var} >= {node['min']!r}")
        if "max" in node:
            parts.append(f"{var} <= {node['max']!r}")
        if "min_size" in node:
            parts.append(f"len({var}) >= {node['min_size']}")
        if "max_size" in node:
            parts.append(f"len({var}) <= {node['max_size']}")
        return "(" + " and ".join(parts) + ")" if len(parts) > 1 else parts[0]

    expression = condition(domain, "x")
    return expression[1:-1] if expression.startswith("(") and expression.endswith(")") and _balanced(expression[1:-1]) else expression


def _balanced(text: str) -> bool:
    depth = 0
    for char in text:
        depth += char == "("
        depth -= char == ")"
        if depth < 0:
            return False
    return depth == 0


def _strategy(node: dict) -> str:
    kind = node["type"]
    if kind == "str":
        rules = node["rules"]
        flags = {r for r in rules if isinstance(r, str)}
        params = {k: v for r in rules if isinstance(r, dict) for k, v in r.items() if k != "ignore_case"}
        excluded = "".join(dict.fromkeys((LINE_BREAKS if "no_line_breaks" in flags else "") + params.get("excludes", "")))
        codec = "ascii" if "ascii" in flags else "utf-8"
        alphabet = f"st.characters(codec={codec!r}" + (f", exclude_characters={excluded!r})" if excluded else ")")
        restricted = bool(excluded) or codec == "ascii"
        if "pattern" in params:
            pattern = next(r for r in rules if isinstance(r, dict) and "pattern" in r)
            flags_source = "re.ASCII | re.IGNORECASE" if pattern["ignore_case"] else "re.ASCII"
            text = (f"st.from_regex(re.compile({params['pattern']!r}, {flags_source}), fullmatch=True"
                    + (f", alphabet={alphabet})" if restricted else ")"))
        elif "identifier" in flags:
            if codec == "ascii":
                text = "st.from_regex(re.compile('[A-Za-z_][A-Za-z0-9_]*'), fullmatch=True)"
            else:
                # Python identifiers start with a letter, letter number or "_" and continue with those, marks,
                # digits and connectors (the XID properties, approximately); `\w` also admits other numbers.
                excluded_arg = f", exclude_characters={excluded!r}" if excluded else ""
                start = f"st.characters(categories=('Lu', 'Ll', 'Lt', 'Lm', 'Lo', 'Nl'), include_characters='_'{excluded_arg})"
                rest = (f"st.text(st.characters(categories=('Lu', 'Ll', 'Lt', 'Lm', 'Lo', 'Nl', 'Mn', 'Mc', 'Nd', 'Pc')"
                        f"{excluded_arg}))")
                text = f"st.tuples({start}, {rest}).map(''.join)"
        else:
            minimum = max(1 if "non_empty" in flags else 0, params.get("min_length", 0))
            sizes = (f", min_size={minimum}" if minimum else "") + (
                f", max_size={params['max_length']}" if "max_length" in params else "")
            text = f"st.text({alphabet}{sizes})"
        # Stripping keeps a generated value inside the domain without discarding it.
        return text + (".map(str.strip)" if "no_surrounding_whitespace" in flags else "")
    if kind in ("int", "float"):
        bounds = "".join(f", {k}_value={node[k]!r}" for k in ("min", "max") if k in node)
        if kind == "int":
            return f"st.integers({bounds[2:]})"
        finite = ", allow_nan=False, allow_infinity=False" if node.get("finite", True) else ""
        return f"st.floats({(bounds + finite)[2:]})"
    if kind == "bool":
        return "st.booleans()"
    if kind == "none":
        return "st.none()"
    sizes = "".join(f", {k}={node[k]}" for k in ("min_size", "max_size") if k in node)
    if kind == "dict":
        return f"st.dictionaries({_strategy(node['keys'])}, {_strategy(node['values'])}{sizes})"
    return f"st.lists({_strategy(node['items'])}{sizes})"


def compile_strategy(domain: dict) -> str:
    """Strategy source defining inputs(), generating inputs inside the domain (the precondition stays the judge)."""
    return f"import re\n\n\ndef inputs():\n    return {_strategy(domain)}\n"


def patterns(domain: dict, path: tuple[str, ...] = ()) -> list[tuple[str, str, bool]]:
    """(part, pattern, ignore_case) for every pattern rule in the domain."""
    found = [(".".join(path) or "x", r["pattern"], r["ignore_case"]) for r in domain.get("rules", ())
             if isinstance(r, dict) and "pattern" in r]
    for step in ("keys", "values", "items"):
        if step in domain:
            found += patterns(domain[step], (*path, step))
    return found


def _rule_holds(rule, value: str) -> bool | None:
    """One str rule on one value; None for a pattern, which is checked out of process."""
    if rule == "non_empty":
        return value != ""
    if rule == "no_line_breaks":
        return not any(c in LINE_BREAKS for c in value)
    if rule == "no_surrounding_whitespace":
        return value == value.strip()
    if rule == "identifier":
        return value.isidentifier()
    if rule == "ascii":
        return value.isascii()
    [(name, parameter)] = [(k, v) for k, v in rule.items() if k != "ignore_case"]
    if name == "excludes":
        return not any(c in value for c in parameter)
    if name == "not_startswith":
        return not value.startswith(tuple(parameter))
    if name == "min_length":
        return len(value) >= parameter
    if name == "max_length":
        return len(value) <= parameter
    return None


def contradicted(domain: dict, value, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], object]]:
    """Every (part, rule) whose rule rejects its part of `value`. Patterns are left out: a model's regex is
    never matched in-process, and a grammar is not dropped for one input."""
    kind, found = domain["type"], []
    if kind == "str" and isinstance(value, str):
        found = [(path, rule) for rule in domain["rules"]
                 if not (isinstance(rule, dict) and "pattern" in rule) and _rule_holds(rule, value) is False]
    elif kind == "dict" and isinstance(value, dict):
        for key, item in value.items():
            found += contradicted(domain["keys"], key, (*path, "keys"))
            found += contradicted(domain["values"], item, (*path, "values"))
    elif kind == "list" and isinstance(value, (list, tuple)):
        for item in value:
            found += contradicted(domain["items"], item, (*path, "items"))
    return found


def without(domain: dict, items: list[tuple[tuple[str, ...], object]]) -> dict:
    """A copy of `domain` without the given (part, rule) pairs."""
    revised = copy.deepcopy(domain)
    for path, rule in items:
        node = node_at(revised, list(path))
        if rule in node.get("rules", []):
            node["rules"].remove(rule)
    return parse_domain(revised)


def explain_rejection(domain: dict, value, path: tuple[str, ...] = ()) -> str | None:
    """Which part and rule exclude `value`, e.g. "the rule 'no_surrounding_whitespace' on part values.values
    rejects '  welcome  '", or None. Pattern rules are skipped: a model's regex is never matched in-process."""
    where = ".".join(path) or "x"
    kind = domain["type"]
    expected = {"str": str, "int": int, "float": float, "bool": bool, "dict": dict, "list": list}.get(kind)
    if kind == "none" and value is not None or expected is not None and (not isinstance(value, expected) or (
            kind == "int" and isinstance(value, bool))):
        return f"part {where} must be a {kind}, but {value!r} is a {type(value).__name__}"
    if kind == "str":
        for rule in domain["rules"]:
            if _rule_holds(rule, value) is False:
                return f"the rule {rule!r} on part {where} rejects {value[:80]!r}"
    for bound, holds in (("min", lambda b: value >= b), ("max", lambda b: value <= b)):
        if kind in ("int", "float") and bound in domain and not holds(domain[bound]):
            return f"the bound {bound}={domain[bound]!r} on part {where} rejects {value!r}"
    if kind in ("dict", "list"):
        for size, holds in (("min_size", lambda b: len(value) >= b), ("max_size", lambda b: len(value) <= b)):
            if size in domain and not holds(domain[size]):
                return f"{size}={domain[size]} on part {where} rejects a {kind} of {len(value)} items"
        pairs = ([("keys", k) for k in value] + [("values", v) for v in value.values()] if kind == "dict"
                 else [("items", v) for v in value])
        for step, item in pairs:
            found = explain_rejection(domain[step], item, (*path, step))
            if found:
                return found
    return None
