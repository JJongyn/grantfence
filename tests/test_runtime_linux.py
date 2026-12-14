from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from grantfence.runtime_backend import current_runtime_backend
from grantfence.runtime_isolation import RuntimeIsolationError, python_runtime_allowlist


pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="Debian Linux Bubblewrap reference profile")
BACKEND = current_runtime_backend()


def test_bubblewrap_preflight_and_runtime_namespace_contract() -> None:
    status = BACKEND.backend_status()
    assert status["available"] is True, status
    assert status["preflight_passed"] is True
    assert status["uses_setuid"] is False
    assert status["version"]
    assert os.geteuid() != 0

    runtime = BACKEND.create_runtime(runtime_readonly_paths=python_runtime_allowlist())
    try:
        probe = r'''import json, os
names = ("user", "mnt", "pid", "net", "ipc", "uts")
caps = next(line.split()[1] for line in open("/proc/self/status") if line.startswith("CapEff:"))
routes = open("/proc/net/route").read().splitlines()[1:]
result = {"uid": os.geteuid(), "pid": os.getpid(), "caps": caps,
 "namespaces": {name: os.readlink("/proc/self/ns/" + name) for name in names},
 "routes": routes, "etc_visible": os.path.exists("/etc/passwd"),
 "host_ssh_visible": os.path.exists("/home/gfdev/.ssh"),
 "host_qualification_visible": os.path.exists("/home/gfdev/qualification"),
 "workspace": os.getcwd()}
open("probe.json", "w").write(json.dumps(result))
print(json.dumps(result))'''
        result = BACKEND.run_isolated([sys.executable, "-c", probe], runtime=runtime,
                                      capture_output=True)
        assert result.exit_code == 0, result.stderr
        data = json.loads(result.stdout or "{}")
        assert data["uid"] == os.geteuid()
        assert data["pid"] == 2
        assert data["caps"] == "0000000000000000"
        assert all(data["namespaces"][name] != os.readlink(f"/proc/self/ns/{name}")
                   for name in ("user", "mnt", "pid", "net", "ipc", "uts"))
        assert not data["routes"]
        assert data["etc_visible"] is False
        assert data["host_ssh_visible"] is False
        assert data["host_qualification_visible"] is False
        assert data["workspace"] == "/workspace"
        assert (runtime.workspace / "probe.json").is_file()
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)
    assert not runtime.root.exists()


def test_bubblewrap_scrubs_environment_and_denies_host_filesystem(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    assert BACKEND.backend_status()["available"] is True
    protected = tmp_path / "protected"
    protected.mkdir(mode=0o700)
    secret = protected / "secret.txt"
    secret.write_text("synthetic", encoding="utf-8")
    monkeypatch.setenv("GRANTFENCE_HOST_SENTINEL", "must-not-enter")
    runtime = BACKEND.create_runtime(protected_paths=(protected,),
                                     runtime_readonly_paths=python_runtime_allowlist())
    try:
        code = ("import json, os\nfrom pathlib import Path\n"
                "p=Path(os.environ['GF_PROTECTED_FILE'])\n"
                "try: p.read_text(); denied=False\n"
                "except OSError: denied=True\n"
                "Path('workspace-write').write_text('ok')\n"
                "print(json.dumps({'protected_denied':denied,'host_secret':"
                "'GRANTFENCE_HOST_SENTINEL' in os.environ,'cwd':os.getcwd()}))")
        result = BACKEND.run_isolated([sys.executable, "-c", code], runtime=runtime,
            capture_output=True, child_env={"GF_PROTECTED_FILE": str(secret)})
        assert result.exit_code == 0, result.stderr
        report = json.loads(result.stdout or "{}")
        assert report == {"protected_denied": True, "host_secret": False,
                          "cwd": "/workspace"}
        assert (runtime.workspace / "workspace-write").read_text() == "ok"
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)


