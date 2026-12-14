# Containment Research Tools

These source-tree tools are for read-only research. The planner never calls the Broker revoke API and never changes authority state. This is not a supported installed GrantFence CLI command or an automatic policy decision.

## Read-only export

```sh
uv run --locked python controlbench/containment_research.py export \
  /path/to/grantfence.sqlite3 artifacts/authority-graph.json
```

The exporter opens the existing database with SQLite `mode=ro` and `query_only`. It exports the observed grant tree, scopes, run/principal identifiers, broker-known operation and dispatch references, current fence verification rows, event sequence, and completeness warnings. It does not export credentials or credential digests. A truncated, malformed, or structurally incomplete graph is marked incomplete.

## Blast radius

```sh
uv run --locked python controlbench/containment_research.py blast-radius \
  /path/to/grantfence.sqlite3 GRANT_ID
```

This reports the observed grant descendants, active grants, queued/dispatch references, and unresolved external work for the selected grant. It is a point-in-time snapshot; it does not reserve a transaction against later changes. Ambiguous remote work stays `UNKNOWN`.

## Explainable plan

```sh
uv run --locked python controlbench/containment_research.py plan \
  /path/to/grantfence.sqlite3 SUSPICIOUS_GRANT_ID [ANOTHER_TARGET_ID]
```

An operator supplies the suspicious target grant IDs; the tool does not infer compromise. For complete small graphs, it enumerates ancestor revocation sets under the Broker's observed descendant-cascade rule and minimizes the number of active grants affected. Grant count is only a transparent proxy for interruption cost. Plans require operator review and always report closure as `UNKNOWN`; they execute no revoke, reservation, or external action. Incomplete snapshots and more than 18 candidate grants cause abstention.

## CPU-only reference benchmark

```sh
uv run --locked python controlbench/containment_research.py benchmark \
  --seeds 30 --grants 16 \
  --output-dir artifacts/containment-benchmark
```

The generated JSON, CSV, and Markdown describe deterministic synthetic fixtures. They are not Broker executions, production workloads, competitive comparisons, or evidence that external effects were contained. See [prior-art and evaluation method](containment-prior-art-and-method.md).
