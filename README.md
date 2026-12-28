# bug-fixer

[![ci](https://github.com/cxnieto/bug-fixer/actions/workflows/ci.yml/badge.svg)](https://github.com/cxnieto/bug-fixer/actions/workflows/ci.yml)

Two tools for Python projects, that work on a copy and prove what they say with the tests:

- **`bug-fixer PROJECT`** starts from a test that fails. It tries small changes one by one, without any AI, or asks a language model.
- **`bug-fixer issue owner/repo#12`** starts from an issue of GitHub. An agent explores the code, writes a test that reproduces the problem, fixes it, runs the suite in Docker and leaves a pull request ready. **It never sends it: that takes a person.**

With small local models the agent solves few real issues, and it is not better than asking the same model once. [The measure is below](#the-agent-on-swe-bench-lite), with the reasons.

![A test of a shop fails. bug-fixer tries five small changes and shows the one that fixes it](docs/demo.gif)

## From a failing test

```text
$ bug-fixer shop --how search
Running the tests as they are
1 tests fail. The most suspicious place is src/shop/cart.py:6

All the tests that failed pass now, and the 2 others still do.
Found by the search in 2 s, after 5 tries:

--- a/src/shop/cart.py
+++ b/src/shop/cart.py
@@ -6,7 +6,7 @@
     for price in prices:
         result += price
-    return result + result * discount / 100
+    return result - result * discount / 100

Nothing was changed in your project. Add --apply to write it.
```

```powershell
pip install -e .
bug-fixer path/to/project --how search
bug-fixer path/to/project --test tests/test_cart.py::test_discount
```

The project needs tests that run with pytest. If it has a `.venv`, its Python is used, because its libraries are there. With another one: `--python`.

For the model it needs a server with the OpenAI format. The default is `qwen2.5-coder:7b` on [Ollama](https://ollama.com), and there are `BUG_FIXER_LLM`, `BUG_FIXER_LLM_URL` and `BUG_FIXER_LLM_KEY` for others. Without `--how` it tries the search first and the model after.

## From an issue

It needs [Docker](https://docs.docker.com/get-docker/) and a model. These commands are the same in PowerShell and in Linux:

```powershell
ollama pull qwen2.5-coder:14b
$env:BUG_FIXER_LLM = "qwen2.5-coder:14b"     # in Linux: export BUG_FIXER_LLM=qwen2.5-coder:14b
bug-fixer issue owner/repo#12
bug-fixer issue problem.txt --repo path/to/project --python 3.12
bug-fixer log RUN      # every decision, with its reason and what it spent
bug-fixer pr RUN       # shows the pull request and asks for your approval
```

The server has to give the model 8,192 tokens of context (`OLLAMA_CONTEXT_LENGTH=8192`).

| Phase | What the model can do | What the program decides |
| --- | --- | --- |
| Reproduce | `SEARCH`, `READ`, `TEST` | The test has to fail, running code of the project, and not because it is badly written |
| Fix | `SEARCH`, `READ`, `EDIT` | It can't touch the tests that exist. Each try starts from the original files |
| Check | nothing | The new test passes and no test that passed before fails. Only then it is *verified* |

- **Budget.** 24 steps, 120,000 tokens and 40 minutes, or what you say with `--steps`, `--tokens` and `--minutes`. It stops before the step that could pass the limit, and keeps the best change as *unverified*.
- **Money.** With a paid API, `--dollars 0.50 --price 0.15 0.60` stops before passing that amount. The prices are for a million tokens, in and out.
- **Useless answers.** It also stops after 10 answers in a row that can't be used: no action, a repeated one or an edit that does not apply. The number comes from the 120 saved runs of the benchmark: 18 of them reach it, none of those found a change after it, and with 8 one would have been lost. It saves little, 2% of the tokens.
- **Record.** `journal.jsonl` has a line for each decision of the model and of the program: action, reason, result and what was spent. `transcript.jsonl` has the exact texts.
- **Whole suite.** If it does not end in time, the test files closest to the change are used, and the pull request says which ones.
- **The pull request.** `bug-fixer pr` shows the title, the text, the change and the new test, and sends them with [`gh`](https://cli.github.com) only if a person at a terminal writes `owner/repo#12`. There is no option to skip it, and a change that is not verified can't be sent.

## The agent on SWE-bench Lite

[SWE-bench Lite](https://www.swebench.com) has 300 real issues of 12 projects, each with hidden tests. I used 60, with two models that run on a free machine of GitHub Actions, without GPU. The comparison is **one answer** of the same model: same search of code, same size of prompt, same format, but without tools, tests or second tries. The official program judges both.

| | Resolved | Rate | 95% interval |
| --- | ---: | ---: | --- |
| 7B, one answer | 4 of 60 | 6.7% | 2.6% to 15.9% |
| 7B, agent | 1 of 60 | 1.7% | 0.3% to 8.9% |
| 14B, one answer | 5 of 60 | 8.3% | 3.6% to 18.1% |
| 14B, agent | 6 of 60 | 10.0% | 4.7% to 20.1% |

**The agent does not show an advantage.** With the 14B, four issues were only solved by the agent and three only by one answer (McNemar, p = 1.00). With the 7B, none and three (p = 0.25). The agent spends about 13 times more tokens: a median of 44,000 against 3,300. With 60 cases, only a big difference could be seen.

### Why it fails

| Where it stopped | 7B, one answer | 7B, agent | 14B, one answer | 14B, agent |
| --- | ---: | ---: | ---: | ---: |
| resolved | 4 | 1 | 5 | 6 |
| breaks other tests | 0 | 1 | 0 | 1 |
| wrong change, in the right function | 8 | 15 | 15 | 16 |
| wrong function, in the right file | 7 | 7 | 6 | 7 |
| wrong file | 12 | 26 | 9 | 18 |
| no change that could be used | 29 | 10 | 25 | 11 |
| my program failed | 0 | 0 | 0 | 1 |

A program puts each case in its row by comparing the change with the real fix. "Right" is where the real fix is, so a good fix in another place would count as wrong.

**The tests that the model writes look like the main problem.** Most of them fail, but not because of the issue:

| Agent | 7B | 14B |
| --- | ---: | ---: |
| wrote a test that fails | 38 | 43 |
| and that passes with the real fix | 6 | 8 |
| said that its change was verified | 2 | 4 |
| and it was resolved | 0 | 1 |

- **A wrong test seems to make it lose good answers.** Six times one answer solved the issue and the agent did not, and in all six its test was wrong. `django-16046` says "when null", but the error that it describes comes from an empty text. One answer of the 14B solves it (`if str_number and str_number[0] == "-"`). The agent wrote a test for `None`, and only fixed `None`.
- **"Verified" is worth little with these models.** Only one of six was right. In `scikit-learn-10508` the test is good, but it only tries `transform`, and the real fix also changes `inverse_transform`. This is why the pull request asks to read the new test first.
- **What the agent does better is to give a change.** One answer leaves nothing useful in almost half of the cases: it copies the function as it was, or corrects the code of the person who wrote the issue. The agent sees the rejection and tries again, but many of those changes go to the wrong file.
- **Many steps are lost.** 29% of the steps of the 7B and 18% of the 14B repeat an action that was already done, and almost half of the edits (50% and 44%) can't be applied. Most of the runs end because there are no more steps.

### How it was measured

- **The sample was fixed before running a model on it**, with a hash and a seed, and each project has its part of the 300 ([sample.json](bench/swe/sample.json)). I improved the agent with other 6 cases, and did not change it after that.
- **Left out:** the project `requests`, because its tests need another server and the official fix failed in the 3 cases that I tried, and `sympy-13146`, that the official program judged once as good and once as bad with the same fix. In the other 60 the official fix passes.
- **Limits of the agent here:** 20 steps, 80,000 tokens and 80 minutes. It ran the test files closest to the change, and not the whole suite.
- **Models:** `qwen2.5-coder` 7B and 14B of Ollama, quantized (Q4_K_M), with 8,192 tokens of context. A bigger model or one trained to use tools can give another result.
- **Repeated:** seven cases of a model where the machine failed or the time of the job ended, with the same program. Where only one of the two answers had failed, only that one was replaced.
- **One case counts against the agent for an error of mine** (`matplotlib-25332`, 14B). It is corrected now, with a test, and I did not measure again.
- The models can have seen these projects in their training.

[Every change, every test and every decision](bench/swe/results) are in the repository. To repeat it: the workflow [bench](.github/workflows/bench.yml), with `swe-test`.

## Results from a failing test

The benchmark has 24 bugs in three small projects written for it. Half are small, such as `<` in place of `<=`. The other half are logic: a missing case, a forgotten copy, a wrong order. Each fix is judged twice, with the tests of the project and with **hidden tests** that the program never sees.

| | Small bugs, correct | Logic bugs, correct | Passed the visible tests and was wrong |
| --- | ---: | ---: | ---: |
| Search, without a model | 11 of 12 | 0 of 12 | 1 |
| qwen2.5-coder 1.5B | 1 of 12 | 1 of 12 | 0 |
| qwen2.5-coder 7B | 6 of 12 | 5 of 12 | 1 |
| **Search, then qwen2.5-coder 7B** | **11 of 12** | **4 of 12** | 2 |

- **The search is hard to beat on small bugs.** It needs no model and usually takes less than 10 seconds.
- **It can't add what is missing.** That is what the model is for: a forgotten negative case, a cache that does not count reading as using.
- **The 1.5B model is not useful here.** It writes the same wrong answer again and again, even with the error in front of it.
- **Both together are better than either.** 15 correct of 24, against 11 of each one. It is also faster than the model alone: 55 minutes for all, against 100.
- **Two fixes of 17 fooled the visible tests.** Only the hidden ones saw them.

The models ran in GitHub Actions, on CPU ([workflow](.github/workflows/bench.yml), [every answer](bench/results)). With 24 bugs, a difference of one or two means nothing.

The suspicious function comes first in 20 of the 24 bugs, and always among the first four.

My first measurement said that the 1.5B model fixed 0 of 24. Reading its answers, I saw that part of it was my fault: my instructions had the example `path/file.py`, the model copied "path/" and the program rejected its changes.

### On real libraries

I also put random bugs in three open source libraries, with their own tests, and used the search:

| Library | Fixed |
| --- | ---: |
| inflection 0.5.1 | 5 of 6 |
| toolz 1.0.0 | 6 of 6 |
| humanize 4.12.0 | 4 of 6 |

These bugs come from the same kind of changes that the search tries, so this measures if it finds the place in real code, not if it can think. There are no hidden tests here: "fixed" means that all the tests of the library pass.

The first time, inflection had 1 of 6. Most of its rules are made when the file is imported, outside any test, and the program did not look there. My own benchmark did not have that case. Now it does.

## How it works from a failing test

1. **See it fail.** The tests run twice. The ones that change from one run to the other are flaky, and they are left out.
2. **Find the place.** While they run, it writes down which lines each test uses. A line that the failing tests use and the others do not is suspicious ([Ochiai's formula](https://en.wikipedia.org/wiki/Spectrum-based_fault_localization)).
3. **Try.** The search makes one small change at a time, from the most suspicious line to the least. The model gets the error, the test and the suspicious functions, and if it fails it gets the new error.
4. **Prove it.** A fix has to pass the tests that failed and all the ones that passed before, twice, and once more in a new copy.

Your project is never touched without `--apply`, and not even then if its files changed in the meantime.

## Safety

Running the tests of a project runs its code, and here also code that a model wrote.

**The agent only runs code in Docker**, in a container that is thrown away each time: no network, no privileges, limits of memory and processes. The project is inside the image, so nothing that runs can touch the clone or its `.git`; the only thing that comes back is the report of the tests. Building the image does have network, because it installs the libraries of the project. The text of the issue reaches the model, but not a terminal, and the model has no tool to send anything.

**From a failing test**, Docker is an option:

- With `--docker IMAGE` there is no network, no access to your files, a read-only system and limits of memory and processes. The image needs pytest and the libraries of the project.
- Without it, the code runs as a normal process on a copy. It does not get your environment variables or the `.env` file, it has limits of time and memory, everything it starts ends with it and, on Linux if the system allows it, it has no network. On macOS there is no limit of memory. **It could still read or delete your files**, so use Docker with code that you do not trust.
- The model can't change the tests, leave the project or use tricks such as looking for pytest or stopping the program.

## Limits

- Passing the tests is not being right. In the benchmark there is a fix that passes all of them and is wrong, and only the hidden tests saw it. Read the change before you use it.
- Only Python and pytest. To test a project that needs more than `pip install`, the agent accepts an image with everything: `--image`. The `addopts` of the project are ignored, because options such as running in parallel hide which test runs each line.
- The search changes one place at a time. It can't add what is missing.
- The benchmark of 24 bugs is small and mine.

## Tests

```bash
pip install -e ".[dev]"
pytest -q
python bench/run_bench.py --check
python bench/run_bench.py --how search
python bench/swe/swe.py report
```

The tests with Docker need `BUG_FIXER_DOCKER`, with the name of an image that has pytest.

MIT License
