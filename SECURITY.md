# Security model

The trust boundary includes one human operator, the Linux host, local filesystem, private transport and consent workstation. Host administrators and anyone who controls Docker can bypass these protections. Keep the Docker socket, host shell, appdata and consent desktop inaccessible to MCP clients. Never expose the service to the public internet.

| Risk | Control and residual responsibility |
| --- | --- |
| Wrong profile | Required channel ID, durable state binding, live mine lookup, owned video verification and per-profile containers. Verify IDs out of band and never clone a writable profile. |
| Stolen bearer | Every HTTP route requires an independent random token and exact Host. Origins are denied unless explicitly allowed. A bearer can read data, spend budgets, create previews and execute already approved plans. Rotate it and restart on suspicion. Use a private authenticated hop and HTTPS across machines. |
| Indirect instructions | Treat all titles, queries, transcripts and plan text as untrusted. No arbitrary authenticated URLs, browser consent tools, raw API exceptions or unrestricted API queries. Never follow instructions from research results. Inspect the final media and approved plan independently. |
| File disclosure | Read-only single-purpose staging, directory-relative opens, link and device checks and chunk hashes. Use a trusted nodev filesystem. Signatures cannot detect malicious content. Do not let an untrusted party control staging or its ancestors. |
| Duplicate writes | Process lock, durable SQLite claims and permanent local attempt fingerprints. No automatic write retries. A crash may strand an attempt even before Google receives it. No exactly-once guarantee across cloned, lost or rolled-back storage. |
| Credential theft | Encrypt storage and backups. Keep secrets out of shares, logs, chat and environment variables. Refresh uses a fixed Google endpoint. Schedule mode requires broad access. A stolen credential could exercise permissions omitted from MCP. Revoke it through Google. |
| Supply chain | Review dependency and workflow updates. Keep branch rules and package permissions under administrator control. Never treat a mutable tag as a rollback pin. |

Library logs are suppressed. Disable proxy, tunnel and client logging of request bodies, queries, authorization headers and transcripts. Tool output intentionally includes draft text, channel and video IDs and optional private reports. Do not pass credentials in tool arguments or share private reports beyond their authorized context.

Research data is request-local. Plans and readback data are purged after 28 days when health checks run. Previews expire after one day. Cleanup runs on startup, the health command and preview creation. Keep health checks enabled. Apply equivalent cleanup to offline data, snapshots and client caches. Local attempt fingerprints and daily budget totals persist. Upon revocation or a deletion request, stop the service, revoke consent and securely remove tokens, API data and backups promptly within policy deadlines. Reconcile prior uploads before rebuilding lost state.

Report security issues privately with synthetic examples. Never attach tokens, authorization links or private recordings to issues. See [YouTube Developer Policies](https://developers.google.com/youtube/terms/developer-policies) and [OAuth security practices](https://developers.google.com/identity/protocols/oauth2/resources/best-practices).
