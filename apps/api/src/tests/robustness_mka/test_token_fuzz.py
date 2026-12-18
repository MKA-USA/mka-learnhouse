"""MKA fork: fuzz coverage for the Qaid claim-link token.

Two layers, kept deliberately apart:

* ``_parse`` — pure, no database. Every malformed input must come back ``None``; anything else is an
  escaped exception in the one function whose whole job is to refuse junk.
* ``redeem`` — the outcome contract ("never raises for outcomes", never links, never burns a jti it
  should not). Signature-valid forgeries live here because they are the only inputs that get past
  ``_parse`` and reach the database.

A claim token has no single canonical textual form. ``_unb64`` runs Python's base64 decoder in
non-strict mode, which discards stray ``=`` padding and translates ``+``/``/`` to ``-``/``_``, so
several distinct strings verify as the SAME token. Those are re-encodings, not forgeries — the
signature is still checked over the decoded bytes and the jti is unchanged — but they must not be
mistaken for rejections, so the corpus guards itself with ``decodes_identically`` (which uses the
stdlib decoder, not the code under test).

No third-party fuzzing dependency: the random cases come from ``random.Random(SEED)``, so a failure is
reproducible from the seed alone.
"""

import base64
import json
import random
import string
from unittest.mock import patch

import pytest
from sqlmodel import select

from src.db.mka_member import MkaMemberClaimToken
from src.services.mka import member_claim_token as mct
from src.services.mka.compliance_scope import Scope
from src.tests.robustness_mka.helpers import (
    CLAIM_SECRET,
    REDEEM_URL,
    all_audits,
    make_client,
    mk_member,
    mk_user,
)

SCOPE_PATCH = "src.services.mka.member_claim_token.resolve_scope"
SEED = 20261217
TOKEN_MAX_LENGTH = 2048  # RedeemIn.token
SIG_LENGTH = 43  # urlsafe b64 of a 32-byte HMAC-SHA256, unpadded: always this long


@pytest.fixture(autouse=True)
def _rate_limit_open(monkeypatch):
    monkeypatch.setattr(mct, "check_rate_limit", lambda **_kw: (True, 1, 60))


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def body_of(payload) -> str:
    return b64(json.dumps(payload, separators=(",", ":")).encode())


def forge(payload: dict, *, over=None) -> str:
    """``payload`` as the body, signed over ``over`` (default: the payload's own j/m/e/x).

    Passing ``over`` produces a token whose SIGNATURE is right for different values than the body
    carries, which isolates the body-level checks from the signature check.
    """
    j, m, e, x = over if over is not None else (payload["j"], payload["m"], payload["e"], payload["x"])
    sig = b64(mct._sign(CLAIM_SECRET.encode(), j, int(m), int(e), int(x)))
    return f"{body_of(payload)}.{sig}"


def sign_over(jti: str, member_id: int, epoch: int, exp: int) -> str:
    return b64(mct._sign(CLAIM_SECRET.encode(), jti, int(member_id), int(epoch), int(exp)))


def qaid_scope(org_id, uid, field="majlis", value="Dallas"):
    return Scope("filtered", org_id, "attribute_filter", uid, filter_field=field, filter_value=value)


def scope_returns(scope):
    async def fake(request, user, org_id, org_slug, db):
        return scope
    return patch(SCOPE_PATCH, side_effect=fake)


async def mint(db, org, *, member_n=1, qaid_n=1):
    qaid = await mk_user(db, org.id, qaid_n)
    member = await mk_member(db, org.id, member_n)
    token, _expires = await mct.mint_token(db, member, qaid.id)
    return qaid, member, token


def split_token(token: str) -> tuple[str, str, dict]:
    body, sig = token.split(".")
    return body, sig, json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _stdlib_decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def decodes_identically(candidate: str, token: str) -> bool:
    """True when both halves of ``candidate`` decode to exactly the bytes of ``token``'s halves.

    Uses the stdlib decoder rather than ``mct._unb64`` so the corpus is not filtered by the code it is
    testing. Anything this accepts MUST be accepted by ``_parse`` too, so excluding it from the
    rejection corpus can never hide a real rejection.
    """
    if candidate.count(".") != 1 or token.count(".") != 1:
        return False
    try:
        cand_body, cand_sig = candidate.split(".")
        body, sig = token.split(".")
        return _stdlib_decode(cand_body) == _stdlib_decode(body) and _stdlib_decode(cand_sig) == _stdlib_decode(sig)
    except Exception:  # noqa: BLE001 - undecodable means "not a re-encoding", i.e. a real rejection
        return False


