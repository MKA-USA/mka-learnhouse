# Office account provisioning

Owner decision 2026-12-19: Ilm mirrors Google Workspace for OFFICE mailboxes. Once the national office has loaded the Reporting
Center roster (`mka_compliance_expected`), every office mailbox gets an Ilm account up front, already in its managed groups
(`course:<uuid>` and identity-sync groups) and enrolled in its required cycle courses, without waiting for the holder's first sign-in.

Code: `apps/api/src/services/mka/office_provision.py`. Endpoint: `POST /api/v1/mka/compliance/cycles/{cycle_id}/office-accounts/provision`.

## What it does

* Reads the distinct emails of the cycle's expected roster. Per email:
  * not on a `MKA_GOOGLE_ONLY_DOMAINS` domain -> skipped (`not_google_only`);
  * a user with that address already exists -> `exists` (org member) or `exists_not_member`; never changed, never auto-added;
  * otherwise a user is created directly (NOT through `create_user`): `signup_method = mka_office_provision`, password `""`,
    `email_verified = false`, org role "User". **No email of any kind is sent, no `USER_SIGNED_UP` analytics or webhook.**
* The account represents the OFFICE, not the person: `first_name` = role title, `last_name` = Majlis, else region, else "National".
  `person_name` from the roster is never copied.
* Then, per created user: attribute refresh (through the proof rule below), managed-group sync, and auto-enrolment (the same
  entry points a login uses, so `MKA_IDENTITY_SYNC_*`, `MKA_COURSE_AUDIENCE_ENABLED` and `MKA_AUTOENROLL_ENABLED` apply as usual).
* The member limit is checked for the WHOLE batch first; if it would be exceeded nothing is created (409 with counts).
* Idempotent: a second run creates nothing. One failing user is reported (masked email, error class) and does not stop the rest.
  Commits every 50 users. One audit row per real run (`mka_automation_event`, `event = office_provision`: actor, cycle, counts, no emails).

## Why it is safe (the trust argument)

Production sets `MKA_GOOGLE_ONLY_DOMAINS=mkausa.org`. For those addresses password login, magic link, password reset, signup
and every non-Google session are blocked; only a Google login whose `hd` claim equals the domain gets in. So such an account
can only be entered by the Workspace owner of that mailbox. This includes org API tokens: `POST /admin/{org_slug}/...token` and the
embed-session mint refuse Google-only addresses (fork edit in `services/admin/admin.py`, logged in `upstream-modifications.md`);
general-membership users on other domains (username + password) are unaffected. That is the ONLY reason it may carry officeholder attributes
before its first login.

`refresh_attributes` therefore accepts `signup_method = mka_office_provision` as proof ONLY when (a) the address is Google-only
and (b) it is on the expected roster (any cycle) of an org the user belongs to. The proof is SYNTHETIC until the first Google login:
the row carries the derived flag `provisioned_unverified`, and every read (`is_address_proven`, `is_stale`) re-checks that the address is
still Google-only. Remove the domain from `MKA_GOOGLE_ONLY_DOMAINS` and never-entered office accounts lose their officeholder scope
at once (managed groups and roles are removed at that user's next identity sync). After the first Google login the `hd`-verified proof replaces it, as for any Google signup. It writes exactly what the Google-only rule writes
(`verified_hd`, `email_seen`). No other signup method gains proof. The service refuses the whole run (409) when
`MKA_GOOGLE_ONLY_DOMAINS` is empty, and skips any address outside it.

On the first Google login `signWithGoogle` matches the existing row by lower-cased email: same user id, attributes and groups kept,
`email_verified` becomes true, `signup_method` is not overwritten.

## Running it

1. Enable the endpoint: `MKA_OFFICE_PROVISION_ENABLED=true` (default off: the route 404s). Org ADMIN session only (no API token, no maintainer).
   The caller must be an org ADMIN member (backoffice staff without membership are refused).
2. Dry run first (the default; writes nothing): `{"dry_run": true}`. Check `candidates`, `would_create`, `would_repair`, `skipped`, `member_limit`. Before applying, `not_office_mailbox` and `not_google_only` must be 0 or explained.
   Try `{"dry_run": false, "limit": 5}` on a handful before the full run.
3. Apply IN BATCHES (one request must stay under the proxy timeout, about 100 s on Cloudflare): `{"dry_run": false, "limit": 200}`.
   `limit` caps the units of work of one call (creations first by email, then repairs by user id). Loop: take `next_cursor` from the response
   and send it back as `"cursor"` (repairs then only consider user ids above it). A FULL PASS is complete when `would_create` is 0 AND
   `next_cursor` is null (all repair candidates were processed); the final pass must also report `hooks_failed` 0. If creations fill a
   call, `next_cursor` is 0 (repairs not started); keep looping. `repair_remaining` counts the repair candidates not processed yet.
   Read `created`, `repaired`, `failed`, `hooks_failed`, `errors`, `groups_added`, `enrolled`. Repairs re-run group sync + auto-enrol for
   provisioned, never-entered accounts that miss a group membership OR an enrolment (both hooks are idempotent), so a failed hook heals on
   the next pass. Accounts that legitimately have no group or no course show up as `repaired` no-ops on every pass: that is expected, not a
   failure (and why the cursor, not a zero count, ends a pass).
   One audit row is written per chunk of 50 (no addresses). Member usage is recorded after the chunk's accounts, membership and audit row commit.
   Roster addresses that are not office mailboxes per the identity parser are skipped (`not_office_mailbox`).
4. Turn the flag off again.

Clearing a cycle's roster (`DELETE /cycles/{id}/expected`) also marks the never-entered provisioned accounts whose address is no longer on any
roster as stale in the same transaction (their synthetic proof ends; a re-import re-proves them on the next refresh). Accounts that completed a
Google login keep their `hd`-verified proof.

## Undo

Only never-logged-in provisioned accounts should be removed (a user who has signed in is a real account). Take a database backup first.
List them with `SELECT id, username, last_login_at FROM "user" WHERE signup_method = 'mka_office_provision'`, then remove only the ones with
`email_verified = false` AND `last_login_at IS NULL` (a Google login sets both; `email_verified` is the stronger signal), preferably through the
normal user-removal path, which also records the member-usage decrease. A raw SQL delete cascades the org membership, attributes and group rows
but bypasses `decrease_feature_usage` (the `UsageEvent` billing ledger): record that separately.

Known and accepted: provisioned accounts are unverified, so `POST /auth/resend-verification` can send a verification mail to an office mailbox on
request (rate-limited; the link cannot sign anyone in).

## Out of scope

Removing an office from the roster does NOT deprovision its account. Offboarding stays with Google Workspace suspension (a suspended
Workspace account can no longer pass the Google-only login).
