"""MKA fork: the sender with campaign emails (full HTML pages and a plain-text part).

The transport is ALWAYS mocked: no test here can send real email. Addresses are ``example.invalid``."""

from datetime import date

import pytest

from src.services.mka import automation_send as send
from src.services.mka import campaign_email as ce
from src.services.mka.automation_send import send_automation_email

REAL = "person@example.invalid"
TESTER = "owner@example.invalid"
NOTE = f"TEST MODE: this message would have gone to {REAL}."
PAGE = '<!DOCTYPE html><html><head><title>t</title></head><BODY class="a" data-x="1>0">\n<p>Hi</p></BODY></html>'


class Transport:
    def __init__(self):
        self.calls = []

    def __call__(self, **message):
        self.calls.append(message)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("MKA_AUTOMATION_TEST_RECIPIENT", "MKA_AUTOMATION_CONTACT_EMAIL",
                 "MKA_AUTOMATION_WEEKLY_REMINDER_CAP", "MKA_COMPLIANCE_TZ"):
        monkeypatch.delenv(name, raising=False)
    for name in ("MKA_AUTOMATION_ENABLED", "MKA_REMINDERS_ENABLED", "MKA_AUTOMATION_CAMPAIGNS_ENABLED"):
        monkeypatch.setenv(name, "true")


@pytest.fixture
def transport(monkeypatch):
    t = Transport()
    monkeypatch.setattr(send.email_pipeline, "deliver_message", t)
    return t


