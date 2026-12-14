"""Experimental, disposable macOS Seatbelt runtime profile.

This is a narrowly scoped reference backend, not a supported general-purpose sandbox. Apple
marks ``sandbox-exec`` deprecated. The profile is generated per run and never changes host
settings. Agent credentials and operator secrets are deliberately not passed to the child.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


class RuntimeIsolationError(RuntimeError):
    """The requested isolation profile cannot be applied safely."""


@dataclass(frozen=True)
class RuntimeWorkspace:
    runtime_id: str
    root: Path
    workspace: Path
    profile: Path


@dataclass(frozen=True)
class RuntimeResult:
    runtime_id: str
    exit_code: int
    elapsed_seconds: float
    workspace_write_allowed_by_profile: bool
    root_removed: bool
    backend: str = "macos-seatbelt-sandbox-exec-experimental"
    stdout: str | None = None
    stderr: str | None = None


def backend_status() -> dict[str, object]:
    executable = shutil.which("sandbox-exec")
    probe_ok = False
    if executable and sys_platform_is_macos():
        try:
            probe = subprocess.run(
                [executable, "-p", '(version 1)(deny default)(allow process*)'
                 '(allow file-read* (subpath "/"))', "/usr/bin/true"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=3, check=False,
            )
            probe_ok = probe.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            probe_ok = False
    return {
        "backend": "macos-seatbelt-sandbox-exec-experimental",
        "available": probe_ok,
        "executable": executable,
        "preflight_probe": "sandbox-exec deny-default trivial process",
        "preflight_passed": probe_ok,
        "deprecated_by_platform": True,
        "supports_network_endpoint_filter": probe_ok,
        "network_policy": "default deny; optional one localhost TCP port",
        "host_changes": False,
    }


def sys_platform_is_macos() -> bool:
    return sys.platform == "darwin"


def _broker_port(endpoint: str | None) -> int | None:
    if endpoint is None:
        return None
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or
            parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise RuntimeIsolationError("Runtime Broker endpoint must be a plain HTTP 127.0.0.1 URL.")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise RuntimeIsolationError("Runtime Broker endpoint has an invalid port.") from exc
    if not 1 <= port <= 65535:
        raise RuntimeIsolationError("Runtime Broker endpoint port is outside the TCP range.")
    return port


def _profile_text(workspace: Path, broker_port: int | None,
                  runtime_readonly_paths: tuple[Path, ...] = ()) -> str:
    # Default deny keeps all host paths inaccessible unless listed below. Do not add a broad
    # filesystem allow here: Seatbelt policy ordering can make later deny exceptions ineffective.
    def quote(path: Path) -> str:
        value = str(path)
        if any(ord(char) < 32 for char in value):
            raise RuntimeIsolationError("Paths containing control characters are not supported.")
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process*)",
        "(allow process-info* (target self))",
        '(allow sysctl-read (sysctl-name "kern.ostype") (sysctl-name "kern.osrelease") '
        '(sysctl-name "kern.version") (sysctl-name "kern.hostname") (sysctl-name "hw.machine"))',
        f'(allow file-read* (subpath {quote(workspace)}))',
        f'(allow file-write* (subpath {quote(workspace)}))',
        '(allow file-read* (subpath "/System") (subpath "/usr/bin") '
        '(subpath "/usr/lib") (subpath "/usr/share") (subpath "/bin") '
        '(subpath "/private/var/db/timezone") (subpath "/private/etc/ssl"))',
        '(allow file-read* file-test-existence (literal "/dev/null") (literal "/dev/zero") '
        '(literal "/dev/random") (literal "/dev/urandom") (literal "/") '
        '(literal "/private/var/select") (literal "/private/var/select/sh"))',
        '(allow file-write-data (literal "/dev/null"))',
        '(allow file-map-executable (subpath "/System/Library/Frameworks") '
        '(subpath "/System/Library/PrivateFrameworks") (subpath "/usr/lib"))',
    ]
    for allowed_path in runtime_readonly_paths:
        scope = "subpath" if allowed_path.is_dir() else "literal"
        lines.append(f'(allow file-read* ({scope} {quote(allowed_path)}))')
    if broker_port is not None:
        lines.append(f'(allow network-outbound (remote tcp {quote(Path(f"localhost:{broker_port}"))}))')
    return "\n".join(lines) + "\n"


def create_runtime(*, protected_paths: tuple[Path, ...] = (), broker_endpoint: str | None = None,
                   repo_root: Path | None = None,
                   runtime_readonly_paths: tuple[Path, ...] = (),
                   runtime_id: str | None = None) -> RuntimeWorkspace:
    status = backend_status()
    if not status["available"]:
        raise RuntimeIsolationError("Experimental macOS sandbox-exec backend is unavailable.")
    base = Path("/private/tmp")
    root = Path(tempfile.mkdtemp(prefix="grantfence-runtime-", dir=base)).resolve()
    try:
        os.chmod(root, 0o700)
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        (workspace / ".home").mkdir(mode=0o700)
        (workspace / ".tmp").mkdir(mode=0o700)
        (workspace / ".cache").mkdir(mode=0o700)
        canonical_protected = tuple(Path(p).resolve() for p in protected_paths)
        canonical_runtime_paths = tuple(Path(p).resolve(strict=True) for p in runtime_readonly_paths)
        if any(root == p or root in p.parents or p == workspace or workspace in p.parents
               for p in canonical_protected):
            raise RuntimeIsolationError("Protected paths must be outside the disposable runtime root.")
        allowed_roots = tuple(Path(path) for path in (
            "/System", "/usr/bin", "/usr/lib", "/usr/share", "/bin",
            "/private/var/db/timezone", "/private/etc/ssl", "/private/var/select",
            "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom",
        ))
        for protected in canonical_protected:
            if any(protected == allowed or protected in allowed.parents or allowed in protected.parents
                   for allowed in allowed_roots):
                raise RuntimeIsolationError(
                    "A protected path overlaps the read-only system runtime allowlist.")
            if any(protected == allowed or protected in allowed.parents or allowed in protected.parents
                   for allowed in canonical_runtime_paths):
                raise RuntimeIsolationError("A protected path overlaps the Agent runtime allowlist.")
        profile = root / "profile.sb"
        profile.write_text(_profile_text(workspace, _broker_port(broker_endpoint),
                                         canonical_runtime_paths), encoding="utf-8")
        os.chmod(profile, 0o600)
        return RuntimeWorkspace(runtime_id or str(uuid.uuid4()), root, workspace, profile)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def _child_environment(workspace: Path) -> dict[str, str]:
    # Intentionally do not inherit credentials, proxy settings, Python paths, or the host home.
    return {
        "HOME": str(workspace / ".home"),
        "TMPDIR": str(workspace / ".tmp"),
        "XDG_CACHE_HOME": str(workspace / ".cache"),
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "LC_ALL": "C",
    }


def python_runtime_allowlist() -> tuple[Path, ...]:
    """Read-only runtime files needed to launch the currently selected Python environment."""
    import site
    import sysconfig

    base = Path(sys.base_prefix).resolve(strict=True)
    candidates = [
        Path(sys.executable).resolve(strict=True),
        base / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}",
        base / "lib" / f"python{sys.version_info.major}{sys.version_info.minor}.zip",
        Path(sysconfig.get_paths()["platstdlib"]),
        *[Path(path) for path in site.getsitepackages()],
    ]
    existing: list[Path] = []
    for path in candidates:
        if path.exists():
            resolved = path.resolve(strict=True)
            if resolved not in existing:
                existing.append(resolved)
    return tuple(existing)


def _stop_runtime_process_group(process: subprocess.Popen[bytes]) -> None:
    def members() -> list[tuple[int, str]]:
        result = subprocess.run(["/bin/ps", "-axo", "pid=,pgid=,stat="],
                                capture_output=True, text=True, check=False)
        if result.returncode:
            return []
        selected = []
        for row in result.stdout.splitlines():
            fields = row.split()
            if len(fields) == 3 and fields[1].isdigit() and int(fields[1]) == process.pid:
                pid = int(fields[0])
                if pid != os.getpid() and not fields[2].startswith("Z"):
                    selected.append((pid, fields[2]))
        return selected

    def signal_members(number: int) -> None:
        for pid, _state in members():
            try:
                os.kill(pid, number)
            except (ProcessLookupError, PermissionError):
                continue

    signal_members(signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and members():
        time.sleep(0.02)
    signal_members(signal.SIGKILL)
    try:
        process.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        pass


def run_isolated(command: list[str], *, protected_paths: tuple[Path, ...] = (),
                 broker_endpoint: str | None = None, repo_root: Path | None = None,
                 runtime: RuntimeWorkspace | None = None,
                 capture_output: bool = False,
                 child_env: dict[str, str] | None = None,
                 runtime_id: str | None = None) -> RuntimeResult:
    if not command or not command[0]:
        raise RuntimeIsolationError("A non-empty command is required.")
    started = time.perf_counter()
    owned_runtime = runtime is None
    process: subprocess.Popen[bytes] | None = None
    exit_code = 125
    stdout: bytes | None = None
    stderr: bytes | None = None
    active_runtime = runtime
    previous_handlers: dict[int, object] = {}

    def handle_termination(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGTERM, signal.SIGHUP):
            previous_handlers[number] = signal.getsignal(number)
            signal.signal(number, handle_termination)
    try:
        runtime_paths: tuple[Path, ...] = ()
        child_command = list(command)
        if Path(command[0]).resolve() == Path(sys.executable).resolve():
            runtime_paths = python_runtime_allowlist()
            child_command[0] = str(Path(command[0]).resolve())
        active_runtime = active_runtime or create_runtime(protected_paths=protected_paths,
            broker_endpoint=broker_endpoint, repo_root=repo_root,
            runtime_readonly_paths=runtime_paths, runtime_id=runtime_id)
        sandbox_exec = str(backend_status()["executable"])
        args = [sandbox_exec, "-f", str(active_runtime.profile), "--", *child_command]
        environment = _child_environment(active_runtime.workspace)
        if runtime_paths:
            import site
            environment["PYTHONPATH"] = os.pathsep.join(site.getsitepackages())
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
        if child_env:
            for key, value in child_env.items():
                if (not isinstance(key, str) or not isinstance(value, str) or
                        key in {"HOME", "TMPDIR", "XDG_CACHE_HOME", "PATH"} or
                        "\x00" in key or "\x00" in value):
                    raise RuntimeIsolationError("Runtime child environment contains a forbidden entry.")
                environment[key] = value
        process = subprocess.Popen(args, cwd=active_runtime.workspace,
                                   env=environment,
                                   stdin=None, stdout=subprocess.PIPE if capture_output else None,
                                   stderr=subprocess.PIPE if capture_output else None, close_fds=True,
                                   start_new_session=True)
        if capture_output:
            stdout, stderr = process.communicate()
            exit_code = process.returncode
        else:
            exit_code = process.wait()
        # Reap same-session descendants if the requested command exits before them.
        _stop_runtime_process_group(process)
    except KeyboardInterrupt:
        if process is not None:
            _stop_runtime_process_group(process)
        exit_code = 130
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        if owned_runtime and active_runtime is not None:
            shutil.rmtree(active_runtime.root, ignore_errors=True)
    if active_runtime is None:
        raise RuntimeIsolationError("Runtime was not created.")
    return RuntimeResult(active_runtime.runtime_id, exit_code, time.perf_counter() - started,
                         workspace_write_allowed_by_profile=True,
                         root_removed=not active_runtime.root.exists(),
                         stdout=stdout.decode("utf-8", errors="replace") if stdout is not None else None,
                         stderr=stderr.decode("utf-8", errors="replace") if stderr is not None else None)