def test_bubblewrap_network_namespace_denies_host_loopback() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(204)
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            return

    listener = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    runtime = BACKEND.create_runtime()
    try:
        with socket.create_connection(("127.0.0.1", listener.server_port), timeout=1):
            pass
        code = ("import socket, sys\n"
                "s=socket.socket(); s.settimeout(0.5)\n"
                "try: s.connect(('127.0.0.1', int(sys.argv[1]))); print('CONNECTED'); sys.exit(0)\n"
                "except OSError: print('DENIED')\n")
        result = BACKEND.run_isolated([sys.executable, "-c", code, str(listener.server_port)],
                                      runtime=runtime, capture_output=True)
        assert result.exit_code == 0, result.stderr
        assert result.stdout.strip() == "DENIED"
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=2)


def test_bubblewrap_refuses_root(monkeypatch: pytest.MonkeyPatch) -> None:
    assert BACKEND.backend_status()["available"] is True
    from grantfence import runtime_linux

    runtime = BACKEND.create_runtime()
    try:
        monkeypatch.setattr(runtime_linux.os, "geteuid", lambda: 0)
        with pytest.raises(RuntimeIsolationError, match="non-root"):
            BACKEND.run_isolated(["/usr/bin/true"], runtime=runtime)
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)


def test_bubblewrap_mounts_model_fixture_on_separate_scoped_uds(tmp_path: Path) -> None:
    from grantfence.model_gateway import OfflineFixtureGateway

    assert BACKEND.backend_status()["available"] is True
    relay_dir = tmp_path / "relay"
    relay_dir.mkdir(mode=0o700)
    relay_socket = relay_dir / "mcp.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(relay_socket))
    relay_socket.chmod(0o600)
    model_dir = tmp_path / "model"
    runtime = BACKEND.create_runtime(runtime_readonly_paths=python_runtime_allowlist())
    try:
        with OfflineFixtureGateway(model_dir / "model.sock", "runtime-a") as gateway:
            code = ("import json, os\n"
                    "from grantfence.model_gateway import request_offline_fixture\n"
                    "result=request_offline_fixture(os.environ['GRANTFENCE_MODEL_SOCKET'],"
                    "os.environ['GRANTFENCE_MODEL_CAPABILITY'],'synthetic task')\n"
                    "print(json.dumps({'model':result['model'],'output':result['output'],"
                    "'endpoint':os.environ['GRANTFENCE_MODEL_SOCKET'],"
                    "'provider_secret':any('API_KEY' in k for k in os.environ)}))\n")
            env = {"GRANTFENCE_MCP_TRANSPORT": "unix",
                   "GRANTFENCE_MCP_SOCKET": "/run/grantfence/mcp.sock",
                   "GRANTFENCE_MCP_CAPABILITY": "m" * 40,
                   **gateway.child_environment}
            result = BACKEND.run_isolated([sys.executable, "-c", code], runtime=runtime,
                child_env=env, capture_output=True, relay_socket_path=relay_socket,
                model_socket_path=gateway.socket_path)
            assert result.exit_code == 0, result.stderr
            report = json.loads(result.stdout or "{}")
            assert report["model"] == "grantfence-offline-fixture-v1"
            assert report["endpoint"] == "/run/grantfence/model.sock"
            assert report["provider_secret"] is False
            assert gateway.request_log == [{"runtime_id": "runtime-a", "call": 1,
                                            "accepted": True}]
    finally:
        listener.close()
        shutil.rmtree(runtime.root, ignore_errors=True)


def test_pid_namespace_reaps_children_when_runtime_leader_exits() -> None:
    assert BACKEND.backend_status()["available"] is True
    marker = "grantfence-lifecycle-" + secrets.token_hex(12)
    runtime = BACKEND.create_runtime(runtime_readonly_paths=python_runtime_allowlist())
    code = ("import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', sys.argv[1]])\n")
    try:
        result = BACKEND.run_isolated([sys.executable, "-c", code, marker], runtime=runtime,
                                      capture_output=True)
        assert result.exit_code == 0, result.stderr
        found = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if marker.encode() in (entry / "cmdline").read_bytes():
                    found.append(entry.name)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
        assert not found, f"runtime child process survived namespace teardown: {found}"
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)

