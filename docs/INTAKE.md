# Private media intake

Disabled unless stage mode and YT_INTAKE_CHANNEL exactly matches the channel ID. No Google calls, publication, approval or remote cleanup. Use only the existing restricted private MCP connection with authenticated channel-specific dashboard requests. Keep bearer and ticket out of browser storage and logs. Local stdio is a trusted process boundary. No new ports. No live rollout in this draft.

Requires separate owner-approved host setup. Mount the same dedicated profile staging directory as the existing read-only media root and as /intake writable. This gives the process write access through the alias. Use an isolated empty directory owned by the process with mode 0700, no shared writers, hard links supported and a local filesystem quota. Never alias a library, another profile, state or secrets. Preserve existing staged media and outstanding jobs. Do not switch roots until reconciled.

Dashboard backend sends channel, sha256 (lowercase hex of complete MP4) and length (bytes) on every call. Never accept user paths or URLs.

1. media_begin returns receiving, ticket and next offset. Repeat after interruption using the same fields. If already sealed, verify the returned channel, digest and length.
2. media_chunk adds ticket, offset, data (standard base64 of 32768 bytes except the final remainder), checksum (lowercase hex SHA-256 of decoded block). Send sequentially. Exact repeated blocks are accepted. Follow the returned offset. No parallel sends. Preserve the 64 KiB request limit.
3. media_finish adds ticket. Only sealed with matching fields and release-<sha256>.mp4 is usable by a separate preview. MP4 header validation is not a codec or safety scan. Do not automatically schedule.

Maximum 2 GiB per file and 8 GiB or 128 lifetime reservations per profile, including abandoned files. No automatic eviction. Partial disk writes, crash during hard-link sealing, mismatched hashes or unknown results require inspection if begin cannot resume. Never overwrite, rename or retry with a new digest to bypass a hold. Many small requests can incur provider costs. Check existing free allowance and bound dashboard throughput before enabling.