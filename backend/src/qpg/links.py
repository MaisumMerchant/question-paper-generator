"""Signed, no-login review links: /r/<link id>.<signature>.

The signature stops anyone from guessing a link; the stored row lets a link be
revoked, and approval locks the paper behind it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from urllib.parse import quote

from sqlalchemy.orm import Session

from . import settings
from .models import Paper, ReviewLink


def _sign(link_id: str) -> str:
    mac = hmac.new(settings.link_secret().encode(), link_id.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode()


def token(link: ReviewLink) -> str:
    return f"{link.id}.{_sign(link.id)}"


def url(link: ReviewLink) -> str:
    return f"{settings.PUBLIC_URL}/r/{token(link)}"


def whatsapp_share(link: ReviewLink, paper: Paper) -> str:
    """A wa.me link that opens WhatsApp with the message ready to send."""
    h = paper.blueprint["header"]
    module = f" Module {h['module']}" if h.get("module") is not None else ""
    text = (f"Dear {link.teacher}, please review the {h['class']} {h['subject']}{module} paper: "
            f"{url(link)}")
    return "https://wa.me/?text=" + quote(text)


def resolve(db: Session, tok: str) -> ReviewLink | None:
    link_id, _, sig = tok.partition(".")
    if not sig or not hmac.compare_digest(sig, _sign(link_id)):
        return None
    link = db.get(ReviewLink, link_id)
    if link is None or link.revoked:
        return None
    return link


def create(db: Session, paper: Paper, teacher: str) -> ReviewLink:
    link = ReviewLink(paper_id=paper.id, teacher=teacher.strip()[:100] or "Teacher")
    db.add(link)
    db.commit()
    return link
