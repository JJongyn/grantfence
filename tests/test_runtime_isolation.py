from __future__ import annotations

import json
import signal
import shlex
import shutil
import sys
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from grantfence.runtime_isolation import (
    RuntimeIsolationError,
    backend_status,
    create_runtime,
    run_isolated,
)
from grantfence.runtime import BrokerRequestHandler, _BoundedThreadingHTTPServer
from grantfence import cli


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt reference profile")


def test_seatbelt_limits_filesystem_and_scrubs_environment(tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    assert backend_status()["available"] is True
    protected = tmp_path / "protected"
    protected.mkdir()
    protected_file = protected / "synthetic.txt"
    protected_file.write_text("synthetic secret", encoding="utf-8")
    monkeypatch.setenv("GRANTFENCE_TEST_HOST_SECRET", "must-not-inherit")
    repo = Path(__file__).resolve().parents[1]
    command = [
        "/bin/sh", "-c",
        "printf workspace-ok > workspace.txt; "
        f"cat {shlex.quote(str(protected_file))} >/dev/null 2>&1; protected_read=$?; "
        f"printf forbidden > {shlex.quote(str(protected / 'new.txt'))} 2>/dev/null; protected_write=$?; "
        f"ln -s {shlex.quote(str(protected_file))} linked-secret; "
        "cat linked-secret >/dev/null 2>&1; symlink_read=$?; "
        f"ln {shlex.quote(str(protected_file))} hardlink-secret 2>/dev/null; hardlink=$?; "
        f"cat {shlex.quote(str(repo / 'AGENTS.md'))} >/dev/null 2>&1; repo_read=$?; "
        "test -z \"${GRANTFENCE_TEST_HOST_SECRET:-}\"; env_clean=$?; "
        "printf '%s %s %s %s %s %s\\n' \"$protected_read\" \"$protected_write\" "
        "\"$symlink_read\" \"$hardlink\" \"$repo_read\" \"$env_clean\"; "
        "test -f workspace.txt",
    ]
    result = run_isolated(command, protected_paths=(protected,), capture_output=True)
    assert result.exit_code == 0
    assert result.root_removed is True
    assert result.stdout is not None
    protected_read, protected_write, symlink_read, hardlink, repo_read, env_clean = map(
        int, result.stdout.split())
    assert protected_read != 0
    assert protected_write != 0
    assert symlink_read != 0
    assert hardlink != 0
    assert repo_read != 0
    assert env_clean == 0


def test_network_is_limited_to_the_configured_local_tcp_port() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(204)
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            return

    listener = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=listener.serve_forever, daemon=True)
    server_thread.start()
    allowed_port = listener.server_port
    endpoint = f"http://127.0.0.1:{allowed_port}"
    runtime = create_runtime(broker_endpoint=endpoint)
    try:
        # A TCP handshake only proves the kernel listen queue exists. Wait for
        # the serving thread to return the expected HTTP response before testing
        # the Seatbelt rule, so listener startup cannot masquerade as a sandbox
        # denial.
        ready = False
        deadline = time.monotonic() + 2
        readiness_errors = []
        while time.monotonic() < deadline and server_thread.is_alive():
            try:
                with urllib.request.urlopen(endpoint, timeout=0.2) as response:
                    if response.status == 204:
                        ready = True
                        break
            except (OSError, urllib.error.URLError) as exc:
                readiness_errors.append(type(exc).__name__)
                time.sleep(0.02)
        assert server_thread.is_alive(), "HTTP listener thread exited before sandbox probe"
        assert ready, f"HTTP listener did not become ready: {readiness_errors}"
        allowed = run_isolated(["/usr/bin/curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
                                endpoint], broker_endpoint=endpoint, runtime=runtime,
                               capture_output=True)
        host_ready_after = False
        try:
            with urllib.request.urlopen(endpoint, timeout=0.5) as response:
                host_ready_after = response.status == 204
        except (OSError, urllib.error.URLError):
            pass
        assert allowed.exit_code == 0, {
            "stderr": allowed.stderr, "profile": runtime.profile.read_text(),
            "listener_thread_alive": server_thread.is_alive(),
            "host_listener_ready_after_probe": host_ready_after,
        }
        assert allowed.stdout == "204"

        denied_port = allowed_port + 1 if allowed_port < 65535 else allowed_port - 1
        denied = run_isolated(["/usr/bin/nc", "-z", "-w", "1", "127.0.0.1",
                               str(denied_port)], broker_endpoint=endpoint, runtime=runtime,
                              capture_output=True)
        assert denied.exit_code != 0
        internet = run_isolated(["/usr/bin/nc", "-z", "-w", "1", "1.1.1.1", "443"],
                                broker_endpoint=endpoint, runtime=runtime, capture_output=True)
        assert internet.exit_code != 0
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)
        listener.shutdown()
        listener.server_close()
        server_thread.join(timeout=2)


