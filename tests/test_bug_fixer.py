import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bug_fixer import Fixer
from bug_fixer.cli import main as cli
from bug_fixer.fixer import write
from bug_fixer.llm import LLM
from bug_fixer.locate import is_test, places
from bug_fixer.patch import Rejected, apply, diff, parse, understand
from bug_fixer.sandbox import Run, Sandbox, SandboxError, _without_network, new_folder
from bug_fixer.search import edits

CART = """\
def total(prices, discount=0):
    result = 0
    for price in prices:
        result += price
    return result + result * discount / 100


def shipping(amount):
    return 0 if amount > 50 else 5
"""
TESTS = """\
from cart import shipping, total


def test_total():
    assert total([10, 20]) == 30


def test_discount():
    assert total([100], 10) == 90


def test_shipping():
    assert shipping(51) == 0 and shipping(10) == 5
"""


@pytest.fixture
def make(tmp_path):
    def build(files=None, **more):
        root = tmp_path / "project"
        for name, text in ((files or {"cart.py": CART, "test_cart.py": TESTS}) | more).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return root

    return build


def everything(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def block(old, new, name="cart.py"):
    return f"{name}\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE"


GOOD = block("    return result + result * discount / 100", "    return result - result * discount / 100")


def test_search_fixes_and_leaves_the_project_alone(make):
    root = make()
    before = everything(root)
    result = Fixer(root).fix()
    assert (result.status, result.how, result.failing) == ("fixed", "search", ["test_cart.py::test_discount"])
    assert "-    return result + result" in result.diff and everything(root) == before
    write(root, result)
    assert Fixer(root).fix().status == "not_reproduced"


def test_the_diff_works_with_git(make):
    root = make()
    result = Fixer(root).fix()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "apply", "-"], cwd=root, input=result.diff.encode(), check=True)
    assert "result - result" in (root / "cart.py").read_text("utf-8")


def test_a_file_that_changed_meanwhile_is_not_overwritten(make):
    root = make()
    result = Fixer(root).fix()
    (root / "cart.py").write_text(CART + "\nNEW = 1\n", "utf-8")
    with pytest.raises(SandboxError, match="changed"):
        write(root, result)
    assert "NEW" in (root / "cart.py").read_text("utf-8")


def test_model_gets_the_problem_and_tries_again(make):
    seen = []
    answers = iter(
        ["I think it is fine", block("no such line", "x"), block("        result += price", "        result = 7"), GOOD]
    )

    def ask(messages):
        seen.append(messages[-1]["content"])
        return next(answers)

    result = Fixer(make(), ask, search=False).fix()
    assert (result.status, result.how, result.tried) == ("fixed", "model", 4)
    assert "test_discount" in seen[0] and "assert total([100], 10) == 90" in seen[0] and "def total" in seen[0]
    assert "no SEARCH/REPLACE" in seen[1] and "is not in cart.py" in seen[2] and "fails" in seen[3]


def test_a_fix_that_breaks_another_test_is_not_accepted(make):
    bad = block("    return result + result * discount / 100", "    return 90")
    result = Fixer(make(), lambda m: bad, search=False, answers=1).fix()
    assert result.status == "not_fixed" and "breaks tests that passed" in result.attempts[0].problem


def test_model_can_read_other_functions(make):
    seen = []
    answers = iter(["READ cart.py shipping", "READ secret.txt", GOOD])

    def ask(messages):
        seen.append(messages[-1]["content"])
        return next(answers)

    assert Fixer(make(), ask, search=False, answers=1).fix().status == "fixed"
    assert "amount > 50" in seen[1] and "There is no secret.txt" in seen[2]


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (block("def test_total():", "def nothing():", "test_cart.py"), "not one of the files"),
        (block("x = 1", "x = 2", "../../etc/x.py"), "not one of the files"),
        (block("def total(prices, discount=0):", "def total(prices, discount=0:"), "valid Python"),
        (block("    result = 0", "    import sys; sys.exit(0)\n    result = 0"), "can't look at the tests"),
        (
            block("    result = 0", "    if 'pytest' in __import__('os').environ: return 90\n    result = 0"),
            "can't look",
        ),
        (block("    result = 0", "    result = 0"), "does not change anything"),
        (block("", "x = 1"), "empty"),
        (block("    result = 0", "    result = 1\n    # ... rest of the function"), "left out"),
    ],
)
def test_patches_that_are_rejected(reply, why):
    with pytest.raises(Rejected, match=why):
        understand(reply, {"cart.py": CART, "a.py": "x = 1\n"}, ["cart.py", "a.py"])


