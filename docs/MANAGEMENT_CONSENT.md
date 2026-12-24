# Isolated management consent candidate

Preparation only. No live run until separate owner approval. Google youtube.force-ssl includes deletion authority. No publisher deletion tool, management runtime or route is added. The existing three-argument invocation remains stage-only.

1. Review the pinned checkout and patch. Build only the consent target locally with `docker build --target consent -t local/yt-consent:management .`. Do not replace the stage image. Preserve the existing grants, ledger and bearers. Confirm the owner accepts the expanded Google permission and possible per-client token limits. Separate local files cannot guarantee Google will retain unrelated grants.
2. Prepare a new root-owned 0700 parent on trusted local storage, outside all three profiles, without bind aliases or writable ancestors. Use the original root-owned 0600 single-link Desktop JSON input, never a stage OAuth file. All three existing containers must have canonical bind mounts for state, secrets and media. The helper checks those paths and the selected configured channel. It mounts only a newly created slot below the candidate parent plus the callback directory. No stage shutdown is needed.
3. With owner authorization, for one slot at a time run the following over trusted SSH from a private terminal. Set the remote variables first or substitute their nonsecret values. The SSH forward for slot a is `-L 127.0.0.1:8765:/tmp/yt-consent-a/pipe/callback.sock` with ExitOnForwardFailure=yes. Match the socket letter to the slot.

   `bash deploy/consent.sh "$SLOT" "$EXPECTED_CHANNEL_ID" "$DESKTOP_JSON" --management-only-force-ssl "$CANDIDATE_PARENT"`

   Open the helper URL privately on the SSH client, select the exact channel and review the grant. Never share the URL, callback, tokens or files. Only an explicit matching scope response and verified Google identity install the candidate. Missing scope evidence fails closed.
4. Keep the candidate offline. Do not point a running publisher at it or copy its grant into stage. Verify the original stage identity independently before proceeding. If anything fails, stop and retain the isolated directory for private review. No retries against existing directories. Rollback means leaving the candidate disconnected and retaining the working configuration. Do not revoke shared Google access or restore an old ledger.
