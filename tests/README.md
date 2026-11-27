# Running the tests

```
pip install pytest-homeassistant-custom-component
python tests/install_requirements.py
pytest
```

The first line brings in Home Assistant core and its test tools. The second
installs the libraries of the few built-in components the tests use, at the
versions that Home Assistant release expects. Use the
Python version your Home Assistant release needs (3.13 at the time of writing).

- `test_core.py` — the policy engine, registry, audit log, offline guard and
  habit maths. No Home Assistant instance involved.
- `test_llama_client.py` — the HTTP client, against a tiny fake server.
- `test_integration.py` — the whole integration inside an in-memory Home
  Assistant, with the language model replaced by scripted replies.

## On Windows

Home Assistant does not officially support Windows, and its test harness
imports two Unix-only modules. `tests/win_shims/` holds empty stand-ins for
them. Put that folder on the path when you run the tests:

```powershell
$env:PYTHONPATH = "tests/win_shims"; pytest
```

`conftest.py` also switches off the harness's socket blocking on Windows,
because the Windows event loop cannot start without a local socket pair. The
tests themselves only ever connect to `127.0.0.1`.

Nothing in `win_shims/` is used by the integration itself, and none of this
applies on Linux, macOS or in CI.

## A brand-new Home Assistant release

The test package above is published a little after each Home Assistant
release. Until then, `dev/smoke_test.py` checks the newest version directly:
it starts a real Home Assistant, adds the integration through its setup flow,
runs two scripted conversations and checks that a light turns on and an
unlock waits for approval.

```
pip install homeassistant==<version>
python dev/smoke_test.py .
```

It prints `RESULT: PASS` or `RESULT: FAIL`. Watch the output for warnings that
mention `warmind`: that is how Home Assistant announces upcoming changes.
