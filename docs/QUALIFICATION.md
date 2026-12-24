# Operator handoff for a single profile

## Existing scheduled inserts

Use the [fresh upload procedure](FRESH_UPLOAD.md) only for a new, owner-reviewed production video. It already ships in the stage publisher. No management consent is needed. Check the running digest and revision against a successful protected-main release. A draft branch is not a release image.

1. With separate rollout approval, an authorized operator opens the existing Unraid Compose project. Record the current digest and configuration privately. Pause ingress and approvals, check for active jobs and uncertain receipts, and back up the stopped profile including its current ledger. Stop on any ambiguity.
2. For just the selected service keep stage mode, grants, directories, networks, restricted hosts and bearer unchanged. Pin the verified image digest and set YT_FRESH_CHANNEL to exactly its existing YT_CHANNEL_ID. Recreate only that service. Verify health, digest, profile_status, verify_channel and tool listing through the existing authenticated path. Do not call execute_fresh for qualification.
3. Return the feature to disabled by removing the opt-in variable and recreating the idle service. If necessary restore the previous compatible digest with the current ledger. Disabling cannot cancel a schedule already accepted by YouTube.

An operator can perform setup through authorized host access. A production submission still requires the independent local human review described in the fresh upload procedure. Automation must never type that approval. A browser-only human approval interface is not implemented.

## Separate management candidate

After explicit consent for the deletion-capable scope, the operator follows [the helper procedure](MANAGEMENT_CONSENT.md) with the reviewed consent build only. Do not redeploy the stage publisher to provision a candidate. Use one slot, the separately checked Studio channel ID and a new private candidate parent outside all publisher mounts.

The operator must have an authenticated SSH session **from the browser machine** with the specified loopback forward. Unraid's web terminal alone cannot provide the browser machine's localhost callback. The operator can establish this session and run the helper, leaving account selection and consent to the owner in a private browser. Keep URLs and codes out of chat, recordings and logs. If that session is unavailable, stop. Never expose the callback over public DNS or a LAN port. Leave the candidate disconnected and recheck the original stage identity. No stage file is replaced.

## Qualification boundary

The offline harness exercises exactly one processed private fixture titled PRIVATE QUALIFICATION FIXTURE. Embedding changes from enabled to disabled. The fixed phrase and exact video ID are entered locally. The decision binds the channel, ETag, current and target metadata digests, privacy and disclosure. A two-minute single-use decision is consumed before the conditional mock request. Any ambiguous result remains held. Tests use empty credential placeholders. Neither this terminal decision nor its database can authorize real HTTP.

A live test is blocked. Before enabling one, independently verify a dedicated disposable video is unscheduled in Studio, obtain explicit approval of that ID and edit, and implement a verified candidate-only grant loader, trusted local approval entry point and separate live ledger. Require proof of disclosure and conditional update support, a private write echo and independent owned readback. An absent publishAt alone is insufficient. Never reuse an existing queue item or previously protected test clip. No public release, upload, deletion or automatic retry is part of this test.
