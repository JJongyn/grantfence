from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("tomlkit")

from grantfence.connect import ConnectError, apply_connect, detect, disconnect, plan_connect


def _fixture(root: Path, client: str = "claude"):
    project = Path(__file__).resolve().parents[1]
    env = {"PATH": str(Path(sys.executable).parent), "PYTHONPATH": str(project / "src"),
           "GRANTFENCE_EFFECT_PATH": str(root / "effect-sink.jsonl")}
    args = ["-m", "grantfence.mcp_test_server"]
    if client == "codex":
        path = root / "codex" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text("# keep user comment\n[mcp_servers.workspace]\n" +
            f"command = {json.dumps(sys.executable)}\nargs = {json.dumps(args)}\n"+
            f"cwd = {json.dumps(str(project))}\n[ mcp_servers.workspace.env ]\n" +
            "\n".join(f"{key} = {json.dumps(value)}" for key, value in env.items()) +
            "\n[mcp_servers.other]\ncommand = \"echo\"\nargs = []\n")
    elif client == "claude":
        path = root / "claude" / ".mcp.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mcpServers": {
            "workspace": {"command": sys.executable, "args": args, "cwd": str(project),
                          "env": env, "description": "retain me"},
            "other": {"command": "echo", "args": ["unrelated"]}},
            "otherSetting": {"kept": True}}, indent=2) + "\n")
    else:
        path = root / "cursor" / ".cursor" / "mcp.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mcpServers": {
            "workspace": {"command": sys.executable, "args": args, "cwd": str(project), "env": env},
            "other": {"command": "echo", "args": ["unrelated"]}}}, indent=2) + "\n")
    path.chmod(0o600)
    profile = root / "grantfence-proxy.toml"
    profile.write_text("\n".join(["schema_version = 1", "", "[broker]",
        'endpoint = "http://127.0.0.1:8765"', "", "[upstream]", 'id = "connect-fixture"',
        'transport = "stdio"', f"command = {json.dumps(sys.executable)}",
        f"args = {json.dumps(args)}", f"cwd = {json.dumps(str(project))}",
        "env = { " + ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                                 for key, value in env.items()) + " }", "", "[[tools]]",
        'id = "connect.write"',
        'name = "write_document"', 'effect = "write"', 'coverage = "dispatch_only"', ""]))
    profile.chmod(0o600)
    token = root / "agent.token"
    token.write_text("fixture-token-do-not-use\n")
    token.chmod(0o600)
    return path, profile, token, env


@pytest.mark.parametrize("client", ["codex", "claude", "cursor"])
def test_c01_c02_c03_c04_format_roundtrip_and_side_effect_free_dry_run(tmp_path, client):
    path, profile, token, _ = _fixture(tmp_path, client)
    before = path.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    result, old, new = plan_connect(client=client, config_path=path, server="workspace",
        fixture_root=tmp_path, proxy_config=profile, agent_token_file=token)
    assert result["original_sha256"] == digest
    assert old == before and new != before
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.bak"))
    if client == "codex":
        assert b"# keep user comment" in new
    assert result["preview"]["environment"] == "[not displayed]"
    assert result["preview"]["routes_auto_approved"] is False


def test_c05_c06_apply_backup_selected_only_and_idempotent(tmp_path):
    path, profile, token, _ = _fixture(tmp_path)
    before = path.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    result = apply_connect(client="claude", config_path=path, server="workspace",
        fixture_root=tmp_path, proxy_config=profile, agent_token_file=token,
        expected_sha256=digest)
    updated = json.loads(path.read_text())
    assert result["status"] == "applied"
    assert updated["mcpServers"]["other"] == {"command": "echo", "args": ["unrelated"]}
    assert updated["otherSetting"] == {"kept": True}
    backup = Path(result["backup_path"])
    assert backup.read_bytes() == before and backup.stat().st_mode & 0o777 == 0o600
    assert apply_connect(client="claude", config_path=path, server="workspace",
        fixture_root=tmp_path, proxy_config=profile, agent_token_file=token,
        expected_sha256=digest)["status"] == "already_applied"


