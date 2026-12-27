# Obsidian protected-main note sync

Goal: all vault changes flow through a PR with a successful up-to-date verify check, without breaking dictation or replacing the outbox.

- [x] Add test for pending proposal, retry, and acknowledgement only after merge.
- [x] Add regression coverage for a subsequent voice turn while CI is pending.
- [x] Implement the opt-in GitSync PR mode: push to sync/zateya, keep queued records until main contains the proposal, preserve merge ancestry.
- [x] Configure production to use PR mode; no new API credentials in the gateway.
- [ ] Run gateway CI and code review, merge only when all checks pass.
- [ ] First deploy the trusted Obsidian workflow that opens and merges the exact checked branch SHA, then deploy this gateway. Verify a real or disposable note batch, then enforce strict main protection including admins.
- [ ] Verify Pages main workflow deployment and that pending/failed notes are not lost. No direct push fallback or bypass after protection.
