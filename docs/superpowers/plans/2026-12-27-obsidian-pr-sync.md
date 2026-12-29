# Obsidian protected-main note sync

Goal: all vault changes flow through a PR with a successful up-to-date verify check, without breaking dictation or replacing the outbox.

- [x] Add test for pending proposal, retry, and acknowledgement only after merge.
- [x] Add regression coverage for a subsequent voice turn while CI is pending.
- [x] Implement the opt-in GitSync PR mode: push to sync/zateya, keep queued records until main contains the proposal, preserve merge ancestry.
- [x] Configure production to use PR mode; no new API credentials in the gateway.
- [ ] Run gateway CI and code review, merge only when all checks pass.
- [ ] After owner approval, pause the direct writer without discarding the outbox. Enforce and verify strict main protection including admins. Land the trusted Obsidian workflow, validate it with a synthetic batch, then deploy this gateway.
- [ ] Verify Pages main workflow deployment and that pending/failed notes are not lost. No direct push fallback or bypass after protection.

## Joint review follow-up (2026-12-28)

- Bind Git path selection to literal outbox paths. Reject unexpected local history before sending a proposal and keep pending tasks recoverable. Exercise both cases against a local bare remote.
- Inspect convergence after a missed workflow event, a failed push and a Pages dispatch failure. Verify the trusted consumer independently using synthetic notes.
- Pause the old direct writer, preserve its persistent outbox, enable and read back strict main protection, then activate the checked receiver and exercise it before switching the gateway. Obtain owner approval before any merge, canary or production change.
