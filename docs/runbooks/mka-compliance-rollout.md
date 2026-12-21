# MKA compliance + identity attributes: rollout to ilm-dev

Branch `feature/mka-compliance-integration` = attributes API (hidden identity attributes, login hook, admin/me API) +
native compliance analytics API + compliance UI. Design record: `docs/superpowers/specs/2026-10-04-mka-*.md`.
Role/access setup for viewers: `docs/runbooks/mka-compliance-roles.md`.

## What ships
- API: `/api/v1/mka/attributes/*`, `/api/v1/mka/compliance/*`; login hook in `services/auth/session.py`.
- Tables, no ALTER of upstream tables. NEW in this branch (6): `mka_user_attributes`, `mka_user_attributes_audit`,
  `mka_roster_override`, `mka_compliance_cycle`, `mka_compliance_cycle_course`, `mka_compliance_expected`.
  `mka_user_profile` (Majlis/mobile/AMC ID/tanzeem) is NOT new: it is already live on dev and holds members' data.
- Web: `/orgs/<slug>/dash/compliance`, course tab `compliance`, nav items (hooks H1-H3).

## Schema: how the tables get created (verified locally)
Alembic now runs automatically at container start: `docker/start.sh` calls `apps/api/scripts/mka-migrate.sh`
(`src/services/mka/schema_migrate.py`) before the API boots. The API itself still only creates missing tables via
`SQLModel.metadata.create_all` (`core/events/database.py::_bootstrap_schema`), which never adds columns; Alembic is what
adds them. So after the first deploy of this branch the 6 new tables above exist, with the indexes/constraints declared
on the models, and the start-up migrate step advances `alembic_version` to head (an unstamped DB is stamped at
`mka_20261008_course_audience` first, see DEPLOYMENT.md). Check `GET /api/v1/mka/health/schema` (`ok` and `alembic_at_head`
true); on failure grep the service log for `MKA_MIGRATE_FAILED` / `MKA_SCHEMA_DRIFT`.

The three migrations (`mka_20261004_user_profile` -> `mka_20261004_user_attributes` -> `mka_20261004_compliance`,
single head, parent `b1c2d3e4f5a6`) are idempotent (every create is guarded by an inspector check). Verified on a
DB built by `create_all`: `alembic stamp b1c2d3e4f5a6 && alembic upgrade head` runs all three as no-ops and ends at
`mka_20261004_compliance (head)`; a second `upgrade head` is a no-op. Conclusion: the start-up migrate step is a safe
no-op for these tables and keeps `alembic_version` matching the code. If ilm-dev `alembic current` is neither `b1c2d3e4f5a6` nor `mka_20261004_user_profile` (the profile migration is already live on dev), stop and check
`alembic heads` before upgrading.

## Env vars
| Var | Where | Value |
|---|---|---|
| `MKA_COMPLIANCE_TZ` | API | optional; default `America/New_York`. Decides the deadline-day boundary for "overdue". |
| `MKA_GOOGLE_ONLY_DOMAINS` | API | UNCHANGED. Also feeds the identity proof (see risks). Do not edit as part of this rollout. |
| `MKA_IDENTITY_SYNC_ENABLED` | API | optional; default `false`. `true` allows per-sign-in role and group sync and `sync-identity --apply` writes (step 7). |
| `MKA_IDENTITY_SYNC_ORG_IDS` | API | comma-separated org ids the sync may write to; required, empty = no writes anywhere. ilm-dev: `1`. |
| `NEXT_PUBLIC_MKA_COMPLIANCE_MOCK` | web build | MUST be unset / not `1`. (The mock is also hard-disabled when `NODE_ENV=production`, and `/examples/mka-compliance-preview*` 404s.) |
| `NEXT_PUBLIC_MKA_COMPLIANCE_REMIND` | web build | leave unset (the "Remind" placeholder stays hidden pending a product decision). |

## Order of steps
1. Back up the DB (or take a snapshot).
2. Deploy the API image of this branch. On startup `create_all` creates the 6 new tables. Check the API log for errors.
3. Confirm the start-up migrate step ran: log has `MKA_MIGRATE_OK`, and `/api/v1/mka/health/schema` returns `ok: true`. (Manual fallback: `cd /app/api && uv run alembic upgrade heads`; set `MKA_SKIP_MIGRATIONS=1` to disable the automatic step.)
4. Deploy the web image (build with the env above).
5. Backfill attributes for existing Google users (idempotent, safe to repeat; it can only reuse proof recorded by a
   Google login, never create it): `cd apps/api && python -m src.services.mka.backfill --dry-run`, then without `--dry-run`.
6. Create an org API token with the **Full Access** permission preset (reads work with Read-only, writes need Full Access; the UI cannot grant users/organizations rights, so the fork maps reads to courses+assignments read and writes to all Full Access update rights; `push-cycle`, `push-roster`, `apply` and `assign-authors` need Full Access) and import the cycle and roster with the
   provisioner: `POST /api/v1/mka/compliance/cycles` then `POST /api/v1/mka/compliance/expected/import?org_slug=<slug>`
   (re-import is idempotent; `dry_run: true` first). Give viewers access per the roles runbook.
7. Roles and groups (after `push-roster`; needs the identity sync API deployed): `cd custom/compliance/apps/provisioner`, then
   `bun run lh identity-status`, `bun run lh sync-identity` (dry run, review the counts), `bun run lh sync-identity --apply --confirm-staging`.
   Set `MKA_IDENTITY_SYNC_ENABLED=true` and `MKA_IDENTITY_SYNC_ORG_IDS=<org id>` on the API only when you want sign-in sync. Runbook: `custom/compliance/docs/runbooks/roles-and-groups.md`.

