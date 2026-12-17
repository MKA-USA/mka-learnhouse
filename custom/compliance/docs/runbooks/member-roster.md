# MKA member roster (Salesforce Khuddam import)

Audience: the person running the provisioner. Design: `docs/superpowers/specs/2026-12-16-mka-member-roster-design.md`. Cadence: monthly, plus right after Nov 1 (Atfal to Khuddam) and Jan 1 (to Ansar).

## Before the first prod import
- MKA has approved storing member names and emails (including minors aged 15 to 17) in Ilm. Record who approved it and when. Prod is blocked until then. Dev is a refreshed prod copy, so the same privacy rules apply there.
- `MKA_MEMBER_CLAIM_SECRET` is set on **dev and prod** (claim links return 503 without it).
- The org API token has the **Full Access** preset (the import needs org-update rights; Read-only gets a 403).

## Steps
1. **Export from Salesforce.** The Salesforce team follows https://claude.ai/artifact/8uLmTTRNPwKx8kVvQf6Kex . Save the CSV in the local, git-ignored data folder. Never commit it or paste it into chat or tickets.
2. **Dry-run on dev** (writes nothing; the default):
   ```
   cd custom/compliance/apps/provisioner
   bun run lh members-import <file.csv>
   ```
   Add `--partial` for a delta file (nobody is deactivated). Without `--partial` the file is treated as a full export and absent members are marked inactive; inactive rows are purged after 2 years (the report shows the count).
3. **Compare counts by majlis** in the report with the Tajneed totals in the Reporting Center (52 majalis). Rejects show line numbers and reasons only. An unknown majlis rejects the row (the import never guesses): fix the export or add an alias in `MAJLIS_ALIASES`, then dry-run again. Do not apply until the counts match or each gap is explained.
4. **Apply on dev:** `bun run lh members-import <file.csv> --apply --confirm-staging`.
5. **Review automatch and pending claims.** The report lists auto-links; pending claims are in the Qaid queue (`GET /mka/members`). Spot-check a few linked profiles (majlis, AMC ID).
   **Provisional links** (decided 2026-12-16): an AMC ID typed at sign-up or in the profile gate whose last name matches links the member **provisionally** at once (course access works immediately) and queues a "Linked, unconfirmed" item for the Qaid, who confirms or rejects it. With no decision it becomes a hard link after 30 days. A last-name mismatch links nothing and waits for the Qaid; a member provisionally held by someone else queues a contested claim (approving it swaps the holder). Reports count provisional links as claimed and show an "unconfirmed" number. Rejecting unlinks the account from the roster row (its own course progress stays on the account).
   **Roster-email proof** (decided 2026-12-17: same email and member ID, then the account is verified): an account that types an AMC ID is linked according to its email. (a) Verified account email equal to the roster email: confirmed link at once, no Qaid step; a provisional holder is displaced (audit `provisional_displaced`). (b) Verified, last name matches, roster email differs: provisional link, and ONE email goes to the roster address ("An Ilm account was linked to your MKA membership", "Yes, this is me" / "This wasn't me", 30 days, at most one per member per 24 hours, no AMC ID or account email in it). The owner confirming makes it a hard link; rejecting removes the link, blocks that account from claiming the member again and shows the member as "flagged" in the majlis digest. (c) Unverified account: a pending `email_unverified` claim, no link; it is re-evaluated when the user verifies and saves their profile again. (d) No roster email: provisional link, the Qaid confirms. A member held provisionally by someone else gets a `contested_provisional` claim from any other verified account (whatever its last name): the queue marks the row "Disputed", the Qaid's Confirm returns 409 until the dispute is decided, the 30-day auto-confirm skips it, contests do not expire while the member is provisional, and a contest older than 14 days is called out in the digest. An unlink, a Qaid reject or an owner reject sticks (no self re-claim); an admin link still works. The import automatch applies rule (a) to provisional members whose roster email matches another verified account. The ownership email needs `MKA_MEMBER_CLAIM_SECRET` and the normal mail settings; with `MKA_AUTOMATION_TEST_RECIPIENT` set it goes to that address instead (subject prefixed `[TEST -> ...]`). Shared family inboxes are accepted.
   Majlis Qaideen also get the weekly "N membership claims waiting for you" line (only that line), linking to `/orgs/<slug>/dash/compliance/members`.
6. **Pilot with 2 Qaideen:** each mints a claim link for a member, a member redeems it, the Qaid approves a mismatch from the queue, and the member report shows the result.
7. **Prod** (only after the approval above and a recent Coolify DB backup): dry-run first with `bun run lh:prod members-import <file.csv> --confirm-prod ilm.mkausa.org`, compare counts again, then re-run with `--apply --confirm-prod ilm.mkausa.org --write`.
8. **Delete the CSV** from the machine once the import is confirmed. Nothing in the repo or in `out/` holds member data.

## Account deletion
Roster rows are not erased. Members are members for life; a deleted account only unlinks. (Account anonymize runs the full unlink; a superadmin hard delete only drops the link via the foreign key.)

## Troubleshooting
- HTTP 403: the token lacks Full Access, or you are not an org admin.
- HTTP 413 / 422: file over 10 MB, or the headers do not match `MEMBER_CSV_COLUMNS` (real Salesforce headers are still open question 1 in the spec).
- The CLI never prints the CSV, contact ids, names or emails; only counts, majlis totals and reject reasons.
