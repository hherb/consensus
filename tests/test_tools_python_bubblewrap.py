"""The Linux sandbox around the worker: bubblewrap (issue #191).

The first half fakes the process launch and runs anywhere. The second runs
``bwrap`` with the command the handler builds; it is skipped where bubblewrap
is not installed or may not create namespaces.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from consensus.tools_python import bubblewrap, create_python_provider
from consensus.tools_python.bubblewrap import find_bwrap  # the real one
from consensus.tools_python.constants import (
    BWRAP_PRIVATE_ROOTS, BWRAP_SYSTEM_PATHS, NO_BWRAP_NOTE, NO_OS_SANDBOX_NOTE,
)
from consensus.tools_python.read_paths import interpreter_paths, readable_paths

from .test_tools_python_failures import CTX, FakeProc, FakeSpawner

EXECUTION = "consensus.tools_python.execution"
MODULE = "consensus.tools_python.bubblewrap"
READ_PATHS = "consensus.tools_python.read_paths"
BWRAP = "/usr/bin/bwrap"
RESULT = json.dumps({"stdout": "x", "stderr": "", "last_expr": None,
                     "error": None}).encode()


async def run(code: str = "1"):
    """Run *code* through the tool."""
    return await create_python_provider().execute("execute_python", {"code": code}, CTX)


# --- which sandbox, and what the result says ---


@pytest.fixture
def linux(monkeypatch):
    """Pretend to be a Linux host with ``bwrap``, on which it was not tried yet."""
    monkeypatch.setattr(f"{EXECUTION}.platform.system", lambda: "Linux")
    monkeypatch.setattr(f"{MODULE}.find_bwrap", lambda: BWRAP)
    monkeypatch.setattr(f"{MODULE}._working", set())


def spawn(monkeypatch, *procs) -> FakeSpawner:
    """Replace the process launch by one that hands out *procs*."""
    spawner = FakeSpawner(*procs)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawner)
    return spawner


async def test_a_run_uses_bubblewrap_after_one_trial(linux, monkeypatch):
    spawner = spawn(monkeypatch, FakeProc(), FakeProc(stdout=RESULT), FakeProc(stdout=RESULT))
    first, second = await run(), await run()
    assert [call[0] for call in spawner.calls] == [BWRAP] * 3, "one trial, two runs"
    assert spawner.calls[0] == spawner.calls[1], "the trial is the run's own command"
    for result in (first, second):
        assert not result.is_error
        assert "operating-system sandbox" not in result.content


@pytest.mark.parametrize("trial", [
    FakeProc(returncode=1, stderr=b"bwrap: No permissions to create new namespace"),
    PermissionError("bwrap"),
], ids=["exits", "does_not_launch"])
async def test_a_bubblewrap_that_does_not_work_is_logged_and_tried_again(
        linux, monkeypatch, caplog, trial):
    spawner = spawn(monkeypatch, trial, FakeProc(stdout=RESULT),
                    FakeProc(), FakeProc(stdout=RESULT))
    without = await run()
    assert spawner.calls[1][0] != BWRAP
    assert not without.is_error
    assert without.content.endswith(NO_BWRAP_NOTE)
    [warning] = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "bubblewrap" in warning
    assert ("No permissions" if isinstance(trial, FakeProc) else "PermissionError"
            ) in warning, "the operator's only clue"
    within = await run()
    assert spawner.calls[3][0] == BWRAP, "it was permitted since; no restart needed"
    assert NO_OS_SANDBOX_NOTE not in within.content


async def test_a_trial_that_hangs_is_killed(linux, monkeypatch):
    trial = FakeProc(hang=True)
    spawn(monkeypatch, trial, FakeProc(stdout=RESULT))
    monkeypatch.setattr(f"{MODULE}.BWRAP_PROBE_TIMEOUT", 0.01)
    result = await run()
    assert trial.killed
    assert result.content.endswith(NO_BWRAP_NOTE)


@pytest.mark.parametrize("system, note", [
    ("Linux", NO_BWRAP_NOTE), ("Windows", NO_OS_SANDBOX_NOTE)])
async def test_a_run_without_a_sandbox_says_so(monkeypatch, system, note):
    monkeypatch.setattr(f"{EXECUTION}.platform.system", lambda: system)
    spawner = spawn(monkeypatch, FakeProc(stdout=RESULT))
    result = await run()
    assert spawner.calls[0][0] != BWRAP
    assert result.content.endswith(note)


async def test_a_failed_run_has_the_note_and_the_trial_no_api_key(linux, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-SECRET")
    spawner = spawn(monkeypatch, FakeProc(returncode=1),
                    FakeProc(returncode=1, stderr=b"boom"))
    result = await run()
    assert result.is_error
    assert result.content.endswith(NO_BWRAP_NOTE)
    assert "OPENAI_API_KEY" not in spawner.kwargs[0]["env"]


async def test_a_bubblewrap_that_stops_working_is_tried_again(
        linux, monkeypatch, caplog):
    """Namespaces forbidden since the trial: not the code's fault, and the next
    run finds out by a trial of its own, never by running this code again."""
    spawner = spawn(
        monkeypatch, FakeProc(), FakeProc(stdout=RESULT),
        FakeProc(returncode=1, stderr=b"bwrap: Creating new namespace failed"),
        FakeProc(returncode=1), FakeProc(stdout=RESULT))
    assert not (await run()).is_error
    broken = await run()
    assert broken.is_error
    assert "not an error in your code" in broken.content
    assert "namespace" not in broken.content
    assert any("namespace failed" in r.getMessage() and r.levelname == "ERROR"
               for r in caplog.records)
    assert len(spawner.calls) == 3, "the code is not started again"
    without = await run()
    assert not without.is_error
    assert without.content.endswith(NO_BWRAP_NOTE)


@pytest.mark.parametrize("signal, message", [(9, "SIGKILL"), (24, "CPU time limit")])
async def test_a_killed_worker_is_recognised_through_bwrap(
        linux, monkeypatch, signal, message):
    spawn(monkeypatch, FakeProc(), FakeProc(returncode=128 + signal))
    assert message in (await run()).content


async def test_an_import_bubblewrap_hides_gets_the_hint(linux, monkeypatch, tmp_path):
    (tmp_path / "mod191.py").write_text("X = 1\n")
    monkeypatch.setattr(sys, "path", [sys.path[0], str(tmp_path), *sys.path[1:]])
    monkeypatch.chdir(tmp_path)  # the cwd is never shown to the worker
    out = json.dumps({"stdout": "", "stderr": "", "last_expr": None, "error":
                      "ModuleNotFoundError: No module named 'mod191'"})
    spawn(monkeypatch, FakeProc(), FakeProc(stdout=out.encode()))
    result = await run()
    assert "not a missing package" in result.content
    assert str(tmp_path) not in result.content


def test_find_bwrap_looks_on_linux_only(monkeypatch):
    monkeypatch.setattr(f"{MODULE}.shutil.which", lambda name: f"/x/{name}")
    monkeypatch.setattr(f"{MODULE}.platform.system", lambda: "Linux")
    assert find_bwrap() == "/x/bwrap"
    monkeypatch.setattr(f"{MODULE}.platform.system", lambda: "Darwin")
    assert find_bwrap() is None


# --- what the worker sees ---


def _pairs(cmd: list[str], option: str) -> list[tuple[str, str]]:
    """Return the two arguments of every *option* in *cmd*."""
    return [(cmd[i + 1], cmd[i + 2]) for i, arg in enumerate(cmd) if arg == option]


def test_the_command_isolates_the_worker(tmp_path, monkeypatch):
    """The boundary itself, checked on hosts without ``bwrap`` too. The run
    directory is under a link, like a symlinked ``TMPDIR``."""
    root = Path(os.path.realpath(tmp_path))
    (root / "real" / "run").mkdir(parents=True)
    (root / "link").symlink_to(root / "real")
    (root / "python").symlink_to(root / "real")
    monkeypatch.setattr(f"{MODULE}.interpreter_paths", lambda: {str(root / "python")})
    monkeypatch.setattr(f"{READ_PATHS}.interpreter_paths", lambda: set())
    worker = ["/usr/bin/python3", "-P", "worker.py"]
    cmd = bubblewrap.build_command(BWRAP, worker, str(root / "link" / "run"))
    end = cmd.index("--")
    options, run_dir = cmd[:end], str(root / "real" / "run")
    assert cmd[end + 1:] == worker
    assert {"--unshare-all", "--die-with-parent", "--new-session"} <= set(options)
    assert options[options.index("--cap-drop") + 1] == "ALL"
    assert _pairs(options, "--bind") == [(run_dir, run_dir)], "all it may write"
    assert not {"--share-net", "--bind-try", "--dev-bind", "--dev-bind-try"} & {*options}
    assert options[options.index("--remount-ro") + 1] == "/"
    assert options.index("--remount-ro") > options.index("--bind")
    assert options[options.index("--chdir") + 1] == run_dir
    assert set(_pairs(options, "--symlink")) == {
        (str(root / "real"), str(root / "link")),
        (str(root / "real"), str(root / "python"))}


def test_the_real_lists_show_no_user_data():
    assert not {"/", "/etc", "/home", "/root", "/tmp", "/var", "/run", "/mnt",
                "/media", "/srv", "/opt", "/proc"} & {*BWRAP_SYSTEM_PATHS}
    assert {"/home", "/root", "/tmp", "/var/tmp", "/mnt", "/media", "/run",
            "/srv"} <= {*BWRAP_PRIVATE_ROOTS}


def test_loader_directories_are_readable_but_not_home(tmp_path, monkeypatch):
    """The worker gets ``LD_LIBRARY_PATH``, so it must see what that names."""
    home, libs = Path(os.path.realpath(tmp_path)) / "home", tmp_path / "libs"
    home.mkdir()
    libs.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{libs}:{home}::relative:/missing191")
    monkeypatch.chdir(home)
    (home / "relative").mkdir()
    assert str(libs) in interpreter_paths()
    assert "relative" not in interpreter_paths()
    shown = readable_paths(())
    assert os.path.realpath(libs) in shown
    assert not {str(home), str(home / "relative")} & {*shown}


def test_a_deleted_working_directory_is_no_error(monkeypatch):
    def gone() -> str:
        raise FileNotFoundError("cwd")
    monkeypatch.setattr(f"{READ_PATHS}.os.getcwd", gone)
    assert readable_paths(BWRAP_PRIVATE_ROOTS)


def test_the_links_to_the_interpreter_are_made_again(tmp_path, monkeypatch):
    """uv's layout: the venv's python names its base through a link in
    ``~/.local`` that no ``sys`` path mentions. Nothing around it is shown."""
    root = Path(os.path.realpath(tmp_path))
    base = root / "local" / "cpython-3.12.5"
    (base / "bin").mkdir(parents=True)
    (base / "bin" / "python3.12").touch()
    (root / "local" / "secret").touch()
    link = root / "local" / "cpython-3.12"
    link.symlink_to("cpython-3.12.5")
    venv = root / "venv"
    (venv / "bin").mkdir(parents=True)
    python = venv / "bin" / "python"
    python.symlink_to(link / "bin" / "python3.12")
    monkeypatch.setattr(f"{MODULE}.BWRAP_PRIVATE_ROOTS", ())
    for module in (MODULE, READ_PATHS):
        monkeypatch.setattr(f"{module}.interpreter_paths",
                            lambda: {str(venv), str(base)})
    cmd = bubblewrap.build_command(BWRAP, [str(python)], str(root))
    assert _pairs(cmd, "--symlink") == [("cpython-3.12.5", str(link))], (
        "the venv is mounted, so its own link is there")
    mounted = [path for path, _ in _pairs(cmd, "--ro-bind-try")]
    assert mounted[len(BWRAP_SYSTEM_PATHS):] == sorted([str(venv), str(base)])


def test_links_to_follows_nested_relative_and_looping_links(tmp_path):
    root = Path(os.path.realpath(tmp_path))
    (root / "a" / "real").mkdir(parents=True)
    (root / "a" / "up").symlink_to("../b")
    (root / "b").symlink_to(root / "a" / "real")
    (root / "loop").symlink_to("loop")
    assert bubblewrap.links_to(f"{root}/a/up/./x") == {
        f"{root}/a/up": "../b", f"{root}/b": f"{root}/a/real"}
    assert bubblewrap.links_to(f"{root}/a/real/../x") == {}
    assert bubblewrap.links_to(f"{root}/loop") == {}


def test_home_the_cwd_and_user_data_roots_are_not_visible(tmp_path, monkeypatch):
    root = Path(os.path.realpath(tmp_path))
    home, cwd, venv = root / "home", root / "home/repo", root / "home/venv"
    for path in (cwd, venv):
        path.mkdir(parents=True)
    monkeypatch.setattr(f"{MODULE}.BWRAP_PRIVATE_ROOTS", ("/data191",))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(f"{READ_PATHS}.interpreter_paths", lambda: {
        str(home), str(root), str(cwd), str(venv), "/data191", "/"})
    assert bubblewrap.visible_paths()[len(BWRAP_SYSTEM_PATHS):] == [str(venv)]


# --- the real thing ---


def _bwrap_works() -> bool:
    """Return True if this host has a bubblewrap that can make namespaces."""
    bwrap = find_bwrap()
    return bwrap is not None and subprocess.run(
        [bwrap, "--unshare-all", "--ro-bind", "/", "/", "--proc", "/proc", "true"],
        capture_output=True).returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_works(),
                                 reason="needs a working bubblewrap (Linux)")


@pytest.fixture
def real_bwrap(monkeypatch):
    """Undo the suite-wide ``no_bubblewrap``."""
    monkeypatch.setattr(f"{MODULE}.find_bwrap", find_bwrap)


@pytest.fixture
def sandbox_dir():
    """A directory made the way the handler makes it."""
    path = tempfile.mkdtemp(prefix="consensus-sandbox-")
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _python(code: str, sandbox_dir: str) -> subprocess.CompletedProcess:
    """Run *code* with plain Python in the sandbox the handler builds."""
    return subprocess.run(
        bubblewrap.build_command(find_bwrap(), [sys.executable, "-I", "-c", code],
                                 sandbox_dir),
        capture_output=True, text=True, timeout=60, cwd=sandbox_dir)


@needs_bwrap
async def test_the_real_worker_runs_under_bubblewrap(real_bwrap):
    result = await run("open('f.txt', 'w').write('hi')\nprint(open('f.txt').read())")
    assert not result.is_error, result.content
    assert "hi" in result.content
    assert "operating-system sandbox" not in result.content


@needs_bwrap
async def test_the_real_worker_imports_a_compiled_package(real_bwrap):
    pytest.importorskip("numpy")
    result = await run("import numpy\nprint(numpy.linalg.inv(numpy.eye(3)).sum())")
    assert not result.is_error, result.content
    assert "3.0" in result.content
    assert "operating-system sandbox" not in result.content


@needs_bwrap
def test_only_the_run_directory_is_writable(sandbox_dir):
    targets = ["/x", "/usr/x", "/etc/x", "/tmp/x", os.path.join(sys.prefix, "x"),
               os.path.join(sandbox_dir, "x")]
    result = _python(f"""
