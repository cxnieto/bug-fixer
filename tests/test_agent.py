import json
import os
import subprocess
import sys

import pytest

from bug_fixer.agent import baseline
from bug_fixer.agent.box import Box, Image, build, docker
from bug_fixer.agent.issue import Issue, IssueError, load
from bug_fixer.agent.journal import Budget, render
from bug_fixer.agent.pull_request import PullRequestError, describe, prepare, send
from bug_fixer.agent.solve import Agent, Outcome, _action, shows_the_bug
from bug_fixer.agent.workspace import Workspace, rank, words
from bug_fixer.cli import main as cli
from bug_fixer.llm import Reply
from bug_fixer.patch import Rejected, understand
from bug_fixer.sandbox import Run, Sandbox, SandboxError

CART = """\
def total(prices, discount=0):
    result = 0
    for price in prices:
        result += price
    return result + result * discount / 100


def shipping(amount):
    return 0 if amount > 50 else 5
"""
TESTS = "from shop.cart import shipping\n\n\ndef test_shipping():\n    assert shipping(51) == 0 and shipping(10) == 5\n"
FILES = {"src/shop/__init__.py": "", "src/shop/cart.py": CART, "tests/test_cart.py": TESTS}
ISSUE = Issue("total() adds the discount", "With a discount of 10, `total([100], 10)` gives 110.", "ana/shop", 7)
SEARCH = "WHY: I look for it.\nSEARCH def total"
TEST = "WHY: This is what the issue says.\nTEST\n```python\nfrom shop.cart import total\n\n\ndef test_discount():\n    assert total([100], 10) == 90\n```"
GOOD = "WHY: The sign is wrong.\nEDIT\n```python\ndef total(prices, discount=0):\n    return sum(prices) * (100 - discount) / 100\n```"
BREAKS = "WHY: Try.\nEDIT\n```python\ndef total(prices, discount=0):\n    return 90\n\n\ndef shipping(amount):\n    return 1\n```"


class Model:
    """Gives these answers in order, and repeats the last."""

    model = "fake"

    def __init__(self, *answers, tokens=100):
        self.answers, self.tokens, self.prompts = list(answers), tokens, []

    def chat(self, messages, max_tokens, temperature=0, seed=0):
        self.prompts.append(messages[-1]["content"])
        text = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return Reply(text, self.tokens, 10, 0.1)


class Folder:
    """The same as Box, but in the sandbox without Docker, so that these tests run on any system."""

    def __init__(self, root):
        self.root, self.image = root, Image("none")

    def tests(self, changes, paths=(), trace=False, timeout=0):
        with Sandbox(self.root) as box:
            for name, text in changes.items():
                (box.root / name).write_text(text, "utf-8")
            return box.run(paths, trace=trace)

    def pytest(self, changes, paths, trace=False, timeout=0):
        return self.tests(changes, paths, trace)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "shop"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, "utf-8")
    return root


def run(project, tmp_path, *answers, budget=None, **more):
    model = Model(*answers)
    agent = Agent(ISSUE, Workspace(project), Folder(project), model, tmp_path / "run", budget, **more)
    return agent.solve(), model


def journal(tmp_path):
    return [json.loads(x) for x in (tmp_path / "run" / "journal.jsonl").read_text("utf-8").splitlines()]


def test_from_the_issue_to_a_verified_change(project, tmp_path):
    out, model = run(project, tmp_path, SEARCH, TEST, BREAKS, GOOD, "The sign was wrong.")
    assert (out.status, out.test_file, out.kept, out.checked) == ("verified", "tests/test_issue_7.py", 1, ["all"])
    assert out.reproduced and "100 - discount" in out.diff and out.explanation == "The sign was wrong."
    assert (project / "src/shop/cart.py").read_text("utf-8") == CART and not (project / out.test_file).exists()
    assert "src/shop/cart.py:1: def total" in model.prompts[1] and "It breaks tests" in model.prompts[3]
    entries = journal(tmp_path)
    chosen = [e for e in entries if e["who"] == "model"]
    assert [e["action"] for e in chosen] == ["SEARCH def total", "TEST", "EDIT", "EDIT"]
    assert chosen[1]["why"] == "This is what the issue says." and chosen[0]["tokens_in"] == 100
    assert [e["accepted"] for e in entries if e["action"] == "check the change"] == [False, True]
    assert "why: The sign is wrong." in render(tmp_path / "run")
    assert json.loads((tmp_path / "run" / "outcome.json").read_text("utf-8"))["spent"]["steps"] == 4


