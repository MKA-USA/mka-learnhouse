"""MKA fork: identity parser, table-driven (spec A4 / B8)."""

import copy
import json
import random
import string

import pytest

from src.services.mka.identity_parser import (
    IdentityRules,
    MkaAttributes,
    load_rules,
    parse_identity,
)
from src.services.users.mka_profile import MAJLIS_TO_REGION

RULES = load_rules()

# Independent copy of the canonical lists so a bad rules edit cannot also fix its test.
LOCAL_DEPT_PREFIXES = {
    "tabligh": "tabligh", "tarbiyyat": "tarbiyyat", "maal": "maal",
    "sanat-o-tijarat": "sanat_o_tijarat", "sehat-e-jismani": "sehat_e_jismani",
    "ishaat": "ishaat", "khidmat-e-khalq": "khidmat_e_khalq",
    "tahrik-e-jadid": "tahrik_e_jadid", "tajneed": "tajneed", "taleem": "taleem",
    "nau-mubaeen": "nau_mubaeen", "amoomi": "amoomi",
    "amoor-e-tuluba": "amoor_e_tuluba", "waqar-e-amal": "waqar_e_amal",
    "mohasib": "mohasib", "rishtanata": "rishta_nata", "wasiyyat": "wasiyyat",
    "waqf-e-nau": "waqf_e_nau", "immigrants": "new_immigrants",
}
NATIONAL_DEPT_MAILBOXES = {**LOCAL_DEPT_PREFIXES, "atfal": "atfal"}
REGIONS = {
    "east": "East", "greatlakes": "Great Lakes", "gulf": "Gulf", "midwest": "Midwest",
    "newyorkmetro": "New York Metro", "northeast": "Northeast",
    "northwest": "Northwest", "southeast": "Southeast", "southwest": "Southwest",
    "virginia": "Virginia",
}


def _slug(name: str) -> str:
    return name.lower().replace(" ", "")


def _check(email, status, holder, level, dept, role, majlis, region, flags=(), rules=RULES):
    a = parse_identity(email, rules)
    assert (a.status, a.is_officeholder, a.level, a.department, a.role, a.majlis, a.region) == (
        status, holder, level, dept, role, majlis, region
    ), email
    for f in flags:
        assert f in a.flags, (email, f, a.flags)
    return a


