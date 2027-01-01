"""MKA fork: the course campaign emails. ``render_campaign`` is one message per person with a card per course still
owed; ``render_escalation`` is the named outstanding list for leaders.

Has its own page shell because the shared layout carries LearnHouse's fonts, logo and "via LearnHouse" footer.
Colours, type and names come from the MKA Brand Center (brand ``mka-usa``). All text is passed raw and escaped here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Optional

from src.services.email.blocks import Block, Ctx, esc
from src.services.mka.automation_templates import Rendered

if TYPE_CHECKING:
    from src.services.mka.campaign_people import CourseState, Person

# Brand Center tokens, flattened to hex: mail clients ignore rgba() and color-mix().
DEEP, CREAM, CARD, MUTED = "#022f40", "#f7f2eb", "#ffffff", "#5d6470"
LINE = "#dcdad5"  # deep teal at 14% on cream
SKY_TINT, GREEN, GREEN_TINT, PEACH, PERIWINKLE_TINT, RASPBERRY_DARK = "#d0e0e9", "#78c197", "#c9e6d5", "#fcd0a1", "#c7cbe4", "#a0324d"
DISPLAY = "'Fraunces', Georgia, 'Times New Roman', serif"
BODY = "'Poppins', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
NUMERALS = "'Sono', ui-monospace, Menlo, Consolas, monospace"
FONTS_URL = "https://fonts.googleapis.com/css2?family=Fraunces:wght@600&family=Poppins:wght@400;600&family=Sono:wght@600&display=swap"
# The full-name lockup, trimmed to its artwork. Clear space on every side is at least the emblem's height.
LOGO_WIDTH, LOGO_HEIGHT = 220, 51
ORG_NAME = "Majlis Khuddamul Ahmadiyya USA"
DESCRIPTION_MAX = 180
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class Card:
    title: str
    description: str
    image_url: Optional[str]
    status: str  # not_started | in_progress | signoff_needed
    lessons_done: int
    lessons_total: int
    due_on: date
    url: str


def _one_line(value: str) -> str:
    return _CTRL.sub(" ", value or "").strip()


def _clip(value: str, limit: int = DESCRIPTION_MAX) -> str:
    text = " ".join((value or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def _lines(value: str) -> str:
    return "<br>".join(esc(line) for line in (value or "").strip().splitlines())


def _type(size: int, color: str = DEEP, weight: int = 400, line: str = "1.55", family: str = BODY) -> str:
    return f"font-family: {family}; font-size: {size}px; line-height: {line}; color: {color}; font-weight: {weight};"


def _table(inner: str, style: str = "", attrs: str = "") -> str:
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"{attrs} '
            f'style="border-collapse: separate; {style}">{inner}</table>')


def _button(label: str, url: str) -> str:
    return (
        f'<!--[if mso]><v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" xmlns:w="urn:schemas-microsoft-com:office:word" href="{esc(url)}" '
        f'style="height:52px;v-text-anchor:middle;width:534px;" arcsize="16%" strokecolor="{DEEP}" fillcolor="{DEEP}"><w:anchorlock/>'
        f'<center style="color:{CREAM};font-family:Arial,sans-serif;font-size:17px;font-weight:bold;">{esc(label)}</center>'
        f'</v:roundrect><![endif]--><!--[if !mso]><!-- --><a href="{esc(url)}" style="display: block; padding: 14px 20px; text-align: center; '
        f'border-radius: 8px; background-color: {DEEP}; {_type(17, CREAM, 600, "24px")} text-decoration: none; mso-hide: all;">{esc(label)}</a><!--<![endif]-->'
    )


def _progress(c: Card | CourseState) -> str:
    if c.status == "signoff_needed":
        return "Lessons done, sign-off needed" if c.lessons_total else "Sign-off needed"
    if c.status == "in_progress":
        return f"{c.lessons_done} of {c.lessons_total} lessons done"
    return "Not started" + (f", {c.lessons_total} lessons" if c.lessons_total > 1 else "")


def _day(value: date) -> str:
    return f"{value:%A, %B} {value.day}"


@dataclass(frozen=True)
class CourseCard(Block):
    card: Card
    today: date

    @property
    def overdue(self) -> bool:
        return self.card.due_on < self.today

    @property
    def action(self) -> str:
        return {"not_started": "Start the course", "signoff_needed": "Sign off"}.get(self.card.status, "Continue the course")

    @property
    def due(self) -> str:
        return ("Was due " if self.overdue else "Due ") + _day(self.card.due_on)

    @property
    def progress(self) -> str:
        return _progress(self.card)

    def _date_tile(self) -> str:
        """A calendar leaf: the due date, colored by where the reader stands."""
        fill, ink = (RASPBERRY_DARK, "#ffffff") if self.overdue else (
            {"in_progress": GREEN_TINT, "signoff_needed": PERIWINKLE_TINT}.get(self.card.status, PEACH), DEEP)
        return (f'<table role="presentation" width="64" cellpadding="0" cellspacing="0" border="0" aria-hidden="true" style="border-collapse: separate; '
                f'width: 64px; background-color: {fill}; border-radius: 10px;"><tr><td align="center" style="padding: 9px 0 0 0; '
                f'{_type(13, ink, 600, "16px")}">{self.card.due_on:%b}</td></tr><tr><td align="center" style="padding: 0 0 9px 0; '
                f'{_type(28, ink, 600, "32px", NUMERALS)}">{self.card.due_on.day}</td></tr></table>')

    def _bar(self) -> str:
        c = self.card
        done = round(100 * c.lessons_done / c.lessons_total) if c.lessons_total else 0
        if c.status != "in_progress" or not 0 < done < 100:
            return ""
        cell = 'height="8" style="height: 8px; font-size: 0; line-height: 0; background-color: {}; border-radius: {};"'
        return _table(f'<tr><td width="{done}%" {cell.format(GREEN, "4px 0 0 4px")}>&nbsp;</td>'
                      f'<td width="{100 - done}%" {cell.format(CREAM, "0 4px 4px 0")}>&nbsp;</td></tr>', "margin: 20px 0 0 0;", ' aria-hidden="true"')

    def html(self, ctx: Ctx) -> str:
        c = self.card
        image = (f'<tr><td style="padding: 0;"><img src="{esc(c.image_url)}" width="600" alt="" style="display: block; width: 100%; '
                 f'height: auto; border: 0; border-radius: 15px 15px 0 0;"></td></tr>') if c.image_url else ""
        text = f'<p style="margin: 20px 0 0 0; {_type(16)}">{esc(_clip(c.description))}</p>' if (c.description or "").strip() else ""
        return _table(
            f'{image}<tr><td class="pad" style="padding: 28px 32px 32px 32px;">'
            + _table(f'<tr><td width="84" valign="top" style="width: 84px; padding: 2px 0 0 0;">{self._date_tile()}</td><td valign="top">'
                     f'<h2 class="title" style="margin: 0 0 6px 0; {_type(24, DEEP, 600, "1.2", DISPLAY)}">{esc(_one_line(c.title))}</h2>'
                     f'<p style="margin: 0; {_type(15, RASPBERRY_DARK if self.overdue else DEEP, 600)}">{esc(self.due)}</p>'
                     f'<p style="margin: 0; {_type(15, MUTED)}">{esc(self.progress)}</p></td></tr>')
            + f'{self._bar()}{text}<div style="padding: 24px 0 0 0;">{_button(self.action, c.url)}</div></td></tr>',
            f"margin: 0 0 24px 0; background-color: {CARD}; border: 1px solid {LINE}; border-radius: 16px;",
        )

    def text(self) -> str:
        c = self.card
        return "\n".join(p for p in (_one_line(c.title), f"{self.due}. {self.progress}.", _clip(c.description), f"{self.action}: {c.url}") if p)


def _first_time(email: str, many: bool) -> tuple[str, str]:
    title = "First time on Ilm?"
    body = f"Your account is ready. Choose Google on the sign-in page, then pick {email}. Your personal Gmail won't show {'these courses' if many else 'this course'}."
    return _table(
        f'<tr><td class="pad" style="padding: 22px 32px;"><h2 style="margin: 0 0 6px 0; {_type(20, DEEP, 600, "1.3", DISPLAY)}">{title}</h2>'
        f'<p style="margin: 0; {_type(16)}">{esc(body).replace(esc(email), f"<strong>{esc(email)}</strong>")}</p></td></tr>',
        f"margin: 0 0 24px 0; background-color: {SKY_TINT}; border-radius: 16px;"), f"{title}\n{body}"


def _page(*, subject: str, preheader: str, headline: str, lead_html: str, body_html: str, help_html: str, footer_html: str, logo_url: Optional[str]) -> str:
    mark = (f'<img src="{esc(logo_url)}" width="{LOGO_WIDTH}" height="{LOGO_HEIGHT}" alt="{ORG_NAME}" style="display: block; width: {LOGO_WIDTH}px; '
            f'height: {LOGO_HEIGHT}px; border: 0; {_type(16, DEEP, 600)}">') if logo_url else ORG_NAME
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">'
        f'<title>{esc(subject)}</title><!--[if !mso]><!-- --><link href="{esc(FONTS_URL)}" rel="stylesheet"><!--<![endif]-->'
        '<!--[if mso]><style>h1,h2{font-family:Georgia,serif!important}p,td,a,span{font-family:Arial,sans-serif!important}</style><![endif]-->'
        '<style>:root{color-scheme:light only}@media (max-width:480px){.pad{padding-left:20px!important;padding-right:20px!important}'
        '.edge{padding-left:12px!important;padding-right:12px!important}.headline{font-size:32px!important}.tile{display:inline-block!important;width:50%!important;box-sizing:border-box!important;padding-bottom:8px!important}.title{font-size:21px!important}}</style></head>'
        f'<body style="margin: 0; padding: 0; background-color: {CREAM}; -webkit-text-size-adjust: 100%;">'
        f'<div style="display: none; max-height: 0; overflow: hidden; mso-hide: all;">{esc(preheader)}</div>'
        + _table(
            '<tr><td align="center" class="edge" style="padding: 0 16px 48px 16px;"><!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->'
            + _table(
                f'<tr><td class="pad" style="padding: 52px 32px 52px 32px; {_type(16, DEEP, 600)}">{mark}</td></tr>'
                f'<tr><td class="pad" style="padding: 0 32px 36px 32px;">'
                f'<h1 class="headline" style="margin: 0 0 20px 0; {_type(42, DEEP, 600, "1.1", DISPLAY)}">{esc(headline)}</h1>{lead_html}</td></tr>'
                f'<tr><td>{body_html}</td></tr>'
                + (f'<tr><td class="pad" style="padding: 26px 32px 28px 32px; background-color: {DEEP}; border-radius: 16px;">{help_html}</td></tr>' if help_html else "")
                +
                f'<tr><td class="pad" style="padding: 24px 32px 0 32px;">{footer_html}</td></tr>', "max-width: 600px; text-align: left;")
            + "<!--[if mso]></td></tr></table><![endif]--></td></tr>", f"background-color: {CREAM};")
        + "</body></html>")


_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight")


def _count(n: int) -> str:
    return _WORDS[n - 1] if 1 <= n <= len(_WORDS) else str(n)


def _headline(cards: list[CourseCard], today: date) -> str:
    """What is owed and how long is left, in one line. Never gives one date for courses that have different ones."""
    many, late = len(cards), sum(c.overdue for c in cards)
    if many > 1 and 0 < late < many:
        return f"{_count(late).capitalize()} of your {_count(many)} courses {'is' if late == 1 else 'are'} overdue"
    if many == 1:
        short = _one_line(cards[0].card.title).split(" | ")[0]
        what, verb = (short if 0 < len(short) <= 44 else "your course"), "is"
    else:
        what, verb = f"{_count(many)} courses", "are"
    subject = what[:1].upper() + what[1:]
    if late:
        return f"{subject} {verb} overdue"
    dates = {c.card.due_on for c in cards}
    left = (min(dates) - today).days
    when = {0: "today", 1: "tomorrow"}.get(left)
    if len(dates) > 1:
        return f"{subject} to finish, the first {when or f'in {left} days'}"
    return f"{subject} {verb} due {when}" if when else f"{left} days left to finish {what}"


def render_campaign(*, subject: str, intro: str, role_title: str, email: str, signed_in: bool, cards: list[Card], today: date,
                    contact: str, logo_url: Optional[str] = None) -> Rendered:
    if not cards:
        raise ValueError("a campaign email needs at least one course")
    subject = _one_line(subject)
    blocks = [CourseCard(c, today) for c in sorted(cards, key=lambda c: (c.due_on, c.title))]
    headline = _headline(blocks, today)
    greeting = f"Assalamo Alaikum {_one_line(role_title)}".strip() + ","
    lead = f'<p style="margin: 0; {_type(17)}">{esc(greeting)}</p>'
    if intro.strip():
        lead += f'<p style="margin: 10px 0 0 0; {_type(17)}">{_lines(intro)}</p>'
    first_html, first_text = ("", "") if signed_in else _first_time(email, len(blocks) > 1)
    help_title = "Can't get in?"
    help_text = f"Reply to this email, or write to {contact}, and MKA USA IT will help you sign in."
    help_html = (f'<h2 style="margin: 0 0 6px 0; {_type(20, CREAM, 600, "1.3", DISPLAY)}">{esc(help_title)}</h2><p style="margin: 0; {_type(16, CREAM)}">'
                 + esc(help_text).replace(esc(contact), f'<a href="mailto:{esc(contact)}" style="color: {CREAM}; text-decoration: underline;">{esc(contact)}</a>') + "</p>")
    why = f"You're getting this because {'these courses are' if len(blocks) > 1 else 'this course is'} required for your office. The reminders stop when you finish."
    html = _page(subject=subject, preheader=" ".join(f"{_one_line(b.card.title)}: {b.progress[:1].lower()}{b.progress[1:]}." for b in blocks), headline=headline, lead_html=lead,
                 body_html=first_html + "".join(b.html(Ctx()) for b in blocks), help_html=help_html,
                 footer_html=f'<p style="margin: 0; {_type(13, MUTED)}">{esc(why)}</p>', logo_url=logo_url)
    text = "\n\n".join(p for p in (headline, greeting, intro.strip(), first_text, *(b.text() for b in blocks), f"{help_title}\n{help_text}", why, ORG_NAME) if p)
    return Rendered(subject=subject, html=html, text=text)


# --- the leaders' list ------------------------------------------------------------------------------------
# What each count means, in the order shown. Each person is in exactly one group.
COUNT_LABELS = (
    ("never_signed_in", "Never signed in", PEACH),
    ("not_started", "Not started", PERIWINKLE_TINT),
    ("in_progress", "In progress", SKY_TINT),
    ("finished", "Finished", GREEN_TINT),
)


def render_escalation(*, campaign_name: str, rows: list[Person], counts: dict[str, int], today: date, url: str,
                      logo_url: Optional[str] = None) -> Rendered:
    """``rows`` are the people with a course still owed; ``counts`` covers everyone in the campaign."""
    name = _one_line(campaign_name)
    total = sum(counts.get(key, 0) for key, _, _ in COUNT_LABELS)
    people = sorted((p for p in rows if p.owed), key=lambda p: (p.signed_in, p.role_title or p.email, p.email))
    finished = counts.get("finished", 0)
    if len(people) != total - finished:
        raise ValueError("counts do not match the people listed")
    if people:
        headline = f"{len(people)} of {total} {'person' if total == 1 else 'people'} still {'has' if len(people) == 1 else 'have'} courses to finish"
        lead = f"Here is where the “{name}” campaign stands today. Everyone who still has a course to finish is listed below."
        subject = f"{name}: {len(people)} of {total} still to finish"
    elif not total:  # no usable course, or the filter reaches nobody: never report that as done
        headline, subject = "Nobody is in this campaign right now", f"{name}: nobody in the campaign"
        lead = f"The “{name}” campaign has no one to remind. Check its courses and people."
    else:
        headline, lead, subject = "Everyone has finished", f"Nobody in the “{name}” campaign has a course left to finish.", f"{name}: everyone has finished"

    tile = ('<td class="tile" width="25%" valign="top" style="padding: 0 4px;">{}</td>')
    tiles = "".join(
        tile.format(_table(
            f'<tr><td style="padding: 14px 12px 0 12px; {_type(30, DEEP, 600, "34px", NUMERALS)}">{counts.get(key, 0)}</td></tr>'
            f'<tr><td style="padding: 2px 12px 14px 12px; {_type(13, DEEP, 600, "18px")}">{label}</td></tr>',
            f"background-color: {fill}; border-radius: 12px;"))
        for key, label, fill in COUNT_LABELS)
    body = _table(f"<tr>{tiles}</tr>", "margin: 0 0 24px 0;")
    texts = ["\n".join(f"{label}: {counts.get(key, 0)}" for key, label, _ in COUNT_LABELS)]

    items = ""
    for i, p in enumerate(people):
        who = _one_line(p.role_title) or p.email
        state = "" if p.signed_in else "Never signed in"
        lines = [(f"{_one_line(c.title)}: {_progress(c)[:1].lower()}{_progress(c)[1:]}, "
                  f"{'was due' if c.due_on < today else 'due'} {c.due_on:%b} {c.due_on.day}", c.due_on < today) for c in p.owed]
        items += (
            f'<tr><td class="pad" style="padding: 16px 32px; {f"border-top: 1px solid {LINE};" if i else ""}">'
            f'<p style="margin: 0; {_type(16, DEEP, 600)}">{esc(who)}'
            + (f' <span style="{_type(14, RASPBERRY_DARK, 600)}">{state}</span>' if state else "") + "</p>"
            + (f'<p style="margin: 0; {_type(14, MUTED)}">{esc(p.email)}</p>' if who != p.email else "")
            + "".join(f'<p style="margin: 4px 0 0 0; {_type(14, RASPBERRY_DARK if late else DEEP)}">{esc(line)}</p>' for line, late in lines)
            + "</td></tr>")
        address = f" ({p.email})" if who != p.email else ""
        texts.append("\n".join([f"{who}{address}{'. ' + state if state else ''}", *(line for line, _ in lines)]))
    if items:
        body += _table(items, f"margin: 0 0 24px 0; background-color: {CARD}; border: 1px solid {LINE}; border-radius: 16px;")
    body += f'<div style="padding: 0 0 8px 0;">{_button("Open the campaign", url)}</div>'

    greeting = "Assalamo Alaikum,"
    why = "You're getting this because you were chosen to follow this campaign."
    if people:
        why += " It contains names, so please don't forward it."
    html = _page(
        subject=subject, preheader=lead, headline=headline,
        lead_html=f'<p style="margin: 0; {_type(17)}">{greeting}</p><p style="margin: 10px 0 0 0; {_type(17)}">{esc(lead)}</p>',
        body_html=body, help_html="", footer_html=f'<p style="margin: 0; {_type(13, MUTED)}">{esc(why)}</p>', logo_url=logo_url)
    text = "\n\n".join([headline, greeting, lead, *texts, f"Open the campaign: {url}", why, ORG_NAME])
    return Rendered(subject=subject, html=html, text=text)
