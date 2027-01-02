#!/usr/bin/env bash
# MKA fork: call the course campaign run until it has nothing left to send. Used by mka-campaigns-cron.yaml.
#
# Env: RUN_URL, MKA_AUTOMATION_CRON_SECRET, DRY_RUN (only "false" sends), ALLOW_404 ("true": not released there yet).
# Each call is bounded on the server and continues where the last one stopped. Prints counts only.
# Red: no usable answer, sending refused by a broken setting, nothing sent while 10 or more people were due or missed, 20%
# or more of a run that did send failed, 10 or more people left out or unconfirmed, a campaign that could not be
# processed, or people still waiting at the end. Anything smaller is a warning.
set -u
MAX_CALLS=30
[ "${DRY_RUN:-}" = "false" ] || DRY_RUN=true

if [ -z "${MKA_AUTOMATION_CRON_SECRET:-}" ]; then
  echo "::notice::The cron secret is not set here. Skipping: nothing was called."
  exit 0
fi
echo "::add-mask::$MKA_AUTOMATION_CRON_SECRET"
answer=$(mktemp)
trap 'rm -f "$answer"' EXIT

# An API from before a count was added does not return it: that reads as 0.
count() { jq -r ".$1 // 0" "$answer"; }
tot_sent=0; tot_failed=0; tot_errors=0; tot_broken=0; test_mode=false; more=false
for i in $(seq 1 "$MAX_CALLS"); do
  rc=0
  # The secret goes through curl's config on stdin, so it is never in a process list or the log.
  status=$(printf 'header = "X-MKA-Cron-Secret: %s"\n' "$MKA_AUTOMATION_CRON_SECRET" | curl --config - \
    --silent --show-error --max-time 150 -X POST --output "$answer" --write-out '%{http_code}' \
    "$RUN_URL?dry_run=$DRY_RUN") || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "::error::Call $i got no answer (curl exit $rc). Some emails may have gone out. Running again is safe: nobody gets a second one today."
    exit 1
  fi
  if [ "$status" = "404" ] && [ "${ALLOW_404:-}" = "true" ]; then
    echo "::notice::Campaigns are not released on this server yet (HTTP 404). Nothing was sent."
    exit 0
  fi
  case "$status" in 2??) ;; *) echo "::error::Call $i returned HTTP $status"; exit 1 ;; esac
  # The counts feed shell arithmetic: anything but non-negative integers is a broken answer.
  if ! jq -e '[.would_send, .sent, .failed, .remaining, .escalations, .paused, .finished, .errors, (.left_out // 0), (.unconfirmed // 0), (.failed_today // 0), (.broken_courses // 0)]
      | all(type == "number" and . == floor and . >= 0)' "$answer" >/dev/null 2>&1; then
    echo "::error::Call $i returned HTTP $status but not the expected JSON"
    exit 1
  fi
  sent=$(count sent); failed=$(count failed); remaining=$(count remaining); escalations=$(count escalations)
  paused=$(count paused); errors=$(count errors); left_out=$(count left_out); unconfirmed=$(count unconfirmed); failed_today=$(count failed_today)
  reason=$(jq -r '.stop_reason // ""' "$answer" | tr -cd 'a-z0-9_')
  echo "call $i: dry_run=$DRY_RUN would_send=$(count would_send) sent=$sent failed=$failed remaining=$remaining escalations=$escalations paused=$paused finished=$(count finished) failed_today=$failed_today left_out=$left_out unconfirmed=$unconfirmed errors=$errors stop=${reason:-none}"
  [ "$paused" -eq 0 ] || echo "::warning::$paused campaign(s) paused because many more people match than were approved. An admin has to check the number and resume."
  # A campaign that fails is tried on every call: keep the worst call, not the sum.
  [ "$errors" -le "$tot_errors" ] || tot_errors=$errors
  broken=$(count broken_courses)
  [ "$broken" -le "$tot_broken" ] || tot_broken=$broken
  if [ "$test_mode" = "false" ] && jq -e '.test_mode == true' "$answer" >/dev/null; then
    test_mode=true
    echo "::warning::Test mode is on: campaign email goes only to the test address, not to office holders."
  fi
  off=$(jq -r '.sending_off // ""' "$answer" | tr -cd 'a-z0-9_')
  if [ "$DRY_RUN" != "false" ] && [ -n "$off" ]; then
    echo "::warning::A real run would send nothing: campaign email is off on this server ($off)."
  fi
  case "$reason" in
    feature_off) echo "::notice::Campaign email is switched off on the server. Nothing was sent."; exit 0 ;;
    invalid_test_recipient|no_site) echo "::error::The server refuses to send ($reason): fix its settings."; exit 1 ;;
  esac
  if [ "$DRY_RUN" != "false" ]; then
    would_send=$(count would_send)
    [ "$would_send" -eq 0 ] || echo "::warning::Preview only: nothing was sent. $would_send people are due an email."
    break
  fi
  tot_sent=$((tot_sent + sent + escalations)); tot_failed=$((tot_failed + failed))
  more=false
  if [ "$remaining" -gt 0 ]; then more=true; fi
  case "$reason" in send_cap_reached|time_budget_reached) more=true ;; esac
  [ "$more" = "true" ] || break
  [ $((sent + escalations)) -gt 0 ] || break
done

# A few dead mailboxes are normal and must not turn every day red; many at once means the provider had trouble.
missed=$((left_out + unconfirmed))
# Due or missed in a run that sent nothing at all: a dead mailbox or one failed retry is a quiet day, ten are not.
stuck=0
if [ "$DRY_RUN" = "false" ] && [ "$tot_sent" -eq 0 ]; then
  stuck=$((tot_failed > failed_today ? tot_failed : failed_today))
  stuck=$((stuck + missed + remaining))
fi
[ "$tot_broken" -eq 0 ] || echo "::warning::$tot_broken active campaign(s) have a course they no longer email about: it is not required, not published, or has no lessons or no due date. Fix the course or take it out of the campaign: until then the campaign may send nothing."
if [ "$missed" -gt 0 ]; then
  echo "::warning::$left_out skipped because their address keeps failing, $unconfirmed never confirmed. See Emails sent on the campaign."
fi
[ "$tot_errors" -eq 0 ] || { echo "::error::$tot_errors campaign(s) or organization(s) could not be processed. See the API log."; exit 1; }
if [ "$failed_today" -gt "$tot_failed" ]; then
  echo "::warning::$((failed_today - tot_failed)) failed in an earlier run today. They are tried again tomorrow."
fi
if [ "$tot_failed" -gt 0 ]; then
  attempted=$((tot_sent + tot_failed))
  if [ "$stuck" -ge 10 ] || { [ "$tot_sent" -gt 0 ] && [ $((tot_failed * 5)) -ge "$attempted" ]; }; then
    echo "::error::$tot_failed of $attempted emails failed. Check the email provider and the campaign's send history."
    exit 1
  fi
  echo "::warning::$tot_failed of $attempted emails failed. They are tried again tomorrow."
fi
if [ "$missed" -ge 10 ]; then
  echo "::error::$missed people were missed. Check the email provider."
  exit 1
fi
if [ "$stuck" -ge 10 ]; then
  echo "::error::Nothing was sent and $stuck people are still due. Check the email provider."
  exit 1
fi
if [ "$more" = "true" ]; then
  echo "::error::People are still waiting after $i call(s). Run this workflow again: nobody gets a second email today."
  exit 1
fi
echo "::notice::Done: $tot_sent sent."
