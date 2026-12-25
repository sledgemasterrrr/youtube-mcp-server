# Local commissioning of an existing silent card

This separate one-shot CLI has no listener, MCP registration, browser route or
signing key. The existing broker continues to require its own passkey flow.
Only a trusted independent operator may authorize this check. Never give an
agent or the broker access to the operator private key or let the caller
supply the trust root. If no independent operator is enrolled, stop.

## Prerequisites

* Confirm the exact disposable card and history independently. It must be
  silent, three seconds long, never public, unqueued, processed, private,
  unscheduled and embeddable. Confirm disclosure No in Studio. A missing API
  field alone does not establish this. Never rename or repurpose production
  media. The exact full title must match `Private silent test pattern [A-Z]`.
* Use the original isolated candidate state, binding, management grant and
  lock. Verify the state lineage and that the broker is idle and disarmed.
  Never initialize another database or roll back a claim. Any existing
  stale_probe table, other operation tables or unfamiliar schema blocks this
  command, even if empty. Keep the protected enrollment disabled and
  conditional_qualified false. Do not mount stage state or MCP tokens.
* Prepare a separate protected directory with the original enrollment.json
  and the five-minute fixture.json defined in FIXTURE_PROBE.md, with exact
  title and disclosure false. All evidence files must be root-owned 0444,
  single-link regular files under a protected host ancestor, mounted read-only.
  Independently pin commissioner.json with exactly channel, video, title,
  client_sha256 (each matching fixture.json), never_public, unqueued, silent,
  disposable (all true) and operator_key (dedicated Ed25519 public key as
  lowercase hex, independently verified and distinct from the queue key).
  Never substitute a service or dashboard credential.

## Operator procedure

Use the reviewed immutable image digest and an existing restricted egress
network. Run only after separate authorization. The host operator supplies
the variables and keeps review output private. Run this local shell function
with review first. No ports or Docker socket are mounted.

```sh
commission_fixture() {
  docker run --rm --pull never --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:10001 \
    --network "${EGRESS_NETWORK:?}" \
    --mount "type=bind,src=${CANDIDATE:?}/state,dst=/candidate/state" \
    --mount "type=bind,src=$CANDIDATE/secrets,dst=/candidate/secrets,readonly" \
    --mount "type=bind,src=$CANDIDATE/media,dst=/candidate/media,readonly" \
    --mount "type=bind,src=${EVIDENCE:?},dst=/native,readonly" \
    -e YT_CHANNEL_ID="${CHANNEL:?}" -e YT_NATIVE_MANAGEMENT_CHANNEL="$CHANNEL" \
    -e YT_COMMISSION_FIXTURE="${VIDEO:?}" --entrypoint /opt/runtime/bin/python \
    "${IMAGE_BY_DIGEST:?}" -IB -m youtube_mcp.commission_fixture "$1"
}
commission_fixture --review
```

Review checks Google identity and the owned resource and consumes read quota.
It may refresh the grant. It sends no video update. The operator verifies
the exact request, expiry, ETag mismatch and fixture pin against independent
evidence, checks the enrollment and commissioner canonical SHA-256 digests,
then verifies decision equals the SHA-256 of canonical review bytes. Use
jobs.canonical (sorted compact ASCII JSON) throughout.

The operator signs UTF-8 `publisher/standing/v1/operator-fixture-conflict-v1`
followed by one NUL byte and canonical JSON containing only decision (the
64-character lowercase hex digest). Install commission-once.json in the
protected directory with exactly decision and signature (hex). Do not
automate signature issuance or accept a caller-selected key.

Within the original five minutes invoke `commission_fixture --probe` once.
The command verifies the exact decision again, commits held in the shared
ledger and sends one status-only conditional PUT. A provider ignoring the
condition could disable embedding and explicitly set disclosure false on
this card. There is no schedule, public transition, delete or automatic
rollback. Only HTTP 412 and unchanged owned readback can yield
rejected_unchanged. Inspect the ledger after any interruption and never
retry an uncertain request. This demonstrates rejection only and never
enables a production operation.
