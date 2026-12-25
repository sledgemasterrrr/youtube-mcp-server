# Standing fresh upload contract • offline review only

Run `python -m pytest -q tests/test_standing_policy.py` with the locked provision extra. The offline simulation lives under tests. The separate default-off publisher implementation in standing.py uses the same canonicalization and Upload validation. Never treat simulation_held as approval. Only use in-memory fixtures.

The owner reviews a batch of exact proposed fresh plan digests and gives one explicit initial decision per channel. Conservative proposed maxima are seven days and ten attempts per lease, no renewal or rollover. The immutable list excludes unseen future work. The owner must review the actual videos and metadata, including disclosure and audience. A filename or title cannot establish production provenance. Stop is terminal for that lease. It prevents new reservations and cannot cancel accepted schedules.

The host pins three distinct channels and three independent Ed25519 public keys each, ordered owner, durable claim issuer and census issuer. No agent or caller chooses these. Sign UTF-8 publisher/standing/v1/ROLE followed by a zero byte then Python canonical JSON bytes as implemented. Roles are lease, claim, census and stop (owner). The dashboard needs exact cross-language serialization tests. Keep signing keys away from agents and the publisher bearer.

## Live rollout requirements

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

Each signature covers only its own canonical object with the role prefix above. Do not send secrets or accept caller-controlled trust roots. Dashboard delivery and end-to-end signing remain unqualified. The integration test checks that even a successful simulated reservation leaves a real synthetic preview unable to execute without manual approval.

## Publisher admission and dispatch

Default off. Never enable on a working channel until the independent dashboard issuer, owner enrollment and inventory have passed integration review. Both fresh mode and YT_STANDING_CHANNEL equal to the exact local channel are required. Do not grant an agent write access to enrollment, signing keys, manifests or the host. The runtime needs the locked Ed25519 verifier, no signing keys or additional Google scopes.

A trusted operator independently installs standing.json under the protected read-only secrets mount, single link, runtime-owned mode 0600. Fields are profiles (exactly three channel IDs mapped to arrays of three distinct raw Ed25519 public keys in lowercase hex, owner then claim then census), active (the single owner-approved lease digest), since (trusted earliest permitted lease start in Unix seconds). Use different keys for every role and profile. Pin only after owner review, with no overlapping authority or rollback. A disabled mount or removed file blocks subsequent guards. The publisher cannot itself establish independent enrollment or protect against rollback of host files and state.

The authenticated execute_standing request extends execute_fresh. It carries job_id, channel, publish_at, confirm equal to SCHEDULE PUBLIC, and proof containing lease, claim, census and signatures. The latter maps lease, claim and census to lowercase hex detached Ed25519 signatures over the messages above. Stop via stop_standing with lease (digest) and signature (hex owner signature of the stop message). The publisher records the stop in the profile database independently of the upload lock. Stops cannot recall an in-flight request or an accepted schedule.

The publisher requires a new preview created strictly after lease start. It measures bytes, verifies the channel and atomically records the capability receipt digest, quota consumption against the lease, shared media and slot attempts and check_studio state before initiating a resumable upload. Existing manual approvals are ineligible. The manual path retains its own approval requirement. Guards recheck proofs, pins, lead and stops between requests. The 30-second census bound also applies during transfer. Long transfers can end held and need manual reconciliation. Never refresh evidence to replay a possibly submitted job. The dashboard must retain signed originals and handle all uncertainty, including pre-claim holds outside the publisher. No live qualification has occurred.

The census must still be fresh immediately before the session POST and every PUT, including the final committing chunk. A delayed final response can complete read-only receipt verification after admission expires. A lost response stays held. Transfers exceeding the proof window before their last chunk require an independently authenticated renewal mechanism that is not implemented. Never restart or replay them.

## Optional unattended new-production mode