@pytest.mark.parametrize(
    ("budget", "stop"),
    [(Budget(steps=3), "steps"), (Budget(tokens=4000, useless=99), "tokens"), (Budget(seconds=0), "seconds")],
)
def test_the_budget_is_never_passed(project, tmp_path, budget, stop):
    out, _ = run(project, tmp_path, SEARCH, "nothing useful", budget=budget)
    assert (out.status, out.stopped_by) == ("no_patch", stop)
    assert budget.used_steps <= budget.steps and budget.used_tokens <= budget.tokens


def test_it_stops_when_the_answers_are_useless(project, tmp_path):
    out, _ = run(project, tmp_path, *["-"] * 9, budget=Budget(useless=4))
    assert (out.status, out.stopped_by, out.spent["steps"]) == ("no_patch", "useful answers", 4)


def test_a_useful_answer_starts_the_count_again(project, tmp_path):
    reads = [f"WHY: x\nSEARCH word{n}" for n in range(4)]
    answers = [a for r in reads[:3] for a in ("-", "-", r)]
    out, _ = run(project, tmp_path, *answers, *["-"] * 3, budget=Budget(steps=40, useless=3))
    assert (out.stopped_by, out.spent["steps"]) == ("useful answers", 12)


def test_the_money_is_never_passed(project, tmp_path):
    budget = Budget(dollars=0.004, price_in=1, price_out=2)
    out, _ = run(project, tmp_path, SEARCH, budget=budget)
    assert out.stopped_by == "money" and budget.used_dollars <= 0.004


def test_without_a_reproduction_nothing_is_verified(project, tmp_path):
    passes = TEST.replace("== 90", "== 110")
    out, _ = run(project, tmp_path, *[passes.replace("110", f"110 + {n} - {n}") for n in range(4)], *["-"] * 6, GOOD)
    assert (out.status, out.reproduced) == ("unverified", False) and out.diff
    with pytest.raises(PullRequestError, match="only a verified"):
        prepare(tmp_path / "run", ISSUE, out, "main")


def test_a_change_that_does_not_pass_is_kept_but_not_verified(project, tmp_path):
    out, _ = run(project, tmp_path, TEST, BREAKS, budget=Budget(steps=4))
    assert (out.status, out.stopped_by) == ("unverified", "steps") and "return 90" in out.diff


def test_the_agent_cannot_change_the_tests(project, tmp_path):
    bad = "EDIT\ntests/test_cart.py\n<<<<<<< SEARCH\ndef test_shipping():\n=======\ndef nothing():\n>>>>>>> REPLACE"
    out, model = run(project, tmp_path, TEST, "WHY: x\nREAD tests/test_cart.py", bad, "-", budget=Budget(steps=4))
    assert out.status == "no_patch" and "not one of the files" in model.prompts[3]


def test_repeating_costs_a_step_and_is_not_done_again(project, tmp_path):
    out, model = run(project, tmp_path, SEARCH, budget=Budget(steps=3))
    assert "already did exactly this" in model.prompts[2] and "\nSEARCH some_text" not in model.prompts[2]