# --- the corpus ---------------------------------------------------------------------------------------------------

RANDOM_ALPHABET = string.printable + "éè日本語\U0001F600\u200b\x00\xff\u202e\u202c\xa0\r\n"


def rejected_corpus(token: str, rng: random.Random) -> list[tuple[str, str]]:
    """Inputs ``_parse`` must refuse. Nothing here carries a valid signature, so none of them may
    reach the database through ``redeem``."""
    body, sig, payload = split_token(token)
    jti, mid, epoch, exp = payload["j"], payload["m"], payload["e"], payload["x"]
    cases: list[tuple[str, str]] = [
        # --- shape ---
        ("empty", ""),
        ("space", " "),
        ("newline", "\n"),
        ("single-dot", "."),
        ("double-dot", ".."),
        ("triple-dot", "..."),
        ("no-dot", body + sig),
        ("body-only", body),
        ("sig-only", sig),
        ("dot-then-sig", "." + sig),
        ("body-then-dot", body + "."),
        ("three-parts", f"{body}.{sig}.{sig}"),
        ("swapped-halves", f"{sig}.{body}"),
        ("body-as-sig", f"{body}.{body}"),
        ("sig-as-body", f"{sig}.{sig}"),
        ("dot-to-slash", token.replace(".", "/")),
        ("dots-everywhere", ".".join(token)),
        ("only-pads", "====.===="),
        ("pads-as-body", "====." + sig),
        ("pads-as-sig", body + ".===="),
        # --- truncation ---
        ("drop-last-char", token[:-1]),
        ("drop-last-3", token[:-3]),
        ("drop-first-char", token[1:]),
        ("first-char-only", token[0]),
        ("half", token[: len(token) // 2]),
        ("truncated-body", token[: len(body) - 1] + "." + sig),
        ("both-ends-truncated", token[1:-1]),
        # --- case ---
        ("upper", token.upper()),
        ("lower", token.lower()),
        # flip a real signature BIT: swapping the last base64 char can change only the 2 unused padding bits, which
        # leaves the decoded signature identical (a mere re-encoding, not a forgery)
        ("flipped-sig-bit", body + "." + b64(bytes([mct._unb64(sig)[-1] ^ 1]).join([mct._unb64(sig)[:-1], b""]))),
        ("flipped-first-body-char", ("A" if token[0] != "A" else "B") + token[1:]),
        # --- trailing whitespace on the signature half (its length is fixed, so this is stable) ---
        ("trailing-newline", token + "\n"),
        ("trailing-space", token + " "),
        ("trailing-tab", token + "\t"),
        # --- signature slot ---
        ("zero-sig", body + "." + b64(b"\x00" * 32)),
        ("short-sig", body + "." + b64(b"\x00" * 16)),
        ("long-sig", body + "." + b64(b"\x00" * 64)),
        ("empty-sig", body + "."),
        ("sig-of-wrong-key", body + "." + b64(mct._sign(b"another-key", jti, mid, epoch, exp))),
        ("sig-over-swapped-fields", body + "." + sign_over(jti, epoch, mid, exp)),
        ("sig-over-empty-jti", body + "." + sign_over("", mid, epoch, exp)),
        # --- body slot: structurally wrong payloads ---
        ("body-not-json", b64(b"not json at all") + "." + sig),
        ("body-empty", b64(b"") + "." + sig),
        ("body-nul", b64(b"\x00\x01\x02") + "." + sig),
        ("body-list", b64(json.dumps([1, 2, 3]).encode()) + "." + sig),
        ("body-string", b64(json.dumps("hello").encode()) + "." + sig),
        ("body-number", b64(json.dumps(123).encode()) + "." + sig),
        ("body-null", b64(json.dumps(None).encode()) + "." + sig),
        ("body-true", b64(json.dumps(True).encode()) + "." + sig),
        ("body-missing-keys", b64(json.dumps({"j": jti}).encode()) + "." + sig),
        ("body-empty-object", b64(b"{}") + "." + sig),
        ("body-deep-nesting", b64(("[" * 5000 + "]" * 5000).encode()) + "." + sig),
        ("body-nested-object", b64(json.dumps({"j": {"j": {"j": jti}}}).encode()) + "." + sig),
        # --- body slot: right shape, wrong types (signed over the REAL values, so the type check —
        #     not the signature — is what has to refuse these) ---
        ("member-id-string", forge({**payload, "m": str(mid)}, over=(jti, mid, epoch, exp))),
        ("member-id-bool", forge({**payload, "m": True}, over=(jti, mid, epoch, exp))),
        ("member-id-float", forge({**payload, "m": float(mid)}, over=(jti, mid, epoch, exp))),
        ("member-id-null", forge({**payload, "m": None}, over=(jti, mid, epoch, exp))),
        ("epoch-bool", forge({**payload, "e": True}, over=(jti, mid, epoch, exp))),
        ("epoch-string", forge({**payload, "e": str(epoch)}, over=(jti, mid, epoch, exp))),
        ("exp-float", forge({**payload, "x": float(exp)}, over=(jti, mid, epoch, exp))),
        ("exp-string", forge({**payload, "x": str(exp)}, over=(jti, mid, epoch, exp))),
        ("exp-null", forge({**payload, "x": None}, over=(jti, mid, epoch, exp))),
        ("jti-not-string", forge({**payload, "j": 5}, over=(jti, mid, epoch, exp))),
        ("jti-null", forge({**payload, "j": None}, over=(jti, mid, epoch, exp))),
        ("jti-empty", forge({**payload, "j": ""}, over=(jti, mid, epoch, exp))),
        # --- non-ASCII and control characters (the decoder refuses non-ASCII outright) ---
        ("non-ascii", "éèê.üöß"),
        ("non-ascii-body", b64("日本語".encode()) + "." + sig),
        ("non-ascii-sig", body + "." + "ééé"),
        ("emoji", "\U0001F600.\U0001F600"),
        ("rtl-override", "\u202e" + token + "\u202c"),
        ("zero-width-prefix", "\u200b" + token),
        ("zero-width-inside", token[:5] + "\u200b" + token[5:]),
        ("nul-separated", "\x00.\x00"),
        ("crlf", "\r\n.\r\n"),
        ("nbsp", "\xa0.\xa0"),
        ("replacement-char", "\ufffd.\ufffd"),
        ("utf8-bom", "\ufeff" + token),
        # --- size ---
        ("huge-1mb", "A" * 1_000_000),
        ("huge-two-parts", "A" * 500_000 + "." + "B" * 500_000),
        ("huge-sig", body + "." + "A" * 1_000_000),
        ("huge-body", "A" * 1_000_000 + "." + sig),
        ("many-dots", ".".join(["A"] * 10_000)),
    ]

    for i in range(150):  # random text, seeded
        n = rng.choice([0, 1, 2, 3, 4, 8, 17, 43, 64, 200, 2000])
        cases.append((f"random-{i}-len{n}", "".join(rng.choice(RANDOM_ALPHABET) for _ in range(n))))

    for i in range(100):  # random edits of the real token, seeded
        chars = list(token)
        for _ in range(rng.randint(1, 6)):
            if not chars:
                break
            op = rng.choice(("replace", "delete", "insert", "swap"))
            pos = rng.randrange(len(chars))
            if op == "replace":
                chars[pos] = rng.choice(RANDOM_ALPHABET)
            elif op == "delete":
                del chars[pos]
            elif op == "insert":
                chars.insert(pos, rng.choice(RANDOM_ALPHABET))
            else:
                other = rng.randrange(len(chars))
                chars[pos], chars[other] = chars[other], chars[pos]
        mutated = "".join(chars)
        if mutated == token:  # an edit that changed nothing is the real token, not a rejection
            mutated = token[:-1] + ("A" if token[-1] != "A" else "B")
        if decodes_identically(mutated, token):  # a re-encoding of the same token: covered separately
            continue
        cases.append((f"mutated-{i}", mutated))

    return cases


# Re-encodings of a real token. The signature half is always SIG_LENGTH characters, so variants that
# touch only that half behave the same on every run; variants that touch the JSON body half depend on
# that body's length, so only the "never DIFFERENT claims" invariant is asserted for them.
STABLE_RE_ENCODINGS = [
    ("trailing-pad", lambda t, b, s: t + "="),
    ("double-pad", lambda t, b, s: t + "=="),
    ("triple-pad", lambda t, b, s: t + "==="),
    ("padded-sig", lambda t, b, s: b + "." + s + "=="),
]

BODY_LENGTH_DEPENDENT_RE_ENCODINGS = [
    ("padded-body", lambda t, b, s: b + "=" + "." + s),
    ("padded-body-2", lambda t, b, s: b + "==" + "." + s),
    ("leading-pad", lambda t, b, s: "=" + t),
    ("both-padded", lambda t, b, s: b + "==" + "." + s + "=="),
    ("leading-space", lambda t, b, s: " " + t),
    ("embedded-bang", lambda t, b, s: t[:5] + "!" + t[5:]),
    ("embedded-newline-in-body", lambda t, b, s: b[:5] + "\n" + b[5:] + "." + s),
]

ALL_RE_ENCODINGS = STABLE_RE_ENCODINGS + BODY_LENGTH_DEPENDENT_RE_ENCODINGS


def _forged_token_using_urlsafe_chars() -> str:
    """A signature-valid token whose base64 really uses ``-`` or ``_`` (HMAC output is uniform, so the
    first few tries always hit one). Deterministic: no randomness, no database."""
    for i in range(500):
        candidate = forge({"j": f"jti{i}", "m": 1, "e": 0, "x": 4_000_000_000})
        if "-" in candidate or "_" in candidate:
            return candidate
    raise AssertionError("no forged token used a urlsafe-only base64 character")


# --- _parse -------------------------------------------------------------------------------------------------------


async def test_the_corpus_is_large_enough_to_be_worth_running(db, org):
    _qaid, _member, token = await mint(db, org)
    assert len(rejected_corpus(token, random.Random(SEED))) >= 230


async def test_every_malformed_token_is_refused_by_the_signature_check(db, org):
    _qaid, _member, token = await mint(db, org)
    for label, candidate in rejected_corpus(token, random.Random(SEED)):
        assert not decodes_identically(candidate, token), f"{label} is a re-encoding, not a rejection"
        assert mct._parse(candidate) is None, f"{label}: {candidate[:60]!r}"


@pytest.mark.parametrize("seed", [1, 2, 3, 7, 11, 101])
def test_random_bytes_never_parse(seed):
    rng = random.Random(seed)
    for _ in range(250):
        raw = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 512)))
        assert mct._parse(raw.decode("latin-1")) is None


