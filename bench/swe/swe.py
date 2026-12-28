"""The agent and one answer without an agent, on a part of SWE-bench Lite, judged by the official program.

python bench/swe/swe.py sample | gold | run --model M --shard 0/12 | report

The sample is chosen and written before any model runs. Nothing of the solution reaches the model: not the patch, not
the names of the tests that will judge it, not the comments of the issue.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from pathlib import Path

from bug_fixer.agent import baseline
from bug_fixer.agent.box import Box, Image, docker
from bug_fixer.agent.issue import Issue
from bug_fixer.agent.journal import Budget
from bug_fixer.agent.solve import Agent
from bug_fixer.agent.workspace import Workspace
from bug_fixer.llm import LLM

HERE = Path(__file__).parent
DATASET, SEED, SIZE, TUNING = "SWE-bench/SWE-bench_Lite", "2026-12-24", 60, 6
PYTHON = "/opt/miniconda3/envs/testbed/bin/python"
DJANGO = """\
import django
from django.conf import settings

settings.configure(
    SECRET_KEY="x",
    USE_TZ=False,
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth"],
    TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}],
)
django.setup()
"""
DJANGO_NOTE = """HOW TO TEST HERE
Django is already configured, with an empty SQLite database in memory and no tables. Do not call settings.configure.
A model that you write in the test needs `class Meta: app_label = "auth"`."""


def rows() -> list[dict]:
    from datasets import load_dataset

    return [dict(r) for r in load_dataset(DATASET, split="test")]


def order(row: dict) -> str:
    return hashlib.sha256(f"{SEED} {row['instance_id']}".encode()).hexdigest()


def choose(data: list[dict], without: list[str], tuning: list[str] | None = None) -> dict:
    """without: cases or whole projects that can't be judged here, because not even the official fix passes.
    tuning: the ones already used to improve the program, which can never judge it.

    Each project has the part that it has in the 300, and inside it the order comes from a hash with a fixed seed."""
    projects: dict[str, list[str]] = {}
    for row in sorted(data, key=order):
        if not {row["instance_id"], row["repo"]} & {*without, *(tuning or [])}:
            projects.setdefault(row["repo"], []).append(row["instance_id"])
    total = Counter(r["repo"] for r in data if r["repo"] in projects)
    exact = {p: SIZE * n / total.total() for p, n in total.items()}
    size = {p: int(x) for p, x in exact.items()}
    for p in sorted(exact, key=lambda p: (size[p] - exact[p], p))[: SIZE - sum(size.values())]:
        size[p] += 1
    test = [i for p in projects for i in projects[p][: size[p]]]
    rest = [r["instance_id"] for r in sorted(data, key=order) if not {r["instance_id"], r["repo"]} & {*test, *without}]
    return {
        "dataset": DATASET,
        "seed": SEED,
        "without": without,
        "test": sorted(test),
        "tuning": tuning or rest[:TUNING],
    }


def grade(row: dict, patches: dict[str, str]) -> dict[str, dict | None]:
    """The report of the official program for each patch. None: it could not judge it."""
    out: dict[str, dict | None] = {}
    for name, patch in patches.items():
        if not patch.strip():
            out[name] = {"resolved": False, "empty": True}
            continue
        i = row["instance_id"]
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            prediction = {"instance_id": i, "model_patch": patch, "model_name_or_path": name}
            (folder / "p.jsonl").write_text(json.dumps(prediction) + "\n", "utf-8")
            (folder / "d.json").write_text(json.dumps([row], default=str), "utf-8")
            command = [sys.executable, "-m", "swebench.harness.run_evaluation", "-d", "d.json", "-p", "p.jsonl"]
            command += ["--run_id", "x", "--max_workers", "1", "-t", "1200"]
            done = subprocess.run(command, cwd=folder, capture_output=True, text=True)
            found = list(folder.glob("logs/**/report.json"))
            if found:
                out[name] = json.loads(found[0].read_text("utf-8"))[i]
            else:
                logs = [f.read_text("utf-8", "replace")[-1500:] for f in folder.glob("logs/**/run_instance.log")]
                print("NO REPORT", i, name, done.stdout[-500:], done.stderr[-500:], *logs, flush=True)
                out[name] = None
    return out


def image_for(row: dict) -> Image:
    """The image of SWE-bench, with pytest if it did not have it. The official judge uses the original one."""
    source, tag = row["image"], f"swe-{row['instance_id'].lower()}"
    install = f"{PYTHON} -c 'import pytest' 2>/dev/null || {PYTHON} -m pip install -q pytest"
    done = docker("build", "-q", "-t", tag, "-", input=f"FROM {source}\nRUN {install}\n".encode(), timeout=1800)
    if done.returncode:
        raise RuntimeError(done.stderr.decode("utf-8", "replace")[-1000:])
    more = {}
    if row["repo"] == "django/django":
        run = ("tests/runtests.py", "--verbosity", "2", "--settings=test_sqlite", "--parallel", "1")
        more = {"prelude": DJANGO, "unittest": run, "unittest_root": "tests", "note": DJANGO_NOTE}
    elif row["repo"] == "pytest-dev/pytest":
        more = {"prelude": 'pytest_plugins = ["pytester"]\n'}
    return Image(tag, "/testbed", PYTHON, **more)


def copy_out(image: Image, folder: Path) -> Path:
    name = docker("create", image.name).stdout.decode().strip()
    try:
        done = docker("cp", f"{name}:/testbed", str(folder / "repo"), timeout=900)
        if done.returncode:
            raise RuntimeError(done.stderr.decode("utf-8", "replace")[-1000:])
    finally:
        docker("rm", "-f", name)
    return folder / "repo"


def solution(row: dict, repo: Path, work: Workspace) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Only to judge, after the model has finished: the files of the real fix and the functions that it changes."""
    where: dict[str, list[str]] = {}
    file = ""
    for line in row["patch"].splitlines():
        if line.startswith("--- a/"):
            file = line[6:]
            where.setdefault(file, [])
            at = 0
        elif match := re.match(r"@@ -(\d+)", line):
            at = int(match[1]) - 1
        elif file and line[:1] in " -+" and not line.startswith(("---", "+++")):
            at += line[0] != "+"
            if line[0] != " " and file in work.files:
                around = [o for o in work.outline(file) if o[1] <= max(at, 1) <= o[2]]
                where[file] += [min(around, key=lambda o: o[2] - o[1])[0] if around else ""]
    with tempfile.TemporaryDirectory() as temporary:
        copy = Path(temporary) / "r"
        for name in where:
            if (repo / name).is_file():
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repo / name, copy / name)
        subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
        subprocess.run(["git", "apply", "-"], cwd=copy, input=row["patch"].encode(), check=True)
        fixed = {p.relative_to(copy).as_posix(): p for p in copy.rglob("*") if p.is_file() and ".git" not in p.parts}
        return {n: p.read_text("utf-8") for n, p in fixed.items()}, {f: sorted(set(n)) for f, n in where.items()}


