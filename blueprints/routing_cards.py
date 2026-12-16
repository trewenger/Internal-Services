import logging
import os
import re
import threading
import traceback
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Blueprint, jsonify, render_template, render_template_string, request, session
from werkzeug.exceptions import HTTPException

from API_Service_Network.DigitalRoutingCardManager import notify, portal, portal_service
from API_Service_Network.DigitalRoutingCardManager.activity_log import CATEGORIES, NOTIFY_TYPES, RoutingLog
from API_Service_Network.DigitalRoutingCardManager.data import (CardData, PortalConfig, StateFileUnreadable,
                                                                order_batches)
from API_Service_Network.DigitalRoutingCardManager.portal_service import IntuiflowUnavailable
from blueprints.auth import access_required, login_required
from config import Config

logger = logging.getLogger(__name__)

routing_cards_bp = Blueprint('routing_cards', __name__)

card_data     = CardData()
portal_config = PortalConfig()

activity_log  = RoutingLog()


# ============================================================================
# Activity log + notifications
# ============================================================================

def _log(category: str, *, notify_now: bool = True, **fields) -> dict | None:
    """
    Write one activity-log entry. Errors and exceptions are emailed immediately (background thread) when
    that email type is switched on; normal logs go out in the hourly transactions email instead.
    Never raises — logging must not break the action being logged.
    """
    try:
        entry = activity_log.add(category, **fields)
    except Exception:
        logger.exception('routing cards: could not write activity log entry %s', fields.get('title'))
        return None
    if notify_now and category in ('errors', 'exceptions'):
        cfg = activity_log.get_notify().get(category) or {}
        if cfg.get('enabled') and cfg.get('recipients'):
            threading.Thread(target=_send_entry_email, args=(entry, list(cfg['recipients'])), daemon=True).start()
    return entry


def _entry_links(entry: dict) -> list:
    """
    Direct links for an emailed error / exception, so nobody has to scan a card to get there:
      - the card's portal page (no login) — only while that card is still on the entry's order; otherwise an
        active card on the order, if any
      - the order in Intuiflow (the URL pasted at assignment, so test-site orders link to the test site)
    Runs in the email thread (no request): the base URL comes from config.
    """
    base  = (Config.APP_BASE_URL or Config.CARD_HOST_BASE_URL or '').rstrip('/')
    card  = entry.get('card_id')
    order = entry.get('order_number')
    if not (card or order):
        return []
    try:
        assignments = card_data.get_all().get('assignments') or []
    except Exception:
        assignments = []
    links = []
    if base:
        active = card_data.get_active_assignment(card) if card else None
        if card and (not order or (active and active['order_number'] == order)):
            links.append((f'Open card {card} in the portal', f'{base}/routing-cards/c/{card}'))
        elif order:
            other = next((a for a in assignments if a.get('order_number') == order and a.get('status') == 'active'), None)
            if other:
                links.append((f"Open order in the portal (card {other['card_id']})",
                              f"{base}/routing-cards/c/{other['card_id']}"))
    if order:
        ref = next((a for a in sorted(assignments, key=lambda a: a.get('id') or 0, reverse=True)
                    if a.get('order_number') == order), None)
        if ref:
            try:
                links.append((f'Open {order} in Intuiflow', portal_service.portal_link(ref)))
            except Exception:
                pass
    return links


def _send_entry_email(entry: dict, recipients: list) -> None:
    try:
        notify.send(*notify.entry_email(entry, links=_entry_links(entry)), recipients)
    except Exception as e:
        word = 'Error' if entry.get('category') == 'errors' else 'Exception'
        _log('errors', notify_now=False, kind='email_failed', title=f'{word} email failed',
             summary=f"The email for log entry #{entry.get('id')} ({entry.get('title')}) was not sent.",
             details=[f'Recipients: {", ".join(recipients)}', f'Detail: {type(e).__name__}: {e}'],
             fix='Check SMTP2GO_API_KEY / SENDER_EMAIL in .env and the recipient addresses. '
                 'The entry itself is still in the log.',
             traceback=traceback.format_exc(), source='Notifications')


def _who() -> str:
    return session.get('username') or 'unknown'


def _ctx(assignment: dict | None = None, *, op_name=None, operator=None, **extra) -> dict:
    a = assignment or {}
    return {'order_number': a.get('order_number'), 'card_id': a.get('card_id'),
            'batch_number': a.get('batch_number'), 'op_name': op_name, 'operator': operator, **extra}


