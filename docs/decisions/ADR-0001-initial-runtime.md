# ADR-0001: Initial local runtime and transaction boundary

Date: 2026-12-10  
Status: accepted for alpha

## Context

The supplied master spec calls for a lightweight first vertical slice on an 8 GiB MacBook Air, with no model, GPU, Docker, or external service. The workspace was empty. Python 3.12.2 and uv were already available; system `python3` is 3.9.6.

## Decisions

- Use one Python distribution (`grantfence`, import package `grantfence`), Python `>=3.12,<3.14`, stdlib `sqlite3`, dataclasses/dicts at this early stage, and stdlib `argparse`.
- Keep core runtime dependency-free. Pin only pytest and Ruff in the optional dev extra; pin the build backend.
- Use one local SQLite database with WAL, foreign keys, `synchronous=FULL`, bounded busy timeout, short `BEGIN IMMEDIATE` transactions, and a single-process supported mode.
- Run the broker as a separate foreground process over a minimal stdlib HTTP API bound to `127.0.0.1`; protect operator/agent routes with distinct bearer tokens, reject Origin/Host mismatches, bound inputs and workers, and enforce one process with `flock`.
- Implement only an atomic SQLite demo sink for the first commit-fencing claim. Do not infer remote effect closure from revoke or transport response.
- Delegation is a bounded single-parent tree. Revoke materializes descendant invalidation in the same transaction for straightforward auditable state in this small MVP.
- The CLI creates an owner-only operator token for a local state directory. This is local credential handling, not isolation from same-UID code.

## Consequences and deviations

- No FastAPI/uvicorn/httpx dependency; the HTTP surface is deliberately small and stdlib-only. The CLI demo launches the broker as a separate process and invokes the protected API; its operator revokes through a separate CLI process.
- No Hypothesis or mypy dependency yet; deterministic pytest coverage is first. Add property testing when initial invariants and operations stabilize.
- Receipt is a persisted versioned scoped JSON object, but there is no hash chain, external trust anchor, late evidence revision flow, or export verifier yet. Receipt claims therefore remain local-sink-only.
- These choices do not establish standards compliance, novelty, universal containment, or a security audit.


## M2 receipt and event integrity increment (2026-12-11)

The M2 slice uses canonical JSON SHA-256 event chaining and a per-revision digest, with standard-library primitives only. The local verifier can compare an exact checkpoint and the offline receipt verifier explicitly does not claim live closure or evidence authenticity. Checkpoints must be retained independently to detect a full database rewrite. Database triggers make event/receipt rows append-only during normal operation; they are not protection from a same-UID actor who can alter the SQLite schema. The integrity features were added incrementally to the existing SQLite implementation rather than replacing the authority kernel. They do not satisfy the M2 gate while queue leases, recovery and evidence conflict/freshness remain absent.