for path in {targets!r}:
    try:
        open(path, "w").write("x")
        print(path)
    except OSError:
        pass
""", sandbox_dir)
    assert result.stdout.split() == targets[-1:], result.stderr
    assert os.listdir(sandbox_dir) == ["x"]


@needs_bwrap
def test_user_data_and_other_processes_are_not_visible(sandbox_dir, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    with tempfile.NamedTemporaryFile(dir=Path.home(), prefix="consensus-test-") as mine:
        result = _python(f"""
import os
print([p for p in ({str(secret)!r}, {mine.name!r},
                   "/etc/passwd", "/root", "/proc/{os.getpid()}/environ")
       if os.path.exists(p)])
print(len([p for p in os.listdir("/proc") if p.isdigit()]) <= 2)
""", sandbox_dir)
    assert result.stdout.split() == ["[]", "True"], result.stderr


@needs_bwrap
def test_a_loader_directory_is_visible(sandbox_dir, tmp_path, monkeypatch):
    (tmp_path / "libs").mkdir()
    lib = tmp_path / "libs" / "lib191.so"
    lib.touch()
    monkeypatch.setenv("LD_LIBRARY_PATH", str(lib.parent))
    result = _python(f"import os; print(os.path.exists({str(lib)!r}))", sandbox_dir)
    assert result.stdout.split() == ["True"], result.stderr


@needs_bwrap
def test_there_is_no_network(sandbox_dir):
    with __import__("socket").create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        result = _python(f"""
