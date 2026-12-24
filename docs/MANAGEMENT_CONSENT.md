# Isolated management consent candidate

Preparation only. No live run until separate owner approval. Google youtube.force-ssl includes deletion authority. No publisher deletion tool, management runtime or route is added. The existing three-argument invocation remains stage-only.

1. Review the pinned checkout and patch. Build only the consent target locally with `docker build --target consent -t local/yt-consent:management .`. Do not replace the stage image. Preserve the existing grants, ledger and bearers. Confirm the owner accepts the expanded Google permission and possible per-client token limits. Separate local files cannot guarantee Google will retain unrelated grants.
2. Prepare a new root-owned 0700 parent on trusted local storage, outside all three profiles, without bind aliases or writable ancestors. Use the original root-owned 0600 single-link Desktop JSON input, never a stage OAuth file. All three existing containers must have canonical bind mounts for state, secrets and media. The helper checks those paths and the selected configured channel. It mounts only a newly created slot below the candidate parent plus the callback directory. No stage shutdown is needed.
3. With owner authorization, for one slot at a time run the following over trusted SSH from a private terminal. Set the remote variables first or substitute their nonsecret values. The SSH forward for slot a is `-L 127.0.0.1:8765:/tmp/yt-consent-a/pipe/callback.sock` with ExitOnForwardFailure=yes. Match the socket letter to the slot.

   `bash deploy/consent.sh "$SLOT" "$EXPECTED_CHANNEL_ID" "$DESKTOP_JSON" --management-only-force-ssl "$CANDIDATE_PARENT"`

   Open the helper URL privately on the SSH client, select the exact channel and review the grant. Never share the URL, callback, tokens or files. Only an explicit matching scope response and verified Google identity install the candidate. Missing scope evidence fails closed.
4. Keep the candidate offline. Do not point a running publisher at it or copy its grant into stage. Verify the original stage identity independently before proceeding. If anything fails, stop and retain the isolated directory for private review. No retries against existing directories. Rollback means leaving the candidate disconnected and retaining the working configuration. Do not revoke shared Google access or restore an old ledger.

## Management admission checkpoint

This local change assumes PR 13 plus PR 12. It stores newly provisioned grants under management-grant.json. Regular publisher startup rejects that marker. Never rename the file, mount a stage directory, run a candidate in the regular publisher, or attach any previously provisioned candidate using the older oauth.json layout. A schedule-mode publisher includes upload capabilities. There is no live management service in this patch.

The unregistered preflight requires explicit opt-in, a separate management layout and one pinned synthetic private resource. Only an in-memory HTTP transport can reach the two fixed HTTPS read requests. It checks configured scopes, channel, ID, ETag, processing and the preserved metadata digest. It reads no grant bytes. It cannot establish Google consent, owner authorization, a verified disposable source or absence of a scheduled release. Even matching evidence returns blocked. The PR 11 fixture ledger accepts locally inserted decisions, only models production provenance and has no private qualification action. PR 13 cannot use a provisioned candidate with that ledger.

Before real admission require all of the following.

1. An independently authenticated candidate-only grant loader and protected deployment binding to the expected client, channel and isolated state. Verify actual scope evidence, token identity and owned readback. Never accept a profile path or bearer as owner proof.
2. An independently enrolled human verifier and a separate private-only qualification purpose. Bind a short-lived single-use decision to the candidate, one owner-designated disposable never-published video, strong ETag, baseline disclosure, exact before and after status, nonce and expiry. Require independent evidence it is unscheduled. A missing publishAt alone is insufficient. No existing queue item, public transition or future release.
3. Verify that proof and consume it atomically with a durable claim under the profile lock before any mutation. Keep the fixture issuer out of production. A fixed conditional videos.update with private status only must reject redirects, missing preservation evidence and stale versions. Reconcile the write echo and an independent owned readback. Hold all conflicts and ambiguous outcomes without retry. Never allow upload or delete endpoints.
