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
can only ever be entered by the Workspace owner of that mailbox. That is the ONLY reason it may carry officeholder attributes
before its first login.

`refresh_attributes` therefore accepts `signup_method = mka_office_provision` as proof ONLY when (a) the address is Google-only
and (b) it is on the expected roster of an org the user belongs to. It writes exactly what the Google-only rule writes
(`verified_hd`, `email_seen`). No other signup method gains proof. The service refuses the whole run (409) when
`MKA_GOOGLE_ONLY_DOMAINS` is empty, and skips any address outside it.

On the first Google login `signWithGoogle` matches the existing row by lower-cased email: same user id, attributes and groups kept,
`email_verified` becomes true, `signup_method` is not overwritten.

## Running it

1. Enable the endpoint: `MKA_OFFICE_PROVISION_ENABLED=true` (default off: the route 404s). Org ADMIN session only (no API token, no maintainer).
2. Dry run first (the default; writes nothing): `{"dry_run": true}`. Check `candidates`, `would_create`, `skipped`, `member_limit`.
   Try `{"dry_run": false, "limit": 5}` on a handful before the full run.
3. Apply: `{"dry_run": false}`. Read `created`, `failed`, `errors`, `groups_added`, `enrolled`.
4. Turn the flag off again.

## Undo

Only never-logged-in provisioned accounts should be removed (a user who has signed in is a real account). Take a database backup first.
List them with `SELECT id, username, last_login_at FROM "user" WHERE signup_method = 'mka_office_provision'`, then remove the ones
whose `last_login_at` is NULL through the normal user-removal path (or a reviewed `DELETE ... WHERE signup_method = 'mka_office_provision'
AND last_login_at IS NULL`). Deleting cascades the org membership, attributes and group rows.

## Out of scope

Removing an office from the roster does NOT deprovision its account. Offboarding stays with Google Workspace suspension (a suspended
Workspace account can no longer pass the Google-only login).
