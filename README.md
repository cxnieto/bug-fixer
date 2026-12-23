# bug-fixer

[![ci](https://github.com/cxnieto/bug-fixer/actions/workflows/ci.yml/badge.svg)](https://github.com/cxnieto/bug-fixer/actions/workflows/ci.yml)

You have a Python project and a test that fails. This program looks for the fix on a copy, proves it with the whole suite and shows you the change. It works in two ways: trying small changes one by one, without any AI, or asking a language model.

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

## Try it

```bash
pip install -e .
bug-fixer path/to/project --how search
bug-fixer path/to/project --test tests/test_cart.py::test_discount
```

The project needs tests that run with pytest. If it has a `.venv`, its Python is used, because its libraries are there. With another one: `--python`.

For the model it needs a server with the OpenAI format. The default is `qwen2.5-coder:7b` on [Ollama](https://ollama.com), and there are `BUG_FIXER_LLM`, `BUG_FIXER_LLM_URL` and `BUG_FIXER_LLM_KEY` for others. Without `--how` it tries the search first and the model after.

## Results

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

## How it works

1. **See it fail.** The tests run twice. The ones that change from one run to the other are flaky, and they are left out.
2. **Find the place.** While they run, it writes down which lines each test uses. A line that the failing tests use and the others do not is suspicious ([Ochiai's formula](https://en.wikipedia.org/wiki/Spectrum-based_fault_localization)).
3. **Try.** The search makes one small change at a time, from the most suspicious line to the least. The model gets the error, the test and the suspicious functions, and if it fails it gets the new error.
4. **Prove it.** A fix has to pass the tests that failed and all the ones that passed before, twice, and once more in a new copy.

Your project is never touched without `--apply`, and not even then if its files changed in the meantime.

## Safety

Running the tests of a project runs its code, and here also code that a model wrote.

- With `--docker IMAGE` there is no network, no access to your files, a read-only system and limits of memory and processes. The image needs pytest and the libraries of the project.
- Without it, the code runs as a normal process on a copy. It does not get your environment variables or the `.env` file, it has limits of time and memory, everything it starts ends with it and, on Linux if the system allows it, it has no network. On macOS there is no limit of memory. **It could still read or delete your files**, so use Docker with code that you do not trust.
- The model can't change the tests, leave the project or use tricks such as looking for pytest or stopping the program.

## Limits

- Passing the tests is not being right. In the benchmark there is a fix that passes all of them and is wrong, and only the hidden tests saw it. Read the change before you use it.
- It needs a test that fails. It does not start from a description of the problem.
- Only Python and pytest. The `addopts` of the project are ignored, because options such as running in parallel hide which test runs each line.
- The search changes one place at a time. It can't add what is missing.
- The benchmark is small and mine. For a serious comparison there is [SWE-bench](https://www.swebench.com).

## Tests

```bash
pip install -e ".[dev]"
pytest -q
python bench/run_bench.py --check
python bench/run_bench.py --how search
```

MIT License