def changed_functions(work: Workspace, files: dict[str, str], patch: str) -> dict[str, list[str]]:
    return solution({"patch": patch}, work.root, work)[1] if patch else {}


def kind(row: dict) -> str:
    """Where it stopped, from facts and not from an opinion. The first that is true."""
    if row["resolved"]:
        return "resolved"
    if row["error"]:
        return "the program failed"
    if row["resolved"] is None:
        return "not judged"
    if not row["diff"]:
        return "no change"
    real, own = row["real"], row["own"]
    if not set(real) & set(own):
        return "wrong file"
    if not any(set(real[f]) & set(own[f]) for f in set(real) & set(own)):
        return "wrong function"
    return "breaks other tests" if row["fixes_issue"] else "wrong change"


def one(row: dict, model: str, out: Path) -> list[dict]:
    folder = Path(tempfile.mkdtemp(prefix="swe-"))
    title, _, body = row["problem_statement"].partition("\n")
    issue = Issue(title.strip(), body.strip())
    base = {"id": row["instance_id"], "repo": row["repo"], "model": model}
    results: list[dict] = []
    image = image_for(row)
    try:
        repo = copy_out(image, folder)
        work, box = Workspace(repo), Box(image, timeout=180)
        arms = {}
        for arm in ("baseline", "agent"):
            start, error = time.perf_counter(), ""
            try:
                if arm == "baseline":
                    result, answer = baseline.solve(issue, work, LLM(model, timeout=1800))
                else:
                    budget = Budget(steps=20, tokens=80_000, seconds=80 * 60, useless=20)
                    runs = out / "runs" / model.replace(":", "-") / row["instance_id"]
                    agent = Agent(issue, work, box, LLM(model, timeout=1800), runs, budget, "related", 600, print)
                    result, answer = agent.solve(), ""
            except Exception:
                traceback.print_exc()
                result, answer, error = baseline.Outcome(), "", traceback.format_exc()[-1500:]
            arms[arm] = result
            seconds = round(time.perf_counter() - start)
            results.append({**base, "arm": arm, "seconds": seconds, "error": error, "answer": answer[:4000]})
        fixed, real = solution(row, repo, work)
        reports = grade(row, {arm: r.diff for arm, r in arms.items()})
        for data in results:
            result, report = arms[data["arm"]], reports[data["arm"]]
            tests = (report or {}).get("tests_status") or {}
            asked = tests.get("FAIL_TO_PASS") or {}
            data |= {"resolved": None if report is None or data["error"] else report["resolved"], "diff": result.diff}
            data |= {"fixes_issue": bool(asked.get("success")) and not asked.get("failure")}
            data |= {"real": real, "own": changed_functions(work, result.files, result.diff)}
            data |= {"status": result.status, "reason": result.reason, "stopped_by": result.stopped_by}
            data |= {"saw_file": bool(set(result.seen) & set(real)), "spent": result.spent}
            data |= {"reproduced": result.reproduced, "test": result.test, "true_reproduction": None}
            if result.reproduced:
                run = box.pytest(fixed | {result.test_file: result.test}, [result.test_file])
                data["true_reproduction"] = bool(run.passed) and not run.failed and not run.errors
            data["kind"] = kind(data)
        return results
    finally:
        # Also in the log, compressed: it can be read without permission to download the files of the run.
        runs = out / "runs" / model.replace(":", "-") / row["instance_id"]
        kept = {f.name: f.read_text("utf-8") for f in runs.glob("*.jsonl")}
        text = json.dumps({"id": row["instance_id"], "model": model, "rows": results, "files": kept})
        packed = base64.b64encode(gzip.compress(text.encode("utf-8"))).decode()
        for n in range(0, len(packed), 8000):
            print("DATA", row["instance_id"], n // 8000, packed[n : n + 8000], flush=True)
        shutil.rmtree(folder, ignore_errors=True)
        docker("rmi", "-f", image.name, row["image"])


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """95% interval for a rate. It also works with 0 of n, where the usual one says from 0 to 0."""
    p, d = k / n, 1 + z * z / n
    middle, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, middle - half), min(1.0, middle + half)