def test_actions_are_understood():
    assert _action("WHY: a\n**READ** `a.py f`", "fix") == ("READ", "a.py f")
    assert _action("WHY: a\nACTION: SEARCH x y", "fix") == ("SEARCH", "x y")
    assert _action("```python\nREAD = 1\n```", "reproduce") == ("", "")
    assert _action("```python\nREAD = 1\n```", "fix") == ("EDIT", "")
    assert _action("a.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE", "fix") == ("EDIT", "")
    assert _action("```python\ndef test_a(): pass\n```", "reproduce") == ("TEST", "")


def failing(text, outcome="failed", lines=None):
    return Run({"t.py::test_a": {"outcome": outcome, "text": text, "lines": {"t.py": [1]} if lines is None else lines}})


def test_a_badly_written_test_is_not_a_reproduction():
    code = {"t.py": [1], "a.py": [3]}
    good = "t.py:3: in test_a\n    assert f() == 1\nE   assert 2 == 1"
    assert shows_the_bug(failing(good, lines=code), "t.py", "")[0]
    assert "without running" in shows_the_bug(failing(good), "t.py", "")[1]
    own = "t.py:3: in test_a\n    f(x)\nE   NameError: name 'x' is not defined"
    assert "of the test itself" in shows_the_bug(failing(own, lines=code), "t.py", "")[1]
    assert shows_the_bug(failing(own, lines=code), "t.py", "It raises NameError")[0]
    inside = own.replace("t.py:3: in test_a", "t.py:3: in test_a\n    f()\na.py:3: in f")
    assert shows_the_bug(failing(inside, lines=code), "t.py", "")[0]
    assert "before it starts" in shows_the_bug(failing(good, "error", code), "t.py", "")[1]
    assert "passes now" in shows_the_bug(failing("", "passed", code), "t.py", "")[1]
    assert not shows_the_bug(Run(), "t.py", "")[0]


def test_workspace(tmp_path):
    files = {
        "django/test/client.py": "class Client:\n    def get(self):\n        return 1\n",
        "tests/client/tests.py": "from django.test.client import Client\n",
        "django/db/models/query.py": "def bulk_create(objs):\n    return objs\n" + "# x\n" * 2000,
        "tests/queries/test_query.py": "import django.db.models.query\n",
        "tests/helpers.py": "x = 1\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, "utf-8")
    work = Workspace(tmp_path)
    assert set(work.code) == {"django/test/client.py", "django/db/models/query.py"}
    assert work.related_tests(["django/db/models/query.py"]) == ["tests/queries/test_query.py"]
    assert work.related_tests(["django/test/client.py"])[0] == "tests/client/tests.py"
    assert work.closest("bulk create fails")[0][:2] == ("django/db/models/query.py", "bulk_create")
    assert work.find("/testbed/models/query.py") == "django/db/models/query.py" and work.find("nope.py") is None
    assert work.search("bulk_create").startswith("django/db/models/query.py:1:")
    assert "lines with bulk_create:" in work.search("QuerySet.bulk_create fails")
    assert "closest files" in work.search("zzz")
    assert "bulk_create (1-2)" in work.read("django/db/models/query.py")
    assert "return objs" in work.read("django/db/models/query.py", "bulk_create")
    assert "return 1" in work.read("django/test/client.py", "Client.get")
    assert "class Client" in work.read("django/test/client.py", "1-1")


def test_the_right_function_of_several_with_the_same_name():
    source = {
        "a.py": "class A:\n    def f(self):\n        return 1\n\n\nclass B:\n    def f(self, x, y):\n        z = x + y\n        return z\n"
    }
    new = "```python\ndef f(self, x, y):\n    z = x - y\n    return z\n```"
    assert "z = x - y" in understand(new, source, [], guess=True)["a.py"]
    with pytest.raises(Rejected, match="2 functions"):
        understand(new, source, [])


def test_words_and_rank():
    assert words("the getUserName of HTTPServer2") == [
        "getusername",
        "get",
        "user",
        "name",
        "httpserver2",
        "http",
        "server",
    ]
    assert [k for _, k in rank("user name", {"a": "x = 1", "b": "user_name = 1", "c": "user"})] == ["b", "c"]


def test_baseline_asks_once(project):
    model = Model(GOOD)
    out, _ = baseline.solve(ISSUE, Workspace(project), model)
    assert out.status == "unverified" and "100 - discount" in out.diff and len(model.prompts) == 1
    assert baseline.solve(ISSUE, Workspace(project), Model("I do not know"))[0].status == "no_patch"


def test_issues(tmp_path, monkeypatch):
    (tmp_path / "issue.md").write_text("# It fails\n\nWhen I use it.", "utf-8")
    assert load(str(tmp_path / "issue.md")) == Issue("It fails", "When I use it.")
    with pytest.raises(IssueError, match="not a file"):
        load("what")
    answers = {"title": "T", "body": None}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: open(tmp_path / "answer.json", "rb"))
    (tmp_path / "answer.json").write_text(json.dumps(answers), "utf-8")
    assert load("a/b#3") == load("https://github.com/a/b/issues/3") == Issue("T", "", "a/b", 3)
    (tmp_path / "answer.json").write_text(json.dumps(answers | {"pull_request": {}}), "utf-8")
    with pytest.raises(IssueError, match="is a pull request"):
        load("a/b#3")