def test_c07_disconnect_preserves_unrelated_edits_and_only_restores_selected_entry(tmp_path):
    path, profile, token, _ = _fixture(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    apply_connect(client="claude", config_path=path, server="workspace", fixture_root=tmp_path,
        proxy_config=profile, agent_token_file=token, expected_sha256=digest)
    doc = json.loads(path.read_text())
    doc["mcpServers"]["other"]["args"] = ["changed-by-user"]
    doc["newSetting"] = "keep"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    result = disconnect(client="claude", config_path=path, server="workspace",
                        fixture_root=tmp_path, dry_run=False)
    restored = json.loads(path.read_text())
    assert result["status"] == "restored"
    assert restored["mcpServers"]["workspace"]["description"] == "retain me"
    assert restored["mcpServers"]["other"]["args"] == ["changed-by-user"]
    assert restored["newSetting"] == "keep"


def test_c08_cb24_changed_managed_entry_conflicts_without_overwrite_or_secret_echo(tmp_path):
    path, profile, token, _ = _fixture(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    apply_connect(client="claude", config_path=path, server="workspace", fixture_root=tmp_path,
        proxy_config=profile, agent_token_file=token, expected_sha256=digest)
    doc = json.loads(path.read_text())
    canary = "fixture-conflict-secret-canary"
    doc["mcpServers"]["workspace"]["args"].append(canary)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    before_disconnect = path.read_bytes()
    with pytest.raises(ConnectError, match="changed") as exc:
        disconnect(client="claude", config_path=path, server="workspace",
                   fixture_root=tmp_path, dry_run=False)
    assert exc.value.code == "MANAGED_ENTRY_CONFLICT"
    assert canary not in str(exc.value)
    assert path.read_bytes() == before_disconnect


def test_c09_reviewed_digest_detects_config_change(tmp_path):
    path, profile, token, _ = _fixture(tmp_path)
    with pytest.raises(ConnectError) as exc:
        apply_connect(client="claude", config_path=path, server="workspace", fixture_root=tmp_path,
            proxy_config=profile, agent_token_file=token, expected_sha256="0" * 64)
    assert exc.value.code == "CONFIG_CHANGED"
    assert not list(tmp_path.glob("*.bak"))


def test_c10_duplicate_invalid_symlink_escape_transport_secret_redaction(tmp_path):
    path, profile, token, _ = _fixture(tmp_path)
    path.write_text('{"mcpServers":{"workspace":{},"workspace":{}}}')
    with pytest.raises(ConnectError) as exc:
        plan_connect(client="claude", config_path=path, server="workspace", fixture_root=tmp_path,
            proxy_config=profile, agent_token_file=token)
    assert exc.value.code == "INVALID_CONFIG"

    valid, profile, token, _ = _fixture(tmp_path / "linked")
    link = valid.with_name("linked-config.json")
    link.symlink_to(valid)
    with pytest.raises(ConnectError) as exc:
        plan_connect(client="claude", config_path=link, server="workspace",
            fixture_root=tmp_path / "linked", proxy_config=profile, agent_token_file=token)
    assert exc.value.code == "SYMLINK_REJECTED"

    with pytest.raises(ConnectError) as exc:
        plan_connect(client="claude", config_path=tmp_path / "escape" / ".mcp.json",
            server="workspace", fixture_root=tmp_path / "linked", proxy_config=profile,
            agent_token_file=token)
    assert exc.value.code == "PATH_ESCAPE"

    doc = json.loads(valid.read_text())
    doc["mcpServers"]["workspace"]["url"] = "http://127.0.0.1:9999"
    valid.write_text(json.dumps(doc))
    with pytest.raises(ConnectError) as exc:
        plan_connect(client="claude", config_path=valid, server="workspace",
            fixture_root=tmp_path / "linked", proxy_config=profile, agent_token_file=token)
    assert exc.value.code == "UNSUPPORTED_TRANSPORT"

    doc["mcpServers"]["workspace"].pop("url")
    doc["mcpServers"]["workspace"]["env"]["API_TOKEN"] = "secret-value"
    valid.write_text(json.dumps(doc))
    with pytest.raises(ConnectError) as exc:
        plan_connect(client="claude", config_path=valid, server="workspace",
            fixture_root=tmp_path / "linked", proxy_config=profile, agent_token_file=token)
    assert exc.value.code == "SECRET_ENV_UNSUPPORTED"
    assert "secret-value" not in str(exc.value)


def test_c11_interrupted_replace_is_recoverable_without_clobbering(tmp_path, monkeypatch):
    import grantfence.connect as connect_module
    path, profile, token, _ = _fixture(tmp_path)
    original = path.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    atomic = connect_module._atomic_replace

    def interrupted(*args, **kwargs):
        atomic(*args, **kwargs)
        raise RuntimeError("simulated interruption after atomic config replacement")

    monkeypatch.setattr(connect_module, "_atomic_replace", interrupted)
    with pytest.raises(RuntimeError):
        apply_connect(client="claude", config_path=path, server="workspace", fixture_root=tmp_path,
            proxy_config=profile, agent_token_file=token, expected_sha256=digest)
    monkeypatch.setattr(connect_module, "_atomic_replace", atomic)
    recovered = disconnect(client="claude", config_path=path, server="workspace",
                            fixture_root=tmp_path, dry_run=False)
    assert recovered["status"] == "restored"
    restored = json.loads(path.read_text())
    assert restored["mcpServers"]["workspace"]["description"] == "retain me"


def test_connect_detect_reads_only_known_fixture_paths_and_redacts(tmp_path):
    _fixture(tmp_path, "codex")
    report = detect(tmp_path)
    assert report["mode"] == "fixture_only_read_only"
    assert report["detected"][0]["server_count"] == 2
    assert all("command" not in json.dumps(entry) for entry in report["detected"])


def test_connect_cli_accepts_explicit_dry_run_and_detect(tmp_path, capsys):
    from grantfence.cli import main
    path, profile, token, _ = _fixture(tmp_path, "claude")
    before = path.read_bytes()
    assert main(["connect", "--detect", "--fixture-root", str(tmp_path)]) == 0
    assert "fixture_only_read_only" in capsys.readouterr().out
    assert main(["connect", "claude", "--fixture-root", str(tmp_path),
        "--config-path", str(path), "--server", "workspace", "--proxy-config", str(profile),
        "--agent-token-file", str(token), "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "dry_run" in output and "fixture-token-do-not-use" not in output
    assert path.read_bytes() == before
