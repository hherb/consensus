"""Limits and security blocklists for the sandboxed Python tools."""

import re

PYTHON_MAX_OUTPUT: int = 50_000  # Max chars of output returned
# Wall-clock timeout multiplier: wall time = CPU limit * this factor.
# Factor > 1 accounts for I/O waits, library load time, and multi-core work
# that doesn't count against RLIMIT_CPU linearly.
WALL_TIMEOUT_MULTIPLIER: float = 1.5
MIN_WALL_TIMEOUT_SECONDS: float = 30.0  # Floor: never less than 30s
# CPU limit assumed when the sandbox worker's own computation fails.
FALLBACK_CPU_LIMIT_SECONDS: int = 30
INSTALL_APPROVAL_TIMEOUT: float = 300.0  # 5 minutes for user to approve
INSTALL_EXEC_TIMEOUT: float = 120.0  # 2 minutes for uv pip install
INSTALL_CHECK_TIMEOUT: float = 30.0  # importlib.metadata "already installed?" probe
INSTALL_ERROR_MAX_CHARS: int = 2000  # uv error output shown to the model
WORKER_DIAGNOSTIC_MAX_CHARS: int = 1000  # worker stdout/stderr shown on a crash
REQUEST_ID_HEX_CHARS: int = 8  # random suffix length of an approval request id
# Replies (lower-cased, stripped) that approve or deny a package install.
INSTALL_APPROVAL_WORDS = frozenset({"yes", "y", "approve", "ok"})
INSTALL_DENIAL_WORDS = frozenset({"no", "n", "deny"})
# Directories holding user data on macOS. The Seatbelt profile lets the
# worker stat paths under them but read no file or listing there, except the
# directories its interpreter needs and its run directory (issue #163), and
# Homebrew's service data dirs (Postgres, Redis, ...; issue #166).
SEATBELT_PRIVATE_ROOTS: tuple[str, ...] = (
    "/Users", "/Volumes", "/private/tmp", "/private/var/tmp", "/private/var/folders",
    "/opt/homebrew/var", "/usr/local/var",
)
# The same for Linux: no path that is or holds one of these is shown to a
# worker under bubblewrap, nor one that is or holds $HOME (issue #191).
BWRAP_PRIVATE_ROOTS: tuple[str, ...] = (
    "/home", "/root", "/tmp", "/var/tmp", "/mnt", "/media", "/run", "/srv",
)
# What a worker under bubblewrap sees of the system, read-only, besides its
# interpreter's own directories: programs and libraries (all of /usr), the
# loader's and alternatives' lookup files, time zone, fonts, and the CPU topology numerical libraries
# read. Those that do not exist are skipped.
BWRAP_SYSTEM_PATHS: tuple[str, ...] = (
    "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32",
    "/nix/store", "/gnu/store",
    "/etc/ld.so.cache", "/etc/alternatives", "/etc/localtime", "/etc/fonts",
    "/sys/devices/system/cpu",
)
# The operating-system sandbox a run is in.
SANDBOX_SEATBELT = "seatbelt"
SANDBOX_BWRAP = "bubblewrap"
SANDBOX_NONE = "none"
BWRAP_PROBE_TIMEOUT: float = 20.0  # an empty run, until one succeeds
MAX_LINKS_FOLLOWED: int = 40  # in one path; Linux gives up there too (ELOOP)
# bwrap reports a worker killed by signal N as exit code 128 + N.
BWRAP_SIGNAL_EXIT_BASE: int = 128
BWRAP_ERROR_PREFIX = "bwrap: "  # starts what bwrap itself writes to stderr
# Shown with the result of a run that no operating-system sandbox held.
NO_OS_SANDBOX_NOTE = (
    "Note: code runs on this host without an operating-system sandbox; only "
    "the in-process restrictions apply."
)
NO_BWRAP_NOTE = (
    NO_OS_SANDBOX_NOTE + " On Linux the app uses bubblewrap (bwrap); if it is "
    "installed, the application log says why it could not start."
)
# The environment variables the sandbox worker inherits. The app's environment
# holds provider API keys, and nothing else of it reaches the worker (issue
# #189). Names are compared upper-cased, as Windows does. Add a variable a
# library needs here; never a prefix that could cover a credential (HF_ has
# HF_TOKEN).
WORKER_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TZ",
    "LANG", "LANGUAGE", "__CF_USER_TEXT_ENCODING",
    # Interpreter environments and the dynamic loader (CUDA, conda libraries).
    "VIRTUAL_ENV", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    # Windows: the interpreter does not start without SYSTEMROOT.
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
})
# Locale, the interpreter's own settings, conda, cache locations, and the
# thread and device settings of the numerical libraries.
WORKER_ENV_PREFIXES: tuple[str, ...] = (
    "LC_", "PYTHON", "CONDA_", "XDG_", "MPL",
    "OMP_", "MKL_", "OPENBLAS_", "VECLIB_", "NUMEXPR_", "KMP_", "BLIS_",
    "CUDA_", "PYTORCH_", "TORCH_", "NUMBA_",
    "KERAS_", "JAX_", "XLA_", "TF_CPP_",
)
# A name that matches a prefix is still dropped when it holds one of these:
# a provider's "API Key Variable Name" is free text, so PYTHON_GATEWAY_API_KEY
# or TORCH_API_KEY would otherwise pass.
WORKER_ENV_SECRET_WORDS: tuple[str, ...] = (
    "KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL",
)
# What `uv pip install` inherits on top of the worker's list (issue #196): it
# may run a package's build code, so the provider API keys stay out, but it
# needs the proxy, certificate, index and compiler settings. A proxy or index
# URL may hold a credential; that is uv's to use.
INSTALL_ENV_NAMES = frozenset({
    "TMPDIR", "TEMP", "TMP",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "SSL_CLIENT_CERT",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NETRC",
    # uv settings that are no secrets, though their names hold a secret word.
    "UV_KEYRING_PROVIDER", "UV_CREDENTIALS_DIR",
    "CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "ARCHFLAGS",
    "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH",
    "PKG_CONFIG_PATH", "SDKROOT", "DEVELOPER_DIR", "MACOSX_DEPLOYMENT_TARGET",
    "CARGO_HOME", "RUSTUP_HOME",
    # Windows: where setuptools looks for Visual C++, and what a developer
    # prompt sets for it.
    "PROGRAMFILES", "PROGRAMFILES(X86)", "INCLUDE", "LIB", "LIBPATH",
})
# Not PIP_: uv does not read pip's variables, so PIP_INDEX_URL would only
# show its credential to the build code.
INSTALL_ENV_PREFIXES: tuple[str, ...] = ("UV_",)
# uv's own names for a private index's credentials: the one pattern by which
# a name holding a word of WORKER_ENV_SECRET_WORDS is passed on.
INSTALL_INDEX_CREDENTIAL_RE = re.compile(r"^UV_INDEX_\w+_(USERNAME|PASSWORD)$")
# Characters that would end or escape a string in a Seatbelt profile.
SEATBELT_UNSAFE_PATH_CHARS = frozenset('"\\')
# The last line of a worker traceback for a failed import of a top-level
# module; group 1 is its name (issue #169).
MISSING_MODULE_RE = re.compile(
    r"^ModuleNotFoundError: No module named '([^'.]+)'\s*\Z", re.MULTILINE)
# Regex for valid PyPI package names (PEP 508)
PACKAGE_NAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")

# Modules blocked at AST analysis level (before execution)
BLOCKED_MODULES = frozenset({
    "os", "sys", "subprocess", "shutil", "pathlib",
    "socket", "http", "urllib", "requests", "httpx",
    "ctypes", "multiprocessing", "threading", "signal",
    "importlib", "pickle", "shelve", "marshal",
    "code", "codeop", "compileall", "py_compile",
    "webbrowser", "antigravity", "turtle",
    "tkinter", "xml", "lxml",
    "resource", "gc", "inspect", "dis",
    "pty", "fcntl", "termios", "tty",
    "select", "selectors", "mmap",
    "asyncio", "concurrent",
})

# Dangerous builtin function names
BLOCKED_BUILTINS = frozenset({
    "exec", "eval", "compile", "__import__", "breakpoint",
})

# Dangerous dunder attributes
BLOCKED_ATTRS = frozenset({
    "__subclasses__", "__globals__", "__builtins__", "__code__",
    "__bases__", "__mro__", "__import__", "__loader__",
    "__spec__", "__qualname__",
})