def _q(v) -> str:
    """Quantity for messages: 100.0 → '100'."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f'{f:g}'


def _send_hourly_digest(now: datetime | None = None) -> None:
    """
    On the hour: email every normal log since the last hour that was sent (at most 24h back), even when
    there were none. Switched off → the window still advances, so turning it on never dumps a backlog.
    A failed send is logged and the same hours are retried next time.
    """
    end   = (now or datetime.now()).replace(minute=0, second=0, microsecond=0)
    start = activity_log.digest_covered_until() or end - timedelta(hours=1)
    start = max(start, end - timedelta(hours=24))
    if start >= end:
        return
    cfg = activity_log.get_notify().get('transactions') or {}
    if not (cfg.get('enabled') and cfg.get('recipients')):
        activity_log.set_digest_covered_until(end)
        return
    entries = activity_log.entries_between('logs', start, end)
    try:
        notify.send(*notify.digest_email(entries, start, end), cfg['recipients'])
    except Exception as e:
        _log('errors', kind='email_failed', title='Hourly email failed',
             summary=f'Transactions {notify.fmt_time(start)} – {notify.fmt_time(end)}: {len(entries)} '
                     f'transaction(s) were not emailed.',
             details=[f'Recipients: {", ".join(cfg["recipients"])}', f'Detail: {type(e).__name__}: {e}'],
             fix="Check SMTP2GO_API_KEY / SENDER_EMAIL in .env and the recipient addresses. These "
                 "transactions are included in the next hour's email.",
             traceback=traceback.format_exc(), source='Hourly transactions email')
        return
    activity_log.set_digest_covered_until(end)


def _job(name: str, fn):
    """Scheduler wrapper: an unexpected failure becomes an application-error log entry."""
    def run():
        try:
            fn()
        except Exception as e:
            _log('errors', kind='app_error', title='Application error', source=f'Scheduled job: {name}',
                 summary=f'{type(e).__name__}: {e}',
                 fix='A bug or an outage in a background job. Send this entry to IT.',
                 traceback=traceback.format_exc())
    return run


def _refresh_portal_snapshot():
    """Every ROUTING_PORTAL_POLL_SECONDS: one shared Intuiflow download for every order a portal page is
    watching (see portal_service.refresh_snapshot). Kiosk polls then read it instead of calling Intuiflow."""
    if not _portal_live():
        return
    try:
        portal_service.refresh_snapshot(card_data)
    except IntuiflowUnavailable as e:
        # Polls fall back to live fetches once the snapshot ages out; those log the outage (throttled).
        logger.warning('routing portal shared refresh: Intuiflow unavailable: %s', e)
    except Exception:
        if activity_log.should_log_outage('job:portal-refresh', minutes=60):
            raise           # → _job logs it as an application error, at most hourly
        logger.exception('routing portal shared refresh failed (already logged this hour)')


def _backup_card_file():
    """Nightly: overwrite the single routing_cards.backup.json. Only a skipped backup is logged."""
    result = card_data.backup()
    if result['skipped'] and result['skipped'] != 'no routing_cards.json yet':
        _log('errors', kind='backup_skipped', title='Card file backup skipped', source='Scheduled job: card file backup',
             summary=result['skipped'],
             fix='routing_cards.json has no cards. If that is wrong, stop the service, copy '
                 'routing_cards.backup.json over routing_cards.json and start it again (contact IT).')


def _auto_close():
    result = card_data.auto_close_wos()
    for order_number, n in (result.get('closed') or {}).items():
        _log('logs', kind='auto_release', title='ORDER AUTO-RELEASED', order_number=order_number,
             source='Scheduled job: auto-close', operator='system',
             summary=f'Closed in Intuiflow — {n} card(s) released automatically.')
    if result.get('error'):
        _log('errors', kind='auto_close_failed', title='Auto-release failed', source='Scheduled job: auto-close',
             summary='Checking Intuiflow for closed work orders failed; cards on closed orders stay assigned '
                     'until the next run (every 10 minutes).',
             details=[f"Detail: {result['error']}"],
             fix='Usually an Intuiflow outage — it retries on its own. If it keeps failing, check the Intuiflow '
                 'API token and the closed-orders call.')


def _migrate_legacy_exceptions() -> None:
    """Move the old Portal Exceptions (routing_cards.json) into the activity log once."""
    try:
        rows = card_data.pop_legacy_exceptions()
    except Exception:
        logger.exception('routing cards: could not read legacy exceptions')
        return
    for e in rows:
        _log('exceptions', notify_now=False, kind='over_receipt', title='Over-receipt', timestamp=e.get('at'),
             order_number=e.get('order_number'), card_id=e.get('card_id'), batch_number=e.get('batch_number'),
             op_name=e.get('op_name'), operator=e.get('name'),
             summary=f"Started {_q(e.get('actual_qty'))} at {e.get('op_name')}; "
                     f"{_q(e.get('expected_qty'))} were completed into it.",
             details=[f"Expected: {_q(e.get('expected_qty'))}   Started: {_q(e.get('actual_qty'))}"]
                     + ([f"Note: {e['note']}"] if e.get('note') else []),
             fix='Check for a miscount upstream or a mis-scanned card. Correct the quantities in Intuiflow if needed.')
    if rows:
        activity_log.prune()


_migrate_legacy_exceptions()
try:
    portal_config.seed_enabled()      # the switch no longer depends on .env once stored
except Exception:
    logger.exception('routing cards: could not seed the portal on/off switch')

_scheduler = BackgroundScheduler()
_scheduler.add_job(_job('auto-close', _auto_close), 'interval', minutes=10, id='job_routing_cards_auto_close')
_scheduler.add_job(_job('hourly transactions email', _send_hourly_digest), 'cron', minute=0,
                   id='job_routing_cards_hourly_digest')
_scheduler.add_job(_job('log retention', activity_log.prune), 'cron', hour=0, minute=5,
                   id='job_routing_cards_log_prune')
_scheduler.add_job(_job('card file backup', _backup_card_file), 'cron', hour=0, minute=15,
                   id='job_routing_cards_backup')
_scheduler.add_job(_job('portal shared refresh', _refresh_portal_snapshot), 'interval',
                   seconds=Config.ROUTING_PORTAL_POLL_SECONDS, max_instances=1, coalesce=True,
                   id='job_routing_cards_portal_refresh')

if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or os.environ.get('PRODUCTION') == '1':
    _scheduler.start()


@routing_cards_bp.errorhandler(Exception)
def _application_error(e):
    """Any unhandled error in this blueprint: log it (with traceback) and answer cleanly."""
    if isinstance(e, HTTPException):
        return e
    card_id = (request.view_args or {}).get('card_id')
    assignment = None
    try:
        assignment = card_data.get_active_assignment(card_id) if card_id else None
    except Exception:
        pass
    _log('errors', kind='app_error', title='Application error', source=f'{request.method} {request.path}',
         **_ctx(assignment, card_id=card_id) if assignment else {'card_id': card_id},
         summary=f'{type(e).__name__}: {e}',
         fix="A bug in the routing cards app — send this entry to IT. The user's action may not have been "
             "recorded; check the card's transactions before retrying.",
         traceback=traceback.format_exc())
    logger.exception('routing cards: unhandled error on %s %s', request.method, request.path)
    if isinstance(e, StateFileUnreadable):
        msg = ('The routing card data file is busy and could not be saved. Wait a moment and reload the page — '
               'check what was recorded before retrying. If it keeps happening, contact IT.')
        if request.path.startswith(('/routing-cards/c/', '/routing-cards/api/')) or request.is_json:
            return jsonify({'error': msg}), 503
        return msg, 503
    msg = 'Unexpected error — it was logged for IT. Your action may not have been recorded; reload the page.'
    if request.path.startswith(('/routing-cards/c/', '/routing-cards/api/')) or request.is_json:
        return jsonify({'error': msg}), 500
    return msg, 500

_UNAVAILABLE_MSG = 'Not recorded — Intuiflow could not be reached. Nothing was saved; please retry.'


def _can_write() -> bool:
    return session.get('access', {}).get('routing-cards') == 'write'


def _portal_on() -> bool:
    """The Portal Settings switch (read per request, so flipping it takes effect immediately)."""
    return portal_config.is_enabled()


def _portal_live() -> bool:
    """Portal turned on AND plant time zone loaded (tzdata present). Otherwise scans use the legacy redirect."""
    return _portal_on() and portal.PLANT_TZ is not None


def _portal_refusal():
    """(response, status) when portal API calls must be refused, else None."""
    if not _portal_on():
        return jsonify({'status': 'disabled',
                        'error': 'The portal was turned off — scan the card again. Nothing was recorded.'}), 404
    if portal.PLANT_TZ is None:
        return jsonify({'status': 'unavailable', 'error': 'The portal is unavailable (server time zone data '
                                                          'missing) — contact IT.'}), 503
    return None


# ============================================================================
# Resolve route — no auth (operator-facing, intranet only)
# ============================================================================

@routing_cards_bp.route('/portal-help')
def portal_how_to():
    """Operator how-to, linked from the portal page. No auth, like the portal itself."""
    card_id = (request.args.get('card') or '').strip()
    return render_template('routing_cards/portal_how_to.html',
                           card_id=card_id if re.fullmatch(r'[A-Za-z0-9_-]{1,40}', card_id) else None)


@routing_cards_bp.route('/c/<card_id>')
def resolve(card_id):
    card = card_data.lookup_card(card_id)
    if card is None:
        return render_template('routing_cards/card_status.html',
                               status='unknown', card_id=card_id), 404

    assignment = card_data.get_active_assignment(card_id)
    if assignment is None:
        return render_template('routing_cards/card_status.html',
                               status='unassigned', card_id=card_id)

    # Orders that were already being run in Intuiflow before the portal saw them finish in Intuiflow.
    if _portal_live() and not card_data.order_intuiflow_only(assignment['order_number']):
        return render_template('routing_cards/portal.html', card_id=card_id,
                               poll_seconds=Config.ROUTING_PORTAL_POLL_SECONDS,
                               plant_timezone=Config.INTUIFLOW_TIMEZONE)

    # ---- Legacy behaviour (portal disabled): redirect to the Intuiflow work order ----
    if not assignment.get('work_order_url'):
        return render_template('routing_cards/card_status.html',
                               status='unassigned', card_id=card_id)

    if not Config.INTUIFLOW_WORKORDER_BASE_URL:
        return render_template('routing_cards/card_status.html',
                               status='config_error', card_id=card_id), 500

    # Reconstruct from stored fields rather than parsing the stored URL's host,
    # so internal-proxy URLs pasted during assignment never pollute the redirect.
    target = portal_service.intuiflow_link(assignment)
    # Use a JS redirect instead of HTTP 302 — IIS ARR rewrites Location headers
    # in redirect responses, changing external hosts back to rwas01.
    return render_template_string(
        '<meta http-equiv="refresh" content="0; url={{ url }}">'
        '<script>window.location.replace({{ url | tojson }});</script>',
        url=target,
    ), 200


# ============================================================================
# Portal API — no auth (operator-facing, same as the resolve route)
# ============================================================================

@routing_cards_bp.route('/c/<card_id>/state')
def portal_state(card_id):
    refusal = _portal_refusal()
    if refusal:
        return refusal
    if card_data.lookup_card(card_id) is None:
        return jsonify({'status': 'unknown', 'card_id': card_id}), 404
    try:
        state = portal_service.build_state(card_data, portal_config, card_id,
                                           persist=request.args.get('poll') != '1')
    except IntuiflowUnavailable as e:
        logger.warning('routing portal state: Intuiflow unavailable for card %s: %s', card_id, e)
        assignment = card_data.get_active_assignment(card_id)
        key = (assignment or {}).get('order_number') or card_id
        if activity_log.should_log_outage(f'state:{key}'):
            _log('errors', kind='intuiflow_unavailable', title='Intuiflow unreachable', **_ctx(assignment),
                 source='Portal page load',
                 summary=f'The portal could not load card {card_id} from Intuiflow. Operators see "Retrying…".',
                 details=[f'Detail: {e}', 'Logged at most once per order every 15 minutes while it stays down.'],
                 fix="Check that the Intuiflow site and RWAS01's network are up. The page retries on its own.")
        return jsonify({'status': 'unavailable', 'card_id': card_id,
                        'error': 'Intuiflow could not be reached. Retrying…'}), 503
    if state.get('status') == 'intuiflow_only' and state.pop('newly_marked', False):
        _log('logs', kind='intuiflow_only', title='ORDER INTUIFLOW-ONLY', order_number=state['order_number'],
             card_id=card_id, batch_number=state.get('batch_number'), source='Portal page load',
             summary='This order already had transactions entered directly in Intuiflow and none from the portal, '
                     'so its cards keep redirecting to Intuiflow until it closes.')
    # Welcome pop-up (Portal Settings): shown by the page on every scan that opens the portal.
    state['welcome_popup'] = portal_config.get_all()['welcome_popup']
    return jsonify(state)


_ACTIONS = ('start', 'partial', 'undo_partial', 'complete', 'receive')


def _portal_assignment(card_id: str, body: dict):
    """(assignment, None) or (None, error response) — the page must still match the live assignment."""
    assignment = card_data.get_active_assignment(card_id)
    if assignment is None or assignment['id'] != body.get('assignment_id'):
        return None, (jsonify({'error': 'This card was released or replaced since the page loaded. '
                                        'Nothing was recorded — reload the page.'}), 409)
    if not assignment.get('routing') or not assignment.get('wo_id'):
        return None, (jsonify({'error': 'Work order details are not cached yet — reload the page.'}), 409)
    return assignment, None


def _operator_name(body: dict):
    """(name, is_new, None) or (None, None, error response)."""
    name = portal.clean_name(body.get('name'))
    if not name:
        return None, None, (jsonify({'error': 'Enter your name.'}), 400)
    new_name = bool(body.get('new_name'))
    if new_name:
        name = portal.normalize_person_name(name)
        if not portal.valid_full_name(name):
            return None, None, (jsonify({'error': "Enter your first and last name, e.g. 'John Doe'."}), 400)
        # A typed name that already exists (any case) is used exactly as stored.
        known = next((o['name'] for o in portal_config.get_all()['operators']
                      if o['name'].lower() == name.lower()), None)
        name = known or name
    return name, new_name, None


def _quantity(body: dict, key: str = 'quantity'):
    try:
        q = float(body.get(key))
    except (TypeError, ValueError):
        return None
    return q if q == q else None     # NaN guard


_ACTION_LABEL = {'start': 'start', 'partial': 'save count', 'undo_partial': 'remove saved count',
                 'complete': 'complete', 'receive': 'receive'}
_STEP_LABEL   = {'start': 'Start', 'receive': 'Receive', 'complete': 'Complete'}


def _log_submit(action: str, result: dict, assignment: dict, op, name, note: str, reason) -> None:
    """Activity log for one portal submit: the transaction, its accepted warnings, or its failure."""
    op_seq, op_name = op[0], op[1]
    ctx   = _ctx(assignment, op_name=op_name, operator=name)
    notes = [f'Note: {note}'] if note else []
    steps = result.get('steps') or []
    is_completion = op_seq == max(r[0] for r in assignment['routing'])
    where = 'into stock' if is_completion else f'into the {op_name} buffer'
    qty   = _q(result.get('quantity'))

    # Accepted warnings — logged whenever the start itself landed, even if its receive then failed.
    if action == 'start' and result.get('over_receipt'):
        o = result['over_receipt']
        _log('exceptions', kind='over_receipt', title='Over-receipt', **ctx, source='Portal',
             summary=f"Started {_q(o['actual'])} at {op_name}; {_q(o['expected'])} were completed into it.",
             details=[f"Expected: {_q(o['expected'])}   Started: {_q(o['actual'])}   "
                      f"Extra: {_q(float(o['actual']) - float(o['expected']))}", *notes],
             fix='Check for a miscount upstream or a mis-scanned card. Correct the quantities in Intuiflow if needed.')
    if action == 'start' and result.get('skipped'):
        _log('exceptions', kind='early_start', title='Started ahead of routing', **ctx, source='Portal',
             summary=f'Started {qty} at {op_name} before this batch finished the earlier resources.',
             details=['Skipped resources:',
                      *[f"  - {k['name']} ({k['op_seq']}): {k['state']}" for k in result['skipped']],
                      f"Start quantity used: {qty}", *notes],
             fix='The batch may have skipped steps, or those steps were not recorded. Check the card and record '
                 'or correct the earlier resources if needed.')

    if not result.get('ok'):
        if not steps:
            return      # portal-only action that found nothing to do (e.g. no saved count to remove)
        failed = next((s for s in steps if s['result'] == 'failed'), None)
        errs   = '; '.join((failed or {}).get('errors') or []) or 'no reason given'
        landed = [s['step'] for s in steps if s['result'] != 'failed']
        if action == 'start' and 'start' in landed and failed and failed['step'] == 'receive':
            _log('errors', kind='receive_after_start', title='Receive rejected after start', **ctx, source='Portal',
                 summary=f'Start of {qty} recorded; the receive of {qty} was rejected.',
                 details=[f'Intuiflow said: {errs}', *notes],
                 fix='The operator can press "Record missing Receive" on the card. Completing is blocked until then.')
        else:
            step = (failed or {}).get('step') or action
            _log('errors', kind='intuiflow_rejected', title=f"{_STEP_LABEL.get(step, step.title())} rejected by Intuiflow",
                 **ctx, source='Portal', summary='Nothing was recorded.',
                 details=[f"Sent: {step} {_q(result.get('quantity'))}", f'Intuiflow said: {errs}', *notes],
                 fix='Check the order in Intuiflow (resource closed early, order on hold, entry already there?), '
                     'correct it there, then have the operator resubmit.')
        return

    if steps and all(s['result'] == 'duplicate' for s in steps):
        return          # a resubmit of something already recorded — nothing new happened
    # the late reason is sent only with the last batch's receive
    late = [f'Late reason: {reason}'] if reason and result.get('receive_is_last') else []
    if action == 'start':
        rec = result.get('received')
        last = ' (last batch)' if result.get('receive_is_last') else ''
        s_last = ' (last batch)' if result.get('start_is_last') else ''
        _log('logs', kind='start', title='START + RECEIVE' if rec else 'START', **ctx, source='Portal',
             summary=f'Started {qty}{s_last}' + (f', received {qty} {where}{last}' if rec else '') + '.',
             details=late + notes)
    elif action == 'receive':
        last = ' (last batch)' if result.get('receive_is_last') else ''
        _log('logs', kind='receive', title='RECEIVE', **ctx, source='Portal',
             summary=f'Recorded the missing receive of {qty} {where}{last}.',
             details=([f'Late reason: {reason}'] if reason and result.get('receive_is_last') else []) + notes)
    elif action == 'partial':
        _log('logs', kind='count_saved', title='COUNT SAVED', **ctx, source='Portal',
             summary=f"{qty} saved as completed so far ({_q(result.get('partial_total'))} in total, "
                     f"{_q(result.get('still_open'))} still open) — portal only.", details=notes)
    elif action == 'undo_partial':
        removed = result.get('removed') or {}
        _log('logs', kind='count_removed', title='COUNT REMOVED', **{**ctx, 'operator': None}, source='Portal',
             summary=f"Removed the saved count of {_q(removed.get('qty'))}"
                     + (f" (saved by {removed['name']})" if removed.get('name') else '') + ' — portal only.')
    else:
        total, scrap = float(result.get('quantity') or 0), float(result.get('scrap') or 0)
        title = 'BATCH SCRAPPED' if total == 0 else ('COMPLETE (LAST)' if result.get('is_last_batch') else 'COMPLETE')
        summary = (f'Completed 0 — the whole batch ({_q(scrap)}) was scrapped at {op_name}' if total == 0
                   else f'Completed {qty}' + (f', scrapped {_q(scrap)}' if scrap > 0 else ''))
        if result.get('is_last_batch'):
            summary += f', last batch at {op_name}'
        if result.get('close_due'):
            summary += '; every batch is now accounted for at the final resource'
        _log('logs', kind='complete', title=title, **ctx, source='Portal', summary=summary + '.', details=notes)
        if total == 0:
            _log('exceptions', kind='batch_scrapped', title='Whole batch scrapped', **ctx, source='Portal',
                 summary=f'Completed 0 at {op_name} — the entire batch of {_q(scrap)} was scrapped.',
                 details=[f'Started: {_q(scrap)}   Completed: 0   Scrapped: {_q(scrap)}',
                          'No later resource will see this batch; the order now has one batch fewer.', *notes],
                 fix='Confirm the scrap is real (not a miscount or a wrong quantity typed). If it was a mistake, the '
                     'operator can press Undo Completion on the card, or correct it in Intuiflow.')


def _log_void(result: dict, assignment: dict) -> None:
    items   = result.get('items') or []
    legs    = {i['leg'] for i in items}
    what    = 'UNDO COMPLETION' if 'complete' in legs else 'UNDO START'
    ctx     = _ctx(assignment, op_name=result.get('op_name'))
    desc    = lambda rows: ', '.join(f"{r['leg']} {_q(r['qty'])} (tx {r['id']})" for r in rows)
    if result.get('ok'):
        _log('logs', kind='void', title=what, **ctx, source='Portal', summary=f'Voided {desc(items)}.')
        return
    done = [i for i in items if i['id'] in (result.get('voided') or [])]
    left = [i for i in items if i not in done]
    _log('errors', kind='void_failed', title=f"{what.title()} {'incomplete' if done else 'failed'}", **ctx,
         source='Portal',
         summary=(f'Voided: {desc(done)}. Not voided: {desc(left)}.' if done else f'Nothing was voided ({desc(left)}).'),
         details=[f"Detail: {result.get('detail') or result.get('error')}"],
         fix=('Void the remaining entries in Intuiflow, or have the operator press Undo again.' if done else
              'Have the operator press Undo again; if it keeps failing, void the entries in Intuiflow.'))


@routing_cards_bp.route('/c/<card_id>/submit', methods=['POST'])
def portal_submit(card_id):
    """
    Operator entry. action:
      start        — one start at the full received qty (server-set); optional confirmed over-receipt
      partial      — portal-only partial completion (never posted to Intuiflow)
      undo_partial — drop the last partial at this op
      complete     — final: ONE complete = partials + quantity. IsLastBatch is derived by the server; the
                     result's close_due tells the page to ask about closing the work order
      receive      — retry a missing receive at a buffered resource (Completion or mid-routing buffer)
    """
    refusal = _portal_refusal()
    if refusal:
        return refusal

    body   = request.get_json(force=True, silent=True) or {}
    action = body.get('action')
    if action not in _ACTIONS:
        return jsonify({'error': 'Invalid action'}), 400
    assignment, err = _portal_assignment(card_id, body)
    if err:
        return err
    op_seq = portal.to_int(body.get('op_seq'))
    op     = next((r for r in assignment['routing'] if r[0] == op_seq), None)
    if op is None:
        return jsonify({'error': 'That resource is not on this order\'s routing.'}), 400

    name = new_name = None
    if action != 'undo_partial':
        name, new_name, err = _operator_name(body)
        if err:
            return err
    note   = (body.get('note') or '').strip()
    notes  = portal.build_notes(card_id, assignment['batch_number'], name or '', note)
    reason = (body.get('reason') or '').strip() or None

    try:
        if action == 'start':
            over = None
            if body.get('over_receipt'):
                over = _quantity(body, 'over_qty')
                if over is None or not body.get('over_receipt_confirmed'):
                    return jsonify({'error': 'Confirm the larger quantity to record it.'}), 400
            result = portal_service.start(card_data, portal_config, assignment, op_seq=op_seq, notes=notes,
                                          reason=reason, over_qty=over)
        elif action == 'receive':
            result = portal_service.receive(card_data, portal_config, assignment, op_seq=op_seq,
                                            notes=notes, reason=reason)
        elif action == 'partial':
            qty = _quantity(body)
            if qty is None:
                return jsonify({'error': 'Enter a valid quantity.'}), 400
            result = portal_service.add_partial(card_data, portal_config, assignment, op_seq=op_seq,
                                                qty=qty, name=name, note=note)
        elif action == 'undo_partial':
            result = portal_service.undo_partial(card_data, portal_config, assignment, op_seq=op_seq)
        else:
            qty = _quantity(body)
            if qty is None:
                return jsonify({'error': 'Enter a valid quantity.'}), 400
            result = portal_service.complete(card_data, portal_config, assignment, op_seq=op_seq, qty=qty,
                                             notes=notes)
    except portal_service.ActionError as e:
        return jsonify({'error': str(e)}), e.status
    except IntuiflowUnavailable as e:
        logger.warning('routing portal %s: Intuiflow unavailable (card %s, op %s): %s', action, card_id, op_seq, e)
        _log('errors', kind='intuiflow_unavailable', title='Intuiflow unreachable',
             **_ctx(assignment, op_name=op[1], operator=name), source='Portal',
             summary=f'Action: {_ACTION_LABEL[action]}. Nothing was recorded, unless the connection dropped '
                     'partway through.',
             details=[f'Detail: {e}'],
             fix="Check that the Intuiflow site and RWAS01's network are up, and check the card's transactions. "
                 'The operator can retry — anything already recorded is not posted twice.')
        return jsonify({'error': _UNAVAILABLE_MSG}), 503

    _log_submit(action, result, assignment, op, name, note, reason)

    if result['ok'] and new_name:
        # Operator added their name — keep it, linked to this resource, for next time.
        portal_config.add_operator(name, op[1])

    payload = {**result, 'success': result['ok'], 'wo_closed': False,
               'operator_name': name, 'intuiflow_link': portal_service.portal_link(assignment)}
    return jsonify(payload), (200 if result['ok'] else 422)


@routing_cards_bp.route('/c/<card_id>/void', methods=['POST'])
def portal_void(card_id):
    """Void one of this card's frontier entries (with the legs above it). There is no un-void."""
    refusal = _portal_refusal()
    if refusal:
        return refusal
    body = request.get_json(force=True, silent=True) or {}
    assignment, err = _portal_assignment(card_id, body)
    if err:
        return err
    try:
        result = portal_service.void(card_data, portal_config, assignment, tx_id=body.get('tx_id'))
    except portal_service.ActionError as e:
        return jsonify({'error': str(e)}), e.status
    except IntuiflowUnavailable as e:
        logger.warning('routing portal void: Intuiflow unavailable (card %s): %s', card_id, e)
        _log('errors', kind='intuiflow_unavailable', title='Intuiflow unreachable', **_ctx(assignment),
             source='Portal', summary='Action: undo. Nothing was voided.', details=[f'Detail: {e}'],
             fix="Check that the Intuiflow site and RWAS01's network are up. The operator can retry.")
        return jsonify({'error': 'Intuiflow could not be reached — nothing was voided. Retry.'}), 503
    _log_void(result, assignment)
    logger.info('routing portal void request: card=%s tx=%s from %s → %s',
                card_id, body.get('tx_id'), request.remote_addr, result)
    return jsonify({**result, 'success': result['ok']}), (200 if result['ok'] else 422)


