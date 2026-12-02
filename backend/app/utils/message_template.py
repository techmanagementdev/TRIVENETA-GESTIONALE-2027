"""Simple {{placeholder}} rendering for bulk email / chat templates."""

from __future__ import annotations

import html as _html
import re as _re


def render_message_template(
    template: str,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    telegram_invite_link: str | None = None,
) -> str:
    tl = telegram_invite_link or ""
    vals = {
        "first_name": first_name or "",
        "last_name": last_name or "",
        "nome": first_name or "",
        "cognome": last_name or "",
        "email": email or "",
        "phone": phone or "",
        "telegram_invite_link": tl,
    }
    out = template or ""
    for k, v in vals.items():
        out = out.replace("{{" + k + "}}", v)
    return out


def render_message_template_html(
    template_html: str,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    telegram_invite_link: str | None = None,
) -> str:
    """Substitute {{placeholders}} inside an HTML template.

    Values are HTML-escaped; the Telegram link becomes a clickable <a>.
    """
    tl = (telegram_invite_link or "").strip()
    tl_html = (
        f'<a href="{_html.escape(tl, quote=True)}" target="_blank" rel="noopener">{_html.escape(tl)}</a>'
        if tl
        else ""
    )
    vals = {
        "first_name": _html.escape(first_name or ""),
        "last_name": _html.escape(last_name or ""),
        "nome": _html.escape(first_name or ""),
        "cognome": _html.escape(last_name or ""),
        "email": _html.escape(email or ""),
        "phone": _html.escape(phone or ""),
        "telegram_invite_link": tl_html,
    }
    out = template_html or ""
    for k, v in vals.items():
        out = out.replace("{{" + k + "}}", v)
    return out


def html_to_plain_text(html_body: str) -> str:
    """Best-effort text/plain fallback from a simple HTML email body."""
    s = html_body or ""
    s = _re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", s)
    s = _re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = _re.sub(r"(?i)<(ul|ol|blockquote)[^>]*>", "\n", s)
    s = _re.sub(r"(?i)</(div|p|li|ul|ol|h[1-6]|blockquote|tr)>", "\n", s)
    s = _re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = _re.sub(r"<[^>]+>", "", s)
    s = _html.unescape(s)
    # Collapse 3+ blank lines, trim trailing spaces per line
    s = "\n".join(line.rstrip() for line in s.split("\n"))
    s = _re.sub(r"\n{3,}", "\n\n", s)
    return s.strip("\n")