def mcnemar(first: int, second: int) -> float:
    """Exact, with the cases that only one of the two solves."""
    n = first + second
    tail = sum(math.comb(n, i) for i in range(min(first, second) + 1)) / 2**n if n else 1
    return min(1.0, 2 * tail)


KINDS = [
    "resolved",
    "breaks other tests",
    "wrong change",
    "wrong function",
    "wrong file",
    "no change",
    "the program failed",
    "not judged",
]


def report(data: list[dict], wanted: list[str]) -> str:
    models = sorted({r["model"] for r in data}, key=lambda m: int(re.search(r"(\d+)b", m)[1]))
    groups = {(m, a): {r["id"]: r for r in data if (r["model"], r["arm"]) == (m, a)} for m in models for a in ARMS}
    names = [f"{m.split(':')[1].upper()}, {ARMS[a]}" for m, a in groups]
    lines = ["| | Resolved | Rate | 95% interval |", "| --- | ---: | ---: | --- |"]
    for name, found in zip(names, groups.values(), strict=True):
        k, n = sum(bool(r["resolved"]) for r in found.values()), len(wanted)
        low, high = wilson(k, n)
        lines.append(f"| {name} | {k} of {n} | {k / n:.1%} | {low:.1%} to {high:.1%} |")
    lines += ["", "| Where it stopped | " + " | ".join(names) + " |", "| --- |" + " ---: |" * len(names)]
    counts = [Counter(r["kind"] for r in g.values()) for g in groups.values()]
    lines += [f"| {k} | " + " | ".join(str(c[k]) for c in counts) + " |" for k in KINDS if any(c[k] for c in counts)]
    lines += ["", "| Agent, step by step | " + " | ".join(models) + " |", "| --- |" + " ---: |" * len(models)]
    steps = {
        "saw a file of the real fix": lambda r: r["saw_file"],
        "wrote a test that fails": lambda r: r["reproduced"],
        "and that passes with the real fix": lambda r: r["true_reproduction"],
        "said that its change was verified": lambda r: r["status"] == "verified",
        "and it was resolved": lambda r: r["status"] == "verified" and r["resolved"],
    }
    for text, test in steps.items():
        lines.append(
            f"| {text} | "
            + " | ".join(str(sum(bool(test(r)) for r in groups[m, "agent"].values())) for m in models)
            + " |"
        )
    lines.append("")
    for m in models:
        a, b = groups[m, "agent"], groups[m, "baseline"]
        only = [sum(bool(x[i]["resolved"]) > bool(y[i]["resolved"]) for i in x if i in y) for x, y in ((a, b), (b, a))]
        lines.append(f"{m}: only the agent {only[0]}, only one answer {only[1]}, McNemar p = {mcnemar(*only):.2f}")
        for name, g in (("agent", a), ("one answer", b)):
            values = [sorted(r["spent"].get(k, 0) for r in g.values()) for k in ("tokens", "steps")]
            times = sorted(r["seconds"] for r in g.values())
            half = len(g) // 2
            lines.append(
                f"  {name}, median: {values[0][half]} tokens, {values[1][half]} steps, {times[half] / 60:.0f} min"
            )
        missing = [i for i in wanted if i not in a or i not in b]
        lines += [f"  MISSING {len(missing)}: {' '.join(missing)}"] if missing else []
    return "\n".join(lines)