def _log_closeout(result: dict, assignment: dict, name: str) -> None:
    """Log the last-batch close-out entries posted before the Close (and any that Intuiflow refused)."""
    items = result.get('closeout') or []
    if not items:
        return
    ctx = _ctx(assignment, operator=name or None)
    by_op: dict = {}
    for i in items:
        by_op.setdefault(i['name'], []).append(i)
    posted = [f"{op}: " + ', '.join(i['leg'] for i in rows if i['ok']) for op, rows in by_op.items()
              if any(i['ok'] for i in rows)]
    failed = [i for i in items if not i['ok']]
    if posted:
        _log('logs', kind='closeout', title='LAST-BATCH CLOSE-OUT', **ctx, source='Portal',
             summary='Marked the last batch (0-quantity entries) before closing: '
                     + ', '.join(op for op, rows in by_op.items() if any(i['ok'] for i in rows)) + '.',
             details=posted)
    if failed:
        blocked = bool(result.get('closeout_blocked'))
        _log('errors', kind='closeout_failed',
             title='Close blocked: final resource not marked' if blocked else 'Close-out incomplete', **ctx,
             source='Portal',
             summary=('The order was NOT closed: Intuiflow refused the last-batch entry at the final resource, '
                      'and closing without it would make the Fishbowl close job skip the inventory update.'
                      if blocked else
                      'Some last-batch entries were refused; the final resource is marked, so the order was closed.'),
             details=[f"{i['name']} {i['leg']}: {'; '.join(i['errors']) or 'not accepted'}" for i in failed],
             fix=('Mark the last batch at the final resource in Intuiflow (complete 0, last batch), then press '
                  'Close again.' if blocked else
                  'Optional: set the last-batch flag on those resources in Intuiflow.'))


