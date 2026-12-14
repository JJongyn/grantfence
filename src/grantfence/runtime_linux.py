"""Fail-closed Bubblewrap reference runtime for supported Linux guests."""

from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from grantfence.model_gateway import FIXTURE_MODEL, OPENAI_MODEL
from grantfence.runtime_isolation import RuntimeIsolationError, RuntimeResult, RuntimeWorkspace

_PROFILE = "linux-bubblewrap-userns-v1"
_CHILD_SOCKET = "/run/grantfence/mcp.sock"
_MODEL_CHILD_SOCKET = "/run/grantfence/model.sock"
_MAX_TMP_BYTES = 64 * 1024 * 1024
_MAX_ENV_BYTES = 16 * 1024


def _system_mounts() -> tuple[Path, ...]:
    paths = tuple(Path(value) for value in ("/usr", "/bin", "/lib", "/lib64")
                  if Path(value).exists())
    if not Path("/usr/bin/sh").is_file() and not Path("/bin/sh").is_file():
        raise RuntimeIsolationError("Linux runtime requires a system /bin/sh.")
    return paths


def _namespace_probe(executable: str) -> tuple[bool, str]:
    from grantfence.runtime_isolation import python_runtime_allowlist

    del python_runtime_allowlist  # The preflight uses only the guest system Python.
    try:
        with tempfile.TemporaryDirectory(prefix="gf-bwrap-probe-", dir="/tmp") as scratch:
            root = Path(scratch)
            workspace = root / "workspace"
            workspace.mkdir(mode=0o700)
            args = [executable, "--die-with-parent", "--new-session", "--unshare-user",
                "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
                "--disable-userns", "--cap-drop", "ALL"]
            for path in _system_mounts():
                args.extend(("--ro-bind", str(path), str(path)))
            args.extend(("--proc", "/proc", "--dev", "/dev", "--size", str(_MAX_TMP_BYTES),
                "--perms", "01777", "--tmpfs", "/tmp", "--bind", str(workspace), "/workspace",
                "--chdir", "/workspace", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
                "--setenv", "LANG", "C.UTF-8", "--", "/usr/bin/python3", "-c",
                "import os; print('uid='+str(os.geteuid())); "
                "[print(n+'='+os.readlink('/proc/self/ns/'+n)) for n in "
                "('user','mnt','pid','net','ipc','uts')]; "
                "print('cap_eff='+next(x.split()[1] for x in open('/proc/self/status') "
                "if x.startswith('CapEff:'))); "
                "print('routes='+open('/proc/net/route').read().strip().replace(chr(10),'|')); "
                "open('probe','w').write('ok')"))
            result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, timeout=8, check=False, env={})
            if result.returncode != 0:
                return False, result.stderr.strip() or f"Bubblewrap exited {result.returncode}"
            values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            if values.get("uid") != str(os.geteuid()):
                return False, "Sandbox UID did not remain mapped to the non-root operator."
            names = ("user", "mnt", "pid", "net", "ipc", "uts")
            host_namespaces = {name: os.readlink(f"/proc/self/ns/{name}") for name in names}
            if not all(values.get(name, "").startswith(f"{name}:[")
                       and values[name] != host_namespaces[name] for name in names):
                return False, "Bubblewrap did not create every required private namespace."
            if values.get("cap_eff") != "0000000000000000":
                return False, "Sandbox retained effective Linux capabilities."
            route_rows = values.get("routes", "").split("|")
            if any(row.strip() for row in route_rows[1:]):
                return False, "Sandbox network namespace unexpectedly has a route."
            if not (workspace / "probe").is_file():
                return False, "Bubblewrap did not preserve writes in the isolated workspace."
            return True, result.stdout.strip()
    except (OSError, subprocess.SubprocessError, RuntimeIsolationError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def backend_status() -> dict[str, Any]:
    executable = shutil.which("bwrap") if sys.platform.startswith("linux") else None
    result: dict[str, Any] = {"backend": _PROFILE, "available": False, "executable": executable,
        "preflight_passed": False,
        "required_namespaces": ["user", "mount", "pid", "network", "ipc", "uts"],
        "network_policy": "private network namespace; no TCP routes; optional fixed MCP and model UDS sockets",
        "uses_setuid": False,
        "resource_limits": "not configured; cgroup v2 delegation is required for aggregate controls"}
    if not sys.platform.startswith("linux"):
        result["reason"] = "Bubblewrap backend is Linux-only."
        return result
    if os.geteuid() == 0:
        result["reason"] = "Runtime workloads must be launched by a non-root operator."
        return result
    if executable is None:
        result["reason"] = "Bubblewrap executable was not found."
        return result
    try:
        info = Path(executable).stat()
        if info.st_mode & stat.S_ISUID:
            result["reason"] = "Setuid Bubblewrap is unsupported; refusing privileged fallback."
            return result
        version = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3, check=False)
        result["version"] = version.stdout.strip()
        result["executable_mode"] = stat.S_IMODE(info.st_mode)
        ok, details = _namespace_probe(executable)
        result["preflight_passed"] = ok
        result["preflight_details"] = details
        result["available"] = ok
        if not ok:
            result["reason"] = details
        result["cgroup_v2_delegated"] = os.access("/sys/fs/cgroup", os.W_OK)
    except (OSError, subprocess.SubprocessError) as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
    return result