ARMS = {"baseline": "one answer", "agent": "agent"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("what", choices=["sample", "gold", "run", "report"])
    parser.add_argument("--part", choices=["test", "tuning"], default="test")
    parser.add_argument("--model", default="qwen2.5-coder:7b")
    parser.add_argument("--shard", default="0/1")
    parser.add_argument("--ids", default="", help="only these cases, to repeat the ones where the machine failed")
    parser.add_argument("--minutes", type=float, default=330, help="do not start another after this")
    parser.add_argument("--out", type=Path, default=HERE / "results")
    ns = parser.parse_args()
    start = time.perf_counter()
    file = HERE / "sample.json"
    old = json.loads(file.read_text("utf-8")) if file.exists() else {}
    if ns.what == "report":
        data = [json.loads(x) for f in sorted(ns.out.glob("rows*.jsonl")) for x in f.read_text("utf-8").splitlines()]
        print(report([r for r in data if r["id"] in old[ns.part]], old[ns.part]))
        return 0
    data = rows()
    if ns.what == "sample":
        sample = choose(data, old.get("without", []), old.get("tuning"))
        file.write_text(json.dumps(sample, indent=1) + "\n", "utf-8")
        print("SAMPLE", json.dumps(sample))
        return 0
    index, of = map(int, ns.shard.split("/"))
    ids = [i for i in old[ns.part] if i in ns.ids.split()][index::of] if ns.ids else old[ns.part][index::of]
    ns.out.mkdir(parents=True, exist_ok=True)
    for row in [r for r in data if r["instance_id"] in ids]:
        if (time.perf_counter() - start) / 60 > ns.minutes:
            print("NO TIME", row["instance_id"], flush=True)
            continue
        if ns.what == "gold":
            found = grade(row, {"gold": row["patch"]})["gold"]
            print("GOLD", row["instance_id"], found and found["resolved"], flush=True)
            docker("rmi", "-f", row["image"])
            continue
        name = f"rows-{ns.model.replace(':', '-')}-{index}.jsonl"
        try:
            for result in one(row, ns.model, ns.out):
                with (ns.out / name).open("a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(result, ensure_ascii=False) + "\n")
                shown = {k: result[k] for k in ("id", "arm", "kind", "status", "reproduced", "true_reproduction")}
                print("ROW", json.dumps(shown | {"seconds": result["seconds"], "spent": result["spent"]}), flush=True)
        except Exception:
            print("FAILED", row["instance_id"], flush=True)
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
