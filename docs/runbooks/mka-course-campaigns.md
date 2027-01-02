# Course campaigns

Campaigns email office holders the required courses they still have to finish: one email per person, with a card for each course. Admins launch them at `/dash/campaigns`. Spec: `docs/superpowers/specs/2026-12-31-mka-course-campaigns-design.md`.

## Who can do what

| Person | Can |
|---|---|
| Organization admin | Create, edit, test, launch, pause, resume, cancel, send now, approve or send back |
| National Mohtamim, Naib Mohtamim | Draft for their own department and submit for approval |
| Sadr, Motamid, Aitmad (national) | See every campaign and its results |
| Everyone else | Nothing |

Opening any `/dash` page also needs an Ilm role with dashboard access. Identity sync gives one to department heads. **The Sadr and Motamid have to be given one by an admin**, or they see "You don't have access to this".

## Switches

API settings in Coolify. Each one also needs a pass-through line in the service's compose file.

| Setting | Effect |
|---|---|
| `MKA_AUTOMATION_ENABLED` | Master switch for all automated email |
| `MKA_AUTOMATION_CAMPAIGNS_ENABLED` | Campaign email. Off: drafting and results still work, nothing is sent, paused or finished |
| `MKA_COURSE_AUDIENCE_ENABLED` | Needed to make a course required and give it a due date |
| `MKA_AUTOMATION_TEST_RECIPIENT` | While set, **every** automated email goes to this one address. Removing it makes sending real |
| `LEARNHOUSE_PLATFORM_URL` | Site address used for links and pictures. Without it nothing is sent |
| `MKA_AUTOMATION_CRON_SECRET` | Shared with the GitHub workflow |

Repository variables: `MKA_CAMPAIGNS_DRY_RUN` (dev) and `MKA_CAMPAIGNS_DRY_RUN_PROD` (production). The daily run sends only when the variable is exactly `false`.

`MKA_AUTOMATION_ENABLED` and `MKA_AUTOMATION_TEST_RECIPIENT` also govern receipts and compliance reminders. Turning the master switch on, or removing the test recipient, makes those real too if `MKA_RECEIPTS_ENABLED` or `MKA_REMINDERS_ENABLED` is on.

## Daily run

`.github/workflows/mka-campaigns-cron.yaml` calls `POST /api/v1/mka/automation/campaigns/run` at 13:00 UTC, an hour before the compliance reminders, and repeats until nobody is waiting.

- A person gets at most one campaign email a day, covering every campaign they are in.
- A missed day is caught up by the next run. Running it again on the same day is safe.
- An email that fails is not tried again until the next day, because it may have been delivered anyway. On the last due date that means one missed reminder.
- An address that failed on 3 days in a week is skipped. Those people are counted as `left_out` in the run and in "Send now".
- A finished person is left out at the moment of sending.
- A campaign pauses itself when at least 5 more people, and more than 10% more, match than were approved. Check the new number in Ilm and resume.
- The day after the last due date, leaders get a final update and the campaign finishes.

Red run: read the error line first. "People are still waiting" means run the workflow again. Failed addresses are under Results, "Emails sent".

To run it by hand, open the workflow, choose the server, and untick "Preview only" only if you mean to send.

## Going live

Each step needs the owner's go-ahead.

1. Merge to `dev`, let it deploy, and check `GET /api/v1/mka/health/schema`. Migrations run at start, but a failure is only logged.
2. On dev, keep the test recipient set, turn the campaigns switch on, launch a small campaign, and run the workflow for `development` with "Preview only" unticked. Open the email in Outlook, Gmail and on an iPhone. Check the pictures, the logo and every link.
3. On dev, set `MKA_AUTOMATION_CAMPAIGNS_ENABLED` back to `false`, then promote. `custom/ops/promote.py` copies every switch from dev to production, so a switch left on in dev turns campaigns on in production. Read its dry run first, including the `MKA_AUTOMATION_TEST_RECIPIENT` line. Afterwards check in Coolify that the production switch is `false` and the test recipient is set, and check the schema again.
4. Confirm `MKA_RECEIPTS_ENABLED` and `MKA_REMINDERS_ENABLED` are off in production, or that the owner wants them real.
5. Set the due date on each course (Course, Access, Audience). Create the campaign as a draft, and compare its count with who should get it.
6. Remove the temporary Mac reminders **first**, so nobody hears from both:
   ```
   launchctl bootout gui/$(id -u)/org.mkausa.cyber-reminders
   mv ~/Library/LaunchAgents/org.mkausa.cyber-reminders.plist ~/.local/share/mka-cyber-reminders/
   ```
7. With the test recipient still set, turn on the campaigns switch and use "Send me a test" in the draft.
8. Remove the production test recipient. Launch. Sending starts with the next daily run, or at once with "Send now".
9. Set `MKA_CAMPAIGNS_DRY_RUN_PROD` to `false`.

If the Mac already emailed people today, launch tomorrow: Ilm does not know about those emails.

## Stop

- One campaign: **Pause** in Ilm.
- Everything: set `MKA_AUTOMATION_CAMPAIGNS_ENABLED` to `false` and restart the API, or set `MKA_CAMPAIGNS_DRY_RUN_PROD` to `true` to stop only the daily run.

An email that has left cannot be recalled.

## Known limits

- If the email provider accepts a message but its answer times out, the shared mail code tries once more, so that person can get two copies.
- Email settings are read when the API starts, so restart it after a change.
