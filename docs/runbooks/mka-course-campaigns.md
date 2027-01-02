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
| `MKA_AUTOMATION_TEST_RECIPIENT` | While set, **every** automated email goes to this one address. Removing it makes sending real. The daily run warns "Test mode is on" |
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
- A new or changed due date cannot be in the past.
- A course that stops being required or published, or loses its due date, drops out of the emails. The daily run warns "a course they no longer email about"; open the campaign to see which one. If the campaign's other dates have all passed, it is held (no emails, not finished) until the date is put back or the course is taken out.

The run turns red when nothing was sent while 10 or more people were due or missed, when 10 or more people were missed, when 20% or more of a run that did send failed, and when the server gives no usable answer or cannot process a campaign. Smaller problems are warnings on a green run, so read the warnings too.

Red run: read the error line first. "People are still waiting" means run the workflow again. Failed addresses are under Results, "Emails sent".

To run it by hand, open the workflow, choose the server, and untick "Preview only" only if you mean to send. A preview that finds people due warns that nothing was sent.

## Going live

Each step needs the owner's go-ahead.

1. Merge to `dev`, let it deploy, and check `GET /api/v1/mka/health/schema`. Migrations run at start; if one fails, the API refuses to start.
2. On dev, rehearse the [rollback](#rollback): stamp, redeploy the previous image, check that the API starts, then deploy the new image again.
3. On dev, keep the test recipient set, turn the campaigns switch on, launch a small campaign, and run the workflow for `development` with "Preview only" unticked. Open the email in Outlook, Gmail and on an iPhone. Check the pictures, the logo and every link.
4. On dev, set `MKA_AUTOMATION_CAMPAIGNS_ENABLED` back to `false`, then promote, following [Every promotion after launch](#every-promotion-after-launch). Before launch, production must end up with the switch `false` and the test recipient set. Check the schema again.
5. After the production release, remove the `ALLOW_404: "true"` line from the workflow. It would hide a missing endpoint.
6. Run the workflow once by hand for `production` with "Preview only" ticked, and look for a `call 1:` line in the log. A green run without it called nothing: a missing secret is also green.
7. Confirm `MKA_RECEIPTS_ENABLED` and `MKA_REMINDERS_ENABLED` are off in production, or that the owner wants them real.
8. Give the Sadr and the Motamid a role with dashboard access, so they can open their campaign results.
9. Set the due date on each course (Course, Access, Audience). Create the campaign as a draft, and compare its count with who should get it.
10. Remove the temporary Mac reminders **first**, so nobody hears from both:
    ```
    launchctl bootout gui/$(id -u)/org.mkausa.cyber-reminders
    mv ~/Library/LaunchAgents/org.mkausa.cyber-reminders.plist ~/.local/share/mka-cyber-reminders/
    ```
11. With the test recipient still set, turn on the campaigns switch and use "Send me a test" in the draft.
12. Set `MKA_CAMPAIGNS_DRY_RUN_PROD` to `false`, so the daily run sends. Do this before launching.
13. Remove the production test recipient. Launch. Sending starts with the next daily run, or at once with "Send now".

If the Mac already emailed people today, launch tomorrow: Ilm does not know about those emails.

## Every promotion after launch

`custom/ops/promote.py` copies `MKA_AUTOMATION_CAMPAIGNS_ENABLED` and `MKA_AUTOMATION_TEST_RECIPIENT` from dev to production. Dev normally has campaigns off or a test recipient set, so an ordinary promotion can stop production campaigns, or send all production email to the test address.

Before:

- Run the dry run and read the lines for both settings. Note what production has now.
- Avoid promoting around 13:00 UTC, when the daily run calls.

After:

- In Coolify, put production back: the campaigns switch `true` and no test recipient (before launch: `false` and set). Restart the API.
- Run the workflow for `production` with "Preview only" ticked. The log must not say "campaign email is off" or "Test mode is on".

## Rollback

An older image does not know the campaigns migration, and its API **refuses to start** on a database stamped with it. Move the stamp back while the new image is still running.

1. Set `MKA_AUTOMATION_CAMPAIGNS_ENABLED` to `false` and restart the API. Set `MKA_CAMPAIGNS_DRY_RUN_PROD` to `true`.
2. In the API container of the **new** image:
   ```
   cd /app/api && uv run alembic stamp mka_20261219_byok
   uv run alembic current
   ```
   `mka_20261219_byok` is the revision before campaigns. If the image you are going back to is older than that, use the result of `uv run alembic heads` in that image.
3. Redeploy the old image straight away. Restarting the new one applies the migration again.
4. Check `GET /api/v1/mka/health/schema`. Disable the campaigns cron workflow (`gh workflow disable "MKA Campaigns Cron" -R MKA-USA/mka-learnhouse`) until campaigns are released again: the old image has no endpoint for it.

The campaign tables stay, and deploying the new image again uses them as they are. **Never run `alembic downgrade`**: it drops campaigns, due dates and who has been emailed.

If the old image was deployed without the stamp, its API does not start. Deploy the new image again, then follow the steps above.

This must be rehearsed on dev before the production release. It covers going back past this release only.

## Stop

- One campaign: **Pause** in Ilm.
- Everything: set `MKA_AUTOMATION_CAMPAIGNS_ENABLED` to `false` and restart the API, or set `MKA_CAMPAIGNS_DRY_RUN_PROD` to `true` to stop only the daily run.

An email that has left cannot be recalled.

## Known limits

- If the email provider accepts a message but its answer times out, the shared mail code tries once more, so that person can get two copies.
- Email settings are read when the API starts, so restart it after a change.
