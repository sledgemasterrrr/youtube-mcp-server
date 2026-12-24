# Combined qualification only

Base 84f274b8b3755e1e793a026ce058df6f5bbae103. Inputs 7d9acb6fc0c5b5bf71fc173aca297aaecc94d6f3, c4a68399d5798fa0a88afabfb73b688bcc3590dd, 657b708ddfbf737851848a4d30a024e5e7204839. Reuse source blobs except the common server catalog, dispatch, imports and mutation annotations. Do not merge the individual drafts on top.

All three additions default off. Keep manual approval. Require independent owner enrollment, protected signers, current complete census, durable reservations and replay/revocation qualification before standing execution. Existing native draft review requires independent provenance and a trusted management capability issuer. It never schedules. The management mutation remains mock only. Intake requires a dedicated isolated host mount, independent profile storage and authorization. See STANDING_POLICY.md, ADOPTION.md and INTAKE.md. Never enable on shared existing media directories.

## Transfer budget

Estimates only. With 32 KiB raw per sequential block, 273,000,000 bytes needs 8,332 blocks plus begin and finish. 273 MiB needs 8,738 calls total. Base64 adds roughly one third before JSON. At 100 ms per round trip the decimal example spends about 14 minutes on round trips alone. If each call uses one incoming Worker request, that is 8.334% of the Workers Free 100,000 daily request allowance before other usage, initialization, retries and polling. Free CPU allowance is 10 ms per invocation (Cloudflare Workers platform pricing). Actual account plan, private routing limits and headroom are unverified. Do not infer zero cost or start transfers without checking them.

Prefer the existing private host-side staging handoff for large files where available. Verify the digest and promote completed bytes without replacing existing content. This still needs an authorized producer on the private network. No automatic bulk relay is assumed. Keep the authenticated private transport, 64 KiB global request ceiling and no public ports. Benchmark with synthetic data before rollout. No new storage or billing changes.
