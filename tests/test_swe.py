import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("swe", Path(__file__).parent.parent / "bench" / "swe" / "swe.py")
swe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swe)


def test_the_interval_of_a_rate():
    low, high = swe.wilson(0, 36)
    assert low == 0 and high == pytest.approx(0.0964, abs=1e-4)
    assert swe.wilson(5, 50) == pytest.approx((0.0435, 0.2136), abs=1e-4)


def test_the_paired_test():
    assert swe.mcnemar(0, 0) == 1 and swe.mcnemar(5, 0) == 0.0625 and swe.mcnemar(3, 3) == 1


def test_the_sample_is_fixed_and_keeps_the_part_of_each_project():
    data = [
        {"repo": r, "instance_id": f"{r}-{n}"} for r, many in (("a", 200), ("b", 90), ("c", 10)) for n in range(many)
    ]
    sample = swe.choose(data, [])
    assert sample == swe.choose(data[::-1], [])
    assert [sum(i.startswith(r) for i in sample["test"]) for r in "abc"] == [40, 18, 2]
    assert not set(sample["test"]) & set(sample["tuning"])
    used = sample["test"][:2]
    assert not set(swe.choose(data, [], used)["test"]) & set(used)
    gone = sample["test"][0]
    again = swe.choose(data, [gone])
    assert gone not in again["test"] and len(again["test"]) == 60 and len(set(again["test"]) - set(sample["test"])) == 1


def test_the_kind_of_a_failure():
    row = {
        "resolved": False,
        "diff": "x",
        "real": {"a.py": ["f"]},
        "own": {"a.py": ["f"]},
        "fixes_issue": False,
        "error": "",
    }
    assert swe.kind(row) == "wrong change" and swe.kind(row | {"fixes_issue": True}) == "breaks other tests"
    assert swe.kind(row | {"own": {"a.py": ["g"]}}) == "wrong function"
    assert swe.kind(row | {"own": {"b.py": ["f"]}}) == "wrong file"
    assert swe.kind(row | {"diff": ""}) == "no change" and swe.kind(row | {"resolved": None}) == "not judged"
    assert swe.kind(row | {"resolved": None, "error": "IndentationError"}) == "the program failed"


def test_the_functions_of_a_patch(tmp_path):
    code = "x = 1\n\n\ndef f():\n    return 1\n\n\ndef g():\n    return 2\n"
    (tmp_path / "a.py").write_bytes(code.encode())
    work = swe.Workspace(tmp_path)
    fixed = {"a.py": code.replace("return 2", "y = 3\n    return y")}
    from bug_fixer.patch import diff

    files, where = swe.solution({"patch": diff(work.files, fixed)}, tmp_path, work)
    assert files == fixed and where == {"a.py": ["g"]}
