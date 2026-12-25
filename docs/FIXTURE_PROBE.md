# One-time negative conditional check

This opt-in broker mode sends a deliberately nonmatching strong If-Match
on videos.update (status only). It tests rejection, not acceptance of a
current ETag. There is no schedule, upload, deletion or automated rollback.
An ignored condition could disable embedding and explicitly set the reviewed
disclosure on the disposable video. Never use a production draft.

1. Obtain independent owner confirmation of a purpose-made private, processed,
   never-public, unscheduled and unqueued disposable fixture titled exactly
   PRIVATE QUALIFICATION FIXTURE or a previously verified silent publisher test card. Verify its disclosure in Studio. Do not
   infer it from a missing field. Use only the existing isolated management
   candidate and protected enrollment with passkey, enabled false and
   conditional_qualified false. Preserve its ledger.
2. Add root-owned mode 0444 fixture.json under the protected read-only
   /native mount. Its exact keys are purpose (disposable-private-if-match-v1),
   channel, video, client_sha256 (same pin as enrollment), disclosure (explicit
   owner-confirmed boolean), issued (current Unix seconds, valid five minutes).
   For a preexisting card add title to fixture.json with the exact original
   title. One permitted form is the case-sensitive regex full match
   `Private silent test pattern [A-Z]`. The other must start with PRIVATE TEST - followed by one space, zero to
   three short alphanumeric label words and publisher verification (initial
   P may be uppercase). Each label word is at most 16 characters. No suffix.
   Omitting title requires PRIVATE QUALIFICATION FIXTURE. The title must
   match exactly at preview, submission and readback. Check the card itself
   and its history independently before pinning. Never relabel a real draft.
   Set YT_NATIVE_FIXTURE to only that video ID in the broker service environment.
   Leave YT_NATIVE_EXECUTE unset. Use the reviewed immutable candidate digest.
   After confirming idle state, use the separate project and an operator-owned
   override with that environment variable.

       docker compose -f deploy/native.compose.yaml -f "$OVERRIDE" --profile native-review config --quiet
       docker compose -f deploy/native.compose.yaml -f "$OVERRIDE" --profile native-review up -d --no-deps native-broker

3. Use the private native_schedule tool with action fixture_preview and the
   exact channel and video. Show plan, possible private change, decision and
   expires. Require owner confirmation via the NATIVE_PASSKEY.md browser
   ceremony. Submit action fixture_probe with channel, video, decision and
   owner assertion within 30 seconds. No reservation or public release action
   is accepted. The fixture pin and isolated ledger replace queue admission
   only for this dedicated negative probe.
4. Require state rejected_unchanged, http_status 412 and the exact decision,
   video and channel. The broker compares a new owned read with the full
   preimage. Only this receipt plus the matching stale_probe ledger row
   demonstrates rejection. A lost response, mismatch, timeout or ignored
   condition requires manual reconciliation. Never repeat or reset the row.
   Remove the override from the Compose invocation after idle verification
   and recreate the broker with execution still off. No qualification flag
   is automatically changed.

## Independent stage evidence

Use the ADOPTION.md native-preview capability export and a trusted host relay
for the 30-second receipt. A separate trusted reconciler must join fresh owned
reads with durable dashboard claims, previous attempts, native and external
scheduler inventories and independently attested upload history. Install
native-inventory.json atomically only on complete coverage. Filename and
length cannot prove provenance. A read-only bind at the verified original
basename can preserve a content-addressed host file without changing bytes.

If containsSyntheticMedia is absent the disclosure is unknown. The broker
cannot establish false from omission, even after an explicit false update.
A separate owner-authorized private disclosure edit would need a current
conditional write, explicit matching update response and independent owned
readback before a new release review. An omitted value leaves release blocked.
This probe never attempts that edit on production media.