@pytest.mark.parametrize(
    "value",
    [b"a.b", b"", None, 0, 1, 1.5, [], {}, (), set(), object(), True, False, bytearray(b"a.b")],
)
def test_a_non_string_token_is_refused_not_crashed(value):
    assert mct._parse(value) is None


async def test_no_secret_configured_refuses_even_a_valid_token(db, org, monkeypatch):
    _qaid, _member, token = await mint(db, org)
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "")
    assert mct._parse(token) is None
    monkeypatch.delenv("MKA_MEMBER_CLAIM_SECRET")
    assert mct._parse(token) is None
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "a-different-secret")
    assert mct._parse(token) is None  # a rotated key invalidates every outstanding link


# --- the re-encoding equivalence class ----------------------------------------------------------------------------


@pytest.mark.parametrize(("label", "variant"), STABLE_RE_ENCODINGS)
async def test_these_alternative_spellings_of_a_token_are_accepted(db, org, label, variant):
    """DOCUMENTED CURRENT BEHAVIOUR, pinned because it is surprising: the decoder is non-strict, so
    stray ``=`` padding is discarded and these strings verify as the SAME token. Not a forgery path —
    the signature is still checked over the decoded bytes and the jti is unchanged — but nothing may
    key on the raw token string."""
    _qaid, _member, token = await mint(db, org)
    body, sig, _payload = split_token(token)
    assert len(sig) == SIG_LENGTH  # these variants are stable only because the sig length is fixed
    canonical = mct._parse(token)
    assert canonical is not None
    assert mct._parse(variant(token, body, sig)) == canonical, label