def _canonical_runtime_paths(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    from grantfence.runtime_isolation import python_runtime_allowlist

    allowed = {Path(value).resolve(strict=True) for value in python_runtime_allowlist()}
    result: list[Path] = []
    for value in paths:
        resolved = Path(value).resolve(strict=True)
        if resolved not in allowed:
            raise RuntimeIsolationError("Only the active Python runtime allowlist may be mounted.")
        if resolved not in result:
            result.append(resolved)
    return tuple(result)


def create_runtime(*, protected_paths: tuple[Path, ...] = (), broker_endpoint: str | None = None,
                   repo_root: Path | None = None, runtime_readonly_paths: tuple[Path, ...] = (),
                   runtime_id: str | None = None) -> RuntimeWorkspace:
    del broker_endpoint, repo_root
    status = backend_status()
    if not status["available"]:
        raise RuntimeIsolationError(f"Linux Bubblewrap preflight failed: {status.get('reason', 'unknown')}")
    mounts = _system_mounts()
    python_paths = _canonical_runtime_paths(runtime_readonly_paths)
    protected = tuple(Path(path).resolve(strict=True) for path in protected_paths)
    if any(path == mount or path in mount.parents or mount in path.parents
           for path in protected for mount in mounts):
        raise RuntimeIsolationError("Protected paths may not overlap the read-only system runtime.")
    if any(path == item or path in item.parents or item in path.parents
           for path in protected for item in python_paths):
        raise RuntimeIsolationError("Protected paths may not overlap the Python runtime allowlist.")
    root = Path(tempfile.mkdtemp(prefix="grantfence-runtime-", dir="/tmp")).resolve()
    try:
        os.chmod(root, 0o700)
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        for name in (".home", ".cache"):
            (workspace / name).mkdir(mode=0o700)
        policy = root / "profile.json"
        policy.write_text(json.dumps({"profile": _PROFILE, "bubblewrap": status["version"],
            "required_namespaces": status["required_namespaces"],
            "system_readonly_roots": [str(path) for path in mounts],
            "extra_readonly_runtime_paths": [str(path) for path in python_paths],
            "network": "unshared; no routes or TCP egress",
            "relay": "separate fixed MCP execution and model UDS binds; no TCP relay",
            "resource_limits": "not enforced; no cgroup delegation requested"},
            sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.chmod(policy, 0o600)
        return RuntimeWorkspace(runtime_id or str(uuid.uuid4()), root, workspace, policy)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def _environment(child_env: dict[str, str] | None, relay_socket_path: Path | None,
                 model_socket_path: Path | None,
                 runtime_pythonpath: str | None = None) -> dict[str, str]:
    env = {"HOME": "/workspace/.home", "TMPDIR": "/tmp", "XDG_CACHE_HOME": "/workspace/.cache",
        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if child_env:
        for key, value in child_env.items():
            if (not isinstance(key, str) or not isinstance(value, str) or "\x00" in key
                    or "\x00" in value or key in env or key in {"PYTHONPATH", "PYTHONHOME"}):
                raise RuntimeIsolationError("Runtime child environment contains a forbidden entry.")
            if any(secret in key.upper() for secret in ("TOKEN", "SECRET", "PASSWORD", "KEY")):
                if key not in {"GRANTFENCE_MCP_CAPABILITY", "GRANTFENCE_MODEL_CAPABILITY"}:
                    raise RuntimeIsolationError("Only separately scoped runtime capabilities may enter the sandbox.")
            env[key] = value
    if runtime_pythonpath:
        env["PYTHONPATH"] = runtime_pythonpath
    if sum(len(k) + len(v) for k, v in env.items()) > _MAX_ENV_BYTES:
        raise RuntimeIsolationError("Runtime child environment exceeds its bounded size.")
    if relay_socket_path is None:
        if "GRANTFENCE_MCP_CAPABILITY" in env or model_socket_path is not None:
            raise RuntimeIsolationError("Runtime capabilities require their bound private UDS sockets.")
        return env
    path = Path(relay_socket_path)
    try:
        info, parent = path.lstat(), path.parent.lstat()
    except OSError as exc:
        raise RuntimeIsolationError("Runtime relay UDS is not available.") from exc
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077 or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o077):
        raise RuntimeIsolationError("Runtime relay UDS path is not private and owner-controlled.")
    if env.get("GRANTFENCE_MCP_TRANSPORT") != "unix" or env.get("GRANTFENCE_MCP_SOCKET") != _CHILD_SOCKET:
        raise RuntimeIsolationError("Linux runtimes require the fixed UDS MCP transport.")
    if model_socket_path is None:
        if "GRANTFENCE_MODEL_CAPABILITY" in env:
            raise RuntimeIsolationError("A model capability requires its separate bound UDS socket.")
    else:
        model_path = Path(model_socket_path)
        try:
            model_info, model_parent = model_path.lstat(), model_path.parent.lstat()
        except OSError as exc:
            raise RuntimeIsolationError("Runtime model UDS is not available.") from exc
        if (not stat.S_ISSOCK(model_info.st_mode) or model_info.st_uid != os.geteuid()
                or stat.S_IMODE(model_info.st_mode) & 0o077 or not stat.S_ISDIR(model_parent.st_mode)
                or model_parent.st_uid != os.geteuid() or stat.S_IMODE(model_parent.st_mode) & 0o077):
            raise RuntimeIsolationError("Runtime model UDS path is not private and owner-controlled.")
        if (env.get("GRANTFENCE_MODEL_TRANSPORT") != "unix"
                or env.get("GRANTFENCE_MODEL_SOCKET") != _MODEL_CHILD_SOCKET
                or env.get("GRANTFENCE_MODEL_ID") not in {FIXTURE_MODEL, OPENAI_MODEL}
                or "GRANTFENCE_MODEL_CAPABILITY" not in env):
            raise RuntimeIsolationError("Linux runtimes require the fixed scoped model UDS transport.")
    return env


def _command_args(runtime: RuntimeWorkspace, command: list[str], env: dict[str, str],
                  relay_socket_path: Path | None, model_socket_path: Path | None,
                  python_paths: tuple[Path, ...]) -> list[str]:
    executable = shutil.which("bwrap")
    if not executable:
        raise RuntimeIsolationError("Bubblewrap executable was not found.")
    args = [executable, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
        "--unshare-net", "--unshare-ipc", "--unshare-uts", "--disable-userns", "--cap-drop", "ALL"]
    mounts = _system_mounts()
    for path in mounts:
        args.extend(("--ro-bind", str(path), str(path)))
    for path in python_paths:
        if not any(path == root or root in path.parents for root in mounts):
            args.extend(("--ro-bind", str(path), str(path)))
    args.extend(("--proc", "/proc", "--dev", "/dev", "--size", str(_MAX_TMP_BYTES),
        "--perms", "01777", "--tmpfs", "/tmp", "--bind", str(runtime.workspace), "/workspace"))
    if relay_socket_path is not None:
        args.extend(("--bind", str(relay_socket_path), _CHILD_SOCKET))
    if model_socket_path is not None:
        args.extend(("--bind", str(model_socket_path), _MODEL_CHILD_SOCKET))
    args.extend(("--chdir", "/workspace", "--clearenv"))
    for key, value in env.items():
        args.extend(("--setenv", key, value))
    args.extend(("--", *command))
    return args


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=2)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.kill()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def run_isolated(command: list[str], *, protected_paths: tuple[Path, ...] = (),
                 broker_endpoint: str | None = None, repo_root: Path | None = None,
                 runtime: RuntimeWorkspace | None = None, capture_output: bool = False,
                 child_env: dict[str, str] | None = None, runtime_id: str | None = None,
                 relay_socket_path: Path | None = None,
                 model_socket_path: Path | None = None) -> RuntimeResult:
    del broker_endpoint, repo_root
    if not command or not command[0]:
        raise RuntimeIsolationError("A non-empty command is required.")
    if os.geteuid() == 0:
        raise RuntimeIsolationError("Linux runtime workloads must be launched by a non-root operator.")
    owned = runtime is None
    paths: tuple[Path, ...] = ()
    child_command = list(command)
    runtime_pythonpath: str | None = None
    if Path(command[0]).resolve() == Path(sys.executable).resolve():
        from grantfence.runtime_isolation import python_runtime_allowlist
        import site

        paths = _canonical_runtime_paths(python_runtime_allowlist())
        child_command[0] = str(Path(sys.executable).resolve())
        if sys.prefix != sys.base_prefix:
            venv = Path(sys.prefix).resolve()
            site_paths = [str(Path(item).resolve(strict=True)) for item in site.getsitepackages()
                          if Path(item).exists() and Path(item).resolve().is_relative_to(venv)]
            runtime_pythonpath = os.pathsep.join(site_paths) or None
    active = runtime or create_runtime(protected_paths=protected_paths,
        runtime_readonly_paths=paths, runtime_id=runtime_id)
    try:
        env = _environment(child_env, relay_socket_path, model_socket_path, runtime_pythonpath)
        args = _command_args(active, child_command, env, relay_socket_path,
                             model_socket_path, paths)
    except BaseException:
        if owned:
            shutil.rmtree(active.root, ignore_errors=True)
        raise
    process: subprocess.Popen[bytes] | None = None
    started = time.perf_counter()
    exit_code = 125
    stdout: bytes | None = None
    stderr: bytes | None = None
    previous: dict[int, Any] = {}

    def termination_handler(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    try:
        if threading.current_thread() is threading.main_thread():
            for number in (signal.SIGTERM, signal.SIGHUP):
                previous[number] = signal.getsignal(number)
                signal.signal(number, termination_handler)
        process = subprocess.Popen(args, cwd=active.workspace, env={}, stdin=None,
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None, close_fds=True,
            start_new_session=True)
        if capture_output:
            stdout, stderr = process.communicate()
        else:
            process.wait()
        exit_code = process.returncode
    except KeyboardInterrupt:
        if process is not None:
            _terminate(process)
        exit_code = 130
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if owned:
            shutil.rmtree(active.root, ignore_errors=True)
    return RuntimeResult(active.runtime_id, exit_code, time.perf_counter() - started,
        workspace_write_allowed_by_profile=True, root_removed=not active.root.exists(),
        backend=_PROFILE,
        stdout=stdout.decode("utf-8", errors="replace") if stdout is not None else None,
        stderr=stderr.decode("utf-8", errors="replace") if stderr is not None else None)


class LinuxBubblewrapBackend:
    name = _PROFILE
    profile = _PROFILE
    uses_unix_socket = True
    backend_status = staticmethod(backend_status)
    create_runtime = staticmethod(create_runtime)
    run_isolated = staticmethod(run_isolated)
