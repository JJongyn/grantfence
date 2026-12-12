"""Fixture-only, reversible MCP client configuration plans for M5 Connect."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

import tomlkit

from grantfence.mcp_config import load_config

SCHEMA_VERSION = 1
CLIENT_FILES = {
    "codex": Path("codex/config.toml"),
    "claude": Path("claude/.mcp.json"),
    "cursor": Path("cursor/.cursor/mcp.json"),
}
SECRET_KEY = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API[_-]?KEY|CREDENTIAL|AUTH)", re.I)


class ConnectError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _within(path: Path, root: Path) -> Path:
    root_real = root.resolve(strict=True)
    absolute = path if path.is_absolute() else root_real / path
    current = root_real
    try:
        relative = absolute.relative_to(root_real)
    except ValueError:
        try:
            relative = absolute.resolve(strict=False).relative_to(root_real)
        except ValueError:
            raise ConnectError("PATH_ESCAPE", "Path must remain inside the supplied fixture root.") from None
    for part in relative.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise ConnectError("SYMLINK_REJECTED", "Symlink paths are not supported.")
    return absolute


def _read(path: Path, root: Path) -> tuple[bytes, dict[str, Any], str]:
    path = _within(path, root)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ConnectError("NOT_REGULAR_FILE", "Configuration must be a regular file.")
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ConnectError("CONFIG_NOT_FOUND", "Configuration file was not found.") from None
    client = _client_from_path(path, root)
    return raw, _parse_document(raw, client), client


def _parse_document(raw: bytes, client: str) -> dict[str, Any]:
    try:
        if client == "codex":
            doc = tomlkit.parse(raw.decode("utf-8"))
            if "mcp_servers" not in doc or not isinstance(doc["mcp_servers"], dict):
                raise ConnectError("INVALID_CONFIG", "Codex config requires an mcp_servers table.")
            return doc
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
            raise ConnectError("INVALID_CONFIG", "Client config requires an mcpServers object.")
        return data
    except ConnectError:
        raise
    except Exception as exc:
        raise ConnectError("INVALID_CONFIG", f"Configuration parse failed ({type(exc).__name__}).") from None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _client_from_path(path: Path, root: Path) -> str:
    resolved = path.resolve(strict=False)
    for client, relative in CLIENT_FILES.items():
        if resolved == (root.resolve() / relative).resolve(strict=False):
            return client
    # Explicit fixture paths may be selected by --client rather than the canonical fixture path.
    suffix = path.name.lower()
    if suffix == "config.toml":
        return "codex"
    if suffix == ".mcp.json" and "claude" in str(path).lower():
        return "claude"
    if suffix == "mcp.json" and ".cursor" in path.parts:
        return "cursor"
    raise ConnectError("CLIENT_PATH_MISMATCH", "Fixture path does not identify a supported client config.")


def _mapping(doc: dict[str, Any], client: str) -> dict[str, Any]:
    return doc["mcp_servers"] if client == "codex" else doc["mcpServers"]


def detect(fixture_root: Path) -> dict[str, Any]:
    root = fixture_root.resolve(strict=True)
    found = []
    for client, relative in CLIENT_FILES.items():
        path = root / relative
        if path.exists() and path.is_file() and not path.is_symlink():
            try:
                raw, doc, _ = _read(path, root)
                count = len(_mapping(doc, client))
                status = "FOUND"
            except ConnectError as exc:
                count, status = None, exc.code
            found.append({"client": client, "path": str(path), "status": status,
                          "server_count": count})
    return {"schema_version": SCHEMA_VERSION, "mode": "fixture_only_read_only",
            "fixture_root": str(root), "detected": found}


def _get_entry(doc: dict[str, Any], client: str, server: str) -> dict[str, Any]:
    entry = _mapping(doc, client).get(server)
    if not isinstance(entry, dict):
        raise ConnectError("SERVER_NOT_FOUND", "Selected server entry was not found.")
    if "url" in entry or "serverUrl" in entry or "httpUrl" in entry:
        raise ConnectError("UNSUPPORTED_TRANSPORT", "Only configured stdio servers are supported.")
    command, args = entry.get("command"), entry.get("args", [])
    if not isinstance(command, str) or not command or not isinstance(args, list) or not all(
        isinstance(item, str) for item in args
    ):
        raise ConnectError("UNSUPPORTED_TRANSPORT", "Selected entry is not a supported stdio command.")
    env = entry.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        raise ConnectError("INVALID_CONFIG", "Environment must be a string map.")
    if any(SECRET_KEY.search(key) for key in env):
        raise ConnectError("SECRET_ENV_UNSUPPORTED",
                           "Secret-bearing environment entries cannot be safely imported.")
    if any("${" in value or "$ENV:" in value for value in [command, *args, *env.values()]):
        raise ConnectError("ENV_INTERPOLATION_UNSUPPORTED",
                           "Environment interpolation is not supported in this profile.")
    return entry


def _proxy_entry(client: str, source: dict[str, Any], server: str, root: Path,
                 proxy_config: Path, agent_token_file: Path) -> dict[str, Any]:
    profile_path = _within(proxy_config, root)
    token_path = _within(agent_token_file, root)
    try:
        profile = load_config(profile_path)
        resolved_source_command = (str(Path(source["command"]).resolve())
            if Path(source["command"]).is_absolute() else shutil.which(source["command"]))
        source_command = resolved_source_command or source["command"]
        profile_command = str(Path(profile.command).resolve()) if Path(profile.command).is_absolute() else profile.command
        source_cwd = source.get("cwd")
        if source_command != profile_command or tuple(source.get("args", [])) != profile.args:
            raise ConnectError("UPSTREAM_PROFILE_MISMATCH",
                               "Trusted proxy profile must match the selected stdio command and arguments.")
        if source_cwd is not None and profile.cwd != str(Path(source_cwd).resolve()):
            raise ConnectError("UPSTREAM_PROFILE_MISMATCH",
                               "Trusted proxy profile working directory does not match the selected entry.")
        if dict(source.get("env", {})) != dict(profile.env):
            raise ConnectError("UPSTREAM_PROFILE_MISMATCH",
                               "Trusted proxy profile environment does not match the selected entry.")
        if profile.tools == ():
            raise ConnectError("EMPTY_ROUTE_ALLOWLIST", "Proxy profile has no explicitly configured routes.")
    except ConnectError:
        raise
    except Exception as exc:
        raise ConnectError("INVALID_PROXY_PROFILE", f"Proxy profile rejected ({type(exc).__name__}).") from None
    info = token_path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        raise ConnectError("AGENT_TOKEN_FILE_PERMISSIONS", "Agent token file must be a regular owner-only file.")
    args = ["-m", "grantfence.cli", "mcp-proxy", "--config", str(profile_path),
            "--agent-token-file", str(token_path)]
    # Keep client-specific display/tool filtering keys but replace only launch fields.
    updated = {key: value for key, value in source.items()
               if key not in {"command", "args", "cwd", "env", "url", "serverUrl", "httpUrl"}}
    runtime_env = {"PATH": os.environ.get("PATH", str(Path(sys.executable).parent))}
    # Preserve the package environment so optional SDK imports resolve for the child process.
    if os.environ.get("VIRTUAL_ENV"):
        runtime_env["VIRTUAL_ENV"] = os.environ["VIRTUAL_ENV"]
    if os.environ.get("CONDA_PREFIX"):
        runtime_env["CONDA_PREFIX"] = os.environ["CONDA_PREFIX"]
    updated.update({"command": sys.executable, "args": args,
                    "cwd": str(root), "env": runtime_env})
    return updated


def _serialize(doc: dict[str, Any], client: str) -> bytes:
    return tomlkit.dumps(doc).encode("utf-8") if client == "codex" else (
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _entry_digest(doc: dict[str, Any], client: str, server: str) -> str:
    data = json.dumps(_mapping(doc, client)[server], sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
    return _sha(data)


def _metadata_path(config_path: Path, client: str, server: str) -> Path:
    suffix = hashlib.sha256(f"{client}:{server}".encode()).hexdigest()[:16]
    return config_path.with_name(f".{config_path.name}.grantfence-connect-{suffix}.json")


def _write_private(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if exclusive:
        flags |= os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)


def _atomic_replace(path: Path, data: bytes, mode: int) -> None:
    temp = path.with_name(f".{path.name}.grantfence-tmp-{os.getpid()}")
    try:
        _write_private(temp, data, exclusive=True)
        os.chmod(temp, mode)
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        raise


def plan_connect(*, client: str, config_path: Path, server: str, fixture_root: Path,
                 proxy_config: Path, agent_token_file: Path) -> tuple[dict[str, Any], bytes, bytes]:
    if client not in CLIENT_FILES:
        raise ConnectError("UNSUPPORTED_CLIENT", "Supported fixture clients: codex, claude, cursor.")
    root = fixture_root.resolve(strict=True)
    path = _within(config_path, root)
    original, doc, detected = _read(path, root)
    if detected != client:
        raise ConnectError("CLIENT_PATH_MISMATCH", "Selected client does not match the fixture config path.")
    old_entry = _get_entry(doc, client, server)
    new_entry = _proxy_entry(client, old_entry, server, root, proxy_config, agent_token_file)
    if old_entry == new_entry:
        raise ConnectError("ALREADY_CONNECTED", "Selected server already points at the GrantFence proxy.")
    _mapping(doc, client)[server] = new_entry
    updated = _serialize(doc, client)
    metadata_path = _metadata_path(path, client, server)
    backup_path = path.with_name(f"{path.name}.grantfence-{_sha(original)[:16]}.bak")
    result = {"schema_version": SCHEMA_VERSION, "client": client, "server": server,
              "mode": "dry_run", "config_path": str(path),
              "original_sha256": _sha(original), "planned_sha256": _sha(updated),
              "backup_path": str(backup_path), "metadata_path": str(metadata_path),
              "preview": {"selected_entry": server, "source_command": "[redacted]",
                          "environment": "[not displayed]", "proxy": "GrantFence stdio proxy",
                          "routes_auto_approved": False}}
    return result, original, updated


def apply_connect(*, client: str, config_path: Path, server: str, fixture_root: Path,
                  proxy_config: Path, agent_token_file: Path, expected_sha256: str) -> dict[str, Any]:
    root = fixture_root.resolve(strict=True)
    path = _within(config_path, root)
    metadata_path = _metadata_path(path, client, server)
    if metadata_path.is_symlink():
        raise ConnectError("SYMLINK_REJECTED", "Connect metadata symlink is not supported.")
    if metadata_path.exists():
        metadata_info = metadata_path.lstat()
        if not stat.S_ISREG(metadata_info.st_mode) or stat.S_IMODE(metadata_info.st_mode) & 0o077:
            raise ConnectError("CONNECT_STATE_PERMISSIONS", "Connect metadata must be owner-only regular file.")
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ConnectError("CONNECT_STATE_INVALID", "Existing Connect metadata is invalid.") from None
        if (metadata.get("schema_version") != SCHEMA_VERSION or metadata.get("client") != client or
                metadata.get("server") != server or metadata.get("config_name") != path.name or
                not isinstance(metadata.get("backup_name"), str) or Path(metadata["backup_name"]).name != metadata["backup_name"]):
            raise ConnectError("CONNECT_STATE_INVALID", "Existing Connect metadata does not match this configuration.")
        current = path.read_bytes()
        if (metadata.get("state") == "APPLIED" and
                _sha(current) == metadata.get("config_sha256")):
            raw, doc, detected = _read(path, root)
            if detected == client and _entry_digest(doc, client, server) == metadata.get(
                "replacement_entry_sha256"):
                return {"schema_version": SCHEMA_VERSION, "client": client, "server": server,
                        "mode": "apply", "status": "already_applied", "config_sha256": _sha(raw),
                        "backup_path": str(path.with_name(metadata["backup_name"])),
                        "routes_auto_approved": False}
        raise ConnectError("CONNECT_STATE_EXISTS", "Prior Connect state requires disconnect or recovery.")
    result, original, updated = plan_connect(client=client, config_path=config_path, server=server,
        fixture_root=fixture_root, proxy_config=proxy_config, agent_token_file=agent_token_file)
    path = Path(result["config_path"])
    metadata_path = _metadata_path(path, client, server)
    backup_path = Path(result["backup_path"])
    if _sha(original) != expected_sha256:
        raise ConnectError("CONFIG_CHANGED", "Configuration differs from the reviewed dry-run digest.")
    info = path.stat()
    if backup_path.exists():
        raise ConnectError("BACKUP_EXISTS", "Refusing to overwrite an existing configuration backup.")
    _write_private(backup_path, original, exclusive=True)
    original_doc = _parse_document(original, client)
    metadata = {"schema_version": SCHEMA_VERSION, "state": "PREPARED", "client": client,
        "server": server, "config_name": path.name, "backup_name": backup_path.name,
        "original_sha256": _sha(original),
        "original_entry_sha256": _entry_digest(original_doc, client, server)}
    # Store a hash of the replacement entry only; the backup is the sole place containing the
    # original user's full config (which may include credentials), and remains mode 0600.
    plan_doc = tomlkit.parse(updated.decode()) if client == "codex" else json.loads(updated)
    metadata["replacement_entry_sha256"] = _entry_digest(plan_doc, client, server)
    _write_private(metadata_path, json.dumps(metadata, sort_keys=True, indent=2).encode() + b"\n")
    current_info = path.stat()
    current = path.read_bytes()
    if (current_info.st_ino != info.st_ino or _sha(current) != expected_sha256):
        raise ConnectError("CONFIG_CHANGED", "Configuration changed while applying; backup retained for recovery.")
    _atomic_replace(path, updated, stat.S_IMODE(info.st_mode))
    metadata["state"] = "APPLIED"
    metadata["config_sha256"] = _sha(updated)
    _write_private(metadata_path, json.dumps(metadata, sort_keys=True, indent=2).encode() + b"\n")
    return {**result, "mode": "apply", "status": "applied",
            "backup_permissions": "0600", "config_permissions_preserved": True}


def disconnect(*, client: str, config_path: Path, server: str, fixture_root: Path,
               dry_run: bool = True) -> dict[str, Any]:
    root = fixture_root.resolve(strict=True)
    path = _within(config_path, root)
    raw, current_doc, detected = _read(path, root)
    if client != detected:
        raise ConnectError("CLIENT_PATH_MISMATCH", "Selected client does not match config path.")
    metadata_path = _metadata_path(path, client, server)
    if metadata_path.is_symlink():
        raise ConnectError("SYMLINK_REJECTED", "Connect metadata symlink is not supported.")
    try:
        meta_info = metadata_path.lstat()
        if not stat.S_ISREG(meta_info.st_mode) or stat.S_IMODE(meta_info.st_mode) & 0o077:
            raise ConnectError("CONNECT_STATE_PERMISSIONS", "Connect metadata must be owner-only.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConnectError("NOT_CONNECTED", "No GrantFence-managed entry exists for this server.") from None
    backup_path = path.with_name(metadata["backup_name"])
    backup_info = backup_path.lstat()
    if not stat.S_ISREG(backup_info.st_mode) or stat.S_IMODE(backup_info.st_mode) & 0o077:
        raise ConnectError("BACKUP_PERMISSIONS", "Connect backup must be a regular owner-only file.")
    backup_raw = backup_path.read_bytes()
    original_doc = _parse_document(backup_raw, client)
    if _sha(backup_raw) != metadata["original_sha256"]:
        raise ConnectError("BACKUP_TAMPERED", "Connect backup digest does not match metadata.")
    current_entry_hash = _entry_digest(current_doc, client, server)
    if metadata.get("state") == "PREPARED" and current_entry_hash == metadata.get("original_entry_sha256"):
        if not dry_run:
            metadata_path.unlink()
        return {"schema_version": SCHEMA_VERSION, "client": client, "server": server,
                "mode": "dry_run" if dry_run else "recover", "status": "already_original",
                "config_sha256": _sha(raw), "backup_path": str(backup_path),
                "secrets_displayed": False}
    if current_entry_hash != metadata["replacement_entry_sha256"]:
        raise ConnectError("MANAGED_ENTRY_CONFLICT",
                           "Managed entry changed; disconnect left the config untouched.")
    if server not in _mapping(original_doc, client):
        raise ConnectError("BACKUP_INVALID", "Selected source entry is absent from Connect backup.")
    original_entry = _mapping(original_doc, client)[server]
    _mapping(current_doc, client)[server] = original_entry
    restored = _serialize(current_doc, client)
    report = {"schema_version": SCHEMA_VERSION, "client": client, "server": server,
              "mode": "dry_run" if dry_run else "disconnect", "status": "would_restore" if dry_run else "restored",
              "config_sha256": _sha(raw), "restored_sha256": _sha(restored),
              "backup_path": str(backup_path), "secrets_displayed": False}
    if dry_run:
        return report
    _atomic_replace(path, restored, stat.S_IMODE(path.stat().st_mode))
    metadata_path.unlink()
    return report
