# Standing fresh upload contract • offline review only

Run `python -m pytest -q tests/test_standing_policy.py` with the locked provision extra. The verifier lives under tests and uses publisher canonicalization and Upload validation. It is absent from runtime images. Never treat simulation_held as approval. Only use in-memory fixtures.

The owner reviews a batch of exact proposed fresh plan digests and gives one explicit initial decision per channel. Conservative proposed maxima are seven days and ten attempts per lease, no renewal or rollover. The immutable list excludes unseen future work. The owner must review the actual videos and metadata, including disclosure and audience. A filename or title cannot establish production provenance. Stop is terminal for that lease. It prevents new reservations and cannot cancel accepted schedules.

The host pins three distinct channels and three independent Ed25519 public keys each, ordered owner, durable claim issuer and census issuer. No agent or caller chooses these. Sign UTF-8 publisher/standing/v1/ROLE followed by a zero byte then Python canonical JSON bytes as implemented. Roles are lease, claim, census and stop (owner). The dashboard needs exact cross-language serialization tests. Keep signing keys away from agents and the publisher bearer.

## Before live integration

1. Enroll owner proof independently and store one active lease per profile under a durable monotonically increasing version. Reject rollback, overlapping leases, old manifests and unknown clock. Preserve signed evidence and audit history including denied and paused decisions. Bind delegation to the authenticated account and exact profile.
2. Dashboard must atomically reserve only new production in D1 after issuance. Prove original content provenance and absence of prior holds by media hash across all profiles, including historical manual and pre-claim holds. Never migrate an existing manual job. Require a complete independent snapshot of all relevant schedulers and local queues excluding only the exact reservation. Missing pages, conflicting slots, uncertain outcomes or unavailable providers block issuance. Retain original evidence matching the signed digest. The offline code checks signed assertions only.
3. Recompute the typed fresh plan with current validators, verify measured bytes and selected channel, and read original creation and state locally. Integrate the contract checks and count with the existing jobs.claim transaction, shared attempts fingerprints and check_studio transition under exclusive profile lock. Never create generic approved state. Single-use authenticated capability only, no generic approve tool. No DB split or second scheduler. Simulation tables are illustrative only.
4. Recheck pause, revocation, deadlines, evidence and lease before outbound work and each chunk. Fail closed on loss of authority. Hold ambiguous outcomes for independent readback without retry. Preserve manual operation unchanged. Test concurrency, crash recovery, replay, account mapping and full integration before any opt-in. No new Google scope. No current activation.

## Proposed dashboard messages

Exact fields are mandatory. Use integer Unix seconds, lowercase SHA-256 hex and canonical UTC seconds with Z for slot. Use the publisher canonical plan digest from preview_fresh, with all defaults present. The dashboard must bind account to the pinned channel before signing.

* Owner lease carries purpose standing-fresh-production-v1, channel, start, end, horizon in seconds, limit and jobs (unique ordered plan digests). Compute lease as the digest of this object. Create eligible previews only after start. Review planned bytes and metadata before activation.
* Both service proofs bind channel, lease, job, media (file digest), slot and id (unique 32-byte reservation identifier encoded as hex).
* Claim also carries issued and state durably_reserved_new_production. Issue after D1 commit. Maximum age is 60 seconds.
* Census also carries checked, evidence (digest of retained complete source inventory), complete true, conflict false, held false and prior_attempt false. Observe after reservation, at most 30 seconds old. Include every external scheduler and prior attempt in the underlying inventory.
* Owner stop carries channel, lease and event stop. Keep stops across restarts and refuse to activate a stopped lease.

Each signature covers only its own canonical object with the role prefix above. Do not send secrets or accept caller-controlled trust roots. No production envelope transport exists. The integration test checks that even a successful simulated reservation leaves a real synthetic preview unable to execute without manual approval.