@routing_cards_bp.route('/c/<card_id>/close-declined', methods=['POST'])
def portal_close_declined(card_id):
    """
    The operator declined the Close prompt after a whole-batch scrap left every live batch accounted for at the
    final resource (no last-batch complete there). Nobody will reach the final resource again, so the order
    would sit open — log an exception so Scheduling closes it. Declining at the final resource itself is not
    logged (the operator there can close it later).
    """
    refusal = _portal_refusal()
    if refusal:
        return refusal
    body = request.get_json(force=True, silent=True) or {}
    assignment, err = _portal_assignment(card_id, body)
    if err:
        return err
    try:
        state = portal_service.build_state(card_data, portal_config, card_id, persist=True)    # live read
    except IntuiflowUnavailable:
        return jsonify({'ok': False}), 503
    close = state.get('close') or {}
    if state.get('status') != 'open' or not close.get('ready') or close.get('last_batch_marked'):
        return jsonify({'ok': True, 'logged': False})
    order = assignment['order_number']
    if not activity_log.should_log_outage(f'close-declined:{order}', minutes=10):
        return jsonify({'ok': True, 'logged': False})
    comp = next((o for o in state.get('ops', []) if o.get('op_seq') == state.get('completion_op_seq')), {})
    _log('exceptions', kind='order_left_open', title='Order left open', **_ctx(assignment), source='Portal',
         summary=f"Every batch is accounted for at {comp.get('name') or 'the final resource'} (the last live batch "
                 'was scrapped whole upstream), but the operator chose not to close the work order.',
         details=[f"Completed at {comp.get('name') or 'the final resource'}: {_q(close.get('completion_completed'))}",
                  *([f"Cards still in flight: {', '.join(c['card_id'] for c in close['in_flight'])}"]
                    if close.get('in_flight') else [])],
         fix='No batch will reach the final resource again. Close the work order from the portal (scan a card on '
             'the order → final resource → Close work order) so the last batch is marked before closing.')
    return jsonify({'ok': True, 'logged': True})


