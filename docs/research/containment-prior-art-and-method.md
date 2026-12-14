# GrantFence Containment Research: Prior Art and Evaluation Method

**Status:** internal research note, 2026-12-13. This is a scoped literature review, not a patent search or legal opinion. The proposed methods below are not claimed to be novel.

## Research question

Given an observed, versioned grant delegation graph and an operator-designated set of suspicious grants, can a read-only planner identify a smaller interruption-cost set of grant revocations than simple stop-all, principal-wide, subtree, or risk-greedy references, while preserving incomplete dispatch and closure evidence as `UNKNOWN`? The planner must never execute the selected revocations or turn missing evidence into proof of containment.

## Prior art relevant to the question

| Area | Prior art | Relevance | Difference and limitation |
|---|---|---|---|
| Attribute authorization | NIST SP 800-162 describes evaluating subject, object, operation, and environmental attributes against policy and relationships. [NIST publication](https://csrc.nist.gov/pubs/sp/800/162/upd2/final) | Authority graph exports can expose observed grant scope and principal metadata for an operator’s decision. | GrantFence's grant lineage is not a general ABAC evaluator, and the exporter is not an authorization decision point. |
| Relationship and graph authorization | Zanzibar models ACL relationships and causally ordered authorization changes at large scale. [USENIX paper](https://www.usenix.org/system/files/atc19-pang.pdf) | Establishes graph-shaped relationships and snapshot consistency as known authorization-system concerns. | GrantFence's delegation tree is a narrower local capability lineage, not a Zanzibar implementation or equivalent consistency service. |
| Delegated capabilities and revocation | Macaroons provide attenuable, contextual bearer credentials and discuss short lifetimes, state checks, epochs, and third-party revocation caveats. [NDSS paper](https://theory.stanford.edu/~ataly/Papers/macaroons.pdf) | Relevant to delegation scope and the limits of stateless revocation. | This research does not propose a new capability format; existing Broker epochs and database state remain authoritative. |
| Attack graph interdiction | Defender–attacker interdiction work chooses affordable graph countermeasures to reduce adversarial loss. [Computers & Operations Research paper](https://www.sciencedirect.com/science/article/pii/S0305054816301113) | Closest broad optimization family for choosing containment actions across a graph. | GrantFence's first model is a deterministic, bounded coverage/cost problem over observed grant lineage; it does not model strategic attackers, exploit probabilities, or network attack paths. |
| Risk-aware portfolio selection | Adversarial risk analysis has studied selecting mitigations against attack plans under bounded rationality and multiple attackers. [arXiv paper](https://arxiv.org/abs/2302.01975) | Shows risk-ranked and adversarial mitigation selection is established prior work. | Our fixtures use declared integer risk and interruption weights only; they are not empirically calibrated probabilities. |

This review is intentionally scoped. It does not establish novelty, freedom to operate, patentability, or exhaustive coverage of access-control, incident response, graph optimization, distributed fencing, or AI-agent security literature.

## Existing state and observability boundary

GrantFence's SQLite `grants.parent_id` records observed delegation ancestry; `scopes_json`, `epoch`, `state`, and sequence fields describe the stored authority snapshot. `queue_jobs` and `remote_dispatches` expose broker-known work states; `current_fence_verifications`, immutable receipts, and evidence records can preserve evidence status. This does **not** reveal all operating-system activity, all direct network paths, all external system state, or business interruption value. Missing parents, truncation, malformed scope, dispatch ambiguity, stale evidence, and unsupported routes must remain visible and must not be converted into zero risk or `CLOSED`.

The exporter opens SQLite with URI `mode=ro` and `PRAGMA query_only=ON`. It neither initializes the schema nor calls revoke. The output is an observation, not a lock over subsequent broker changes; consumers must use the event sequence and treat the snapshot as stale after newer events.

## Optimization fixture and fair references

For each deterministic seed, the generator creates one rooted delegation tree, per-grant integer risk and interruption weights, per-grant queued-work counts, a suspicious target set, and an explicit evidence-completeness flag. All strategies receive that identical fixture and target set:

* **Global stop:** select every active grant.
* **Agent level:** select active grants belonging to the principals associated with target grants.
* **Subtree:** select each target grant; descendants are included by the common cascade model.
* **Greedy risk:** repeatedly select the action covering the highest remaining target risk, without optimizing interruption cost.
* **Exact oracle:** enumerate action subsets and minimize declared interruption cost subject to covering every target. This is an exact answer only for the generated model and the configured small-instance limit.
* **Verification-aware:** uses the same exact candidate when evidence is complete; abstains when the evidence-completeness flag is false and preserves closure as `UNKNOWN` when external work is unresolved.

Interruption cost is the sum across affected grants of `interruption_weight + 3 * queued_work_count`. It is a synthetic unitless fixture cost, not dollars, elapsed time, or a measured human impact. Unknown external work is reported separately and never converted to `CLOSED`. No strategy performs actual reservations, effects, revocations, or sink observations. The current fixture has no runtime overhead, revocation-latency measurement, effect oracle, or broker request; those fields are explicitly not measured. Thus these runs measure combinatorial behavior only, not containment effectiveness.

The exact oracle is exponential (`2^N`) and must remain capped; it is a reference for small instances, not a scalable production solver. The generated tree and weights are not representative of a production population. Reported rates describe only the listed seeds.

## Claim discipline / open questions

The initial experiment can test whether cost-aware selection lowers the *declared synthetic interruption objective* against the references while retaining target coverage. It cannot establish real containment advantage, security superiority, correctness for arbitrary Broker states, or real-world disruption reduction. A potential verification-aware benefit is currently an abstention behavior under incomplete inputs, not a demonstrated reduction in effects or cost. A measured advantage should be claimed only after a separate independently observed effect-sink study with identical production-relevant scenarios and an explicit external closure contract.

Follow-up questions: which observed dependency edges are trustworthy enough to include; how to price independent task survival without conflating unrelated grants; how to model concurrent Broker mutations; how to account for unknown/late external effects without an unjustified scalar penalty; whether operator-reviewed plans have lower disruption; and whether a useful approximation can be proven or empirically characterized at larger graph sizes.
