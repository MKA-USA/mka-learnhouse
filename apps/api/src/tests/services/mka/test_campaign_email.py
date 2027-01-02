"""MKA fork: the course campaign emails (golden snapshots, escaping, wording).

Regenerate the goldens deliberately with ``UPDATE_GOLDEN=1`` and REVIEW the diff: a missing golden fails."""

import os
import re
from datetime import date
from pathlib import Path

import pytest

from src.services.mka import campaign_email as ce
from src.services.mka.campaign_people import CourseState, Person

GOLDEN = Path(__file__).parent / "golden"
TODAY = date(2027, 1, 21)
DUE = date(2027, 1, 31)
URL = "https://ilm.example.org/course/abc"


def card(**kw):
    base = dict(title="Leadership Cybersecurity | Core", description="Protect member information.", image_url="https://x.example/i.jpg",
                status="not_started", lessons_done=0, lessons_total=13, due_on=DUE, url=URL)
    return ce.Card(**{**base, **kw})


def mail(cards, **kw):
    base = dict(subject="Your courses", intro="Please finish.", role_title="Mohtamim Taleem", email="taleem@mkausa.org",
                signed_in=True, cards=cards, today=TODAY, contact="it@mkausa.org")
    return ce.render_campaign(**{**base, **kw})


def check_golden(name, out):
    path = GOLDEN / f"campaign_{name}.golden.txt"
    body = f"SUBJECT: {out.subject}\n\nTEXT:\n{out.text}\n\nHTML:\n{out.html}\n"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(body, encoding="utf-8")
    assert path.exists(), f"missing golden {path.name}; run with UPDATE_GOLDEN=1 and review it"
    assert body == path.read_text(encoding="utf-8")


SIGNOFF = dict(title="Officeholders Foundation Course", status="signoff_needed", lessons_done=14, lessons_total=14)


def test_golden_one_first_time():
    check_golden("one_first_time", mail([card()], signed_in=False))


def test_golden_two():
    check_golden("two", mail([card(status="in_progress", lessons_done=5), card(**SIGNOFF)]))


def test_golden_overdue():
    check_golden("overdue", mail([card(status="in_progress", lessons_done=5, image_url=None)], today=date(2027, 2, 3)))


def test_cards_sorted_and_labelled():
    out = mail([card(title="Zakat", due_on=date(2027, 2, 9)), card(title="B course", status="in_progress", lessons_done=5),
                card(title="A course", status="signoff_needed"), card(title="Late", due_on=date(2027, 1, 17))])
    titles = ["Late", "A course", "B course", "Zakat"]
    assert [m for m in re.findall(r'<h2 class="title"[^>]*>([^<]+)</h2>', out.html)] == titles
    for body in (out.html, out.text):
        for phrase in ("Not started, 13 lessons", "5 of 13 lessons done", "Lessons done, sign-off needed", "Due Sunday, January 31",
                       "Was due Sunday, January 17", "Start the course", "Sign off", "Continue the course"):
            assert phrase in body


def test_first_time_block_only_when_never_signed_in():
    new, known = mail([card()], signed_in=False), mail([card()])
    for body in (new.html, new.text):
        assert body.index("Choose Google") < body.index("Protect member information.") and "taleem@mkausa.org" in body
    assert "won't show this course." in new.text
    assert "won't show these courses." in mail([card(), card(**SIGNOFF)], signed_in=False).text
    assert "Choose Google" not in known.html + known.text and "taleem@mkausa.org" not in known.html + known.text


def test_user_text_is_literal():
    out = mail([card(title='A | B <script>&"', description='<img src=x onerror="1">')], intro="One <b>\nTwo", subject="Hi\r\nBcc: x@y.z",
               role_title="<i>Sadr</i>", email='a"><script>@mkausa.org', signed_in=False)
    assert "<script" not in out.html and "onerror=\"1\"" not in out.html and "<i>" not in out.html
    assert "One &lt;b&gt;<br>Two" in out.html and "A | B &lt;script&gt;&amp;&quot;" in out.html
    assert 'A | B <script>&"' in out.text and "One <b>\nTwo" in out.text
    assert "\n" not in out.subject and "\r" not in out.subject


def test_works_without_images():
    out = mail([card(image_url=None)], logo_url=None)
    assert "<img" not in out.html
    for phrase in ("Leadership Cybersecurity | Core", "Due Sunday, January 31", "Start the course", ce.ORG_NAME):
        assert phrase in out.html


def test_logo_has_name_as_alt_text():
    assert f'alt="{ce.ORG_NAME}"' in mail([card()], logo_url="https://x.example/logo.png").html


def test_no_cards_raises():
    with pytest.raises(ValueError):
        mail([])