## Pre-go-live checklist
- Verify ONE real @atfalusa.org Google sign-in carries `hd=atfalusa.org` (or whether atfalusa.org is a secondary domain
  of the mkausa.org Workspace, in which case Google reports `hd=mkausa.org`). Until then Atfal officeholders appear
  unrecognized / not signed in.

## Post-deploy checks
- `GET /api/v1/mka/compliance/scope?org_id=<id>` as an org admin -> `scope: all`, the cycle and its courses; as a plain
  learner -> `scope: none` and no Compliance nav item.
- Overview totals: `expected` equals the imported roster size; `not_signed_in` is high until people sign in with Google
  (an account counts only when its CURRENT email was proven by a Google login).
- A course author sees only their course (other course = 404); CSV download works and is capped.
- No request to `/mka/compliance/*` returns 5xx in the API log; `Cache-Control: private, no-store` on responses.
- Sign in with Google as a test officeholder, then the admin attributes list shows the derived row.

## After an identity-rules version bump
Bumping the rules version marks stored ATTRIBUTES for refresh (the fail-closed reader reports them unrecognized, and
attribute-based compliance scope `all` is withheld until refreshed) but does NOT change who is matched in compliance or
their progress (proof depends on the mailbox only). Run `python -m src.services.mka.backfill` (or the admin recompute)
after any rules bump so attributes are refreshed.

Rules 2026.2 (Muqami): `muqami@mkausa.org` now parses as the matched national Mohtamim Muqami (also region/Majlis
"Muqami", department `muqami`, no department course) instead of partial/needs_review. After deploying a rules bump an
admin MUST run the recompute (or users re-login): attribute reads fail closed (`unrecognized`, scope `all` withheld)
for any row stored under an older `rules_version` until it is refreshed. Existing compliance matches and attestations are
unaffected. Re-import the roster so the new national `muqami@` row (+1 national, 28 total national rows) exists.

## Rollback
- Web: redeploy the previous web image (hooks are inert without it).
- API: redeploy the previous image. The new tables are unused by old code and harmless; leave them. The login hook
  is fail-open, so the previous image is not affected by the extra rows.
- Data removal (only if requested), export first. **WARNING: never run `alembic downgrade b1c2d3e4f5a6`** - it also
  runs `mka_20261004_user_profile.downgrade()`, which drops `mka_user_profile` and DELETES every member's Majlis, mobile,
  AMC ID and tanzeem. To remove only what this branch adds use `alembic downgrade mka_20261004_user_profile` (chain:
  `b1c2d3e4f5a6` -> `mka_20261004_user_profile` -> `mka_20261004_user_attributes` -> `mka_20261004_compliance`); it drops
  the 6 new tables (imported cycles, rosters, derived attributes and audit rows). Clearing just a roster:
  `DELETE /mka/compliance/cycles/{id}/expected`.

## Known risks to keep in mind
- Identity proof for Google-only domains: a Google-signup account on a domain in `MKA_GOOGLE_ONLY_DOMAINS` is treated
  as proven for ANY address of that domain on recompute, even if its email was later changed by a non-self-service
  route (admin edit/DB). Self-service changes within a Google-only domain are blocked by `block_email_change`. Not
  reachable by normal users; revisit if admins edit emails of officeholders.
- An admin attribute override does not make an account "matched" for compliance (override is not proof of the mailbox).

## Token hygiene
- Writes (`push-*`, `apply`, `assign-authors`, `reconcile --apply`) need a token created with the **Full Access** preset; narrower Custom tokens (e.g. course editing only) are refused because writes change the identity roster.
- A Read-only-preset token can still read learner lists (names, emails, answers): treat every token as a secret, store it only in the keychain / a secret manager.
- Use a SEPARATE Read-only token for any reminder or reporting workflow (Make.com, n8n); never reuse the Full Access token there.
- Rotate tokens on staff changes.

Rules 2026.3 (New York Metro): `newyorkmetro.region@mkausa.org` is the New York Metro Regional Qaid mailbox (product owner, 2026-10-05), via the explicit `regional_mailbox_aliases` entry (add `east.region` etc. there as one line each when confirmed); `qaid.newyorkmetro@mkausa.org` stays recognised too. The earlier `newyorkmetro-region` "unconfirmed slug" was an error and is removed. Because the version changed, stored attribute rows read as unrecognized until the user's next Google login or an admin recompute (`python -m src.services.mka.backfill`). Mailbox proof and attestations are unaffected. The provisioner roster still emits `qaid.newyorkmetro@mkausa.org` for this Qaid (roster-email question still open with the product owner).

Rules 2026.6 (Zaeem): `zaeem.{majlis}.{halqa}@mkausa.org` is a halqa leader (Zaeem), a local officeholder of that Majlis with no department (general course only; groups `Majlis: <name>`, `Region: <region>`, `Local Amila`). The halqa segment (`[a-z0-9-]+`) is ignored for scope. **After deploying, run `python -m src.services.mka.backfill` (or the admin recompute) at once**: the version changed, so every stored 2026.5 attribute row reads as stale/unrecognized until recomputed. Zaeem mailboxes become office accounts, so personal-claim/link flows are refused for them. Load the Zaeem rows into `mka_compliance_expected` (cycle 2026-27) before the office-provision dry run.