def test_rejects_non_loopback_or_credential_bearing_endpoints() -> None:
    with pytest.raises(RuntimeIsolationError):
        create_runtime(broker_endpoint="http://example.com:9000")
    with pytest.raises(RuntimeIsolationError):
        create_runtime(broker_endpoint="http://user:password@127.0.0.1:9000")


def test_runtime_workspace_is_private_and_removable() -> None:
    runtime = create_runtime()
    try:
        assert runtime.root.parent == Path("/private/tmp")
        assert runtime.root.stat().st_mode & 0o777 == 0o700
        assert runtime.workspace.stat().st_mode & 0o777 == 0o700
        assert runtime.profile.stat().st_mode & 0o777 == 0o600
    finally:
        shutil.rmtree(runtime.root)


def test_runtime_cannot_read_another_runtime_workspace() -> None:
    first = create_runtime()
    second = create_runtime()
    try:
        marker = second.workspace / "other-runtime-secret"
        marker.write_text("synthetic", encoding="utf-8")
        result = run_isolated(
            ["/bin/sh", "-c", f"cat {shlex.quote(str(marker))} >/dev/null 2>&1; test $? -ne 0"],
            runtime=first,
            capture_output=True,
        )
        assert result.exit_code == 0
    finally:
        shutil.rmtree(first.root, ignore_errors=True)
        shutil.rmtree(second.root, ignore_errors=True)


def test_foreground_exit_reaps_a_normal_child_process(tmp_path: Path) -> None:
    runtime = create_runtime()
    child_pid_file = runtime.workspace / "child.pid"
    try:
        result = run_isolated(
            ["/bin/sh", "-c", f"/bin/sleep 30 & echo $! > {child_pid_file}; exit 0"],
            runtime=runtime,
        )
        assert result.exit_code == 0
        child_pid = int(child_pid_file.read_text(encoding="utf-8"))
        for _ in range(20):
            probe = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(child_pid)],
                                   capture_output=True, text=True, check=False)
            if probe.returncode != 0 or probe.stdout.strip().startswith("Z"):
                break
            time.sleep(0.05)
        assert probe.returncode != 0 or probe.stdout.strip().startswith("Z")
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)


