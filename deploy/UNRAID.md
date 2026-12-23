# Unraid operator guide

Run one container per channel. Choose either Compose or the Docker Manager template. Use Linux x86-64 and a local pool filesystem supporting SQLite locks and fsync. Do not put state on SMB, NFS or a share moved while the service runs. One channel must have exactly one active state directory. Never share bearer files or Google grants across profiles.

## 1. Prepare private storage

Choose a private absolute appdata directory outside the checkout. Use separate a, b and c directories, never publicly shared. Run the following on the host as an administrator after setting `YT_ROOT`. Use fresh paths. These examples assume UID and GID 10001 are available.

```sh
: "${YT_ROOT:?Set a private absolute appdata path}"
umask 077
for slot in a b c
do
  for kind in state secrets media
  do
    install -d -m 0700 -o 10001 -g 10001 "$YT_ROOT/$slot/$kind"
  done
  file="$YT_ROOT/$slot/secrets/mcp.token"
  (set -C; openssl rand -hex 32 > "$file") || exit 1
  chown 10001:10001 "$file"
  chmod 0600 "$file"
done
```

Only `state` is writable in the container. It holds `publisher.sqlite`, lock and OAuth state. Mount `secrets` and `media` read-only. Restrict host access to UID 10001 and the operator. Keep OAuth files outside the repository. Finish and validate exports elsewhere, copy into a temporary name on the staging filesystem and atomically rename into place. Make files readable by 10001. Never stage secrets, hardlinks or symlinks.

## 2. Start offline

Use an existing verified GHCR digest from the Actions summary or build from the exact reviewed checkout. This example builds and tests locally before starting. It requires Docker Compose v2.

```sh
docker build --pull -t local/youtube-publisher:reviewed .
sh deploy/smoke.sh local/youtube-publisher:reviewed
export YT_IMAGE=local/youtube-publisher:reviewed
export YT_ROOT
export YT_A_ID=UCaaaaaaaaaaaaaaaaaaaaaa
export YT_B_ID=UCbbbbbbbbbbbbbbbbbbbbbb
export YT_C_ID=UCcccccccccccccccccccccc
docker compose config --quiet
docker compose up -d
docker compose ps
```

Use dummy IDs only with disposable offline state. Before creating persistent state, replace each ID with the correct 24-character channel ID obtained independently from Studio. The database binds on first startup, including offline. Never relabel an existing database. Keep a private mode-0600 Compose env file outside the checkout and supply it with `docker compose --env-file "$PROFILE_ENV" ...`. Use `YT_A_MODE`, `YT_B_MODE`, `YT_C_MODE` and corresponding `YT_A_ANALYTICS`, `YT_B_ANALYTICS`, `YT_C_ANALYTICS` (0 or 1). Recreate the affected instance when variables change.

