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

## Separate attended live command (disabled by default)

No live validation has occurred. Only a trusted host owner can attest the fixture. The host administrator controls mounts and terminals. This cannot protect against a malicious administrator. Stop if an agent or an untrusted operator controls the decision surface. No automated answers, pasted scripts, recorded console, dashboard approval, remote bearer or shared host.

1. After separate authorization use the isolated consent procedure above. Confirm that the candidate belongs to the selected channel and has no stage mounts. Keep the original candidate ledger permanently. Never clone or reset a candidate to retry.
2. The owner independently verifies in Studio one purpose-made, never-published, processed, private, unscheduled video titled exactly `PRIVATE QUALIFICATION FIXTURE` with embedding enabled. Check disclosure and all queues. Exclude protected test clips and any existing content. Freeze edits. No upload is part of this command.
3. On trusted storage outside the candidate, the owner supplies a single-link root-owned 0444 JSON file in a private directory. Its only keys are `purpose` (exactly `studio-disposable-never-public-unqueued-unscheduled-disable-embedding-v1`), `channel` and `video` (exact IDs), `client_sha256` (lowercase SHA-256 of the independently verified desktop client ID without newline), `disclosure` (Studio boolean) and `issued` (integer Unix seconds now). It expires in five minutes. Keep it private. No agent may issue it. The attestation supplies evidence when the list API omits disclosure or scheduling data.
4. Use the reviewed local consent image ID with no ports or server. The operator may prepare this invocation. Only the owner controls the interactive session.

```sh
docker run -it --read-only --cap-drop ALL --security-opt no-new-privileges --log-driver none \
  --mount "type=bind,src=$CANDIDATE_SLOT,dst=/candidate" \
  --mount "type=bind,src=$OWNER_FILE,dst=/fixture.json,readonly" \
  -e YT_CHANNEL_ID="$EXPECTED_CHANNEL_ID" -e YT_PRIVATE_QUALIFICATION=one-disposable-edit \
  --entrypoint /opt/runtime/bin/python "$REVIEWED_IMAGE_ID" -I -B -m youtube_mcp.qualify_private --qualify-private
```

5. Review the printed channel, ID, disclosure, private status, before and after values, ETag, snapshot and deadline. Only embedding may change. The human enters the exact video ID and fixed phrase within two minutes. The command verifies ownership and snapshot again, commits a singleton held decision and attempts one status-only conditional PUT. It requires disclosure in the echo and independent owned readback. A missing explicit refresh scope, missing evidence or changed metadata blocks verification. Inspect Studio and the candidate database table `private_qualification` privately after any interruption. Never retry a held or verified attempt. Success cannot prove rejection of a stale If-Match condition. Production queue editing remains blocked pending separate conditional-conflict qualification.
