"""The bundled benchmark's answer key must itself be correct.

For every task: the shipped code violates its documented promise (a counterexample exists
inside the documented domain), each reference fix satisfies that promise, the clean
control holds, and nothing in the agent-visible repo hints at the answer.
"""

import importlib.util
import json
import string
from pathlib import Path

import pytest
from hypothesis import HealthCheck, find, given, settings, strategies as st

ROOT = Path(__file__).resolve().parents[1] / "benchmarks"
MANIFEST = json.loads((ROOT / "manifest.json").read_text())
TASKS = {t["task_id"]: t for t in MANIFEST["tasks"]}
LINE_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85  "
FAST = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def load(task_id: str, fix: str | None = None):
    task = TASKS[task_id]
    base = ROOT / (task["fixes"][fix] if fix else task["path"])
    path = base / task["package"] / "__init__.py"
    spec = importlib.util.spec_from_file_location(f"bench_{task_id}_{fix or 'shipped'}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def no_breaks(extra: str = "", **kwargs):
    return st.text(alphabet=st.characters(blacklist_characters=LINE_BREAKS + extra), **kwargs)


def edge_free(s: str) -> bool:
    return bool(s) and s == s.strip()


toy_maps = st.dictionaries(no_breaks("="), no_breaks(), max_size=5)
env_maps = st.dictionaries(st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,8}", fullmatch=True), no_breaks(), max_size=5)
ini_names = no_breaks("[]", min_size=1).map(str.strip).filter(bool)
ini_keys = no_breaks("=", min_size=1).map(str.strip).filter(lambda k: bool(k) and k[0] not in ";#[")
ini_data = st.dictionaries(ini_names, st.dictionaries(ini_keys, no_breaks(), max_size=3), max_size=3)
pre_tags = st.sampled_from(["a", "b", "c", "rc", "alpha", "beta", "preview"]).flatmap(
    lambda t: st.sampled_from([t, t.upper(), t.capitalize()]))
versions = st.builds(
    lambda ws, prefix, release, pre: ws + prefix + ".".join(map(str, release)) + pre + ws,
    st.sampled_from(["", " "]), st.sampled_from(["", "v", "V"]),
    st.lists(st.integers(0, 30), min_size=1, max_size=4),
    st.one_of(st.just(""), st.builds(lambda a, tag, b, n: a + tag + b + n, st.sampled_from(["", "-", ".", "_"]),
                                     pre_tags, st.sampled_from(["", ".", "-"]),
                                     st.one_of(st.just(""), st.integers(0, 20).map(str)))),
)

PROMISES = {
    "decode-strips-value-whitespace": ("toycodec", toy_maps, lambda m, d: m.decode(m.encode(d)) == d),
    "slugify-fast-whitespace": ("toycodec", st.text(), lambda m, s: m.slugify_fast(s) == m.slugify(s)),
    "dump-env-edge-whitespace": ("envcodec", env_maps, lambda m, d: m.parse_env(m.dump_env(d)) == d),
    "normalize-version-prerelease": ("vercanon", versions, lambda m, v: m.normalize_version(v) == m.canonical_version(v)),
    "ini-value-whitespace-lost": ("iniparser", ini_data, lambda m, d: m.loads_ini(m.dumps_ini(d)) == d),
}


def test_manifest_lists_every_promise_once():
    defects = [d for t in MANIFEST["tasks"] for d in t["known_defects"]]
    assert sorted(defects) == sorted(PROMISES)
    for task in MANIFEST["tasks"]:
        assert set(task["fixes"]) == set(task["known_defects"])


@pytest.mark.parametrize("defect", sorted(PROMISES))
def test_shipped_code_breaks_its_documented_promise(defect):
    task_id, strategy, holds = PROMISES[defect]
    module = load(task_id)
    counterexample = find(strategy, lambda x: not holds(module, x), settings=settings(max_examples=2000, deadline=None))
    assert not holds(module, counterexample)


@pytest.mark.parametrize("defect", sorted(PROMISES))
def test_reference_fix_satisfies_the_promise(defect):
    task_id, strategy, holds = PROMISES[defect]
    module = load(task_id, defect)

    @FAST
    @given(strategy)
    def check(x):
        assert holds(module, x)

    check()


def test_clean_control_task_holds_its_promises():
    module = load("urlcanon")

    @FAST
    @given(st.text())
    def roundtrip(s):
        assert module.decode_component(module.encode_component(s)) == s

    roundtrip()
    for malformed in ("%", "%1", "%ZZ", "a%2", "%+1", "% 1", "%FF"):
        with pytest.raises(ValueError):
            module.decode_component(malformed)


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_agent_visible_repo_does_not_leak_the_answer_key(task_id):
    repo = ROOT / TASKS[task_id]["path"]
    for path in repo.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text().lower()
            for hint in ("bug", "fixme", "todo", "known defect", "answer key"):
                assert hint not in text, f"{path} mentions {hint!r}"
    assert set(string.ascii_lowercase) & set(TASKS[task_id]["package"])
