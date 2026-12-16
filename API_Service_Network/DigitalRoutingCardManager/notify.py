"""
Routing Cards notification emails (branded template from common.Utils.EmailTemplate).

- entry_email(entry)                    → (subject, html) for one error / exception, sent immediately
- digest_email(entries, start, end)     → (subject, html) for the hourly transactions email; an empty
                                          hour still produces an email that says so
- send(subject, html, recipients)       → send_email wrapper (raises on failure — the caller logs it)
"""

from datetime import datetime
from html import escape

from common.Utils.EmailTemplate import (ERROR_RED, SUCCESS_GREEN, WARNING_AMBER, email_wrap,
                                        status_pill)

EYEBROW = 'ROUTING CARDS'

_MUTED = 'color:#9ca3af;'
_WHITE = 'color:#ffffff;'
_TD    = 'padding:4px 8px;border-bottom:1px solid #374151;font-size:12px;vertical-align:top;'


def fmt_time(ts) -> str:
    """'2026-12-15T13:10:00' → '12/15/2026 1:10 PM'."""
    dt = ts if isinstance(ts, datetime) else _parse(ts)
    if dt is None:
        return str(ts or '')
    return dt.strftime('%m/%d/%Y ') + dt.strftime('%I:%M %p').lstrip('0')


def fmt_hour(dt: datetime) -> str:
    return dt.strftime('%I:%M %p').lstrip('0')


def _parse(ts):
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def context_line(e: dict) -> str:
    """'15683:001 · Card 00047 (Batch 2) · Lathe · Bob Smith' — whichever parts the entry has."""
    parts = []
    if e.get('order_number'):
        parts.append(str(e['order_number']))
    if e.get('card_id'):
        parts.append(f"Card {e['card_id']}" + (f" (Batch {e['batch_number']})" if e.get('batch_number') else ''))
    if e.get('op_name'):
        parts.append(str(e['op_name']))
    if e.get('operator'):
        parts.append(str(e['operator']))
    if e.get('source') and not parts:
        parts.append(str(e['source']))
    return ' · '.join(parts)


def links_html(links) -> str:
    """[(label, url)] → plain underlined text links, one per line."""
    rows = ''.join(
        f'<a href="{escape(url, quote=True)}" target="_blank" style="color:#60a5fa;text-decoration:underline;">'
        f'{escape(label)}</a><br>'
        for label, url in links or [] if url)
    return f'<p style="margin:0 0 12px 0;font-size:13px;line-height:20px;">{rows}</p>' if rows else ''


def entry_email(e: dict, links=None) -> tuple[str, str]:
    """links — [(label, url)] shown under the context line (e.g. open the card in the portal / order in Intuiflow)."""
    is_error = e.get('category') == 'errors'
    word     = 'Error' if is_error else 'Exception'
    ctx      = context_line(e)
    subject  = f"Routing Cards {word}: {e.get('title', '')}" + (f" — {e['order_number']}" if e.get('order_number') else '')

    body = status_pill(word, ERROR_RED if is_error else WARNING_AMBER, '#ffffff' if is_error else '#000000')
    if ctx:
        body += f'<p style="margin:0 0 12px 0;font-size:13px;{_WHITE}font-weight:700;">{escape(ctx)}</p>'
    body += links_html(links)
    if e.get('summary'):
        body += f'<p style="margin:0 0 12px 0;font-size:13px;{_WHITE}">{escape(e["summary"])}</p>'
    if e.get('details'):
        items = ''.join(f'<li style="margin:2px 0;{_MUTED}">{escape(d)}</li>' for d in e['details'])
        body += f'<ul style="margin:0 0 16px 0;padding-left:18px;font-size:13px;">{items}</ul>'
    if e.get('fix'):
        body += (f'<p style="margin:0 0 4px 0;font-weight:700;font-size:13px;color:#FEC303;">What to do</p>'
                 f'<p style="margin:0 0 16px 0;font-size:13px;{_WHITE}">{escape(e["fix"])}</p>')
    if e.get('traceback'):
        body += (f'<p style="margin:0 0 4px 0;font-weight:700;font-size:13px;color:#FEC303;">Traceback</p>'
                 f'<pre style="margin:0;padding:8px;background:#111827;{_MUTED}font-size:11px;white-space:pre-wrap;'
                 f'word-break:break-word;">{escape(e["traceback"])}</pre>')
    html = email_wrap(escape(e.get('title', word)), f"Logged {fmt_time(e.get('timestamp'))}", body, eyebrow=EYEBROW)
    return subject, html


def digest_email(entries: list, start: datetime, end: datetime) -> tuple[str, str]:
    window  = f'{fmt_hour(start)}–{fmt_hour(end)}' if start.date() == end.date() else \
              f'{fmt_time(start)} – {fmt_time(end)}'
    n       = len(entries)
    subject = f'Routing Cards — transactions {window} ({n})'
    body    = status_pill(f'{n} transaction{"s" if n != 1 else ""}', SUCCESS_GREEN)
    if not entries:
        body += (f'<p style="margin:0;font-size:13px;{_WHITE}">No routing card transactions were recorded between '
                 f'{escape(fmt_time(start))} and {escape(fmt_time(end))}.</p>')
    else:
        by_order: dict[str, list] = {}
        for e in entries:
            by_order.setdefault(e.get('order_number') or 'Other', []).append(e)
        for order, rows in by_order.items():
            trs = ''.join(
                f'<tr><td style="{_TD}{_MUTED}white-space:nowrap;">{escape(fmt_hour(_parse(r["timestamp"]) or start))}</td>'
                f'<td style="{_TD}color:#FEC303;font-weight:700;white-space:nowrap;">{escape(r.get("title", ""))}</td>'
                f'<td style="{_TD}{_WHITE}">{escape(context_line({**r, "order_number": None}))}'
                f'<br><span style="{_MUTED}">{escape(r.get("summary", ""))}</span></td></tr>'
                for r in rows)
            body += (f'<p style="margin:16px 0 6px 0;font-weight:700;font-size:13px;color:#FEC303;">{escape(order)}</p>'
                     f'<table width="100%" cellpadding="0" cellspacing="0" border="0">{trs}</table>')
    html = email_wrap('Routing Card Transactions', f'{fmt_time(start)} – {fmt_time(end)}', body, eyebrow=EYEBROW)
    return subject, html


def send(subject: str, html: str, recipients: list) -> None:
    from common.Clients.Email.EmailApi import send_email
    from config import Config
    resp = send_email(subject=subject, html_body=html, recipients=list(recipients), sender=Config.SENDER_EMAIL)
    status = (resp or {}).get('status')
    if status is not None and not 200 <= int(status) < 300:
        raise RuntimeError(f'email service returned HTTP {status}: {(resp or {}).get("data")}')
