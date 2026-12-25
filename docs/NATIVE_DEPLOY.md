# Private review broker

Use deploy/native.compose.yaml as a separate Compose project for one prequalified
management candidate. The profile is opt-in and the execute setting is absent.
Never mount publisher state or reuse an upload token. Keep the existing stage
containers running unchanged. Do not start another broker with the same network alias.

1. Verify the reviewed build revision and pre-load its immutable image. Set
   NATIVE_REPOSITORY, NATIVE_DIGEST (hex only), NATIVE_CHANNEL, NATIVE_NETWORK
   (existing trusted isolated bridge) and NATIVE_ROOT (absolute private sibling
   directory outside all stage roots). Inspect resolved mounts before startup.
2. Under that root use separate real directories. Give UID/GID 10001 private
   0700 state, secrets, media and broker directories. Use the existing candidate
   consent helper and exact channel check with separate owner consent for
   youtube.force-ssl, which also permits deletion. Keep management-grant.json,
   publisher.lock and publisher.sqlite in state, desktop.json in secrets,
   and a distinct 64-character random lowercase hex mcp.token in broker.
   These files must be single-link 0600 owned by UID 10001. Never print them.
   Keep native root-owned and traversable by the service under a private host
   ancestor. Its enrollment.json and owner.json must be root-owned 0444 on
   the read-only mount. Follow ADOPTION.md for the independent pins and proofs.
3. Run docker compose -f deploy/native.compose.yaml --profile native-review config --quiet
   before separately authorized startup. Use the same prefix with up -d.
   Health verifies transport and local file checks only. Require an authenticated
   tools/list containing only native_schedule, then an exact preview.
   The existing private mTLS proxy must enforce a dedicated client identity,
   verified origin TLS and a separate private binding, forwarding only POST /mcp
   to native-broker:8000 with that exact Host and the unique broker bearer.
   No public ingress, logs of headers or bodies, or retries. If the bridge has
   untrusted peers, do not attach. Enrollment, owner review and queue reservation
   remain independent. Never enable execution before conditional qualification.
4. To pause, block new proxy admissions and reconcile any outstanding decision
   before stopping the broker. Preserve state including uncertain claims. Use
   only an independently verified compatible prior digest, never restore an old
   ledger or repeat an ambiguous update.

## Optional stage reader for the dashboard

Only on the separate stage service with intake already enabled, setting
YT_SEALED_READ_CHANNEL to that channel authorizes the private bearer to read
sealed assets. Keep it unset unless this additional access is approved. Permit
only GET /private/media-sealed on the trusted private binding, without query,
Origin, compression, caching, redirects or retries. Pass X-Media-Channel,
X-Media-Length (whole bytes up to 128 MiB), X-Media-Sha256 (lowercase hex) and
X-Media-Offset (canonical decimal, aligned to 4194304). The server verifies
the complete sealed digest on each read. Expect 200 application/octet-stream,
those four echoed headers, exact Content-Length and X-Media-Checksum (range
SHA-256 hex). Verify all fields and reassemble in order, including a short
last block. A full 128 MiB read takes 32 requests and up to 4 GiB of local
hash input plus block verification. Keep the bearer server-side.
