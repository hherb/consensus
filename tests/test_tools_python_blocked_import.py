"""A Seatbelt-blocked import is reported as a sandbox fault (#169).

When the profile stops the worker listing a directory on its ``sys.path``,
``import x`` in user code fails with a plain ``ModuleNotFoundError``, which
reads as "not installed". The handler tells the two apart by asking the host
interpreter, which is not sandboxed, whether it can find the module.
"""

import asyncio
import json

import pytest

from consensus.tools_python import create_python_provider
from consensus.tools_python.result import blocked_import

from .test_tools_python_failures import CTX, FakeProc, FakeSpawner
from .test_tools_python_seatbelt import needs_seatbelt

EXECUTION = "consensus.tools_python.execution"


def _traceback(last_line: str) -> str:
    """Return a worker traceback ending in *last_line*."""
    return ('Traceback (most recent call last):\n  File "<sandbox>", line 1, '
            f"in <module>\n{last_line}\n")


def _missing(name: str) -> str:
    """Return the traceback of a failed ``import name``."""
    return _traceback(f"ModuleNotFoundError: No module named '{name}'")


# --- the pure check ---


def test_a_module_the_host_finds_is_reported_with_its_origin():
    name, origin = blocked_import(_missing("json"))
    assert name == "json"
    assert origin.endswith("__init__.py")


@pytest.mark.parametrize("error", [
    _missing("no_such_module_anywhere_169"),          # really missing
    _missing("json.no_such_submodule"),               # the parent package was readable
    _traceback("ValueError: No module named 'json'"),  # another error's text
    _missing("json") + _traceback("KeyError: 'x'"),   # not what ended the run
    "",
])
def test_other_errors_are_not_reported(error):
    assert blocked_import(error) is None


# --- through the handler ---


async def _run(monkeypatch, error: str, sandboxed: bool = True):
    """Run the handler over a fake worker that reports *error*."""
    cmd = (lambda *a: ["/usr/bin/sandbox-exec", "-p", "x", a[0], *a[1]]) if sandboxed \
        else (lambda *a: None)
    monkeypatch.setattr(f"{EXECUTION}._build_macos_sandbox_cmd", cmd)
    stdout = json.dumps({"stdout": "", "stderr": "", "last_expr": None, "error": error})
    monkeypatch.setattr(asyncio, "create_subprocess_exec",
                        FakeSpawner(FakeProc(stdout=stdout.encode())))
    return await create_python_provider().execute("execute_python", {"code": "import json"}, CTX)


async def test_blocked_import_gets_a_hint_and_an_error_log(monkeypatch, caplog):
    with caplog.at_level("ERROR", logger="consensus.tools_python"):
        result = await _run(monkeypatch, _missing("json"))
    assert result.is_error
    assert "No module named 'json'" in result.content, "the traceback stays"
    assert "not a missing package" in result.content
    origin = blocked_import(_missing("json"))[1]
    assert origin not in result.content, "the host path stays in the log"
    assert any("'json'" in r.getMessage() and origin in r.getMessage()
               for r in caplog.records)


async def test_a_really_missing_module_gets_no_hint(monkeypatch, caplog):
    with caplog.at_level("ERROR", logger="consensus.tools_python"):
        result = await _run(monkeypatch, _missing("no_such_module_anywhere_169"))
    assert result.is_error
    assert "not a missing package" not in result.content
    assert not caplog.records


async def test_no_hint_without_the_sandbox(monkeypatch):
    result = await _run(monkeypatch, _missing("json"), sandboxed=False)
    assert result.is_error
    assert "not a missing package" not in result.content


@needs_seatbelt
async def test_real_seatbelt_blocked_import_is_reported(tmp_path, monkeypatch):
    """End to end: a module on the worker's path in a directory it may not list."""
    # ``pillow`` is on the worker's import whitelist but is no real module name.
    (tmp_path / "pillow.py").write_text("X = 1\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))  # on the worker's sys.path
    monkeypatch.syspath_prepend(str(tmp_path))  # sys.path[0]: found here, not re-allowed
    result = await create_python_provider().execute(
        "execute_python", {"code": "import pillow"}, CTX)
    assert result.is_error
    assert "No module named 'pillow'" in result.content
    assert "not a missing package" in result.content