@routing_cards_bp.route('/c/<card_id>/close', methods=['POST'])
def portal_close(card_id):
    """Close the work order (retry path, or after declining at submit). Never Reopen."""
    refusal = _portal_refusal()
    if refusal:
        return refusal
    body = request.get_json(force=True, silent=True) or {}
    assignment, err = _portal_assignment(card_id, body)
    if err:
        return err
    try:
        # live read (not the poll snapshot): the gate must see a scrap posted a moment ago
        state = portal_service.build_state(card_data, portal_config, card_id, persist=True)
        if state.get('status') == 'intuiflow_only':
            return jsonify({'status': 'intuiflow_only', 'redirect_url': state.get('redirect_url'),
                            'error': portal_service._INTUIFLOW_ONLY_MSG}), 409
        if state.get('status') == 'closed':
            n = card_data.close_work_order(assignment['order_number'])['closed_count']
            _log('logs', kind='order_closed', title='ORDER CLOSED', **_ctx(assignment), source='Portal',
                 summary=f'Work order was already closed in Intuiflow; {n} card(s) released.')
            return jsonify({'success': True, 'ok': True, 'already_closed': True, 'wo_closed': True})
        if state.get('status') != 'open' or not state['close']['ready']:
            return jsonify({'error': 'Every batch must be completed (or scrapped) at the final resource before '
                                     'the work order can be closed here.'}), 409
        n_cards = card_data.active_card_count(assignment['order_number'])
        name = portal.normalize_person_name(body.get('name') or '')
        result = portal_service.close_order(card_data, portal_config, assignment,
                                            name=name if portal.valid_full_name(name) else '')
    except portal_service.ActionError as e:
        return jsonify({'error': str(e)}), e.status
    except IntuiflowUnavailable as e:
        logger.warning('routing portal close: Intuiflow unavailable (card %s): %s', card_id, e)
        _log('errors', kind='intuiflow_unavailable', title='Intuiflow unreachable', **_ctx(assignment),
             source='Portal', summary='Action: close work order. The order was not closed.',
             details=[f'Detail: {e}'],
             fix="Check that the Intuiflow site and RWAS01's network are up, then press Close again.")
        return jsonify({'error': 'Intuiflow could not be reached — the order was not closed. Retry.'}), 503
    _log_closeout(result, assignment, name)
    if result.get('closeout_blocked'):
        return jsonify({**result, 'success': False, 'wo_closed': False}), 422
    if result['ok']:
        _log('logs', kind='order_closed', title='ORDER CLOSED', **_ctx(assignment), source='Portal',
             summary=(f'Work order was already closed in Intuiflow; {n_cards} card(s) released.'
                      if result.get('already_closed') else
                      f'Work order closed in Intuiflow; {n_cards} card(s) released.'))
    else:
        _log('errors', kind='close_failed', title='Close failed', **_ctx(assignment), source='Portal',
             summary='The work order is still open in Intuiflow.',
             details=[f'Intuiflow said: {m}' for m in (result.get('errors') or ['no reason given'])],
             fix="Check the order's resources in Intuiflow and close it there if needed, then press Close again "
                 '(an order already closed is recognised).')
    return jsonify({**result, 'success': result['ok'], 'wo_closed': result['ok']}), (200 if result['ok'] else 422)


