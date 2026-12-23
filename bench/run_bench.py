"""Puts each bug in its project, asks for the fix and judges it with tests that were never shown.

python bench/run_bench.py --how search [--check] [--no-locate] [--out folder]

plausible: passes all the tests of the project. correct: it also passes the hidden ones. The difference are the fixes
that fool the tests.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from bug_fixer.fixer import Fixer, Result, write
from bug_fixer.llm import LLM, LLMError

ROOT = Path(__file__).parent
KINDS = ("small", "logic")


def prepare(bug: dict, folder: Path) -> Path:
    project = folder / bug["id"]
    shutil.copytree(ROOT / bug["project"] / "project", project, ignore=shutil.ignore_patterns("__pycache__"))
    path = project / bug["file"]
    text = path.read_text("utf-8")
    if text.count(bug["good"]) != 1:
        raise ValueError(f"{bug['id']}: the good code is {text.count(bug['good'])} times in the file")
    path.write_text(text.replace(bug["good"], bug["bad"]), "utf-8", newline="\n")
    return project


def passes(project: Path, tests: Path) -> bool:
    env = os.environ | {"PYTHONPATH": str(project / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(tests)]
    try:
        return subprocess.run(command, env=env, cwd=project, capture_output=True, timeout=60).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def check(bugs: list[dict], folder: Path) -> int:
    """The benchmark is fair only if every bug is seen by both groups of tests, and the good code passes them."""
    wrong = []
    for name in sorted({b["project"] for b in bugs}):
        if not all(passes(ROOT / name / "project", ROOT / name / t) for t in ("project/tests", "hidden")):
            wrong.append(f"{name}: the good code does not pass")
    for bug in bugs:
        project = prepare(bug, folder)
        for tests in (project / "tests", ROOT / bug["project"] / "hidden"):
            if passes(project, tests):
                wrong.append(f"{bug['id']}: {tests.name} does not see it")
    print("\n".join(wrong) or f"{len(bugs)} bugs, all of them seen by the tests of the project and by the hidden ones.")
    return 1 if wrong else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--how", choices=["search", "model", "both"], default="search")
    parser.add_argument("--check", action="store_true", help="only check the benchmark")
    parser.add_argument("--no-locate", action="store_true", help="give the model whole files and no suspicious places")
    parser.add_argument("--changes", type=int, default=300)
    parser.add_argument("--only")
    parser.add_argument("--out")
    ns = parser.parse_args()
    bugs = [b for b in json.loads((ROOT / "bugs.json").read_text("utf-8")) if ns.only in (None, b["id"])]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        folder = Path(temporary)
        if ns.check:
            return check(bugs, folder)
        llm = None if ns.how == "search" else LLM(timeout=1200)
        name = "search" if llm is None else f"{llm.model}{' after search' if ns.how == 'both' else ''}"
        name += " without locating" if ns.no_locate else ""
        rows, start = [], time.perf_counter()
        for bug in bugs:
            project = prepare(bug, folder)
            fixer = Fixer(project, llm, ns.how != "model", changes=ns.changes, timeout=20, locate=not ns.no_locate)
            try:
                result = fixer.fix()
            except LLMError as e:
                result = Result("not_fixed", f"the model did not answer: {e}")
            correct = False
            if result.status == "fixed":
                write(project, result)
                correct = passes(project, ROOT / bug["project"] / "hidden")
            files = [p.file for p in result.places[:3]]
            row = {"id": bug["id"], "kind": bug["kind"], "plausible": result.status == "fixed", "correct": correct}
            row |= {"how": result.how, "tried": result.tried, "seconds": round(result.seconds, 1), "diff": result.diff}
            row |= {"message": result.message, "answers": [[a.change[:1500], a.problem[:300]] for a in result.attempts]}
            row["file_in_top_3"] = bug["file"] in files
            rows.append(row)
            mark = "correct" if correct else "plausible" if row["plausible"] else "-"
            print(
                f"{bug['id']:22} {bug['kind']:6} {mark:10} {result.tried:4} tries {result.seconds:5.1f} s", flush=True
            )
        count = Counter((r["kind"], k) for r in rows for k in ("plausible", "correct") if r[k])
        total = Counter(r["kind"] for r in rows)
        report = {"name": name, "bugs": len(rows), "seconds": round(time.perf_counter() - start)}
        report |= {f"{k}_{what}": f"{count[k, what]}/{total[k]}" for k in KINDS for what in ("plausible", "correct")}
        print("RESULT", json.dumps(report))
        if llm:
            print("ROWS", json.dumps(rows, ensure_ascii=False))
        if ns.out:
            Path(ns.out).mkdir(parents=True, exist_ok=True)
            path = Path(ns.out) / f"{name.replace(':', '-').replace(' ', '-')}.json"
            path.write_text(
                json.dumps({**report, "rows": rows}, ensure_ascii=False, indent=1) + "\n", "utf-8", newline="\n"
            )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