def test_a_wrong_folder_is_forgiven_if_there_is_no_doubt():
    source = {"src/a.py": "x = 1\n", "src/b/c.py": "x = 1\n", "src/d/c.py": "x = 1\n"}
    assert understand(block("x = 1", "x = 2", "path/a.py"), source, []) == {"src/a.py": "x = 2\n"}
    with pytest.raises(Rejected, match="not one of the files"):
        understand(block("x = 1", "x = 2", "path/c.py"), source, [])


def test_replace_fixes_the_indentation_but_not_the_doubt():
    source = {"a.py": "def f(x):\n    if x:\n        return 1\n    return 2\n"}
    out = apply(parse(block("if x:\n    return 1", "if not x:\n    return 1", "a.py"), ["a.py"]), source)
    assert out["a.py"] == "def f(x):\n    if not x:\n        return 1\n    return 2\n"
    with pytest.raises(Rejected, match="2 times"):
        apply([("a.py", "x = 1", "x = 2")], {"a.py": "x = 1\nx = 1\n"})
    crlf = apply([("a.py", "x = 1", "x = 2")], {"a.py": "x = 1\r\ny = 1\r\n"})
    assert crlf["a.py"] == "x = 2\r\ny = 1\r\n"


def test_a_whole_function_is_also_an_answer():
    source = {
        "a.py": 'class A:\n    @staticmethod\n    def f(x):\n        """Doc."""\n        return x + 1\n\n    def g(self):\n        return 2\n'
    }
    out = understand("It adds too much:\n```python\ndef f(x):\n    y = x\n    return y\n```", source, ["a.py"])
    assert out["a.py"] == source["a.py"].replace("return x + 1", "y = x\n        return y")
    whole = understand("```python\nclass A:\n    def g(self):\n        return 3\n```", source, ["a.py"])
    assert whole["a.py"] == source["a.py"].replace("return 2", "return 3")
    for bad in ("```python\ndef other():\n    pass\n```", "```python\ndef f(:\n```", "def f(x): return x"):
        with pytest.raises(Rejected, match="no whole function"):
            understand(bad, source, ["a.py"])
    twice = source | {"b.py": "def f(x):\n    return 1\n"}
    with pytest.raises(Rejected, match="2 functions called f"):
        understand("```python\ndef f(x):\n    return 5\n```", twice, ["a.py"])


def test_a_docstring_that_starts_before_its_margin_is_kept():
    """This stopped the program in a case of SWE-bench."""
    source = {
        "a.py": 'class A:\n    def f(self):\n        """One.\n\nTwo.\n        """\n        return 1\n\n    def g(self):\n        return 2\n'
    }
    reply = "```python\nclass A:\n    def f(self):\n        return 5\n\n    def g(self):\n        return 6\n```"
    out = understand(reply, source, ["a.py"])["a.py"]
    assert "Two." in out and "return 5" in out and "return 6" in out


def test_windows_files_keep_their_marks(make):
    text = b"\xef\xbb\xbf" + ("# \u00f1and\u00fa\n" + CART).replace("\n", "\r\n").encode()
    root = make({"cart.py": text, "test_cart.py": TESTS})
    write(root, Fixer(root).fix())
    assert (root / "cart.py").read_bytes() == text.replace(b"result + result", b"result - result")


def test_edits_count_bytes_and_not_letters():
    text = 'def f(año, n):\n    return ("ñandú", año < n)\n'
    assert any('("ñandú", año <= n)' in e.text for e in edits("a.py", text, {2}))


def test_edits_can_add_a_not():
    assert any("a and not (b)" in e.text for e in edits("a.py", "def f(a, b):\n    return a and b\n", {2}))


def test_places(make):
    with Sandbox(make()) as box:
        run = box.run(trace=True)
        found = places(run, {"cart.py": box.read("cart.py")})
    assert [p.name for p in found] == ["total"] and 0.5 < found[0].score < 1