# ============================================================================
# Page routes — require login + routing-cards access
# ============================================================================

@routing_cards_bp.route('/')
@access_required('routing-cards')
def index():
    can_write = _can_write()
    cards     = card_data.list_cards_with_assignments()
    card_host = Config.CARD_HOST_BASE_URL.rstrip('/')

    unassigned_cards = [a for a in cards if not a.get("assignment")]
    assigned_cards = [a for a in cards if a.get("assignment")]
    assigned_cards = sorted(assigned_cards, key=lambda d: ([d.get("assignment").get("order_number"),
                                                            d.get("assignment").get("batch_number")]))

    # Derive active orders for the close-work-order dropdown
    order_counts = {}
    for c in cards:
        if c['assignment']:
            on = c['assignment']['order_number']
            order_counts[on] = order_counts.get(on, 0) + 1
    active_orders = [{'order_number': on, 'card_count': cnt}
                     for on, cnt in sorted(order_counts.items())]

    return render_template('routing_cards/index.html',
                           assigned_cards=assigned_cards, unassigned_cards = unassigned_cards,
                           can_write=can_write, card_host=card_host, active_orders=active_orders,
                           portal_config=portal_config.get_all(),
                           log_counts=activity_log.counts(),
                           notify_config=activity_log.get_notify(),
                           portal_enabled=_portal_on(),
                           portal_tz_error=portal.PLANT_TZ_ERROR)


@routing_cards_bp.route('/how-to')
@access_required('routing-cards')
def how_to():
    return render_template('routing_cards/how_to.html')


@routing_cards_bp.route('/assign')
@access_required('routing-cards')
def assign():
    return render_template('routing_cards/assign.html', can_write=_can_write(),
                           portal_enabled=_portal_on())


# ============================================================================
# API routes — require login
# ============================================================================

def _missing_batch_msg() -> str:
    return 'Missing/invalid batch size in Intuiflow — contact IT.'


def _order_checks(order_number: str):
    """
    Intuiflow checks shared by assigning and replacing a card. Returns (wo_fields | None, None) or
    (None, error response). With the portal enabled the order must be open/released with a batch size.
    """
    try:
        detail = portal_service.get_wo_detail(order_number)
    except IntuiflowUnavailable:
        if _portal_on():
            return None, (jsonify({'error': 'Intuiflow could not be reached — card not assigned. Retry the scan.'}), 503)
        return None, None
    if detail:
        wo_fields = portal.normalize_wo_detail(detail)
        # An order that already has cards keeps its frozen snapshot — the live batch size is not re-read.
        snap = card_data.order_snapshot(order_number)
        effective = {**wo_fields, **snap} if snap else wo_fields
        if _portal_on() and portal.missing_batch_data(effective):
            return None, (jsonify({'error': _missing_batch_msg()}), 409)
        return wo_fields, None
    if detail == {} and _portal_on():
        return None, (jsonify({'error': f'Order {order_number} was not found in Intuiflow as an open, '
                                        'released work order.'}), 409)
    return None, None


