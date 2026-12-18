# Adversarial security suite — MKA member roster

Attacks the member roster API (`/api/v1/mka/members` plus the `PUT /mka/profile/me` self-claim hook): cross-unit
and cross-tenant IDOR, maintainer exclusion, identity-tier leakage, API-token row suppression, the self-claim
oracle and its rate limits, claim-link replay / forgery / epoch invalidation, and the contested-provisional vs
30-day auto-confirm race.

Test-only. No product code is touched, and nothing here is imported by the shipped suites. All data is synthetic
(`@example.invalid`, invented surnames, `9001xxx` AMC IDs).

## Running

```bash
cd apps/api
LEARNHOUSE_AUTH_JWT_SECRET_KEY=dummy uv run --with greenlet python -m pytest src/tests/security_mka -q
```

`python -m pytest`, not bare `pytest`: `uv run --with greenlet pytest` resolves to `.venv/bin/pytest`, whose
shebang points at `.venv/bin/python` and so bypasses the uv overlay that holds greenlet. Every database fixture
then dies with `ValueError: the greenlet library is required to use this function`. The same failure hits the
pre-existing `test_mka_*` suites, so it is an invocation problem, not something this suite introduced.

Current result: **126 passed** (all 7 original SECURITY findings fixed on feature/mka-member-roster, 2026-12-17).

## Files

| File | Area |
|---|---|
| `conftest.py` | seeded two-org world, real-scope viewers, clients, `state_snapshot`, real rate limiter |
| `test_sec_idor.py` | Majlis / region / tenant boundaries, unknown ids, the scope predicate itself |
| `test_sec_maintainer.py` | maintainers refused on every management surface, allowed on reports at the reduced tier |
| `test_sec_tiers.py` | exact row key sets + forbidden-value scans for every GET endpoint at every tier |
| `test_sec_api_token.py` | rollups only, never rows; every management action refused; token-id confusion |
| `test_sec_self_claim_oracle.py` | one neutral answer for every outcome; 5/account/day, 200/IP/hour, fail closed |
| `test_sec_claim_links.py` | replay, epoch bump, forgery, key rotation, expiry, org / minter / mailbox binding |
| `test_sec_contest_autoconfirm.py` | an open contest must block the 30-day auto-confirm |

## How the suite is built

* **The real decider runs.** Viewers get their authority from real `MkaUserAttributes` rows, so
  `compliance_scope.resolve_scope` derives every scope itself — nothing patches the resolver. Rate limits run
  against a real `fakeredis` behind the real `check_rate_limit` (autouse `fake_redis`); `broken_redis` replaces it
  with one that raises, to prove the gates fail closed. Patching the deciding function would leave tests that stay
  green when the gate is deleted.
* **A refusal is asserted twice**: the status code, and `state_snapshot(db)` equality — link state, claim state,
  minted tokens, the audit trail and profile AMC IDs. A 403 that still wrote something is not a 403.
* **Leak assertions are never vacuous.** Each tier test also asserts the viewer really did receive the rows it is
  entitled to, and each file has a positive control proving the tier above it *does* carry the sensitive value
  (surname, roster mailbox, claimant email). Without those, an empty response would satisfy every "must not
  contain" check.
* **Mutation-checked.** Removing the tier branch in `member_identity.tier_identity`, the `scope.source != "token"`
  row suppression in `member_reports`, the `is_admin` narrowing in `scope_manages_member`, the org comparison in
  `_scope_could_manage`, the row filter in `member_queue._in_scope`, the epoch check or both single-use layers in
  `member_claim_token.redeem`, and the rate-limit gate in `member_claim._claim_by_amc` each turns this suite red.
  (Removing either single-use layer *alone* does not: they are redundant defences, and only removing both is
  observable.)

## SECURITY findings (all fixed)

The suite was written with seven strict-xfail findings: contest vs auto-confirm (4), the self-claim response oracle, API-token redeem id confusion, and a cross-tenant id existence oracle. All are fixed and the markers removed; the tests now guard against regression.