@pytest.fixture
def test_to(monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", TESTER)


async def deliver(db, org, **over):
    args = dict(org_id=org.id, kind="campaign", dedupe_key="campaign:2027-01-05:person", to_email=REAL,
                subject="Your courses", html_body=PAGE, dry_run=False)
    args.update(over)
    return await send_automation_email(db, **args)


def banner_and_rest(body: str, opening_tag: str) -> tuple[str, str]:
    """Split what follows ``opening_tag`` into the banner ``<div>`` and the rest."""
    after = body.split(opening_tag, 1)[1]
    assert after.startswith("<div"), after[:80]
    end = after.index("</div>") + len("</div>")
    return after[:end], after[end:]


async def test_banner_goes_inside_body(db, org, transport, test_to):
    await deliver(db, org)
    body = transport.calls[0]["body"]
    assert body.startswith("<!DOCTYPE html>")
    banner, rest = banner_and_rest(body, '<BODY class="a" data-x="1>0">')
    assert NOTE in banner
    assert body.replace(banner, "") == PAGE and rest == "\n<p>Hi</p></BODY></html>"


async def test_banner_goes_inside_the_body_of_a_rendered_campaign(db, org, transport, test_to):
    card = ce.Card(title="Course", description="About.", image_url=None, status="not_started", lessons_done=0,
                   lessons_total=3, due_on=date(2027, 1, 31), url="https://ilm.example.invalid/c")
    mail = ce.render_campaign(subject="Your courses", intro="", role_title="Nazim", email=REAL, signed_in=True,
                              cards=[card], today=date(2027, 1, 5), contact="it@example.invalid")
    await deliver(db, org, html_body=mail.html, text_body=mail.text)
    call = transport.calls[0]
    assert call["body"].startswith("<!DOCTYPE html>")
    opening = mail.html[mail.html.index("<body"):]
    banner, _ = banner_and_rest(call["body"], opening[:opening.index(">") + 1])
    assert NOTE in banner and call["body"].replace(banner, "") == mail.html
    assert call["text"] == f"{NOTE}\n\n{mail.text}"


@pytest.mark.parametrize("page", [
    "<html><body><p>Hi</p></body></html>",
    '\ufeff\n <!-- note --> <!doctype HTML><HTML lang="en"><Body\n  class="b"><p>Hi</p></Body></HTML>',
    "<!DOCTYPE html><html><head><!--[if mso]><body><![endif]--></head><body><p>Hi</p></body></html>",
])
async def test_banner_position_in_other_full_pages(db, org, transport, test_to, page):
    await deliver(db, org, html_body=page)
    body = transport.calls[0]["body"]
    start = body.index("<div")
    end = body.index("</div>") + len("</div>")
    assert body[:start] + body[end:] == page
    assert body[end:].startswith("<p>Hi</p>")


@pytest.mark.parametrize("page,before", [
    ("<!DOCTYPE html><html><head></head><p>Hi</p></html>", "</head>"),
    ('<!DOCTYPE html><html lang="en"><p>Hi</p></html>', '<html lang="en">'),
    ("<!DOCTYPE html><p>Hi</p>", "<!DOCTYPE html>"),
])
async def test_full_page_without_body_tag_still_shows_the_banner(db, org, transport, test_to, page, before):
    await deliver(db, org, html_body=page)
    body = transport.calls[0]["body"]
    banner, _ = banner_and_rest(body, before)
    assert NOTE in banner and body.replace(banner, "") == page


@pytest.mark.parametrize("head,opening", [
    ("<head><title>Fix the <body> tag</title></head>", "<body>"),
    ("<head><style>/* <body> */</style></head>", "<body>"),
    ('<head><script type="text/x">"<body>"</script></head>', "<body>"),
    ("<head><TITLE>a <!-- b</TITLE></head>", "<body><!-- c -->"),  # a "<!--" in a title opens no comment
    ("<head><!-- <title> --></head>", "<body><title>t</title>"),  # a "<title>" in a comment opens no title
    ("<head><title>a </head> b</title></head>", ""),
    ("<head><style>/* </head> */</style></head>", ""),
])
async def test_tags_written_as_text_do_not_take_the_banner(db, org, transport, test_to, head, opening):
    before = f"<!DOCTYPE html><html>{head}"
    if opening:
        before, after = before + "<body>", opening.removeprefix("<body>") + "<p>Hi</p></body></html>"
    else:
        after = "<p>Hi</p></html>"
    await deliver(db, org, html_body=before + after)
    assert transport.calls[0]["body"] == before + send._test_banner(REAL) + after


@pytest.mark.parametrize("fragment", ["<p>Hi</p>", "<p>about the &lt;html&gt; and <body> tags</p>"])
async def test_fragments_keep_the_banner_in_front(db, org, transport, test_to, fragment):
    await deliver(db, org, html_body=fragment)
    assert transport.calls[0]["body"] == send._test_banner(REAL) + fragment


async def test_live_send_leaves_a_full_page_untouched(db, org, transport):
    await deliver(db, org)
    assert transport.calls[0]["body"] == PAGE


async def test_text_part_is_sent(db, org, transport):
    await deliver(db, org, text_body="Hello\nworld")
    assert transport.calls[0]["text"] == "Hello\nworld"


async def test_text_part_says_test_mode_on_its_first_line(db, org, transport, test_to):
    await deliver(db, org, to_email="a&b@example.invalid", text_body="Hello")
    assert transport.calls[0]["text"] == "TEST MODE: this message would have gone to a&b@example.invalid.\n\nHello"


@pytest.mark.parametrize("test_mode", [True, False])
async def test_without_a_text_body_the_transport_gets_no_text_argument(db, org, transport, monkeypatch, test_mode):
    if test_mode:
        monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", TESTER)
    await deliver(db, org, html_body="<p>Hi</p>")
    assert set(transport.calls[0]) == {"to", "subject", "body", "headers", "sender_name"}


async def test_reply_to_kept_when_live(db, org, transport, monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_CONTACT_EMAIL", "help@example.invalid")
    await deliver(db, org, headers={"Reply-To": "it@mkausa.org"}, text_body="Hi")
    assert transport.calls[0]["headers"] == {"Reply-To": "it@mkausa.org"}


async def test_campaign_kind_ignores_weekly_reminder_cap(db, org, transport):
    first = await deliver(db, org, kind="reminder", dedupe_key="reminder:2027-W01:person")
    capped = await deliver(db, org, kind="reminder", dedupe_key="manual:1:2027-W01:person")
    campaigns = [await deliver(db, org, dedupe_key=f"campaign:2027-01-0{d}:person") for d in (5, 6)]
    assert (first.status, capped.status) == ("sent", "capped")
    assert [r.status for r in campaigns] == ["sent", "sent"]