M = "matched"
# (email, status, is_officeholder, level, department, role, majlis, region)
HAND_ROWS = [
    # --- every local department mailbox x Albany --------------------------------
    *[
        (f"{p}.albany@mkausa.org", M, True, "local", d, "nazim_dept", "Albany", "Northeast")
        for p, d in LOCAL_DEPT_PREFIXES.items()
    ],
    # --- every national mailbox ---------------------------------------------------
    *[
        (f"{p}@mkausa.org", M, True, "national", d, "mohtamim", None, None)
        for p, d in NATIONAL_DEPT_MAILBOXES.items()
    ],
    # --- national exact, non-department -------------------------------------------
    ("sadr@mkausa.org", M, True, "national", None, "sadr", None, None),
    ("legal@mkausa.org", M, True, "national", None, "national_staff", None, None),
    ("events@mkausa.org", M, True, "national", None, "national_staff", None, None),
    ("it@mkausa.org", M, True, "national", None, "national_staff", None, None),
    ("media@mkausa.org", M, True, "national", None, "national_staff", None, None),
    ("expense@mkausa.org", M, True, "national", None, "national_staff", None, None),
    # --- Aitmad / Motamid ------------------------------------------------------------
    ("motamid@mkausa.org", M, True, "national", "aitmad", "motamid", None, None),
    ("motamid.albany@mkausa.org", M, True, "local", "aitmad", "motamid", "Albany", "Northeast"),
    ("motamid.houston@mkausa.org", M, True, "local", "aitmad", "motamid", "Houston", "Gulf"),
    # --- qaid / naib qaid ---------------------------------------------------------------
    ("qaid.albany@mkausa.org", M, True, "local", None, "qaid", "Albany", "Northeast"),
    ("naibqaid.houston@mkausa.org", M, True, "local", None, "naib_qaid", "Houston", "Gulf"),
    ("qaid.northeast@mkausa.org", M, True, "regional", None, "regional_qaid", None, "Northeast"),
    # slug collision risks resolved through the known lists
    ("qaid.virginia@mkausa.org", M, True, "regional", None, "regional_qaid", None, "Virginia"),
    ("qaid.newyorkmetro@mkausa.org", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("qaid.gulf@mkausa.org", M, True, "regional", None, "regional_qaid", None, "Gulf"),
    ("qaid.northvirginia@mkausa.org", M, True, "local", None, "qaid", "North Virginia", "Virginia"),
    ("qaid.southvirginia@mkausa.org", M, True, "local", None, "qaid", "South Virginia", "Virginia"),
    ("qaid.longisland@mkausa.org", M, True, "local", None, "qaid", "Long Island", "New York Metro"),
    # --- special slugs -------------------------------------------------------------------------
    ("tabligh.syracuse-binghamton@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Syracuse-Binghamton", "Northeast"),
    ("tabligh.kansascity@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Kansas City", "Midwest"),
    ("tabligh.saintlouis@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Saint Louis", "Midwest"),
    ("tabligh.siliconvalley@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Silicon Valley", "Northwest"),
    ("tabligh.losangeles@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Los Angeles", "Southwest"),
    ("tabligh.longisland@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Long Island", "New York Metro"),
    ("tabligh.northjersey@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "North Jersey", "East"),
    ("tabligh.centraljersey@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Central Jersey", "East"),
    ("tabligh.northvirginia@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "North Virginia", "Virginia"),
    ("tabligh.southvirginia@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "South Virginia", "Virginia"),
    ("tabligh.fortworth@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Fort Worth", "Gulf"),
    ("tabligh.lasvegas@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Las Vegas", "Southwest"),
    ("tabligh.baypoint@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Bay Point", "Northwest"),
    ("tabligh.rtp@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "RTP", "Virginia"),
    ("tabligh.muqami@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Muqami", "Muqami"),
    # --- Atfal on the other domain ---------------------------------------------------------------------
    ("nazim.albany@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", "Albany", "Northeast"),
    ("murabbi.albany@atfalusa.org", M, True, "local", "atfal", "murabbi_atfal", "Albany", "Northeast"),
    ("nazim.syracuse@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", "Syracuse-Binghamton", "Northeast"),
    ("murabbi.syracuse@atfalusa.org", M, True, "local", "atfal", "murabbi_atfal", "Syracuse-Binghamton", "Northeast"),
    ("nazim.syracuse-binghamton@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", "Syracuse-Binghamton", "Northeast"),
    ("nazim.kansascity@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", "Kansas City", "Midwest"),
    ("murabbi.siliconvalley@atfalusa.org", M, True, "local", "atfal", "murabbi_atfal", "Silicon Valley", "Northwest"),
    # --- naib sadr personal-name entries ------------------------------------------------------------------
    ("mahmood.kauser@mkausa.org", M, True, "national", None, "naib_sadr", None, None),
    ("ashfaq.khan@mkausa.org", M, True, "national", None, "naib_sadr", None, None),
    ("abdul.naseer@mkausa.org", M, True, "national", None, "naib_sadr", None, None),
    ("ibrahim.chaudhry@mkausa.org", M, True, "national", None, "naib_sadr", None, None),
    # --- case / whitespace / plus addressing ------------------------------------------------------------------
    ("Tabligh.Albany@MKAUSA.ORG", M, True, "local", "tabligh", "nazim_dept", "Albany", "Northeast"),
    ("  tabligh.albany@mkausa.org  ", M, True, "local", "tabligh", "nazim_dept", "Albany", "Northeast"),
    ("\ttabligh.albany@mkausa.org\n", M, True, "local", "tabligh", "nazim_dept", "Albany", "Northeast"),
    ("tabligh.albany+x@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "Albany", "Northeast"),
    ("QAID.NORTHEAST+training@mkausa.org", M, True, "regional", None, "regional_qaid", None, "Northeast"),
    ("sadr+test@mkausa.org", M, True, "national", None, "sadr", None, None),
    ("NAZIM.Syracuse@AtfalUSA.org", M, True, "local", "atfal", "nazim_atfal", "Syracuse-Binghamton", "Northeast"),
    # --- rishtanata: parsed as Rishta Nata, flagged ---------------------------------------------------------------
    ("rishtanata.albany@mkausa.org", M, True, "local", "rishta_nata", "nazim_dept", "Albany", "Northeast"),
    # --- partial: role known, slug unknown / unconfirmed -------------------------------------------------------------
    ("tabligh.atlantis@mkausa.org", "partial", True, None, "tabligh", "nazim_dept", None, None),
    ("qaid.atlantis@mkausa.org", "partial", True, None, None, "qaid", None, None),
    # --- New York Metro Regional Qaid: explicit alias newyorkmetro.region@ (2026-10-05) + the qaid.{region} form -----
    ("newyorkmetro.region@mkausa.org", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("NEWYORKMETRO.REGION@MKAUSA.ORG", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("  NewYorkMetro.Region@mkausa.org \n", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("newyorkmetro.region+test@mkausa.org", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("qaid.newyorkmetro@mkausa.org", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("QAID.NewYorkMetro@mkausa.org", M, True, "regional", None, "regional_qaid", None, "New York Metro"),
    ("newyorkmetro.region@atfalusa.org", "unrecognized", None, None, None, None, None, None),
    ("newyorkmetro.region@example.com", "not_applicable", False, None, None, None, None, None),
    ("east.region@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("newyorkmetro.region2@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("newyorkmetro.regions@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("newyorkmetro.region.x@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("region.newyorkmetro@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("naibqaid.northeast@mkausa.org", M, True, "regional", None, "naib_qaid", None, "Northeast"),
    ("naibqaid.newyorkmetro@mkausa.org", M, True, "regional", None, "naib_qaid", None, "New York Metro"),
    ("naibqaid.albany@mkausa.org", M, True, "local", None, "naib_qaid", "Albany", "Northeast"),
    ("naibqaid.atlantis@mkausa.org", "partial", True, None, None, "naib_qaid", None, None),
    ("tabligh.northeast@mkausa.org", M, True, "regional", "tabligh", "regional_nazim_dept", None, "Northeast"),
    ("tabligh.syracuse@mkausa.org", "partial", True, None, "tabligh", "nazim_dept", None, None),
    ("nazim.atlantis@atfalusa.org", "partial", True, None, "atfal", "nazim_atfal", None, None),
    ("nazim.northeast@atfalusa.org", "matched", True, "regional", "atfal", "regional_nazim_dept", None, "Northeast"),
    # --- unrecognized: officeholder domain, no rule -------------------------------------------------------------------
    ("john.smith@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("jsmith@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("a.b.c@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh.albany.extra@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("bogus.albany@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("nazim.albany@mkausa.org", "unrecognized", None, None, None, None, None, None),   # nazim only on atfalusa.org
    ("tabligh.albany@atfalusa.org", "unrecognized", None, None, None, None, None, None),  # tabligh only on mkausa.org
    ("qaid.albany@atfalusa.org", "unrecognized", None, None, None, None, None, None),
    ("sadr@atfalusa.org", "unrecognized", None, None, None, None, None, None),
    ("atfal@atfalusa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh.@mkausa.org", "unrecognized", None, None, None, None, None, None),
    (".albany@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh..albany@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh.al bany@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("+x@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh.Albany-x@mkausa.org", "partial", True, None, "tabligh", "nazim_dept", None, None),
    # --- not applicable: other domains --------------------------------------------------------------------------------------
    ("someone@gmail.com", "not_applicable", False, None, None, None, None, None),
    ("tabligh.albany@gmail.com", "not_applicable", False, None, None, None, None, None),
    ("tabligh.albany@mkausa.com", "not_applicable", False, None, None, None, None, None),
    ("tabligh.albany@mail.mkausa.org", "not_applicable", False, None, None, None, None, None),   # subdomain
    ("tabligh.albany@mkausa.org.evil.com", "not_applicable", False, None, None, None, None, None),
    ("tabligh.albany@evilmkausa.org", "not_applicable", False, None, None, None, None, None),
    ("nazim.albany@atfalusa.com", "not_applicable", False, None, None, None, None, None),
    ("sadr@example.org", "not_applicable", False, None, None, None, None, None),
    # --- malformed ------------------------------------------------------------------------------------------------------------
    ("", "unrecognized", None, None, None, None, None, None),
    ("   ", "unrecognized", None, None, None, None, None, None),
    ("a@@b", "unrecognized", None, None, None, None, None, None),
    ("@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("tabligh.albany@", "unrecognized", None, None, None, None, None, None),
    ("tabligh.albany", "unrecognized", None, None, None, None, None, None),
    ("tabligh.albany@mkausa.org@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("not an email", "unrecognized", None, None, None, None, None, None),
]

# Every Majlis as a local Qaid (expected computed independently from the map).
QAID_ROWS = [
    (f"qaid.{_slug(m)}@mkausa.org", M, True, "local", None, "qaid", m, r)
    for m, r in MAJLIS_TO_REGION.items()
]
# Every region as a Regional Qaid.
REGION_ROWS = [
    (f"qaid.{s}@mkausa.org", M, True, "regional", None, "regional_qaid", None, n)
    for s, n in REGIONS.items()
]
# Regional department officeholders: {dept}.{region}@mkausa.org for every dept x region.
# (Derived from Thinkific regional directories; pattern UNCONFIRMED by the user.)
REGIONAL_DEPT_ROWS = [
    (f"{p}.{s}@mkausa.org", M, True, "regional", d, "regional_nazim_dept", None, n)
    for p, d in LOCAL_DEPT_PREFIXES.items() for s, n in REGIONS.items()
] + [
    (f"motamid.{s}@mkausa.org", M, True, "regional", "aitmad", "regional_motamid", None, n)
    for s, n in REGIONS.items()
] + [
    ("mohasib.east@mkausa.org", M, True, "regional", "mohasib", "regional_nazim_dept", None, "East"),
    ("sehat-e-jismani.northwest@mkausa.org", M, True, "regional", "sehat_e_jismani", "regional_nazim_dept", None, "Northwest"),
    ("tabligh.virginia@mkausa.org", M, True, "regional", "tabligh", "regional_nazim_dept", None, "Virginia"),
    ("tabligh.northvirginia@mkausa.org", M, True, "local", "tabligh", "nazim_dept", "North Virginia", "Virginia"),
    ("Tabligh.GreatLakes+x@MKAUSA.ORG", M, True, "regional", "tabligh", "regional_nazim_dept", None, "Great Lakes"),
    ("rishtanata.gulf@mkausa.org", M, True, "regional", "rishta_nata", "regional_nazim_dept", None, "Gulf"),
    ("tabligh.newyorkmetro@mkausa.org", M, True, "regional", "tabligh", "regional_nazim_dept", None, "New York Metro"),
]

# Every Majlis as Atfal Nazim (alias for Syracuse covered above).
ATFAL_ROWS = [
    (f"nazim.{_slug(m)}@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", m, r)
    for m, r in MAJLIS_TO_REGION.items()
]

# Muqami: the national Mohtamim Muqami mailbox AND its own chapter + region (one entity).
_MQ_LOCAL = ("local", "Muqami", "Muqami")
MUQAMI_ROWS = [
    ("muqami@mkausa.org", M, True, "national", "muqami", "mohtamim", "Muqami", "Muqami"),
    ("MUQAMI@MKAUSA.ORG", M, True, "national", "muqami", "mohtamim", "Muqami", "Muqami"),
    ("  muqami@mkausa.org\n", M, True, "national", "muqami", "mohtamim", "Muqami", "Muqami"),
    ("muqami+x@mkausa.org", M, True, "national", "muqami", "mohtamim", "Muqami", "Muqami"),
    ("qaid.muqami@mkausa.org", M, True, "local", None, "qaid", "Muqami", "Muqami"),
    ("Qaid.Muqami@MKAUSA.org", M, True, "local", None, "qaid", "Muqami", "Muqami"),
    ("naibqaid.muqami@mkausa.org", M, True, "local", None, "naib_qaid", "Muqami", "Muqami"),
    *[
        (f"{p}.muqami@mkausa.org", M, True, "local", d, "motamid" if p == "motamid" else "nazim_dept", "Muqami", "Muqami")
        for p, d in {**LOCAL_DEPT_PREFIXES, "motamid": "aitmad"}.items()
    ],
    ("nazim.muqami@atfalusa.org", M, True, "local", "atfal", "nazim_atfal", "Muqami", "Muqami"),
    ("murabbi.muqami@atfalusa.org", M, True, "local", "atfal", "murabbi_atfal", "Muqami", "Muqami"),
    # junk stays unrecognized: muqami is not a department prefix
    ("muqami.x@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("muqami.muqami@mkausa.org", "unrecognized", None, None, None, None, None, None),
    ("muqami@atfalusa.org", "unrecognized", None, None, None, None, None, None),
]

ALL_ROWS = MUQAMI_ROWS + HAND_ROWS + QAID_ROWS + REGION_ROWS + REGIONAL_DEPT_ROWS + ATFAL_ROWS


def test_matrix_size():
    assert len(ALL_ROWS) >= 150
    assert len(MAJLIS_TO_REGION) == 52


@pytest.mark.parametrize("row", ALL_ROWS, ids=[r[0] or "<empty>" for r in ALL_ROWS])
def test_parse_matrix(row):
    _check(*row)


# --- flags / titles / source -------------------------------------------------------------------------

def test_rishtanata_flagged_shared_mailbox():
    a = _check("rishtanata.albany@mkausa.org", M, True, "local", "rishta_nata", "nazim_dept", "Albany", "Northeast")
    assert "shared_mailbox_note" in a.flags
    b = parse_identity("tabligh.albany@mkausa.org", RULES)
    assert "shared_mailbox_note" not in b.flags


def test_atfal_amoor_e_tuluba_not_swapped():
    assert parse_identity("atfal@mkausa.org", RULES).department == "atfal"
    assert parse_identity("amoor-e-tuluba@mkausa.org", RULES).department == "amoor_e_tuluba"
    assert parse_identity("amoor-e-tuluba.albany@mkausa.org", RULES).department == "amoor_e_tuluba"
    # atfal has no local mkausa.org mailbox; its local roles are on atfalusa.org
    assert parse_identity("atfal.albany@mkausa.org", RULES).status == "unrecognized"


def test_muqami_national_officeholder_is_multi_level():
    a = parse_identity("muqami@mkausa.org", RULES)
    assert a.status == "matched" and a.level == "national" and a.department == "muqami"
    assert a.role_title == "Mohtamim Muqami" and (a.majlis, a.region) == ("Muqami", "Muqami")
    assert a.flags == []  # muqami_unconfirmed / needs_review are gone
    assert RULES.raw["departments"][-1] == {"key": "muqami", "name": "Muqami", "has_course": False}
    assert "muqami" in RULES.department_names  # admin overrides may name it
    assert "muqami_unconfirmed" not in json.dumps(RULES.raw)


def test_muqami_local_roles_are_chapter_and_region_not_ambiguous():
    assert parse_identity("qaid.muqami@mkausa.org", RULES).role_title == "Qaid"
    for e in ("qaid.muqami@mkausa.org", "tabligh.muqami@mkausa.org", "motamid.muqami@mkausa.org"):
        a = parse_identity(e, RULES)
        assert a.status == "matched" and a.level == "local" and "ambiguous_slug" not in a.flags
        assert (a.majlis, a.region) == ("Muqami", "Muqami")


def test_same_entity_region_and_majlis_is_not_a_collision():
    # Even if a rules edit lists Muqami as a region slug, Region == Majlis -> local, never ambiguous.
    raw = copy.deepcopy(RULES.raw)
    raw["regions"]["muqami"] = "Muqami"
    assert "muqami" in raw["same_entity_slugs"]
    rules = IdentityRules.from_dict(raw, MAJLIS_TO_REGION)
    # without the explicit same-entity declaration the overlap is (correctly) ambiguous
    undeclared = copy.deepcopy(raw)
    undeclared["same_entity_slugs"] = []
    assert parse_identity("qaid.muqami@mkausa.org", IdentityRules.from_dict(undeclared, MAJLIS_TO_REGION)).status == "ambiguous"
    assert rules.collisions() == []
    for e in ("qaid.muqami@mkausa.org", "tabligh.muqami@mkausa.org"):
        a = parse_identity(e, rules)
        assert (a.status, a.level, a.majlis, a.region) == ("matched", "local", "Muqami", "Muqami")


def test_unconfirmed_slug_mechanism_kept_but_empty():
    assert RULES.raw["unconfirmed_slugs"] == [] and RULES.unconfirmed_slugs == set()
    raw = copy.deepcopy(RULES.raw)
    raw["unconfirmed_slugs"] = ["madeup"]
    a = parse_identity("tabligh.madeup@mkausa.org", IdentityRules.from_dict(raw, MAJLIS_TO_REGION))
    assert a.status == "partial" and "needs_review" in a.flags and a.majlis is None


def test_newyorkmetro_region_alias():
    a = parse_identity("newyorkmetro.region@mkausa.org", RULES)
    assert (a.status, a.level, a.role, a.role_title, a.region, a.majlis, a.department) == (
        "matched", "regional", "regional_qaid", "Regional Qaid", "New York Metro", None, None)
    assert a.flags == []
    b = parse_identity("qaid.newyorkmetro@mkausa.org", RULES)
    assert (b.role_title, b.region) == (a.role_title, a.region)
    # the alias is explicit data, not a generalised {region}.region pattern
    assert set(RULES.domains["mkausa.org"]["regional_mailbox_aliases"]) == {"newyorkmetro.region"}
    assert "regional_mailbox_aliases" not in RULES.domains["atfalusa.org"]
    assert RULES.collisions() == []


def test_alias_to_unknown_region_fails_closed():
    raw = copy.deepcopy(RULES.raw)
    raw["domains"]["mkausa.org"]["regional_mailbox_aliases"]["east.region"] = {"region": "nowhere", "department": None, "role": "regional_qaid"}
    r = IdentityRules.from_dict(raw, MAJLIS_TO_REGION)
    assert parse_identity("east.region@mkausa.org", r).status == "unrecognized"
    raw["domains"]["mkausa.org"]["regional_mailbox_aliases"]["east.region"]["region"] = "east"
    assert parse_identity("east.region@mkausa.org", IdentityRules.from_dict(raw, MAJLIS_TO_REGION)).region == "East"


def test_newyorkmetro_region_slug_gone_from_rules():
    assert "newyorkmetro-region" not in json.dumps(RULES.raw)


def test_regional_department_title_and_counts():
    assert len(REGIONAL_DEPT_ROWS) >= 40
    a = parse_identity("mohasib.east@mkausa.org", RULES)
    assert a.role_title == "Regional Nazim Mohasib" and a.level == "regional" and a.majlis is None


def test_titles():
    assert parse_identity("tabligh.albany@mkausa.org", RULES).role_title == "Nazim Tabligh"
    assert parse_identity("tabligh@mkausa.org", RULES).role_title == "Mohtamim Tabligh"
    assert parse_identity("qaid.northeast@mkausa.org", RULES).role_title == "Regional Qaid"
    assert parse_identity("qaid.albany@mkausa.org", RULES).role_title == "Qaid"
    assert parse_identity("motamid@mkausa.org", RULES).role_title == "National Motamid"
    assert parse_identity("motamid.albany@mkausa.org", RULES).role_title == "Motamid"
    assert parse_identity("nazim.albany@atfalusa.org", RULES).role_title == "Nazim Atfal"
    assert parse_identity("someone@gmail.com", RULES).role_title is None


def test_source_is_parser():
    assert parse_identity("tabligh.albany@mkausa.org", RULES).source == "parser"


def test_to_dict_roundtrip_is_json_serialisable():
    d = parse_identity("tabligh.albany@mkausa.org", RULES).to_dict()
    assert json.loads(json.dumps(d)) == d
    assert set(d) == {
        "status", "is_officeholder", "level", "department", "role", "role_title",
        "majlis", "region", "source", "flags",
    }


# --- collisions ---------------------------------------------------------------------------------

def _rules_with_extra_majlis(extra: dict) -> IdentityRules:
    return IdentityRules.from_dict(
        copy.deepcopy(RULES.raw), {**MAJLIS_TO_REGION, **extra}
    )


def test_synthetic_collision_is_ambiguous_never_guessed():
    # A Majlis literally named "Gulf" collides with the Gulf region slug.
    rules = _rules_with_extra_majlis({"Gulf": "Gulf"})
    a = parse_identity("qaid.gulf@mkausa.org", rules)
    assert a.status == "ambiguous"
    assert a.level is None and a.majlis is None and a.region is None and a.role is None
    assert a.is_officeholder is True
    assert "ambiguous_slug" in a.flags
    # department prefixes now have regional roles too: also ambiguous, never guessed
    b = parse_identity("tabligh.gulf@mkausa.org", rules)
    assert b.status == "ambiguous" and b.level is None and b.region is None and b.majlis is None
    # since rules 2026.5 atfalusa.org nazim./murabbi. have a regional role too: the same slug is ambiguous there as well
    c = parse_identity("nazim.gulf@atfalusa.org", rules)
    assert c.status == "ambiguous" and c.level is None and c.majlis is None


def test_default_rules_have_no_collisions():
    assert RULES.collisions() == []


def test_collisions_reports_overlap():
    rules = _rules_with_extra_majlis({"Virginia": "Virginia"})
    assert rules.collisions() == ["virginia"]


# --- robustness ----------------------------------------------------------------------------------

@pytest.mark.parametrize("junk", [None, 0, 1.5, [], {}, b"tabligh.albany@mkausa.org", object()])
def test_non_string_input_never_raises(junk):
    a = parse_identity(junk, RULES)
    assert isinstance(a, MkaAttributes) and a.status == "unrecognized"


def test_parser_never_raises_on_fuzz_and_is_deterministic():
    rng = random.Random(1234)
    alphabet = string.printable + "éم‮\x00"
    for _ in range(3000):
        s = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        a = parse_identity(s, RULES)
        assert a.status in {"matched", "partial", "ambiguous", "unrecognized", "not_applicable"}
        assert parse_identity(s, RULES).to_dict() == a.to_dict()
    for _ in range(1000):
        s = rng.choice(["tabligh", "qaid", "nazim", "x", ""]) + rng.choice([".", "..", "+", ""]) + \
            rng.choice(["albany", "northeast", "", "x y"]) + rng.choice(["@mkausa.org", "@atfalusa.org", "@", ""])
        parse_identity(s, RULES)


def test_parser_swallows_internal_errors():
    broken = IdentityRules.from_dict(copy.deepcopy(RULES.raw), MAJLIS_TO_REGION)
    broken.domains = None  # type: ignore[assignment]
    assert parse_identity("tabligh.albany@mkausa.org", broken).status == "unrecognized"


def test_non_ascii_never_matches():
    cyr = "\u0430"
    assert parse_identity(f"tabligh.{cyr}lbany@mkausa.org", RULES).status == "unrecognized"
    assert parse_identity("tabligh.albany\uff20mkausa.org", RULES).status == "unrecognized"
    assert parse_identity(f"t{cyr}bligh.albany@mkausa.org", RULES).status == "unrecognized"
    # KELVIN SIGN lowercases INTO ascii: must still be rejected
    assert parse_identity("qaid.albany@m\u212ausa.org", RULES).status == "unrecognized"
    assert parse_identity("qaid.albany@mkausa.org", RULES).status == "matched"


# --- rules file integrity -------------------------------------------------------------------------

def test_rules_version_and_domains():
    assert RULES.version == "2026.6"
    assert set(RULES.domains) == {"mkausa.org", "atfalusa.org"}


def test_every_rule_department_is_canonical():
    keys = {d["key"] for d in RULES.raw["departments"]}
    assert len(keys) == 22  # 21 course departments + muqami (has_course: false)
    assert {d["key"] for d in RULES.raw["departments"] if d.get("has_course") is False} == {"muqami"}
    for dom in RULES.raw["domains"].values():
        for table in ("local_prefixes", "national_exact", "personal_mailboxes"):
            for e in dom[table].values():
                assert e.get("department") is None or e["department"] in keys


def test_every_rule_role_has_a_title():
    titles = RULES.raw["role_titles"]
    for dom in RULES.raw["domains"].values():
        for table in ("local_prefixes", "national_exact", "personal_mailboxes"):
            for e in dom[table].values():
                for r in (e.get("role"), e.get("regional")):
                    if r:
                        assert r in titles, r


def test_region_names_exist_in_majlis_map():
    assert set(RULES.raw["regions"].values()) <= set(MAJLIS_TO_REGION.values())


def test_slug_aliases_point_to_real_majlis():
    for dom in RULES.raw["domains"].values():
        for target in dom["slug_aliases"].values():
            assert target in MAJLIS_TO_REGION
    for target in RULES.raw["slug_aliases"].values():
        assert target in MAJLIS_TO_REGION


def test_amoor_e_tuluba_and_atfal_national_mailboxes_in_rules():
    nat = RULES.raw["domains"]["mkausa.org"]["national_exact"]
    assert nat["atfal"]["department"] == "atfal"
    assert nat["amoor-e-tuluba"]["department"] == "amoor_e_tuluba"


# --- rules 2026.4: Naib Mohtamim vocabulary (identity sync spec 2026-10-07) -------------------------

def test_naib_mohtamim_is_a_known_role_with_a_title():
    assert RULES.title("naib_mohtamim", "national", "tabligh") == "Naib Mohtamim Tabligh"
    from src.services.mka import attributes as attrs

    layer = attrs.validate_layer({"role": "naib_mohtamim", "level": "national", "department": "tabligh"}, RULES)
    assert layer["role"] == "naib_mohtamim"  # a roster / admin override can now carry it


def test_rules_2026_4_differs_from_2026_3_only_by_the_naib_additions():
    import copy

    from src.services.mka.identity_parser import load_rules

    old, new = copy.deepcopy(load_rules("2026.3").raw), copy.deepcopy(load_rules("2026.4").raw)
    assert new["role_titles"].pop("naib_mohtamim") == "Naib Mohtamim {department}"
    assert new["domains"]["mkausa.org"]["local_prefixes"]["naibqaid"].pop("regional") == "naib_qaid"
    new["version"] = old["version"]
    assert new == old


# --- rules 2026.5: office-mailbox shapes found in the real roster ----------------------------------

def test_rules_2026_5_differs_from_2026_4_only_by_the_roster_mailbox_additions():
    old, new = copy.deepcopy(load_rules("2026.4").raw), copy.deepcopy(load_rules("2026.5").raw)
    assert new["role_titles"].pop("regional_murabbi_atfal") == "Regional Murabbi Atfal"
    mka, atfal = new["domains"]["mkausa.org"], new["domains"]["atfalusa.org"]
    for p in ("naibqaid2", "naibqaid3"):
        assert mka["local_prefixes"].pop(p) == mka["local_prefixes"]["naibqaid"]
    assert mka["personal_mailboxes"].pop("additional.maal") == {"department": "maal", "role": "mohtamim"}
    for prefix, role in (("nazim", "regional_nazim_dept"), ("murabbi", "regional_murabbi_atfal")):
        assert atfal["local_prefixes"][prefix].pop("regional") == role
        assert atfal["local_prefixes"][prefix].pop("counterpart_regional") is False  # keeps counterparts output unchanged
    new["version"] = old["version"]
    assert new == old


@pytest.mark.parametrize("prefix", ["naibqaid", "naibqaid2", "naibqaid3"])
def test_naibqaid_numbered_mailboxes_behave_like_naibqaid(prefix):
    local = parse_identity(f"{prefix}.albany@mkausa.org", RULES)
    assert (local.status, local.level, local.role, local.department, local.majlis) == ("matched", "local", "naib_qaid", None, "Albany")
    assert local.role_title == "Naib Qaid"
    regional = parse_identity(f"{prefix}.northeast@mkausa.org", RULES)
    assert (regional.status, regional.level, regional.role, regional.region) == ("matched", "regional", "naib_qaid", "Northeast")


@pytest.mark.parametrize("prefix,role,title", [
    ("nazim", "regional_nazim_dept", "Regional Nazim Atfal"),
    ("murabbi", "regional_murabbi_atfal", "Regional Murabbi Atfal"),
])
def test_atfalusa_regional_mailboxes(prefix, role, title):
    a = parse_identity(f"{prefix}.northeast@atfalusa.org", RULES)
    assert (a.status, a.level, a.department, a.role, a.role_title, a.region, a.majlis) == (
        "matched", "regional", "atfal", role, title, "Northeast", None)


def test_atfalusa_local_prefixes_unchanged():
    for prefix, role, title in (("nazim", "nazim_atfal", "Nazim Atfal"), ("murabbi", "murabbi_atfal", "Murabbi Atfal")):
        a = parse_identity(f"{prefix}.albany@atfalusa.org", RULES)
        assert (a.status, a.level, a.department, a.role, a.role_title, a.majlis, a.region) == (
            "matched", "local", "atfal", role, title, "Albany", "Northeast")
    assert set(RULES.domains["atfalusa.org"]["local_prefixes"]) == {"nazim", "murabbi"}


def test_additional_maal_is_the_national_maal_mohtamim():
    a = parse_identity("additional.maal@mkausa.org", RULES)
    assert (a.status, a.level, a.department, a.role, a.role_title, a.majlis, a.region) == (
        "matched", "national", "maal", "mohtamim", "Mohtamim Maal", None, None)


# --- rules 2026.6: Zaeem (halqa leader) office mailboxes: zaeem.{majlis}.{halqa}@mkausa.org -----------------------

# Every real shape found in the 2026-27 Reporting Center "Halqa Jaat" sheet (role mailboxes only): majlis slug -> Majlis.
ZAEEM_SHAPES = [
    ("zaeem.chicago.vanburen@mkausa.org", "Chicago", "Midwest"),
    ("zaeem.chicago.baituljaamay@mkausa.org", "Chicago", "Midwest"),
    ("zaeem.harrisburg.mechanicsburg@mkausa.org", "Harrisburg", "East"),
    ("zaeem.losangeles.east@mkausa.org", "Los Angeles", "Southwest"),
    ("zaeem.losangeles.sandiego@mkausa.org", "Los Angeles", "Southwest"),
    ("zaeem.muqami.annearundelcounty@mkausa.org", "Muqami", "Muqami"),
    ("zaeem.muqami.pgcounty@mkausa.org", "Muqami", "Muqami"),
    ("zaeem.northjersey.middletown@mkausa.org", "North Jersey", "East"),
    ("zaeem.northvirginia.pwc@mkausa.org", "North Virginia", "Virginia"),
    ("zaeem.rochester.buffalo@mkausa.org", "Rochester", "Northeast"),
    ("zaeem.southvirginia.woodbridgenorth@mkausa.org", "South Virginia", "Virginia"),
]


@pytest.mark.parametrize("email,majlis,region", ZAEEM_SHAPES)
def test_zaeem_mailbox_is_a_local_officeholder_of_its_majlis(email, majlis, region):
    a = parse_identity(email, RULES)
    assert (a.status, a.is_officeholder, a.level, a.department, a.role, a.role_title, a.majlis, a.region) == (
        "matched", True, "local", None, "zaeem", "Zaeem", majlis, region)


def test_zaeem_halqa_segment_is_ignored_and_case_and_plus_tag_are_normalised():
    a = parse_identity("zaeem.chicago.noor@mkausa.org", RULES)
    assert parse_identity("ZAEEM.Chicago.Sadiq+x@MKAUSA.org", RULES) == a


@pytest.mark.parametrize("email", [
    "zaeem.chicago@mkausa.org",              # halqa prefix needs the halqa segment
    "zaeem@mkausa.org",                      # no national zaeem mailbox
    "zaeem.northeast.foo@mkausa.org",        # a Region is not a Majlis
    "zaeem.atlantis.foo@mkausa.org",         # unknown Majlis: fail closed, never partial
    "zaeem.chicago.foo.bar@mkausa.org",      # too many segments
    "zaeem.chicago.@mkausa.org",             # empty halqa
    "zaeem..foo@mkausa.org",                 # empty majlis
    "zaeemkhan@mkausa.org",                  # lookalike, no dot
    "zaeem.chicago.noor@gmail.com",          # personal domain
    "zaeem.losangeles.orangecounty",         # the sheet row that lacks a domain
    "zaeem.chicago.noor@atfalusa.org",       # zaeem is an mkausa.org office only
    "qaid.chicago.noor@mkausa.org",          # three segments are only for halqa prefixes
    "tabligh.chicago.noor@mkausa.org",
    "zaeem.chicago.no%or@mkausa.org",        # halqa segment must be [a-z0-9-]
    'zaeem.chicago.no"or@mkausa.org',
    "zaeem.chicago.no_or@mkausa.org",
    "zaeem.chicago.n\u00f6or@mkausa.org",
    "zaeem.chicago.no'or@mkausa.org",
])
def test_non_zaeem_shapes_are_not_officeholders(email):
    a = parse_identity(email, RULES)
    assert a.is_officeholder is not True, (email, a)


def test_zaeem_domain_outside_mkausa_is_not_applicable_or_unrecognized():
    assert parse_identity("zaeem.chicago.noor@gmail.com", RULES).status == "not_applicable"
    assert parse_identity("zaeem.chicago.noor@atfalusa.org", RULES).status == "unrecognized"


def test_existing_two_segment_shapes_unchanged_by_halqa_support():
    assert parse_identity("qaid.albany@mkausa.org", RULES).level == "local"
    assert parse_identity("qaid.northeast@mkausa.org", RULES).level == "regional"
    assert parse_identity("tabligh.chicago@mkausa.org", RULES).department == "tabligh"


def test_rules_2026_6_differs_from_2026_5_only_by_the_zaeem_addition():
    old, new = copy.deepcopy(load_rules("2026.5").raw), copy.deepcopy(RULES.raw)
    assert new["role_titles"].pop("zaeem") == "Zaeem"
    assert new["domains"]["mkausa.org"]["local_prefixes"].pop("zaeem") == {"department": None, "role": "zaeem", "halqa": True}
    for r in (old, new):
        r["version"] = ""
        r["domains"]["mkausa.org"].pop("_comment_prefixes")
    assert new == old


def test_zaeem_halqa_segment_allows_digits_and_hyphen():
    for halqa in ("noor", "halqa-2", "9"):
        assert parse_identity(f"zaeem.chicago.{halqa}@mkausa.org", RULES).role == "zaeem"
