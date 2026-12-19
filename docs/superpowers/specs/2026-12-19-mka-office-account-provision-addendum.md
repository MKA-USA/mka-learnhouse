# Addendum 2026-12-19: office mailboxes are pre-provisioned (overrides D4 for OFFICE mailboxes only)

Applies to `2026-12-16-mka-member-roster-design.md`. That spec's decision **D4** ("no placeholder users") is overridden by the
owner for OFFICE mailboxes ONLY: Ilm creates an account for every Google-only office mailbox on the loaded Reporting Center roster,
without waiting for a first sign-in. The Khuddam member roster stays roster-only (no placeholder users for members).

* Why it is acceptable: Google-only domains can only be entered by the Workspace owner of the mailbox, so the pre-created account
  cannot be taken over, including by org API tokens, whose session mint refuses Google-only addresses (see `docs/runbooks/office-account-provision.md`).
* The account represents the office (`first_name` = role title, `last_name` = Majlis / region / "National"); the person's name is never copied.
* No email is sent and no signup analytics/webhook fires.

NOTE: the spec file named above is not present on the `feature/mka-office-provision` branch (base `origin/dev` e7130f937), so this
addendum is standalone. Append its content to that spec when the two meet.