@pytest.mark.parametrize("cards, today, expected", [
    ([card()], TODAY, "10 days left to finish Leadership Cybersecurity"),
    ([card()], date(2027, 1, 30), "Leadership Cybersecurity is due tomorrow"),
    ([card()], DUE, "Leadership Cybersecurity is due today"),
    ([card()], date(2027, 2, 1), "Leadership Cybersecurity is overdue"),
    ([card(title="x" * 60)], TODAY, "10 days left to finish your course"),
    ([card(title="x" * 60)], DUE, "Your course is due today"),
    ([card(), card(**SIGNOFF)], TODAY, "10 days left to finish two courses"),
    ([card(), card(**SIGNOFF)], date(2027, 2, 1), "Two courses are overdue"),
    ([card(), card(due_on=date(2027, 2, 28))], TODAY, "Two courses to finish, the first in 10 days"),
    ([card(), card(due_on=date(2027, 2, 28))], DUE, "Two courses to finish, the first today"),
    ([card(), card(due_on=date(2027, 1, 3))], TODAY, "One of your two courses is overdue"),
])
def test_headline(cards, today, expected):
    out = mail(cards, today=today)
    assert out.text.startswith(expected + "\n") and f">{expected}</h1>" in out.html


def person(uid, title, signed_in, *courses):
    return Person(uid, f"p{uid}@mkausa.org", title, "Taleem", signed_in, courses)


def state(status="not_started", done=0, due=DUE, title="Cyber"):
    return CourseState(1, title, due, status, done, 13)


ROWS = [person(1, "Mohtamim Maal", True, state("in_progress", 5), state(due=date(2027, 1, 3), title="Foundation")),
        person(2, "Mohtamim <Atfal>", False, state()), person(3, "", False, state()), person(4, "Mohtamim Umumi", True, state("finished", 13))]
COUNTS = dict(never_signed_in=2, not_started=0, in_progress=1, finished=1)


def leaders(rows=ROWS, counts=COUNTS):
    return ce.render_escalation(campaign_name="January courses", rows=rows, counts=counts, today=TODAY, url="https://ilm.example.org/dash/campaigns/1")


def test_escalation_lists_role_titles():
    out = leaders()
    assert out.subject == "January courses: 3 of 4 still to finish"
    assert "Mohtamim <Atfal> (p2@mkausa.org). Never signed in" in out.text and "Mohtamim &lt;Atfal&gt;" in out.html
    assert "Cyber: 5 of 13 lessons done, due Jan 31" in out.text and "Foundation: not started, 13 lessons, was due Jan 3" in out.text
    assert "p3@mkausa.org. Never signed in" in out.text
    assert "Mohtamim Umumi" not in out.text + out.html  # finished
    assert out.text.index("p2@") < out.text.index("p1@")  # never signed in comes first


def test_signoff_only_course_does_not_claim_lessons():
    only = dict(status="signoff_needed", lessons_total=0)
    out, lead = mail([card(**only)], signed_in=False), leaders([person(1, "Sadr", False, CourseState(1, "Cyber", DUE, "signoff_needed", 0, 0))], dict(never_signed_in=1))
    for body in (out.html, out.text, lead.html, lead.text):
        assert "essons done" not in body and "ign-off needed" in body


HOSTILE = '"><script>x</script>'
HOSTILE_HTML = "&quot;&gt;&lt;script&gt;x&lt;/script&gt;"


@pytest.mark.parametrize("kw, where", [
    (dict(subject=HOSTILE), 1), (dict(contact=HOSTILE), 2), (dict(logo_url=HOSTILE), 1), (dict(intro=HOSTILE), 1),
    (dict(cards=[card(url=HOSTILE)]), 2), (dict(cards=[card(image_url=HOSTILE)]), 1), (dict(cards=[card(title=HOSTILE)]), 3),
])
def test_every_field_is_escaped(kw, where):
    """``where``: how many places show the value (link and Outlook button, title and hidden preview line, ...)."""
    html = mail(**{"cards": [card()], **kw}).html
    assert "<script" not in html and html.count(HOSTILE_HTML) == where


def test_escalation_escapes_everything_and_keeps_one_line_subject():
    rows = [Person(1, HOSTILE, HOSTILE, None, True, (state(title=HOSTILE),))]
    out = ce.render_escalation(campaign_name=f"A\r\nBcc: {HOSTILE}", rows=rows, counts=dict(not_started=1), today=TODAY, url=HOSTILE)
    assert "<script" not in out.html and out.html.count(HOSTILE_HTML) == 7  # title, preview, lead, name, course, two links
    assert "\n" not in out.subject and "\r" not in out.subject


def test_escalation_with_nobody_is_not_reported_as_finished():
    out = leaders([], {})
    assert "finished" not in out.subject and "Everyone has finished" not in out.html + out.text
    assert "Nobody is in this campaign right now" in out.html
    assert "don't forward" not in out.text


@pytest.mark.parametrize("rows, counts", [([], dict(never_signed_in=2)), (ROWS, dict(finished=4)), (ROWS[:1], COUNTS)])
def test_escalation_refuses_counts_that_disagree(rows, counts):
    with pytest.raises(ValueError):
        leaders(rows, counts)


def test_golden_escalation():
    check_golden("escalation", leaders())


def test_escalation_when_everyone_finished():
    out = leaders([ROWS[3]], dict(finished=1))
    assert out.subject == "January courses: everyone has finished" and "Everyone has finished" in out.html


@pytest.mark.parametrize("out", [mail([card()], signed_in=False), leaders()])
def test_single_full_document(out):
    assert out.html.startswith("<!DOCTYPE html>") and out.html.count("<body") == 1 and out.html.count("</html>") == 1
    assert "learnhouse" not in (out.html + out.text).lower()