# The pull request


@pytest.fixture
def ready(project, tmp_path, monkeypatch):
    """A verified run, a remote that is a folder and a gh that writes what it gets."""

    def git(*args, cwd):
        done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    git("init", "-q", "-b", "main", cwd=project)
    git("config", "core.autocrlf", "false", cwd=project)
    git("add", "-A", cwd=project)
    who = ("-c", "user.name=a", "-c", "user.email=a@a.a")
    git(*who, "commit", "-qm", "x", cwd=project)
    remote = tmp_path / "remote.git"
    git("clone", "-q", "--bare", str(project), str(remote), cwd=tmp_path)
    folder = tmp_path / "run"
    out, _ = run(project, tmp_path, TEST, GOOD, "Thanks @ana, see #3.")
    git("clone", "-q", "-c", "core.autocrlf=false", str(remote), str(folder / "repo"), cwd=tmp_path)
    git("config", "user.name", "a", cwd=folder / "repo")
    git("config", "user.email", "a@a.a", cwd=folder / "repo")
    prepare(folder, ISSUE, out, "main")
    calls = []
    real = subprocess.run

    def fake(command, **more):
        if command[0] == "gh":
            calls.append((command, more["input"].decode()))
            return subprocess.CompletedProcess(command, 0, b"https://github.com/ana/shop/pull/8\n", b"")
        return real(command, **more)

    monkeypatch.setattr("bug_fixer.agent.pull_request.subprocess.run", fake)
    monkeypatch.setattr("bug_fixer.agent.pull_request.shutil.which", lambda name: name)
    return folder, calls, lambda: git("branch", "--list", cwd=remote).split(), lambda ref: git("show", ref, cwd=remote)


@pytest.mark.parametrize("answer", ["", "y", "yes", "ana/shop#8"])
def test_nothing_is_sent_without_the_exact_approval(ready, answer):
    folder, calls, branches, _ = ready
    assert send(folder, lambda q: answer, lambda: True) == "Nothing was sent."
    assert not calls and branches() == ["*", "main"]


def test_a_program_cannot_approve(ready):
    folder, calls, branches, _ = ready
    with pytest.raises(PullRequestError, match="needs a person"):
        send(folder, lambda q: "ana/shop#7", lambda: False)
    assert cli(["pr", str(folder)]) == 2 and not calls and branches() == ["*", "main"]


def test_with_approval_it_sends_what_it_showed(ready, capsys):
    folder, calls, branches, show = ready
    assert send(folder, lambda q: "ana/shop#7", lambda: True).endswith("/pull/8")
    assert "bug-fixer/issue-7" in branches()
    sent = show("bug-fixer/issue-7")
    assert "+    return sum(prices) * (100 - discount) / 100" in sent and "tests/test_issue_7.py" in sent
    command, body = calls[0]
    assert command[:4] == ["gh", "pr", "create", "--repo"] and body in capsys.readouterr().out
    assert "Fixes #7" in body and "@ana" not in body and "1 passed before and still pass" in body