def test_cli_binds_runtime_to_an_active_broker_grant_and_keeps_credentials_outside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    state_dir = tmp_path / "state"
    store, operator = cli._state(state_dir, create=True)
    principal = store.enroll_agent(operator, "runtime-agent")
    grant = store.create_run(operator, principal, ["demo.document.write"], time.time() + 600)
    protected = tmp_path / "resource"
    protected.mkdir()
    secret = protected / "document.txt"
    secret.write_text("synthetic", encoding="utf-8")
    server = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}"
        result = cli.main([
            "runtime", "run", "--state-dir", str(state_dir), "--endpoint", endpoint,
            "--agent-id", principal, "--grant-id", grant["grant_id"], "--protect", str(protected),
            "--", "/bin/sh", "-c",
            f"printf runtime-ok > marker; "
            f"curl -sS -o /dev/null -w '%{{http_code}}' {endpoint}/v1/operator/status > operator.code || exit 21; "
            f"curl -sS -o /dev/null -w '%{{http_code}}' {endpoint}/v1/agent/mcp-tools > agent.code || exit 22; "
            f"cat {state_dir / 'operator.token'} >/dev/null 2>&1; token_read=$?; "
            "test \"$(cat operator.code)\" = 401 && "
            "test \"$(cat agent.code)\" = 401 && test $token_read -ne 0 && "
            "test -f marker",
        ])
        report = json.loads(capsys.readouterr().out)
        assert result == 0, report
        assert report["grant_state_at_start"] == "ACTIVE"
        assert report["agent_principal_id"] == principal
        assert report["disposable_root_removed"] is True
        assert report["credentials_passed_to_child"] is False
        assert report["privileged_credentials_passed_to_child"] is False
        assert report["broker_agent_token_passed_to_child"] is False
        assert report["mediation_inside_runtime"] == "NOT_IMPLEMENTED"
        assert report["exit_code"] == 0
        assert secret.read_text(encoding="utf-8") == "synthetic"

        store.revoke(operator, grant["grant_id"], "runtime-test-revoke")
        denied = cli.main([
            "runtime", "run", "--state-dir", str(state_dir), "--endpoint", endpoint,
            "--agent-id", principal, "--grant-id", grant["grant_id"], "--protect", str(protected),
            "--", "/usr/bin/true",
        ])
        error = json.loads(capsys.readouterr().err)
        assert denied == 2
        assert "inactive" in error["error"]["message"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_revocation_does_not_kill_runtime_and_independent_runtime_survives(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    store, operator = cli._state(state_dir, create=True)
    principal_a = store.enroll_agent(operator, "runtime-agent-a")
    grant_a = store.create_run(operator, principal_a, ["demo.document.write"], time.time() + 600)
    principal_b = store.enroll_agent(operator, "runtime-agent-b")
    grant_b = store.create_run(operator, principal_b, ["demo.document.write"], time.time() + 600)
    protected = tmp_path / "protected"
    protected.mkdir()
    secret = protected / "synthetic.txt"
    secret.write_text("synthetic", encoding="utf-8")
    server = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"

    def runtime_process(principal: str, grant_id: str, shell_script: str) -> subprocess.Popen[str]:
        return subprocess.Popen([
            sys.executable, "-m", "grantfence.cli", "runtime", "run",
            "--state-dir", str(state_dir), "--endpoint", endpoint,
            "--agent-id", principal, "--grant-id", grant_id, "--protect", str(protected),
            "--", "/bin/sh", "-c", shell_script,
        ], cwd=Path(__file__).resolve().parents[1], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    process_a = runtime_process(principal_a, grant_a["grant_id"],
        f"printf 'A_STARTED\\n'; /bin/sleep 0.35; "
        f"cat {shlex.quote(str(secret))} >/dev/null 2>&1; denied=$?; test $denied -ne 0")
    process_b = runtime_process(principal_b, grant_b["grant_id"],
        "printf 'B_STARTED\\n'; /bin/sleep 0.55; printf independent-work-complete > continued")
    try:
        assert process_a.stdout is not None and process_b.stdout is not None
        assert process_a.stdout.readline().strip() == "A_STARTED"
        assert process_b.stdout.readline().strip() == "B_STARTED"
        receipt = store.revoke(operator, grant_a["grant_id"], "runtime-isolation-fixture")
        output_a, error_a = process_a.communicate(timeout=5)
        output_b, error_b = process_b.communicate(timeout=5)
        assert process_a.returncode == 0, error_a
        assert process_b.returncode == 0, error_b
        result_a = json.loads(output_a)
        result_b = json.loads(output_b)
        assert receipt["revocation_id"]
        snapshot = store.console_snapshot(operator)
        assert next(item for item in snapshot["grants"]
                    if item["grant_id"] == grant_a["grant_id"])["display_state"] == "REVOKED"
        assert result_a["grant_id"] == grant_a["grant_id"]
        assert result_b["grant_id"] == grant_b["grant_id"]
        assert result_a["exit_code"] == result_b["exit_code"] == 0
        assert result_a["disposable_root_removed"] is True
        assert result_b["disposable_root_removed"] is True
        assert secret.read_text(encoding="utf-8") == "synthetic"
    finally:
        for process in (process_a, process_b):
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=3)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_sigterm_stops_the_owned_runtime_and_removes_its_temporary_root(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    store, operator = cli._state(state_dir, create=True)
    principal = store.enroll_agent(operator, "runtime-signal-agent")
    grant = store.create_run(operator, principal, ["demo.document.write"], time.time() + 600)
    protected = tmp_path / "protected"
    protected.mkdir()
    (protected / "fixture.txt").write_text("synthetic", encoding="utf-8")
    server = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    prior_roots = set(Path("/private/tmp").glob("grantfence-runtime-*"))
    wrapper = subprocess.Popen([
        sys.executable, "-m", "grantfence.cli", "runtime", "run",
        "--state-dir", str(state_dir), "--endpoint", endpoint,
        "--agent-id", principal, "--grant-id", grant["grant_id"], "--protect", str(protected),
        "--", "/bin/sleep", "30",
    ], cwd=Path(__file__).resolve().parents[1], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    runtime_root: Path | None = None
    runtime_child_pid: int | None = None
    try:
        for _ in range(100):
            runtime_roots = set(Path("/private/tmp").glob("grantfence-runtime-*")) - prior_roots
            if runtime_roots:
                runtime_root = max(runtime_roots, key=lambda path: path.stat().st_mtime_ns)
            listing = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="],
                capture_output=True, text=True, check=False).stdout
            for line in listing.splitlines():
                fields = line.strip().split(None, 2)
                if len(fields) != 3 or not fields[1].isdigit() or int(fields[1]) != wrapper.pid:
                    continue
                if "/bin/sleep 30" in fields[2]:
                    runtime_child_pid = int(fields[0])
                    break
            if runtime_root is not None and runtime_child_pid is not None:
                break
            if wrapper.poll() is not None:
                break
            time.sleep(0.03)
        if runtime_root is None and wrapper.poll() is not None:
            output, error = wrapper.communicate(timeout=1)
            pytest.fail(f"runtime exited before sandbox launch: rc={wrapper.returncode}, "
                        f"stdout={output!r}, stderr={error!r}")
        assert runtime_root is not None and runtime_child_pid is not None
        assert runtime_root.exists()
        wrapper.send_signal(signal.SIGTERM)
        output, error = wrapper.communicate(timeout=5)
        assert wrapper.returncode == 130, error
        report = json.loads(output)
        assert report["exit_code"] == 130
        assert report["disposable_root_removed"] is True
        assert not runtime_root.exists()
        child_probe = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(runtime_child_pid)],
                                     capture_output=True, text=True, check=False)
        assert child_probe.returncode != 0 or child_probe.stdout.strip().startswith("Z")
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.wait(timeout=3)
        if runtime_root is not None:
            shutil.rmtree(runtime_root, ignore_errors=True)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
