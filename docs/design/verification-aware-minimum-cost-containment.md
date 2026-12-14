# Verification-aware Minimum-cost Containment

## Status

Research transition design note only. No containment optimizer or new revocation
algorithm is implemented here. This note makes no novelty claim; a prior-art
review would be required before making one.

## Existing state available to an optimizer

The current authority store records grant lineage (`parent_grant_id`), agent
principals, scoped tool identifiers, epochs, revocation state, queued jobs,
dispatch leases, and revocation receipts. Registered MCP routes include route
revisions and descriptor hashes. Cooperative sink registration and route
bindings provide a bounded view of which effects have a cooperative fence
contract. Remote dispatch and evidence records can preserve unresolved or
conflicting observations.

These records do not provide a complete execution dependency graph, a verified
OS-level agent identity, a general estimate of interruption cost, or a complete
business-impact estimate. Active dispatch obligations are recorded only for
supported Broker routes. Sink coverage is scoped to registered cooperative
contracts. Missing or stale records must therefore be represented as UNKNOWN,
not as zero cost or no risk.

## Candidate formulation

Let `G=(V,E)` be the observed grant delegation graph. For each candidate grant
`v`, let `r_v` be estimated risk reduction, `c_v` the expected business
interruption cost, and `u_v` an uncertainty indicator. Let `D(v)` be its
delegation descendants and `O(v)` its observed active obligations. Select a set
of revocations `x_v ∈ {0,1}` to minimize estimated interruption cost while
meeting a required risk-reduction threshold:

`min Σ_v c_v x_v`

subject to `Σ_v r_v x_v ≥ R_min`, delegation closure constraints for any policy
that requires descendants to be revoked with a parent, and a hard safety
constraint that no grant with UNKNOWN authority or obligation state is treated
as proven contained. A practical formulation must also bound residual risk from
unresolved external effects and distinguish "new dispatch denied" from
"previously dispatched effect fenced".

Unknown values cannot safely be imputed as zero. A future solver could return a
set of feasible plans with explicit assumptions, or refuse to recommend a
selective plan when evidence coverage is insufficient. This is a research
question, not an implemented behavior.

## Baselines for evaluation

1. Global stop: revoke all active grants.
2. Agent-level revocation: revoke every grant belonging to one observed agent.
3. Delegation-subtree revocation: revoke a selected grant and descendants.
4. Greedy risk-based revocation: repeatedly revoke the highest estimated risk
   reduction, without interruption-cost optimization.
5. Cost-aware graph containment: optimize across the observed delegation and
   dependency graph under explicit safety constraints.

Evaluation should report interruption cost, residual risk estimate, unresolved
obligations, late effects, false closure claims, and the fraction of decisions
whose inputs were complete. All results should be compared on the same recorded
graph and evidence snapshot. No baseline should be presented as a competitor
product absent a separately executed comparison.