@routing_cards_bp.route('/api/wo-detail')
@login_required
def api_wo_detail():
    """
    Stage-1 lookup for the assign wizard: confirm the order exists and has batch data, and list the
    cards already actively assigned to it (so re-entering an order's URL shows and edits them).
    """
    order_number = (request.args.get('order_number') or '').strip()
    if not order_number:
        return jsonify({'error': 'order_number is required'}), 400
    existing = [{'card_id': a['card_id'], 'batch_number': a['batch_number'], 'id': a['id'],
                 'submitted': card_data.is_submitted(a)}
                for a in card_data.active_assignments(order_number)]
    try:
        detail = portal_service.get_wo_detail(order_number)
    except IntuiflowUnavailable:
        return jsonify({'error': 'Intuiflow could not be reached — retry in a moment.',
                        'assignments': existing}), 503
    if not detail:
        return jsonify({'success': True, 'found': False, 'assignments': existing})
    wo = portal.normalize_wo_detail(detail)
    # Cards already assigned → the order's frozen snapshot (batch size, qty, Y) is what counts.
    snap = card_data.order_snapshot(order_number)
    if snap:
        wo.update({k: v for k, v in snap.items() if v is not None})
    wo['order_batches'] = (snap or {}).get('order_batches') or order_batches(wo['order_quantity'], wo['batch_size'])
    return jsonify({'success': True, 'found': True,
                    'assignments': existing,
                    'active_cards': len(existing),
                    'snapshot': bool(snap),
                    'missing_batch_data': portal.missing_batch_data(wo),
                    'missing_batch_msg': _missing_batch_msg(),
                    'detail': {k: wo[k] for k in ('batch_size', 'order_batches', 'order_quantity',
                                                  'part_description', 'promise_date', 'raw_material_type')}})


@routing_cards_bp.route('/api/assign', methods=['POST'])
@login_required
def api_assign():
    body            = request.get_json(force=True, silent=True) or {}
    card_id         = (body.get('card_id') or '').strip()
    order_number    = (body.get('order_number') or '').strip()
    part_number     = (body.get('part_number') or '').strip()
    revision        = (body.get('revision') or '').strip()
    work_order_url  = (body.get('work_order_url') or '').strip()

    if not card_id or not order_number:
        return jsonify({'error': 'card_id and order_number are required'}), 400

    # Same card scanned twice, or a card on another order — reject before the (slow) Intuiflow lookup.
    # Cards are never moved between orders; they return to the pool when their order closes.
    current = card_data.get_active_assignment(card_id)
    if current and current['order_number'] == order_number:
        return jsonify({'error': 'This card is already assigned to this work order.',
                        'already_on_order': True}), 409
    if current:
        return jsonify({'error': f"Card {card_id} is assigned to order {current['order_number']}. A card stays "
                                 'with its order until that order closes — use a card from the unassigned pool.',
                        'conflict': True, 'current_order': current['order_number']}), 409

    # Cache WO detail on the assignment. With the portal enabled the detail is mandatory
    # (wo_id keys every transaction call; batch math needs BatchSize). Y and the batch size are frozen
    # at the order's first assignment (CardData.assign_card copies the snapshot to later cards).
    wo_fields, err = _order_checks(order_number)
    if err:
        return err

    result = card_data.assign_card(
        card_id, order_number, part_number, revision,
        assigned_by=session.get('username', 'unknown'),
        work_order_url=work_order_url,
        wo_fields=wo_fields,
    )
    if not result['ok']:
        if result.get('conflict'):
            return jsonify({'error': result['error'], 'conflict': True,
                            'current_order': result['current_order']}), 409
        return jsonify({'error': result['error'], 'full': bool(result.get('full'))}), 409

    y = result.get('order_batches')
    of_y = f" of {y}" if y else ''
    _log('logs', kind='assign', title='ASSIGN', order_number=order_number, card_id=card_id,
         batch_number=result['batch_number'], operator=_who(), source='Assign wizard',
         summary=f"Card {card_id} assigned as batch {result['batch_number']}{of_y}.")
    return jsonify({'success': True, 'batch_number': result['batch_number'], 'id': result['id'],
                    'order_batches': result.get('order_batches'), 'assigned': result.get('assigned')})


@routing_cards_bp.route('/api/assign/complete', methods=['POST'])
@login_required
def api_assign_complete():
    """The assign wizard's Complete button: submit the order's cards (no unassigning after this) and log it."""
    body         = request.get_json(force=True, silent=True) or {}
    order_number = (body.get('order_number') or '').strip()
    if not order_number:
        return jsonify({'error': 'order_number is required'}), 400
    card_data.submit_order(order_number)
    rows = sorted(card_data.active_assignments(order_number), key=lambda a: a['batch_number'])
    y    = (card_data.order_snapshot(order_number) or {}).get('order_batches')
    _log('logs', kind='order_assigned', title='WORK ORDER ASSIGNED', order_number=order_number,
         operator=_who(), source='Assign wizard',
         summary=f"All {len(rows)}{f' of {y}' if y else ''} card(s) assigned.",
         details=[f"Batch {a['batch_number']}: card {a['card_id']}" for a in rows])
    return jsonify({'success': True})


@routing_cards_bp.route('/api/cards/<card_id>/replace', methods=['POST'])
@login_required
def api_replace_card(card_id):
    """
    Lost / stuck / damaged card (never scrapped): a new card takes over its batch on the same order,
    with all of its history. Same checks as a fresh assignment.
    """
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    body         = request.get_json(force=True, silent=True) or {}
    new_card_id  = (body.get('new_card_id') or '').strip()
    order_number = (body.get('order_number') or '').strip()
    old_card_id  = card_id.strip()
    if not new_card_id or not order_number:
        return jsonify({'error': 'new_card_id and order_number are required'}), 400

    current = card_data.get_active_assignment(new_card_id)
    if current and current['order_number'] == order_number:
        return jsonify({'error': 'That card is already assigned to this work order.'}), 409
    if current:
        return jsonify({'error': f"Card {new_card_id} is assigned to order {current['order_number']}. A card "
                                 'stays with its order until that order closes — use a card from the unassigned pool.',
                        'conflict': True, 'current_order': current['order_number']}), 409
    _, err = _order_checks(order_number)
    if err:
        return err

    result = card_data.replace_card(old_card_id, new_card_id, order_number,
                                    assigned_by=session.get('username', 'unknown'))
    if not result['ok']:
        if result.get('conflict'):
            return jsonify({'error': result['error'], 'conflict': True,
                            'current_order': result['current_order']}), 409
        return jsonify({'error': result['error']}), 409
    logger.info('routing cards: card %s replaced by %s on order %s (batch %s) by %s', old_card_id, new_card_id,
                order_number, result['batch_number'], session.get('username'))
    _log('logs', kind='replace', title='REPLACE CARD', order_number=order_number, card_id=new_card_id,
         batch_number=result['batch_number'], operator=_who(), source=body.get('source') or 'Admin page',
         summary=f"Card {old_card_id} replaced by {new_card_id} (batch {result['batch_number']}) — its "
                 'history and saved counts carried over.')
    return jsonify({'success': True, **result})