def test_the_standard_base64_alphabet_spelling_of_a_token_verifies_too():
    """``urlsafe_b64decode`` translates ``+``→``-`` and ``/``→``_`` before decoding, so the
    standard-alphabet spelling of the same signature also verifies."""
    token = _forged_token_using_urlsafe_chars()
    standard = token.replace("-", "+").replace("_", "/")
    assert standard != token
    assert mct._parse(token) is not None
    assert mct._parse(standard) == mct._parse(token)


@pytest.mark.parametrize(("label", "variant"), ALL_RE_ENCODINGS)
async def test_no_re_encoding_of_a_token_ever_yields_different_claims(db, org, label, variant):
    """The invariant that matters: whatever spelling the non-strict decoder accepts, it must decode to
    the SAME claims. A re-encoding that produced different claims would be a forgery."""
    _qaid, _member, token = await mint(db, org)
    body, sig, _payload = split_token(token)
    canonical = mct._parse(token)
    assert mct._parse(variant(token, body, sig)) in (None, canonical), label


async def test_single_use_holds_across_every_accepted_spelling(db, org):
    """The security consequence: every accepted spelling names the same jti, so the atomic consume still
    makes a link single-use however it is spelled."""
    qaid, member, token = await mint(db, org)
    holder = await mk_user(db, org.id, 2)
    attacker = await mk_user(db, org.id, 3)
    body, sig, _payload = split_token(token)
    checked = 0
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, holder) is True
        for label, variant in ALL_RE_ENCODINGS:
            candidate = variant(token, body, sig)
            if mct._parse(candidate) is None:  # a spelling the decoder happens to refuse
                continue
            checked += 1
            assert await mct.redeem(db, candidate, attacker) is False, label
    assert checked >= 1
    await db.refresh(member)
    assert member.user_id == holder.id
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.used_by == holder.id and row.used_at is not None


