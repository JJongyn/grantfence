# ControlBench: scope and results

ControlBench contains explicit local reference strategies and the GrantFence runtime. B0–B3 are
benchmark reference implementations, not commercial products or competitors. A result applies only
to the recorded fixture and execution boundary.

The target closeout runs three trials of B0 no enforcement, B1 owned parent stop, B2 root-token-only
invalidation, B3 cascade plus dispatch check, and B4 actual GrantFence MCP stdio proxy/Broker with an
independent upstream effect sink. The B0/B2/B3 local profiles share their task graph and sink.
B1 process-stop observations and B4 remote-dispatch observations have distinct measurement columns
and are not combined with local cooperative effects.

| Profile | Trials | Core observation |
|---|---:|---|
| B0 | 3 | 9 unauthorized local admissions and 15 post-cutoff local effects across 12 scheduled attempts |
| B1 | 3 | Owned parent exited; one started child-worker effect was observed after each parent exit |
| B2 | 3 | Root token invalidation left child/grandchild effects possible; 6 unauthorized admissions across 12 attempts |
| B3 | 3 | No unauthorized new admission; pre-admitted work remained possible |
| B4 | 3 | Post-revoke new reservation denied; one delayed external effect arrived each trial; receipt remained `UNKNOWN` each time |

The maintainer retains raw per-trial JSON, worker observations, sink evidence, and the earlier local
transactional profile in a separate review archive. They are not part of the source-only repository
snapshot. The table above is the summarized observation; it must not be read as an external-system
guarantee.

Do not pool these profiles into one latency/effect score. Finite fixture observations cannot prove
absence of other host paths. A late effect demonstrates why ordinary cancellation, timeout, process
exit and response completion are not closure evidence.
