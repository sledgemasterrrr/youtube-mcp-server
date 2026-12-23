# Maintain a bound profile over SSH

Use a pinned, reviewed checkout on the Docker host. Build once from its root with `docker build --target consent -t local/yt-consent:rotation .`. Do not build from the appdata directory. This helper is separate from the running server. It requires the existing Desktop client in the protected secrets mount, a bound analytics-enabled stage or schedule profile and the exact channel ID from Studio. No new upload or schedule runs during maintenance.

## Choose one operation

- **renew** requests a fresh grant for the current exact scopes. Use this for Testing expiry. The initial `deploy/consent.sh` remains initial-only.
- **upgrade** replaces stage access with schedule access. Get explicit owner consent first. The owner must authorize adding `https://www.googleapis.com/auth/youtube.force-ssl` in Google Auth Platform → Data Access for the same Desktop client project. This scope permits broad management including deletion at Google. The publisher exposes no deletion tool. Schedule mode requests this scope instead of youtube.upload, plus youtube.readonly and yt-analytics.readonly. Do not change the OAuth audience or request revenue access. A stage-only client or dashboard will refuse schedule mode until separately adapted.
- **restore** verifies a named backup using a fresh Google token exchange and a live channel read. It saves the displaced grant separately before switching back. A revoked or expired backup cannot be restored. No operation revokes a Google grant.

## One slot at a time

First confirm no approved or unresolved attempts and pause automated updaters for this profile. Use a private local filesystem with trusted parents, no exported shares, and no other writers to these mounts. Keep the old Compose configuration and image digest. Never edit a channel ID, move the DB or clear attempts. The examples use slot a. Substitute the same slot everywhere for b or c. Keep real values off shared screens.

On the server, stop just the target with `docker stop -t 300 private-youtube-a`. In a Mac terminal create the private forward, substituting the trusted SSH destination. Keep host key checks enabled.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:/tmp/yt-consent-a/pipe/callback.sock root@YOUR_SERVER
```

In a second authenticated server terminal, from the pinned checkout, use a unique lowercase backup label. Record the label privately. Default to renewal. Only substitute upgrade after the owner has explicitly accepted the broader scope.

```sh
read -r -p 'Verified channel ID: ' CHANNEL
LABEL="grant-$(date -u +%Y%m%d%H%M%S)"
printf 'Rollback label %s\n' "$LABEL"
bash deploy/rotate.sh a "$CHANNEL" renew "$LABEL"
```

Open the printed URL privately on that Mac and choose only the intended channel. The loopback PKCE flow has a three-minute deadline. Do not share URLs or codes. The helper checks the local DB binding and exact grant, verifies a disposable profile against Google, exercises refresh and verifies the identity again. Only then does it save a separate owner-only backup and atomically replace oauth.json. The DB, media, client and bearer are unchanged. Close the forward after completion.

Keep the runtime stopped until the success message identifies the required mode. From the existing Compose project set only YT_A_MODE to the reported mode in the protected configuration and keep YT_A_ANALYTICS=1. Preserve the network, mounts and immutable image. Run `docker compose up -d --no-deps --pull never profile-a`, then `docker compose ps profile-a`. Confirm the exact channel through authenticated verify_channel and mode through profile_status before enabling traffic. Container health alone does not verify Google access.

For recovery, stop the same profile. From the pinned checkout use `bash deploy/rotate.sh a "$CHANNEL" restore "$LABEL"` with the original backup label. No browser forward is needed. The protected sibling directory grant-a-LABEL contains the old grant and, after restoration, before-restore.json. Never mount that directory in the runtime. On any uncertainty keep the profile stopped and inspect identity and grant status locally before further action. Do not blindly repeat or copy stale tokens. New consent can invalidate an old Google token regardless of local backups.

## Verify a schedule separately

Keep the existing scheduler responsible until an owner-approved pilot. Select an original private upload approved for eventual public release, never a diagnostic clip. Confirm private visibility, completed processing, verified ownership and no other scheduled copy. Use dry_run_schedule and preview_schedule as described in the [operator workflow](../README.md#approve-a-private-upload-then-schedule-it). Confirm the UTC instant, title and exact job locally. Only a separate local approval followed by execute_approved may set publishAt. The readback must show private with that future instant. Check Studio independently and check eventual publication. On timeout or check_studio never retry. Reconcile the specific item first.

External Testing refresh tokens for these scopes normally expire after seven days. Account restrictions can still prevent release. Review [token expiry](https://developers.google.com/identity/protocols/oauth2#expiration), [videos.update](https://developers.google.com/youtube/v3/docs/videos/update) and the [November 2026 policy change](https://developers.google.com/youtube/data/revision_history) before retiring an existing workflow.