async def test_pure_padding_is_still_refused(db, org):
    _qaid, _member, token = await mint(db, org)
    body, sig, _payload = split_token(token)
    assert mct._parse("====.====") is None
    assert mct._parse("====." + sig) is None
    assert mct._parse(body + ".====") is None


# --- redeem -------------------------------------------------------------------------------------------------------


async def test_every_malformed_token_is_refused_by_redeem_without_touching_the_database(db, org):
    qaid, member, token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    cases = rejected_corpus(token, random.Random(SEED))
    assert len(cases) >= 230

    for label, candidate in cases:
        assert not decodes_identically(candidate, token), f"{label} is a re-encoding, not a rejection"
        assert await mct.redeem(db, candidate, recipient) is False, label

    await db.refresh(member)
    assert member.user_id is None
    # a token that fails its signature is refused before any read or write: no rejection audit, and
    # the real jti is untouched and still redeemable
    assert await all_audits(db, "claim_link_rejected") == []
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, recipient) is True  # positive control
    await db.refresh(member)
    assert member.user_id == recipient.id and member.claim_method == "claim_link"


@pytest.mark.parametrize("value", [None, "", 0, [], {}, object()])
async def test_redeem_refuses_a_non_string_token(db, org, value):
    _qaid, member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    assert await mct.redeem(db, value, recipient) is False
    await db.refresh(member)
    assert member.user_id is None


async def test_a_validly_signed_token_pointing_at_another_member_never_links(db, org):
    qaid, member, token = await mint(db, org)
    other = await mk_member(db, org.id, 2)
    recipient = await mk_user(db, org.id, 2)
    _body, _sig, payload = split_token(token)
    forged = forge({**payload, "m": other.id})

    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, forged, recipient) is False

    await db.refresh(member)
    await db.refresh(other)
    assert member.user_id is None and other.user_id is None
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None
    assert "unknown_or_used" in (await all_audits(db, "claim_link_rejected"))[0].reason


async def test_a_validly_signed_token_with_a_bumped_epoch_is_refused_and_burns_the_jti(db, org):
    qaid, member, token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    _body, _sig, payload = split_token(token)
    forged = forge({**payload, "e": payload["e"] + 1})

    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, forged, recipient) is False

    await db.refresh(member)
    assert member.user_id is None
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is not None
    assert "epoch_mismatch" in (await all_audits(db, "claim_link_rejected"))[0].reason