import socket
print([name for _, name in socket.if_nameindex()])
try:
    socket.create_connection(("127.0.0.1", {port}), timeout=3)
    print("CONNECTED")
except OSError:
    print("REFUSED")
""", sandbox_dir)
    assert result.stdout.split() == ["['lo']", "REFUSED"], result.stderr


@needs_bwrap
def test_a_signal_is_reported_as_asyncio_would(sandbox_dir):
    result = _python("import os; os.kill(os.getpid(), 9)", sandbox_dir)
    assert bubblewrap.worker_returncode(result.returncode) == -9


@needs_bwrap
async def test_a_timeout_leaves_no_worker_behind(real_bwrap, monkeypatch):
    """Killing ``bwrap`` must take the worker in its namespace with it."""
    def workers() -> list[str]:
        """Return the command lines of the live sandbox workers."""
        found = []
        for proc in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                line = proc.read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if "sandbox_worker.py" in line:
                found.append(line)
        return found

    assert not (await run()).is_error  # the trial, outside the short timeout
    monkeypatch.setattr(f"{EXECUTION}._compute_wall_timeout", lambda: 2.0)
    task = asyncio.create_task(run("while True: pass"))
    await asyncio.sleep(1)
    assert workers(), "it was running"
    assert "timed out" in (await task).content
    for _ in range(50):
        if not workers():
            break
        await asyncio.sleep(0.05)
    assert workers() == []