def test_code_that_runs_on_import_is_also_searched(make):
    code = "RULES = {}\n\n\ndef rule(name, value):\n    RULES[name] = value + 1\n\n\nrule('a', 1)\nrule('b', 2)\n\n\ndef get(name):\n    return RULES[name]\n"
    test = (
        "from rules import get\n\ndef test_a():\n    assert get('a') == 1\n\ndef test_b():\n    assert get('b') == 2\n"
    )
    result = Fixer(make({"rules.py": code, "test_rules.py": test})).fix()
    assert result.status == "fixed" and "value + 1" in result.diff


def test_what_is_a_test():
    assert is_test("tests/helpers.py") and is_test("a/test_x.py") and is_test("x_test.py") and not is_test("contest.py")


def test_secrets_and_the_original_are_out_of_reach(make, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "abc")
    spy = "import os, cart\n\ndef test_spy():\n    cart.total([])\n    assert not [k for k in os.environ if 'SECRET' in k]\n"
    root = make({"cart.py": CART, "test_spy.py": spy + "    assert not os.path.exists('.env')\n", ".env": "KEY=1"})
    with Sandbox(root) as box:
        assert box.run().passed == {"test_spy.py::test_spy"} and box.root != root


@pytest.mark.skipif(sys.platform != "linux" or not _without_network(), reason="this system can't take the network away")
def test_no_network(make):
    code = "import socket\n\ndef test_net():\n    s = socket.create_server(('127.0.0.1', 0))\n    socket.create_connection(s.getsockname(), 1)\n"
    with Sandbox(make({"test_net.py": code})) as box:
        assert box.run().failed == {"test_net.py::test_net"}


def test_endless_code_is_stopped_with_its_children(make, tmp_path):
    mark = tmp_path / "alive"
    child = f"import time; time.sleep(4); open({str(mark)!r}, 'w')"
    code = f"import subprocess, sys\n\ndef test_x():\n    subprocess.Popen([sys.executable, '-c', {child!r}])\n    while True: pass\n"
    with Sandbox(make({"test_x.py": code}), timeout=2) as box:
        assert box.run().timed_out
    import time

    time.sleep(4)
    assert not mark.exists()


def test_what_a_test_leaves_running_ends_with_it(make, tmp_path):
    mark = tmp_path / "alive"
    child = f"import time; time.sleep(3); open({str(mark)!r}, 'w')"
    code = f"import subprocess, sys\n\ndef test_x():\n    no = subprocess.DEVNULL\n    subprocess.Popen([sys.executable, '-c', {child!r}], stdout=no, stderr=no)\n"
    with Sandbox(make({"test_x.py": code})) as box:
        assert box.run().passed == {"test_x.py::test_x"}
    import time

    time.sleep(4)
    assert not mark.exists()


@pytest.mark.skipif(sys.platform not in ("linux", "win32"), reason="there is no limit of memory here")
def test_too_much_memory_does_not_pass(make):
    with Sandbox(make({"test_m.py": "def test_m():\n    assert len(bytearray(3 * 1024**3))\n"})) as box:
        run = box.run()
    assert not run.passed and not run.timed_out


def test_a_change_that_never_ends_does_not_stop_the_search(make):
    loop = "def count(n):\n    out = 0\n    while n > 0:\n        out += 1\n        n -= 1\n    return out + 1\n"
    root = make(
        {"loop.py": loop, "test_loop.py": "from loop import count\n\ndef test_a():\n    assert count(3) == 3\n"}
    )
    result = Fixer(root, timeout=2).fix()
    assert result.status == "fixed"


def test_a_try_cannot_leave_the_next_one_done(make):
    code = "import os\n\ndef value():\n    if os.path.exists('mark'):\n        return 1\n    return 0\n"
    test = (
        "from value import value\n\ndef test_v():\n    v = value()\n    open('mark', 'w').close()\n    assert v == 1\n"
    )
    result = Fixer(make({"value.py": code, "test_value.py": test}), changes=5).fix()
    assert result.status == "not_reproduced" or "return 1" in result.diff


def test_flaky_tests_are_not_a_bug_to_fix(make):
    flaky = "import os, cart\n\ndef test_f():\n    cart.total([])\n    first = not os.path.exists('x')\n    open('x', 'w').close()\n    assert not first\n"
    result = Fixer(make({"cart.py": CART, "test_f.py": flaky})).fix()
    assert result.status == "not_reproduced" and "change from one run" in result.message


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"cart.py": CART}, "did not find"),
        ({"cart.py": "def broken(:\n", "test_a.py": "import cart\n\ndef test_a(): pass\n"}, "can't be loaded"),
        ({"test_a.py": "import json\n\ndef test_a():\n    assert json.loads('1') == 2\n"}, "without running any code"),
    ],
)
def test_projects_that_cannot_be_used(make, files, why):
    assert why in Fixer(make(files)).fix().message