def test_the_body_tells_what_failed_already():
    out = Outcome("verified", checked=["tests/a.py"], kept=3, already_failing=2, test_file="t.py", model="m")
    out.spent = {"steps": 1, "tokens": 2, "seconds": 3}
    body = describe(ISSUE, out)[1]
    assert "2 tests failed already" in body and "`tests/a.py`" in body and "no explanation" in body


# With Docker

IMAGE = os.environ.get("BUG_FIXER_DOCKER", "")
needs_docker = pytest.mark.skipif(not IMAGE, reason="set BUG_FIXER_DOCKER to an image with pytest")


@pytest.fixture
def box(project):
    image = build(project, IMAGE)
    yield Box(image, timeout=60)
    docker("rmi", "-f", image.name)


@needs_docker
def test_docker_agent(project, tmp_path, box):
    agent = Agent(ISSUE, Workspace(project), box, Model(TEST, BREAKS, GOOD, "x"), tmp_path / "run")
    out = agent.solve()
    assert (out.status, out.kept) == ("verified", 1), journal(tmp_path)


@needs_docker
def test_docker_box_keeps_everything_inside(project, box, monkeypatch):
    monkeypatch.setenv("BUG_FIXER_LLM_KEY", "abc")
    spy = """\
import os, socket, pytest, shop.cart

def test_net():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 53), 2)

def test_files():
    shop.cart.total([])
    open("src/shop/cart.py", "w").write("x = 1")
    with pytest.raises(OSError):
        open("/box/changes/a", "w")
    assert "BUG_FIXER_LLM_KEY" not in os.environ
    os.symlink("/etc/passwd", "/out/other")
"""
    run = box.tests({"tests/test_spy.py": spy}, ["tests/test_spy.py"])
    assert len(run.passed) == 2, run
    assert (project / "src/shop/cart.py").read_text("utf-8") == CART
    assert box.tests({}, []).passed == {"tests/test_cart.py::test_shipping"}


@needs_docker
def test_docker_stops_what_never_ends(box):
    box.timeout = 4
    code = "def test_x():\n    while True: pass\n"
    assert box.tests({"tests/test_x.py": code}, ["tests/test_x.py"]).timed_out
    link = "import os\n\ndef test_x():\n    os.symlink('/etc/passwd', '/out/report.json')\n    os._exit(0)\n"
    assert not box.tests({"tests/test_x.py": link}, ["tests/test_x.py"]).tests
    left = subprocess.run(["docker", "ps", "-q", "--filter", "name=bug-fixer-"], capture_output=True).stdout
    assert not left.strip()


@needs_docker
def test_docker_unittest(project):
    code = "import sys, unittest\nsys.path.insert(0, 'src')\nunittest.main(module=None, argv=['x', *sys.argv[1:]])\n"
    test = "import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n\n    def test_b(self):\n        self.fail('no')\n"
    (project / "run.py").write_text(code, "utf-8")
    (project / "tests" / "__init__.py").write_text("", "utf-8")
    (project / "tests" / "test_u.py").write_text(test, "utf-8")
    image = build(project, IMAGE)
    try:
        box = Box(Image(image.name, unittest=("run.py", "-v")))
        run = box.tests({}, ["tests/test_u.py"])
        assert len(run.passed) == 1 and len(run.failed) == 1 and "no" in run.tests[min(run.failed)]["text"], run
    finally:
        docker("rmi", "-f", image.name)


def test_without_docker_it_does_not_run(monkeypatch):
    monkeypatch.setattr(
        "bug_fixer.agent.box.subprocess.run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError())
    )
    with pytest.raises(SandboxError, match="not installed"):
        docker("version")
    assert sys.version_info >= (3, 11)
