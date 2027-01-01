"""Write sample course campaign emails to a folder, to look at in a browser. Sends nothing and reads no data.

    cd apps/api && uv run python scripts/mka_preview_campaign_email.py /tmp/campaign-preview
"""

import os
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("LEARNHOUSE_AUTH_JWT_SECRET_KEY", "preview-only-not-a-secret-0123456789")  # config import needs one; nothing is signed

from src.services.mka import campaign_email as ce  # noqa: E402
from src.services.mka.campaign_people import CourseState, Person  # noqa: E402

LOGO = Path(__file__).resolve().parents[2] / "web/public/emails/mka/mka-usa-logo-dark.png"
DUE, URL = date(2027, 1, 31), "https://example.org/course/sample"


def samples() -> dict:
    cyber = dict(title="Leadership Cybersecurity | Core", description="Practice the decisions that protect member information.",
                 image_url=None, lessons_total=13, due_on=DUE, url=URL)
    base = dict(subject="Your courses", intro="Every National Amila member is required to complete this.", role_title="Mohtamim Taleem",
                email="taleem@mkausa.org", contact="it@mkausa.org", logo_url="logo.png")
    started, new = ce.Card(**cyber, status="in_progress", lessons_done=5), ce.Card(**cyber, status="not_started", lessons_done=0)
    signoff = ce.Card(**{**cyber, "title": "Officeholders Foundation Course", "lessons_total": 14}, status="signoff_needed", lessons_done=14)
    state = [CourseState(1, cyber["title"], DUE, "not_started", 0, 13), CourseState(1, cyber["title"], DUE, "in_progress", 5, 13)]
    rows = [Person(1, "maal@mkausa.org", "Mohtamim Maal", "Maal", False, (state[0],)),
            Person(2, "taleem@mkausa.org", "Mohtamim Taleem", "Taleem", True, (state[1],))]
    counts = dict(never_signed_in=1, not_started=0, in_progress=1, finished=30)
    return {
        "first_time": ce.render_campaign(**base, signed_in=False, cards=[new], today=date(2027, 1, 5)),
        "two_courses": ce.render_campaign(**base, signed_in=True, cards=[started, signoff], today=date(2027, 1, 21)),
        "overdue": ce.render_campaign(**base, signed_in=True, cards=[started], today=date(2027, 2, 3)),
        "escalation": ce.render_escalation(campaign_name="January courses", rows=rows, counts=counts, today=date(2027, 1, 22), url=URL, logo_url="logo.png"),
    }


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(LOGO, out / "logo.png")
    for name, mail in samples().items():
        (out / f"{name}.html").write_text(mail.html, encoding="utf-8")
        (out / f"{name}.txt").write_text(mail.text, encoding="utf-8")
        print(name, "|", mail.subject)