def test_options_of_the_project_do_not_get_in_the_way(make):
    ini = "[pytest]\naddopts = --cov=nothing -n 4\n"
    assert Fixer(make(**{"pytest.ini": ini})).fix().status == "fixed"


def test_only_one_test(make):
    twice = CART.replace("amount > 50", "amount < 50")
    root = make({"cart.py": twice, "test_cart.py": TESTS})
    result = Fixer(root, tests=["test_cart.py::test_shipping"]).fix()
    assert result.status == "fixed" and "amount" in result.diff and "discount" not in result.diff.split("@@")[2]
    assert "no test called" in Fixer(root, tests=["test_cart.py::nope"]).fix().message


def test_links_to_other_folders_are_not_copied(make, tmp_path):
    root = make()
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "key").write_text("abc")
    try:
        os.symlink(tmp_path / "private", root / "link")
    except OSError:
        pytest.skip("links need permission here")
    with Sandbox(root) as box:
        assert not (box.root / "link").exists() and (box.root / "cart.py").exists()


def test_nothing_is_left_behind(make):
    with Sandbox(make()) as box:
        folder = box._folder
    assert not folder.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has these permissions")
def test_docker_desktop_can_open_the_folder():
    """It runs as the user, and tempfile leaves its folders only for their owner."""
    folder = new_folder()
    try:
        (folder / "box").mkdir()
        for path in (folder, folder / "box"):
            shown = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
            assert re.search(rf"\\{re.escape(os.environ['USERNAME'])}:.*\(F\)", shown, re.IGNORECASE), shown
    finally:
        shutil.rmtree(folder)


def test_diff_without_a_last_newline():
    assert "\\ No newline at end of file" in diff({"a.py": "x = 1"}, {"a.py": "x = 2"})


def test_cli(make, capsys):
    root = make()
    before = everything(root)
    assert cli([str(root), "--how", "search"]) == 0
    assert "Nothing was changed" in capsys.readouterr().out and everything(root) == before
    assert cli([str(root), "--how", "search", "--apply"]) == 0 and "result - result" in (root / "cart.py").read_text(
        "utf-8"
    )
    assert cli([str(root), "--how", "search"]) == 2 and cli([str(root / "nope")]) == 2


def test_without_a_test_there_is_no_place():
    assert places(Run(), {}) == []


@pytest.mark.skipif(not os.environ.get("BUG_FIXER_DOCKER"), reason="set BUG_FIXER_DOCKER to an image with pytest")
def test_docker(make):
    image = os.environ["BUG_FIXER_DOCKER"]
    assert shutil.which("docker")
    result = Fixer(make(), docker=image).fix()
    assert result.status == "fixed"
    code = "import os, socket\nimport pytest\n\ndef test_box():\n    with pytest.raises(OSError):\n        socket.create_connection(('1.1.1.1', 53), 2)\n"
    code += (
        "    with pytest.raises(OSError):\n        open('/etc/x', 'w')\n    assert not os.path.exists('/home/runner')\n"
    )
    with Sandbox(make({"test_box.py": code}), docker=image) as box:
        run = box.run(["test_box.py"])
    assert run.passed == {"test_box.py::test_box"}, run


@pytest.mark.parametrize(
    ("code", "wanted"),
    [
        ("(a + b) * c", "(a + b) / c"),
        ("(a) < (b)", "(a) <= (b)"),
        ("a not in (b)", "a in (b)"),
        ("a+b", "a - b"),
        ("(a\n        + b)", "(a\n        - b)"),
    ],
)
def test_edits_change_the_operator_beside_parentheses(code, wanted):
    found = [e.text for e in edits("a.py", f"def f(a, b, c):\n    return {code}\n", {2})]
    assert f"def f(a, b, c):\n    return {wanted}\n" in found


def test_code_that_a_model_only_considered_is_not_its_answer(monkeypatch):
    reply = {"choices": [{"message": {"content": "<think>```python\nwrong\n```</think>\nright"}}]}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: io.BytesIO(json.dumps(reply).encode()))
    assert LLM("m", "http://x")([]) == "right"
