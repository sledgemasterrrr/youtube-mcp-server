# Scheduled insert candidate — disabled by default

Only for a new, reviewed production MP4. Never use for test cards or to change an existing video. No new grant or API project. Requires the existing stage profile with youtube.upload and youtube.readonly. No automatic rollout, public endpoint, scheduler or remote approval method.

## Integration contract

After independent review and rollout, pin the approved image by digest. For one container only, set YT_FRESH_CHANNEL exactly equal to its configured channel ID and retain stage mode. An empty or different value disables both tools. Disabling the flag cannot cancel an accepted schedule.

1. Use the existing authenticated private service. Verify profile_status and verify_channel against the selected active account. Only accept a new operator-reviewed production asset from read-only staging named release-<lowercase SHA-256>.mp4. No thumbnail in this flow. Hash alone cannot classify test content. The trusted operator must inspect the actual video and reject test content.
2. Before review and again before submission reconcile native Studio, existing schedulers, local jobs, duplicate content and release slots. Stop on any unknown or conflict. The publisher fences same-profile attempted bytes across both upload paths and fresh timestamps. It cannot see other queues or independent profiles. The dashboard must fence these separately before integration.
3. Call preview_fresh with channel, sha256, publish_at (UTC seconds with Z, over an hour ahead), intent NEW_PRODUCTION_PUBLIC_RELEASE and upload (standard Upload metadata with explicit audience and synthetic disclosure). Compare every returned plan field and exact job digest. The immutable plan specifies private until automatic public release, subscriber notifications disabled.
4. Require explicit owner authorization for the exact plan. The trusted local approve CLI requires SCHEDULE PUBLIC followed by a space and the full job ID. Approval expires after 15 minutes and cannot be renewed for the same job. No browser-supplied approval or consent via MCP. A future trusted local operator UI could invoke the same approval logic with independently authenticated human confirmation and no exposed approval API. This PR does not supply that UI.
5. Recheck identity and reserve a durable dashboard attempt before calling execute_fresh once with job_id, channel, publish_at and confirm equal to SCHEDULE PUBLIC. Never expose generic tool selection. Hold on error, disconnect, timeout or unknown outcome. Read job_status and reconcile Studio, never retry, rename or reset claims.
6. scheduled_processing_unverified means the schedule is confirmed but processing is pending. scheduled_processed means processed at readback. Neither proves eventual publication. Compare video_status with Studio. Synthetic disclosure is verified from the write echo only, never inferred from videos.list.

The publisher rechecks approval and one-hour lead before starting and sending each chunk. A final request can succeed remotely after local timeout. Processing cannot be verified before scheduling. A check_studio result may already be scheduled and the upload grant cannot unschedule it. Keep deadlines generous, monitor Studio and use private staging instead if prior processing review or guaranteed cancellation is required.

[Insert](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert) · [Video status](https://developers.google.com/youtube/data/reference/rest/v3/videos#status.publishAt)

## Readback and recovery

Verify the owned video's title, description, category and ordered tag list exactly. Missing fields, including omitted empty tags, leave the attempt at check_studio. No normalization or second insert. A mismatch may already be live or scheduled. This upload-only grant cannot unschedule it. Check native Studio immediately and let the owner decide any intervention there. Never test with a live card. See [human approval design](OWNER_VERIFICATION.md) for a future alternative to terminal confirmation.
