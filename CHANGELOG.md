# Changelog

## 0.4.0

### Added
- Channel-bound HTTP and stdio service, separate desktop consent, scoped access modes, private upload previews, manual approvals, scheduling verification and persistent attempt history.
- Read-only YouTube research and Analytics, text-only editorial scoring and metadata drafts.
- Three-profile Compose example, Unraid template, offline tests, CI, runtime SBOM and protected-main GHCR promotion.

### Changed
- This fork requires Linux and Python 3.12. The runtime image supports x86-64. The explicit tool registry replaces the upstream suite. Remove old client entries and configure individual channels with fresh grants.
- Metadata is set on private staging. Arbitrary edits, deletion, playlists, comments, authenticated report downloads, transcripts, scraping and remote OAuth initiation are unavailable.

### Fixed
- Separate search and upload budgets, Pacific rollover, explicit audience and altered media choices, status preservation and private readback.
- Fail closed on channel mismatch, changed media, altered packaging or uncertain writes. Protect staging and credential paths and sanitize remote errors.

### Upgrade and rollback
- Create new appdata. No upstream tokens or databases are imported. Preserve the current attempt ledger across restarts. Follow the [operator guide](deploy/UNRAID.md#recovery-and-updates).
- Limitations include manual recovery of ambiguous requests, one active process per channel, no cross-profile budget coordination, no guarantee of public eligibility and no built-in public OAuth gateway. Release publication requires a protected main branch.