async def test_a_bumped_member_epoch_kills_the_real_token_too(db, org):
    qaid, member, token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    member.claim_epoch += 1
    await db.commit()
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, recipient) is False
    await db.refresh(member)
    assert member.user_id is None


@pytest.mark.parametrize("delta", [-1, -3600, -(2**31), 60])
async def test_a_signed_expiry_in_the_past_is_refused_before_any_database_access(db, org, delta):
    """``exp`` is checked against the clock before ``db.get``, so an expired link writes nothing at all
    — not even a rejection audit. ``delta`` of +60 is the control: still in the future, so it goes on
    to fail on the unknown jti instead."""
    _qaid, member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    forged = forge(
        {"j": "never-minted", "m": member.id, "e": member.claim_epoch, "x": mct._ts(mct.utcnow()) + delta}
    )

    assert await mct.redeem(db, forged, recipient) is False
    await db.refresh(member)
    assert member.user_id is None
    if delta <= 0:
        assert await all_audits(db, "claim_link_rejected") == []  # refused on the signed expiry alone
    else:
        assert "unknown_or_used" in (await all_audits(db, "claim_link_rejected"))[0].reason


async def test_a_signed_token_for_a_jti_that_was_never_minted_is_refused(db, org):
    _qaid, member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    forged = forge(
        {"j": "never-minted", "m": member.id, "e": member.claim_epoch, "x": mct._ts(mct.utcnow()) + 3600}
    )
    assert await mct.redeem(db, forged, recipient) is False
    await db.refresh(member)
    assert member.user_id is None
    assert "unknown_or_used" in (await all_audits(db, "claim_link_rejected"))[0].reason


async def test_a_signed_token_for_a_member_that_does_not_exist_is_refused(db, org):
    _qaid, _member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    forged = forge({"j": "never-minted", "m": 999999, "e": 0, "x": mct._ts(mct.utcnow()) + 3600})
    assert await mct.redeem(db, forged, recipient) is False
    assert await all_audits(db, "claim_link_rejected") == []


@pytest.mark.parametrize("member_id", [2**63 - 1, 2**62, 2**31, 0, -1, -(2**31)])
async def test_a_signed_token_with_an_in_range_but_unknown_member_id_is_refused_cleanly(db, org, member_id):
    _qaid, member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    forged = forge({"j": "never-minted", "m": member_id, "e": 0, "x": mct._ts(mct.utcnow()) + 3600})
    assert await mct.redeem(db, forged, recipient) is False
    await db.refresh(member)
    assert member.user_id is None


@pytest.mark.parametrize("member_id", [2**63, 2**64, 10**400])
async def test_a_signed_token_with_an_out_of_range_member_id_does_not_escape_redeem(db, org, member_id):
    _qaid, member, _token = await mint(db, org)
    recipient = await mk_user(db, org.id, 2)
    forged = forge({"j": "never-minted", "m": member_id, "e": 0, "x": mct._ts(mct.utcnow()) + 3600})
    assert mct._parse(forged) is None  # signature-valid, but refused at parse: outside the database integer range
    assert await mct.redeem(db, forged, recipient) is False
    await db.refresh(member)
    assert member.user_id is None


# --- HTTP layer ---------------------------------------------------------------------------------------------------


def expected_status(candidate: str) -> int:
    """``RedeemIn.token`` is capped at 2048 characters, so an over-long token is a 422 from request
    validation; everything shorter reaches the handler and gets the one neutral answer."""
    return 422 if len(candidate) > TOKEN_MAX_LENGTH else 200


async def test_the_redeem_endpoint_never_answers_anything_but_submitted_or_422(db, org, member_client):
    _qaid, member, token = await mint(db, org)
    cases = rejected_corpus(token, random.Random(SEED))
    seen = {200: 0, 422: 0}
    for label, candidate in cases:
        r = await member_client.post(REDEEM_URL, json={"token": candidate})
        assert r.status_code < 500, f"{label}: {r.status_code} {r.text[:200]}"
        assert r.status_code == expected_status(candidate), f"{label}: {r.status_code} {r.text[:200]}"
        if r.status_code == 200:
            assert r.json() == {"status": "submitted"}
            assert r.headers["cache-control"] == "private, no-store"
        seen[r.status_code] += 1
    assert seen[200] > 200 and seen[422] >= 5  # both branches were really exercised
    await db.refresh(member)
    assert member.user_id is None


