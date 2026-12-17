"""The release check's own rules (scripts/release_check.py), and that the release set points at real files."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("release_check", ROOT / "scripts" / "release_check.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


def test_every_file_in_the_release_set_exists_and_says_what_it_guards():
    from tests import release_set
    assert len(release_set.RELEASE_SET) >= 25
    for f, _core, guards in release_set.RELEASE_SET:
        assert (ROOT / "tests" / "tier2" / f).exists(), f
        assert len(guards) > 15, f
    assert set(release_set.files("core")) < set(release_set.files("full"))


def test_repeated_runs_fold_into_one_moment():
    assert rc.moment_of("t.py::test_x[2]") == "t.py::test_x"
    assert rc.moment_of("t.py::test_x[case-3]") == "t.py::test_x[case]"
    assert rc.moment_of("t.py::test_x[SKIP-False]") == "t.py::test_x[SKIP-False]"
    assert rc.moment_of("t.py::test_x") == "t.py::test_x"


def test_two_of_three_passes_and_one_of_three_does_not():
    m = rc.fold([{"t.py::a[1]": "pass", "t.py::a[2]": "fail", "t.py::a[3]": "pass",
                  "t.py::b[1]": "fail", "t.py::b[2]": "fail", "t.py::b[3]": "pass", "t.py::c": "skip"}])
    assert rc.verdict(m["t.py::a"]) and not rc.verdict(m["t.py::b"]) and "t.py::c" not in m


def test_a_single_run_failure_gets_its_other_attempts(monkeypatch):
    calls = []

    def fake(targets):
        calls.append(list(targets))
        if len(calls) == 1:
            return {"t.py::flaky": "fail", "t.py::solid": "pass", "t.py::broken": "fail"}
        return {"t.py::flaky": "pass", "t.py::broken": "fail"}
    monkeypatch.setattr(rc, "run_pytest", fake)
    m = rc.check(["t.py"], log=lambda *_: None)
    assert rc.verdict(m["t.py::flaky"]) and rc.verdict(m["t.py::solid"]) and not rc.verdict(m["t.py::broken"])
    assert len(calls) == 3 and "t.py::solid" not in calls[1]          # only the failed ones are rerun


def test_compared_with_the_last_run():
    now = {"a": {"pass": 3, "fail": 0}, "b": {"pass": 0, "fail": 3}, "c": {"pass": 0, "fail": 3}, "d": {"pass": 3, "fail": 0}}
    last = {"moments": {"a": {"ok": True}, "b": {"ok": True}, "c": {"ok": False}, "d": {"ok": False}}}
    assert dict((n, l) for l, n in rc.compare(now, last)) == {"a": "ok", "b": "REGRESSED", "c": "STILL FAILS", "d": "FIXED"}
    assert dict((n, l) for l, n in rc.compare(now, None))["b"] == "FAILS"
