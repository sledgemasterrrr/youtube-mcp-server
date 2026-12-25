# Existing video schedule only

Source candidate. Disabled by default. No file upload, provenance assertion, snippet edit, deletion, cancellation or immediate release. The owner chooses one exact private, processed, never-public production video. An existing schedule must be positively identified. Missing publishAt alone cannot prove unscheduled history. Hold on any uncertainty.

## Broker controls

Use the isolated native broker, original management-only grant, protected enrollment.json, same channel and candidate database, private mTLS and independent bearer as in ADOPTION.md. Require the enrolled passkey and independently confirmed stale If-Match qualification. No new scopes. Leave YT_NATIVE_FIXTURE and YT_NATIVE_EXECUTE unset. Setting YT_NATIVE_STATUS_CHANNEL to the exact profile channel replaces the tool catalog with native_status_schedule alone. Leave YT_NATIVE_STATUS_EXECUTE unset for review. Only one-existing-status permits submission after dashboard qualification.

Only the independent trusted operator may supply /native/status.json under the existing read-only root-owned pin rules. Exact fields:

- purpose native-status-schedule-v1, channel, video, issued (Unix seconds, 15 minutes maximum), client_sha256, queue_key and conditional_qualified true.
- production and never_public true after independent verification. For an unscheduled draft require unscheduled true and from null. For rescheduling require unscheduled false and from equal to current publishAt. Both from when present and target use whole-second UTC Z, distinct and over one hour ahead.
- disclosure_etag matching the live revision and disclosure as in ADOPTION.md, An unchecked answer cannot support preserve. Only an explicit proposed boolean under mode set and source owner_decision may establish an answer through the exact owner-approved status change. Never infer it from a manifest or API omission. No content hash or file path.

## Dashboard handoff

Use the same authenticated broker transport and exact channel and video on every action. No additional input fields on preview. The preview returns the following plan fields plus decision, expires (Unix seconds, up to 30 seconds) and publicKey.

    {purpose,channel,video,etag,current,prior,from,target,disclosure,body}

Decision is the existing standing.digest of exactly those plan fields. Current is the owned snippet, prior the actual status. Body is exactly {id,status} with privacyStatus private, publishAt target and unchanged license, embeddable, publicStatsViewable and selfDeclaredMadeForKids. For preserve, omit containsSyntheticMedia. For set, add containsSyntheticMedia equal to disclosure.value, display the proposed answer as a change before signing and require its exact write echo. The owned read may omit that field. Contradictory evidence or missing required echo leaves the claim held. Validate and show the current video, existing time or verified absence, evidence, disclosure, target and automatic public release to the owner. Use the existing passkey response as owner.

Before signing, independently verify authoritative slot occupancy, current revision and all competing manual, native, fresh and external scheduler records. Require an explicit verified hold for a competing legacy draft bound by organization, destination, post ID and revision. Unknown or disputed evidence blocks signing. Atomically reserve the exact channel, video and UTC slot across all paths, retaining that evidence with the decision. The broker cannot see external scheduler changes. Do not arm until these dashboard safeguards exist.

Submit once with decision, owner and reservation {claim,signature}. Claim is exactly {id:decision,decision,checked,state:"native_status_exclusive_clear_v1"} with checked integer Unix seconds after challenge issuance, less than 30 seconds old. Use the existing queue Ed25519 key and standing signature convention with role native-status-reservation. A legacy reservation is invalid.

The local fence consumes the challenge atomically with the video and slot claim. It shares the adoption uniqueness constraints with SQL NULL media and stores a separate status receipt. This version admits one operation per video and slot, including uncertain attempts. Do not reset the fence. A receipt query takes decision and returns the historical verified {channel,video,target,decision,state:"verified",etag} only after successful owned readback. After lost replies query receipt only. Missing receipt, provider rejection, or drift requires independent reconciliation. Never retry or create another upload.