@pytest.mark.parametrize("length", [0, 1, 2047, 2048, 2049, 100_000, 1_000_000])
async def test_the_token_length_cap_is_enforced_at_the_edge(db, org, member_client, length):
    _qaid, member, _token = await mint(db, org)
    candidate = "A" * length
    r = await member_client.post(REDEEM_URL, json={"token": candidate})
    assert r.status_code == expected_status(candidate)
    assert r.status_code < 500
    if r.status_code == 200:
        assert r.json() == {"status": "submitted"}
    await db.refresh(member)
    assert member.user_id is None


@pytest.mark.parametrize("body", [
    {"token": 123}, {"token": None}, {"token": ["a"]}, {"token": {"a": 1}}, {"token": True},
    {}, {"Token": "x"},
])
async def test_a_non_string_or_missing_token_body_is_422_never_500(db, org, member_client, body):
    _qaid, member, _token = await mint(db, org)
    r = await member_client.post(REDEEM_URL, json=body)
    assert r.status_code == 422, r.text
    await db.refresh(member)
    assert member.user_id is None


async def test_unexpected_body_keys_are_ignored_not_rejected(db, org, member_client):
    """The redeem answer is meant to be indistinguishable whatever happens, so extra keys must not turn
    it into a different response."""
    _qaid, member, _token = await mint(db, org)
    r = await member_client.post(REDEEM_URL, json={"token": "junk", "extra": "y", "admin": True})
    assert r.status_code == 200 and r.json() == {"status": "submitted"}
    await db.refresh(member)
    assert member.user_id is None


async def test_an_out_of_range_member_id_over_http_is_still_submitted(db, org, member_client):
    """The router's catch-all is the only thing standing between the OverflowError above and a 500."""
    _qaid, member, _token = await mint(db, org)
    forged = forge({"j": "never-minted", "m": 10**400, "e": 0, "x": mct._ts(mct.utcnow()) + 3600})
    r = await member_client.post(REDEEM_URL, json={"token": forged})
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "submitted"}
    await db.refresh(member)
    assert member.user_id is None


async def test_a_re_encoded_token_over_http_links_once(db, org):
    qaid, member, token = await mint(db, org)
    holder = await mk_user(db, org.id, 70)
    body, sig, _payload = split_token(token)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        async with make_client(db, holder.id) as client:
            first = await client.post(REDEEM_URL, json={"token": token})
            again = await client.post(REDEEM_URL, json={"token": body + "." + sig + "="})
    assert first.status_code == 200 and again.status_code == 200
    assert first.json() == again.json() == {"status": "submitted"}
    await db.refresh(member)
    assert member.user_id == holder.id  # linked once, by the first spelling only


async def test_the_endpoint_still_redeems_a_real_link_after_the_storm(db, org):
    """Positive control for the whole file: the corpus is refused because it is wrong, not because the
    endpoint has stopped working."""
    qaid, member, token = await mint(db, org)
    recipient = await mk_user(db, org.id, 60)
    other = await mk_user(db, org.id, 61)
    async with make_client(db, other.id) as noise:
        for label, candidate in rejected_corpus(token, random.Random(SEED))[:60]:
            assert (await noise.post(REDEEM_URL, json={"token": candidate})).status_code < 500, label
    with scope_returns(qaid_scope(org.id, qaid.id)):
        async with make_client(db, recipient.id) as client:
            r = await client.post(REDEEM_URL, json={"token": token})
    assert r.status_code == 200 and r.json() == {"status": "submitted"}
    await db.refresh(member)
    assert member.user_id == recipient.id and member.claim_method == "claim_link"


def test_json_beyond_the_decoders_recursion_limit_is_an_invalid_token_not_an_exception(monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", CLAIM_SECRET)
    deep = b64(("[" * 500000 + "]" * 500000).encode())
    assert mct._parse(deep + "." + b64(b"\x00" * 32)) is None
