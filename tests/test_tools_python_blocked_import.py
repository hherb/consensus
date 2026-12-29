"""A Seatbelt-blocked import is reported as a sandbox fault (#169).

When the profile stops the worker listing a directory on its ``sys.path``,
``import x`` in user code fails with a plain ``ModuleNotFoundError``, which
reads as "not installed". The handler tells the two apart by looking for the
module, from the host (which is not sandboxed), in the path entries the
worker searches but the profile hides (``hidden_path_entries``).
"""

import asyncio
import errno
import json
import os
import sys

import pytest

from consensus.tools_python import create_python_provider
from consensus.tools_python.constants import PYTHON_MAX_OUTPUT
from consensus.tools_python.read_paths import hidden_path_entries
from consensus.tools_python.result import blocked_import

from .test_tools_python_failures import CTX, FakeProc, FakeSpawner
from .test_tools_python_seatbelt import needs_seatbelt

EXECUTION = "consensus.tools_python.execution"
READ_PATHS = "consensus.tools_python.read_paths"


def _traceback(last_line: str) -> str:
    """Return a worker traceback ending in *last_line*."""
    return ('Traceback (most recent call last):\n  File "<sandbox>", line 1, '
            f"in <module>\n{last_line}\n")


def _missing(name: str) -> str:
    """Return the traceback of a failed ``import name``."""
    return _traceback(f"ModuleNotFoundError: No module named '{name}'")


@pytest.fixture
def hidden(tmp_path) -> str:
    """Return a directory holding module ``mod169`` and namespace package ``ns169``."""
    (tmp_path / "mod169.py").write_text("X = 1\n")
    (tmp_path / "ns169").mkdir()
    return str(tmp_path)


# --- the check ---


def test_a_module_in_a_hidden_dir_is_reported_with_its_origin(hidden):
    assert blocked_import(_missing("mod169"), lambda: [hidden]) == (
        "mod169", os.path.join(hidden, "mod169.py"))


def test_a_namespace_package_is_reported_with_its_directory(hidden):
    name, where = blocked_import(_missing("ns169"), lambda: [hidden])
    assert name == "ns169"
    assert os.path.join(hidden, "ns169") in where


@pytest.mark.parametrize("error", [
    _missing("no_such_module_anywhere_169"),            # really missing
    _missing("json"),                                   # on the host, in no hidden dir
    _missing("x.mod169"),                               # dotted: only top-level names
    _traceback("ValueError: No module named 'mod169'"),  # another error's text
    _missing("mod169") + _traceback("KeyError: 'x'"),   # not what ended the run
    "",
])
def test_other_errors_are_not_reported(hidden, error):
    assert blocked_import(error, lambda: [hidden]) is None


def test_a_check_that_fails_is_logged_and_reports_nothing(caplog):
    def no_descriptors() -> list[str]:
        """Fail the way a path lookup does when descriptors run out."""
        raise OSError(errno.EMFILE, "Too many open files")

    with caplog.at_level("WARNING", logger="consensus.tools_python"):
        assert blocked_import(_missing("mod169"), no_descriptors) is None
    assert any("'mod169'" in r.getMessage() for r in caplog.records)


def test_hidden_entries_are_those_the_worker_searches_but_may_not_read(monkeypatch):
    monkeypatch.setattr(f"{READ_PATHS}.SEATBELT_PRIVATE_ROOTS", ("/priv169",))
    monkeypatch.setattr(f"{READ_PATHS}.worker_read_paths", lambda: ["/priv169/venv"])
    monkeypatch.setattr(sys, "path", [
        "/priv169/first",            # sys.path[0]: not on the worker's path
        "/priv169/venv/site",        # re-allowed
        "/priv169/launch",           # under a private root, not re-allowed
        "/public169/lib",            # the profile denies nothing here
        "",
    ])
    assert hidden_path_entries() == ["/priv169/launch"]


# --- through the handler ---


