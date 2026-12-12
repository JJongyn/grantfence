# Connect and Doctor (fixture scope)

`grantfence connect --detect --fixture-root PATH` reads only the known Codex, Claude Code, and Cursor
configuration paths below that explicit fixture root. It never searches a real home directory.
`grantfence connect CLIENT --fixture-root PATH --config-path PATH --server NAME --proxy-config PATH
--agent-token-file PATH` prints a redacted dry-run plan by default. Review the digest, then repeat
with `--apply --expected-sha256 DIGEST` to atomically replace only the selected stdio server entry.
Connect preserves a private mode-0600 backup and ownership metadata. `grantfence disconnect ...` is
also read-only until `--apply`; it restores only an unchanged managed entry and retains unrelated
edits. A changed entry produces a conflict instead of an overwrite. Tool discovery/approval is a
separate operator action; Connect never grants a route.

Only a strict local stdio profile is supported. HTTP/remote transports, environment interpolation,
secret-bearing environment keys, symlinks, duplicate JSON keys, and paths outside the fixture root
are rejected. A real user client installation has not been modified or tested. Apply only while the
fixture config is not concurrently edited by another process: the digest/inode check narrows but
cannot eliminate a race with non-cooperating writers.

`grantfence doctor [--config PATH] [--state-dir PATH] [--agent-token-file PATH] [--json]` is read-only.
It checks configuration parsing and, when credentials/state are explicitly supplied, loopback
Broker and route/grant visibility. It does not launch an upstream server or invoke a tool. `--test` explicitly runs the built-in
synthetic local revoke/effect demo in an automatically cleaned temporary state; it does not use the
provided Broker or user tools. The report includes the observed Broker schema version, agent-visible
route IDs/revisions and profile parse status when available. `UNKNOWN`, `UNSUPPORTED`, and
`NOT_TESTED` are meaningful results; Doctor does not claim that external effects are closed. Direct shell, Python, hosted tools, and unrelated network paths are outside its check.
