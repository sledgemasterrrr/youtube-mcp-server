# Private dashboard census

Opt in on one authenticated stage profile by setting YT_CENSUS_CHANNEL to
its exact bound channel. The bearer then has access to media fingerprints,
including historic attempts. Keep these responses server-side. No change to
the normal channel_sync limit, analytics consent or Google scopes. Do not
poll. This tool is for an independent inventory issuer before a reservation
is accepted for release.

## Wire

Allowlist channel_census on the existing private MCP client. Call with
{channel} first, then {channel, cursor} using the preceding nextCursor unmodified
and the same service instance. The first call performs the scan. Allow up to
30 seconds and bound every response to 131072 bytes. Continuations read only
the local ledger and in-memory snapshot. No title, filename, job ID, raw plan,
provider page token or credential is returned.

* channel is the exact profile. scan is opaque. page starts at zero and
  increments by one. checked is the Unix second at scan start, not completion.
  Keep this time when signing evidence.
* videos contains {id, privacy, processing, schedule}. The schedule uses the
  existing channel_sync format with state scheduled, checkedAt and publishAt
  in UTC milliseconds, or state unknown and checkedAt. Missing publishAt
  never proves absence of a schedule. Reconcile unresolved private records.
* receipts contains {action, state, video, media, slot} for all retained
  non-preview jobs. Video IDs, SHA-256 hex and UTC target slots may be null.
  Approved jobs reserve intent. check_studio is a hold even with no video ID.
* attempts contains {kind, fingerprint, state, media, slot}. Fingerprint is
  SHA-256 hex of the full UTF-8 local attempts key. Upload attempts include
  media SHA-256. Fresh-slot attempts include slot. Schedule attempts conceal
  the stage job identifier. Retained state is joined locally. A durable key
  surviving detail expiry has state historical_unknown and remains a fence.
  Never infer success or no prior write from an absent receipt.
* nextCursor is a single-use opaque string or null. Require the same channel,
  scan and checked throughout, all pages in order, and final nextCursor null,
  complete true and reasons empty. Intermediate complete is always false.
  Each page carries at most 50 rows per array. Discard the entire run on
  timeout, tool error, missing page, changed ledger, expired cursor or restart.
  Only one start per process per 30 seconds. The original checked time must
  still be fresh at the irreversible boundary.

## Limits and interpretation

At most ten uploads playlist pages of 50 and 1000 rows each for attempts
and receipts. Reasons include playlist_incomplete, local_limit, missing_attempt,
missing_video and provider_unverified. No new provider data is stored on disk.
At most 43 quota-accounted reads per scan including owned identity, a first-page
consistency check on multipage inventories and batches of 50 unique videos
including recent receipts absent from the playlist. The ordinary daily quota
guard still applies. Do not start during an active upload.

Complete describes traversal of the API-visible uploads and this profile's
retained ledger only. YouTube does not give a transactional snapshot. A complete
scan can contain holds, unknown statuses and previously attempted media.
It cannot prove production provenance or the absence of another copy by
content hash. Independently combine all profiles, native management claims,
dashboard reservations, historical pre-claim holds and external scheduler
evidence. Hold on unknowns, missing coverage or conflict. Never sign a clear
census merely because the final page says complete.