async def _run(monkeypatch, error: str, hidden_dirs: tuple[str, ...] = (),
               sandboxed: bool = True, stdout: str = ""):
    """Run the handler over a fake worker that reports *error*."""
    cmd = (lambda *a: ["/usr/bin/sandbox-exec", "-p", "x", a[0], *a[1]]) if sandboxed \
        else (lambda *a: None)
    monkeypatch.setattr(f"{EXECUTION}._build_macos_sandbox_cmd", cmd)
    monkeypatch.setattr(f"{EXECUTION}.hidden_path_entries", lambda: list(hidden_dirs))
    out = json.dumps({"stdout": stdout, "stderr": "", "last_expr": None, "error": error})
    monkeypatch.setattr(asyncio, "create_subprocess_exec",
                        FakeSpawner(FakeProc(stdout=out.encode())))
    return await create_python_provider().execute("execute_python", {"code": "import x"}, CTX)


async def test_blocked_import_gets_a_hint_and_an_error_log(monkeypatch, caplog, hidden):
    with caplog.at_level("ERROR", logger="consensus.tools_python"):
        result = await _run(monkeypatch, _missing("mod169"), (hidden,))
    assert result.is_error
    assert "No module named 'mod169'" in result.content, "the traceback stays"
    assert "not a missing package" in result.content
    assert hidden not in result.content, "the host path stays in the log"
    assert any("'mod169'" in r.getMessage() and os.path.join(hidden, "mod169.py")
               in r.getMessage() for r in caplog.records)


async def test_the_hint_survives_output_truncation(monkeypatch, hidden):
    result = await _run(monkeypatch, _missing("mod169"), (hidden,),
                        stdout="x" * (PYTHON_MAX_OUTPUT + 10))
    assert "truncated" in result.content
    assert "not a missing package" in result.content


@pytest.mark.parametrize("name", ["no_such_module_anywhere_169", "json"],
                         ids=["really_missing", "on_the_host_but_readable"])
async def test_a_module_in_no_hidden_dir_gets_no_hint(monkeypatch, caplog, hidden, name):
    """``json``: a hand-raised error, or a module the worker's own bundle lacks."""
    with caplog.at_level("ERROR", logger="consensus.tools_python"):
        result = await _run(monkeypatch, _missing(name), (hidden,))
    assert result.is_error
    assert "not a missing package" not in result.content
    assert not caplog.records


async def test_no_hint_without_the_sandbox(monkeypatch, hidden):
    result = await _run(monkeypatch, _missing("mod169"), (hidden,), sandboxed=False)
    assert result.is_error
    assert "not a missing package" not in result.content


@needs_seatbelt
async def test_real_seatbelt_blocked_import_is_reported(tmp_path, monkeypatch):
    """End to end: the launch directory is on ``PYTHONPATH``, as in ``PYTHONPATH=.``."""
    if not os.path.realpath(tmp_path).startswith("/private/var/folders/"):
        pytest.skip(f"tmp_path is not under a root the profile denies: {tmp_path}")
    # ``pillow`` is on the worker's import whitelist but is no real module name.
    (tmp_path / "pillow.py").write_text("X = 1\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))  # on the worker's sys.path
    # Where PYTHONPATH puts it in the host at startup; as the cwd it is never re-allowed.
    monkeypatch.setattr(sys, "path", [sys.path[0], str(tmp_path), *sys.path[1:]])
    monkeypatch.chdir(tmp_path)
    run = {"code": "import pillow\nprint(pillow.X)"}
    with monkeypatch.context() as unsandboxed:
        unsandboxed.setattr(f"{EXECUTION}._build_macos_sandbox_cmd", lambda *a: None)
        control = await create_python_provider().execute("execute_python", run, CTX)
    assert not control.is_error, "without the profile the worker imports it"
    result = await create_python_provider().execute("execute_python", run, CTX)
    assert result.is_error
    assert "No module named 'pillow'" in result.content
    assert "not a missing package" in result.content
    assert str(tmp_path) not in result.content