@routing_cards_bp.route('/api/cards/<card_id>/unassign', methods=['POST'])
@login_required
def api_unassign_card(card_id):
    body   = request.get_json(force=True, silent=True) or {}
    result = card_data.unassign_card(card_id.strip())
    if not result['ok']:
        return jsonify({'error': result['error']}), (409 if result.get('submitted') else 404)
    _log('logs', kind='unassign', title='UNASSIGN', order_number=result['order_number'], card_id=card_id.strip(),
         batch_number=result['batch_number'], operator=_who(), source=body.get('source') or 'Admin page',
         summary=f"Card {card_id.strip()} unassigned from {result['order_number']} (batch {result['batch_number']}).")
    return jsonify({'success': True})


@routing_cards_bp.route('/api/close', methods=['POST'])
@login_required
def api_close():
    body         = request.get_json(force=True, silent=True) or {}
    order_number = (body.get('order_number') or '').strip()
    if not order_number:
        return jsonify({'error': 'order_number is required'}), 400
    result = card_data.close_work_order(order_number)
    _log('logs', kind='admin_release', title='ORDER RELEASED (ADMIN)', order_number=order_number,
         operator=_who(), source='POST /routing-cards/api/close',
         summary=f"{result['closed_count']} active card(s) released by the admin close route. The order was "
                 'NOT closed in Intuiflow.')
    return jsonify({'success': True, 'closed_count': result['closed_count']})


@routing_cards_bp.route('/api/cards')
@login_required
def api_cards():
    return jsonify({'success': True, 'cards': card_data.list_cards_with_assignments()})


@routing_cards_bp.route('/api/cards/register', methods=['POST'])
@login_required
def api_register_cards():
    body         = request.get_json(force=True, silent=True) or {}
    card_ids_raw = body.get('card_ids', '')
    if isinstance(card_ids_raw, list):
        card_ids = card_ids_raw
    else:
        card_ids = [c.strip() for c in re.split(r'[\n,\s]+', str(card_ids_raw)) if c.strip()]

    if not card_ids:
        return jsonify({'error': 'No card IDs provided'}), 400

    result = card_data.register_cards(card_ids)
    if result['added']:
        _log('logs', kind='cards_registered', title='CARDS REGISTERED', operator=_who(), source='Admin page',
             summary=f"{len(result['added'])} card(s) added to the pool"
                     + (f"; {len(result['duplicates'])} already registered" if result['duplicates'] else '') + '.',
             details=[f"Added: {', '.join(result['added'])}"]
                     + ([f"Already registered: {', '.join(result['duplicates'])}"] if result['duplicates'] else []))
    return jsonify({'success': True, 'added': result['added'], 'duplicates': result['duplicates']})


@routing_cards_bp.route('/api/logs')
@login_required
def api_logs():
    """All three log categories (newest first) plus their counts."""
    return jsonify({'success': True, 'counts': activity_log.counts(),
                    **{c: activity_log.entries(c) for c in CATEGORIES}})


@routing_cards_bp.route('/api/logs/<category>', methods=['DELETE'])
@login_required
def api_clear_logs(category):
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    if category not in CATEGORIES:
        return jsonify({'error': 'Unknown log category'}), 400
    cleared = activity_log.clear(category)
    logger.info('routing cards: %s cleared %s %s log entries', _who(), cleared, category)
    return jsonify({'success': True, 'cleared': cleared, 'counts': activity_log.counts()})


@routing_cards_bp.route('/api/notifications')
@login_required
def api_get_notifications():
    return jsonify({'success': True, 'notify': activity_log.get_notify()})


@routing_cards_bp.route('/api/notifications/<notify_type>', methods=['PUT'])
@login_required
def api_put_notifications(notify_type):
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    if notify_type not in NOTIFY_TYPES:
        return jsonify({'error': 'Unknown notification type'}), 400
    body = request.get_json(force=True, silent=True) or {}
    recipients = body.get('recipients')
    if not isinstance(recipients, list):
        return jsonify({'error': 'recipients must be a list'}), 400
    bad = [r for r in recipients if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', str(r).strip())]
    if bad:
        return jsonify({'error': f"Not a valid email address: {', '.join(map(str, bad))}"}), 400
    if body.get('enabled') and not recipients:
        return jsonify({'error': 'Add at least one recipient before switching this email on.'}), 400
    return jsonify({'success': True, 'notify': activity_log.set_notify(notify_type, bool(body.get('enabled')),
                                                                      recipients)})


@routing_cards_bp.route('/api/portal-enabled', methods=['PUT'])
@login_required
def api_put_portal_enabled():
    """The Portal Settings on/off switch. Takes effect on the next scan / portal request."""
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    body = request.get_json(force=True, silent=True) or {}
    if not isinstance(body.get('enabled'), bool):
        return jsonify({'error': 'enabled must be true or false'}), 400
    was = _portal_on()
    enabled = portal_config.set_enabled(body['enabled'])['enabled']
    if enabled != was:
        _log('logs', kind='portal_toggle', title='PORTAL TURNED ON' if enabled else 'PORTAL TURNED OFF',
             operator=_who(), source='Portal Settings',
             summary=('Scans now open the routing portal.' if enabled else
                      'Scans now redirect to Intuiflow; open portal pages stop on their next refresh or submit.'))
    return jsonify({'success': True, 'enabled': enabled,
                    'tz_error': portal.PLANT_TZ_ERROR if enabled and portal.PLANT_TZ is None else None})


@routing_cards_bp.route('/api/portal-welcome', methods=['PUT'])
@login_required
def api_put_portal_welcome():
    """Portal Settings: the welcome pop-up shown every time a card opens the portal."""
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    body = request.get_json(force=True, silent=True) or {}
    if not isinstance(body.get('enabled'), bool):
        return jsonify({'error': 'enabled must be true or false'}), 400
    was = portal_config.get_all()['welcome_popup']
    on  = portal_config.set_welcome_popup(body['enabled'])['welcome_popup']
    if on != was:
        _log('logs', kind='portal_welcome', title='WELCOME POP-UP ON' if on else 'WELCOME POP-UP OFF',
             operator=_who(), source='Portal Settings',
             summary=('Operators see the welcome pop-up every time they scan a card into the portal.' if on else
                      'The portal welcome pop-up is no longer shown.'))
    return jsonify({'success': True, 'enabled': on})


@routing_cards_bp.route('/api/portal-config', methods=['GET'])
@login_required
def api_get_portal_config():
    return jsonify({'success': True, 'config': portal_config.get_all()})


@routing_cards_bp.route('/api/portal-config', methods=['PUT'])
@login_required
def api_put_portal_config():
    if not _can_write():
        return jsonify({'error': 'Write access required'}), 403
    body = request.get_json(force=True, silent=True) or {}
    updates = {k: body[k] for k in (*PortalConfig.LISTS, 'operators') if isinstance(body.get(k), list)}
    if not updates:
        return jsonify({'error': 'No lists provided'}), 400
    return jsonify({'success': True, 'config': portal_config.update(updates)})