This separate opt-in permits future jobs within one owner-signed policy.
It never adopts an existing draft, backfills an old seal or grants a new
Google scope. Existing manual approvals and fixed batches are unchanged.
A successful insert schedules public release even if the dashboard goes
offline. The upload grant cannot cancel it.

### One-time operator setup per authorization period

1. Use a dedicated production approval service. It may sign only validated
   new production jobs from the authorized workflow. It must independently
   verify source provenance, content rights, exact metadata, audience and
   disclosure. It must exclude all samples, prior uploads, held media and
   test assets even if renamed. Never expose this signing key to an agent,
   uploader, queue signer or browser. Neither a title nor a hash proves
   rights. Block issuance when classification or history is unavailable.
2. Independently confirm the profile and signer fingerprints. The owner
   signs the following exact policy object under role production-policy
   with the existing offline channel owner Ed25519 key. The browser passkey
   for native edits is unrelated. Keep the owner key offline.
   Use Unix integer seconds and lowercase hex for all digests and keys.
   Each object has exactly these fields.

   * purpose equals new-production-only-v1, channel equals the exact channel.
   * signer, claim_key and census_key are distinct raw public keys. The last
     two must match the profile pins. Use a unique signer for each channel.
   * start and end bound the grant to at most 90 days. Set start after
     reconciliation, never backdate. No automatic renewal.
   * daily limits attempts to 1–3 per rolling 86400 seconds. limit caps total
     attempts from start at daily through 90. Held attempts consume capacity.
   * horizon is 3601–604800 seconds. category is the allowed category ID
     string and made_for_kids is the exact boolean audience setting.
   * excluded is an array of SHA-256 hex digests for known blocked media.
     Include existing drafts and test assets. The independent census must
     also cover new holds since enrollment.
3. Install protected standing.json with exactly profiles and since as above,
   policy, signature (owner signature hex) and active equal to digest(policy).
   Keep an independent secure backup of the ledger. Pin only one active
   policy. Refuse rollback or overlapping authority. Set YT_FRESH_CHANNEL,
   YT_INTAKE_CHANNEL, YT_STANDING_CHANNEL and YT_PRODUCTION_CHANNEL all to
   this exact stage channel only after separate commissioning approval.
   Retain private mTLS, bearer auth and isolated staging mounts.
   To revoke use stop_standing with lease equal to digest(policy) signed
   by the owner as above. Also disarm the profile for maintenance. Keep
   all stop and claim rows. Revocation cannot recall accepted writes.

### Dashboard adapter

Use the authenticated existing private MCP transport. Do not use the
nine-item migration batch reviewer to issue new-production permissions.
No new approval endpoint exists. The protected backend needs a dedicated
producer adapter and trusted D1 reservation and census issuers.

1. Use media_begin, private chunk transfer and media_finish on the selected
   profile. Only local seals recorded strictly after policy start qualify.
   Preview through preview_fresh after the lease start second. Verify
   returned job_id equals digest(plan) including default fields.
2. Create the same v1 lease as above with jobs equal to [job_id], limit 1,
   start no earlier than policy start and before preview creation, end
   within seven days of start and within policy end. Use a horizon no greater
   than the policy. Require an exact UTC slot more than one hour ahead
   within both bounds. The production signer signs the lease under role
   production-lease/ followed immediately by digest(policy). For all roles
   use the existing prefix, NUL and canonical object bytes. Do not send
   the policy or trust roots over MCP.
3. Reserve durably then collect complete independent evidence. Claim and
   census use the unchanged roles and fields above with lease equal to
   digest(lease), not digest(policy). Call execute_standing once with the
   same proof envelope including signatures.lease for the production
   signature. Inspect job_status on uncertainty. Never issue a replacement
   claim after an ambiguous outcome. Processing pending is not publication.

The tests exercise the private MCP handler and synthetic provider. Real
producer admission, signer provisioning, dashboard adapter, full census,
transfer timing and provider behavior need separate qualification.
