"""A pytest plugin that writes which lines each test runs and how it ends. It is copied into the sandbox, so it can
only use the standard library and pytest."""

import json
import os
import sys
import threading

import pytest

ROOT = os.path.realpath(os.environ["BUG_FIXER_ROOT"]) + os.sep
OUT = os.environ["BUG_FIXER_OUT"]
TRACE = os.environ.get("BUG_FIXER_TRACE") == "1"
MAX_TEXT = 6000
report = {"tests": {}, "errors": [], "imported": {}}
names = {}
lines = {}


def mine(filename):
    if filename not in names:
        path = os.path.realpath(filename)
        names[filename] = path[len(ROOT) :].replace(os.sep, "/") if path.startswith(ROOT) else None
    return names[filename]


def on_call(frame, event, arg):
    name = mine(frame.f_code.co_filename)
    if name is None:
        return None
    seen = lines.setdefault(name, set())

    def on_line(frame, event, arg):
        if event == "line":
            seen.add(frame.f_lineno)
        return on_line

    return on_line


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection(session):
    """The files of the project are imported here, so this is when their constants are made."""
    if TRACE:
        sys.settrace(on_call)
    yield
    sys.settrace(None)
    report["imported"] = {k: sorted(v) for k, v in lines.items()}


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    lines.clear()
    if TRACE:
        threading.settrace(on_call)
        sys.settrace(on_call)
    yield
    sys.settrace(None)
    threading.settrace(None)
    found = report["tests"].setdefault(item.nodeid, {"outcome": "error", "text": ""})
    found["lines"] = {k: sorted(v) for k, v in lines.items()}


def pytest_runtest_logreport(report: pytest.TestReport):
    found = globals()["report"]["tests"].setdefault(report.nodeid, {"outcome": "passed", "text": ""})
    if report.failed:
        found.update(outcome="failed" if report.when == "call" else "error", text=str(report.longrepr)[-MAX_TEXT:])
    elif report.skipped and found["outcome"] == "passed":
        found["outcome"] = "skipped"


def pytest_collectreport(report):
    if report.failed:
        globals()["report"]["errors"].append({"where": report.nodeid, "text": str(report.longrepr)[-MAX_TEXT:]})


def pytest_sessionfinish(session):
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f)
