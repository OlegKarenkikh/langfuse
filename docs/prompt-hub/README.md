# Prompt Hub: OSS governance and ADR plan
Status: PROPOSED. Baseline: OlegKarenkikh/langfuse main f99c1cb94d17fc4d49d47ea0a29d86295f08d809 (Langfuse 3.134.0). Pilot domain: OSAGO.
No corporate prompt, customer data, or production output is stored in this repo folder.

## Fixed requirements
Astra Linux is a previously purchased corporate license and remains the approved runtime. Existing container images are already InfoSec-approved and in the internal Artifactory: reconcile their digests and SBOM, do not initiate re-approval or procurement. Any NEW components must be FOSS modifiable and internally usable without mandatory public disclosure of proprietary corporate code. No new paid Enterprise subscription or external cloud eval. Both inference and LLM-as-a-Judge are local. PII is prohibited in prompts, benchmark examples, tracing, and debug logs. Domains own golden examples and thresholds.

## ADR decisions (candidate classes / choice / revisit trigger)

| Story | Candidate classes | Proposed decision | Revisit condition |
|---|---|---|---|
| A storage/versions | Langfuse OSS, Git, custom database | Langfuse versioned prompts + independent Git 4-eyes release approval and immutable audit | Cannot prevent UI/API/MCP bypass of production promotion |
| B reuse | Copy-paste, Git fragments, Langfuse dependencies | Namespaced library, resolved/version-pinned Langfuse dependency graph | Second domain cannot reuse without copying |
| C quality | Manual review, custom tests, Langfuse datasets/judges | Langfuse OSS experiments and local judge + offline fail-closed CI comparator | Authentic fixed-digest runs cannot be produced on-prem |
| E observability | Full raw tracing, metadata-only tracing, SaaS | Langfuse OSS with allowlisted metadata only, no raw input/output | Canary PII reaches DB, S3, queue, worker debug, export or OTEL |
| D monitoring | Manual sampling, periodic score aggregation, streaming alerts | Local scores and drift monitor, validator review to golden | Quality alerts cannot be attributed to prompt/model/dataset versions |

Dependencies: A to B, A to C, E to D, C to D.
For every ADR, apply identical criteria: offline deployment, Astra/Artifactory, FOSS licensing, security/no PII, maturity, cross-domain neutrality, audit, reproducibility, operations. Owners are Platform (core), Domain OSAGO (golden/quality), DevOps (offline delivery), InfoSec/Compliance (PII/license), Audit (evidence).

## Licensing baseline

Astra Linux: already paid corporate OS; no additional purchase and no OS replacement.
Langfuse Core: MIT; ee/, web/src/ee/, worker/src/ee/ are enterprise licensed. Do not treat source presence as OSS entitlement. Self-hosted OSS audit viewer and protected labels are NOT assumed available. Build independent FOSS controls.
PostgreSQL: PostgreSQL License; ClickHouse: Apache-2.0; Valkey: BSD-3-Clause, all permitted candidates.
MinIO OSS: AGPLv3. Establish deployed immutable image digest, modifications and actual network users before the AGPLv3 section 13 decision; using its S3 interface does not automatically subject the independent corporate app to AGPL. AIStor Free is NOT an unconditional production substitute. SeaweedFS Apache-2.0 is a fallback subject to integration tests.
Redis: determine exact version and digest; the redis:7 Docker tag is not a fixed licensing-era identifier.
All new app dependencies need an immutable SBOM, SPDX license identifiers, obligations, notices and owners. Already approved images are the starting point; verify—not replace by assumption.

## First implementation: offline, fail-closed regression comparator

File: tools/prompt_hub/regression_gate.py, Python standard library only. Does NOT make any network calls. It checks evaluation score metadata exported by a separate internal runner. It DOES NOT execute the judge, validate signed provenance, grant publish approval, or detect all PII.
Local repeatable tests:

    python3 -m unittest discover -s tests/prompt_hub -v

Production usage on approved internal CI runner:

    python3 tools/prompt_hub/regression_gate.py --baseline /internal/baseline.json --candidate /internal/candidate.json --policy /internal/policy.json --output /internal/decision.json

Runs require the exact keys: run_id, dataset_sha256, judge_sha256, judge_config_sha256, prompt, cases.
Prompt exact keys: name, version, sha256, model_sha256. Every case: id (opaque only), metrics (0..1 numeric scores), critical_failure (boolean). No raw prompt, input/output or arbitrary metadata.
Policy exact keys: min_cases (positive integer), metrics. Every metric rule: direction (higher/lower), limit (0..1), max_regression (0..1).
Example policy (synthetic demonstration):

    {"min_cases":100,"metrics":{"quality":{"direction":"higher","limit":0.9,"max_regression":0.02},"pii_leak_rate":{"direction":"lower","limit":0,"max_regression":0}}}

Identical dataset digest, identical judge and judge config, matching unique case IDs, full metrics, min sample count, no critical failures, absolute thresholds and paired non-regression are REQUIRED. Candidate may change generator model but must be compared against exactly the same judge and dataset. Exit codes: 0 PASS, 1 FAIL, 2 INVALID (all non-zero block release).
Output contains aggregate-only metadata; no individual answer, per-case metrics, input or output.
Authenticity of score export must be separately attested by the runner; JSON may otherwise be forged. An untrusted tool producing a PASS JSON is not an authorization to publish.

## Required acceptance evidence (T01–T18)

T01 prompt version CRUD/recovery; T02 unauthorized publish rejected from UI/API/MCP; T03 two distinct authorized reviewers and release signature; T04 immutable prompt/dependency/model/system lineage recorded with artifact; T05 changing nested shared block cannot alter pinned artifact; T06 second domain uses shared component without copying; T07 on-prem golden dataset/judge, pinned digests; T08 quality regression/missing run/judge change fail closed; T09 production promotion cannot bypass CI; T10 PII canary absent from trace/queue/S3/DB/export/logs; T11 prompt/model/tokens/latency/release/scores correlate; T12 post-release quality drift triggers alert; T13 validator feedback enters reviewed new golden version; T14 rollback and alert test; T15 WORM audit and restore test; T16 no outbound egress; T17 rebuild replays same versions; T18 approved Astra baseline and immutable internal image digests/SBOM/notice ledger.

## Blockers and ownership
P0: publisher bypass (Platform+DevOps); accidental PII retention, especially worker debug logs (App+InfoSec); missing tamper-resistant audit trail (Audit+Platform); untrusted judge score export / missing local runner (Platform+Domain). Do not assert these are completed in this PR.
P1: mutable dependency labels (Platform), MinIO/version-SBOM verification (Compliance+DevOps), drift monitor and validator feedback (Quality owner), no source changes for domain two (Platform).
Phases: inventory -> A -> B/C -> E -> D -> independent test and sign-off. Pilot GO requires all P0 closed, T01–T18 evidence and owner sign-off.

## Grounding in code
LICENSE; ee/LICENSE; web/src/features/entitlements/constants/entitlements.ts; web/src/features/prompts/server/actions/createPrompt.ts; web/src/features/prompts/server/routers/promptRouter.ts; packages/shared/src/features/prompts/parsePromptDependencyTags.ts; web/src/features/experiments/server/router.ts; worker/src/features/evaluation/evalService.ts; packages/shared/prisma/schema.prisma; packages/shared/clickhouse/migrations/unclustered/0002_observations.up.sql.

This PR is an incremental implementation and is not proof of successful on-prem integration.