For native Unraid, copy [the template](unraid.xml) to the Docker Manager user templates directory as `my-private-youtube-a.xml`. Create a dedicated user-defined bridge named `yt-a` first. In Docker → Add Container select the template and map the three directories. Check the image tag or digest and the extra parameters. Repeat with distinct names, bridges, host paths, IDs and allowed HTTP hosts. Confirm the resulting command has one restart policy, no privileged or host networking, no socket, no published ports, a read-only root and the listed restrictions. Use Unraid Autostart after verification. [Unraid container management](https://docs.unraid.net/unraid-os/using-unraid-to/run-docker-containers/managing-and-customizing-containers/) · [Docker networking](https://docs.docker.com/engine/network/port-publishing/) · [Compose services](https://docs.docker.com/reference/compose-file/services/)

## 3. Grant only the required Google scopes

Use a dedicated Cloud project with YouTube Data API v3 and optionally YouTube Analytics API v2. Create an OAuth Desktop client. Configure the audience and consent screen for your use case. The Reporting API, API keys, service accounts, partner and monetary scopes are unnecessary. Obtain a separate grant for each intended YouTube or Brand Account. A valid Google account alone does not identify the channel.

| Mode | Data API scopes | Behavior |
| --- | --- | --- |
| offline | None | Local drafts and dry run only |
| read | youtube.readonly | Read-only research and checks |
| stage | youtube.readonly and youtube.upload | Private upload including optional thumbnail |
| schedule | youtube.force-ssl | Staging and approval-gated status updates |

Analytics adds `yt-analytics.readonly` and requires `youtube.readonly` in every connected mode. [Google's update method](https://developers.google.com/youtube/data/reference/rest/v3/videos/update) does not accept upload-only consent. The separate scheduling grant **also permits destructive management actions at Google**. The service has no deletion tools. Decide whether to grant it. Use stage mode and schedule manually in Studio to avoid that grant.

On a trusted Linux desktop with a browser, use a fresh directory outside the checkout, the same source version and `uv sync --locked --extra provision`. Set `PROFILE` to the private absolute desktop folder for one channel. Set `YT_CHANNEL_ID` to the intended real ID privately. Use your downloaded Desktop client JSON as `$CLIENT_FILE`. Never post the file, tokens, callback or browser URL.

```sh
umask 077
export YT_STATE="$PROFILE/state" YT_MEDIA="$PROFILE/media" YT_SECRETS="$PROFILE/secrets"
mkdir -m 0700 -p "$YT_STATE" "$YT_MEDIA" "$YT_SECRETS"
install -m 0600 "$CLIENT_FILE" "$YT_SECRETS/desktop.json"
export YT_CHANNEL_ID YT_MODE=stage YT_ANALYTICS=1
.venv/bin/youtube-studio-mcp provision
```

Only after explicit approval for the broader grant, configure the scope in Google, set `YT_MODE=schedule` and provision with `--allow-scheduling-scope`. The local browser flow uses PKCE and loopback. Select the correct identity. The command verifies `channels.list(mine=true)` before saving. It refuses unexpected grants. If necessary, review old grants in Google before retrying. Do not authorize from a remote MCP request.

Stop the target container. Securely transfer only `secrets/desktop.json` and `state/oauth.json` to the matching directories via an encrypted channel. Set both to 0600 and 10001:10001. Preserve the existing database and bearer. Do not transfer the desktop SQLite database. Match the mode, channel and Analytics settings exactly. Start, check health, then call `verify_channel` before using other tools. Repeat independently for b and c. A mode, client or scope change requires new consent. Refresh is automatic with atomic replacement. On revocation, stop, review and provision again.

External apps in **Testing** normally receive a seven-day refresh grant for these scopes. For ongoing personal use, first review the consent screen, audience, data use and any Google verification requirements. An authorized owner must deliberately choose an appropriate production status and obtain fresh grants. The code never changes project status. Consent, OAuth verification, API compliance and a channel's upload, thumbnail and release eligibility are separate. Do not assume public release is available. [Google token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [Analytics authorization](https://developers.google.com/youtube/analytics/reference/reports/query)

## 4. Connect privately

* For a trusted local subprocess on Linux, set the same profile variables and use `youtube-studio-mcp stdio`. This pipe inherits operating-system access. Use a dedicated account and do not duplicate running profiles.
* HTTP uses stateless Streamable HTTP at `/mcp`. The direct CLI binds loopback by default. Docker uses `--container` inside a dedicated bridge. Only a trusted per-profile gateway should join that bridge. Route to `http://profile-a:8000/mcp` and set the upstream Host to `profile-a:8000` for a. Use separate gateways or separately authorized routes and credentials. Protect all cross-host traffic with private HTTPS. Disable request logging and redirects. Never publish a plain HTTP port on the LAN or internet.
* Set a random bearer independently on every request, including `GET /health`. Each file is exactly 64 lowercase hex characters plus optional final newline. Restart after rotation. The default rejects any Origin header. If needed, set `YT_HTTP_ORIGIN` to one exact trusted HTTPS origin. `YT_HTTP_HOST` adds one exact Host including any port. Do not blindly forward arbitrary Host or Origin headers.
* In a [Codex MCP configuration](https://developers.openai.com/codex/mcp/), point a server at your authenticated private HTTPS gateway and reference its bearer through `bearer_token_env_var`. Keep values in a local secret manager. For supported ChatGPT clients use a [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) with a trusted local target. The tunnel handles reachability. The backend still requires authorization. When a client cannot forward the bearer, use an independently authenticated gateway that verifies the caller and injects the correct secret on the private hop. Never offer an anonymous forwarding route. This service does not implement a public OAuth provider. Confirm product support and workspace policies before relying on a native app connection.

The service limits HTTP bodies to 64 KiB. Increase client request timeouts for hashing and large uploads. If a client disconnects, inspect the job and Studio before acting. A liveness check tests configuration, state and authenticated HTTP reachability. It never contacts Google.

## Quotas

Google documents daily project defaults of 100 search calls, 100 uploads and 10,000 general units. The local defaults per profile are 30 searches, 30 uploads and 3,000 general units. Adjust `YT_SEARCHES`, `YT_UPLOADS` and `YT_UNITS` inside each container to fit actual combined limits and other clients. These counters reserve before calls, including failures, and reset at Pacific midnight. List reads cost one, thumbnail and status writes cost 50 each. Search and insert each use one of their separate calls. Analytics has separate limits. The Cloud console is authoritative. Other clients, provisioning and project rate limits can still block a request. [Official costs](https://developers.google.com/youtube/data/determine_quota_cost)

## Recovery and updates

* Protect main in GitHub Settings → Rules with a required pull request and the `checks` status. Block force pushes and branch deletion. Allow Actions to publish to the intended GHCR package. On a protected main push or manual Publisher run on protected main, the release job requires successful checks, rebuilds from the trusted checkout, smokes the exact image offline, checks current branch identity and pushes unique revision and version tags. It verifies the digest and updates `stable` in a serialized job. On an unprotected branch the release is skipped. No registry image is implied by a passing PR. The workflow attaches a runtime dependency SBOM and records the rollback digest in the summary. [GitHub image publishing](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images)
* Use `ghcr.io/sledgemasterrrr/youtube-mcp-server:stable` only after verifying the first successful release. For a private package configure a read-only pull credential through the host credential store. Record the old digest before each update. Prefer digest pins where unattended changes are unsuitable. In Unraid enable update checks and use a maintenance window for the individual container. No updater or host automation is installed. Avoid unrestricted auto-updaters with access to the Docker socket.
* Pause approvals and client traffic. Check for in-flight work and wait until it settles. Stop the instance cleanly. Back up the complete matching appdata directory, including the database and any journal, on encrypted storage. Read migration notes. For Compose, pull and recreate one profile at a time with `docker compose pull profile-a` then `docker compose up -d --no-deps profile-a`. Verify health, identity, a dry run and existing job state before resuming. Unraid Docker Manager users can update the matching container with the same mounts and safeguards.
* To roll back, set `YT_IMAGE` or the template repository to the recorded `ghcr.io/sledgemasterrrr/youtube-mcp-server@sha256:…` and recreate using the current compatible state. Never roll the ledger back over new writes. If schemas differ, stop and reconcile the latest state and every outstanding attempt against Studio before restoring a compatible snapshot. Version 0.4.0 is the first schema. There is no automatic import from upstream.
* Resumable transport sends verified chunks. The service does not retry an uncertain upload or resume a lost session. A durable claim blocks repeat media even after the plan expires. If interrupted, inspect Studio by channel, ID, title and time. Complete missing thumbnail or scheduling steps manually after checking what succeeded. Never bypass a claim with changed bytes or a new profile. Live schedules remain at YouTube when the service stops.
