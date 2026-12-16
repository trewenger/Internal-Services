"""
Routing portal — Intuiflow-facing service layer (no Flask).

- Short-TTL cache around get_wo_detail_by_num (it pulls every open order + rope items, so
  portal polling must not hit it on every request).
- build_state(): fetch → reconstruct → integrity → JSON-ready dict for the portal page.
- start / add_partial / complete / receive / void / close_order: each re-fetches and re-checks under a
  per-card lock before writing. Success is IsValid, not HTTP 200. Partials never reach Intuiflow.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode, urlparse

import requests

from common.Clients.Intuiflow import IntuiflowApi as api
from config import Config

from . import portal
from .data import WO_CACHE_FIELDS, WO_VOLATILE_FIELDS

logger = logging.getLogger(__name__)


class IntuiflowUnavailable(Exception):
    """Intuiflow could not be reached or returned a non-2xx status."""


# ---------------------------------------------------------------------------
# Detail cache
# ---------------------------------------------------------------------------

_detail_cache: dict[str, tuple[float, dict]] = {}
_detail_lock = threading.Lock()


def get_wo_detail(order_number: str, max_age: float | None = None) -> dict:
    """Returns the raw detail dict, or {} if the order is not open/released. Raises IntuiflowUnavailable."""
    ttl = Config.ROUTING_PORTAL_DETAIL_TTL_SECONDS if max_age is None else max_age
    with _detail_lock:
        hit = _detail_cache.get(order_number)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
    try:
        detail = api.get_wo_detail_by_num(order_number).get('data') or {}
    except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
        raise IntuiflowUnavailable(str(e)) from e
    with _detail_lock:
        _detail_cache[order_number] = (time.monotonic(), detail)
    return detail


def invalidate_detail(order_number: str) -> None:
    with _detail_lock:
        _detail_cache.pop(order_number, None)


def get_transactions(wo_id) -> list:
    try:
        resp = api.get_wo_transactions(wo_id)
    except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
        raise IntuiflowUnavailable(str(e)) from e
    if resp.get('status') != 200:
        raise IntuiflowUnavailable(resp.get('reason') or 'transactions lookup failed')
    data = resp.get('data') or []
    # get_wo_transactions already drops voided rows; filter again so this layer never depends on it
    return [t for t in data if not t.get('Voided')] if isinstance(data, list) else []


# ---------------------------------------------------------------------------
# Shared snapshot — one background refresh for every watched order
# ---------------------------------------------------------------------------
# Kiosks poll /state every ROUTING_PORTAL_POLL_SECONDS. Instead of each poll calling Intuiflow, one job
# (refresh_snapshot, every POLL_SECONDS) downloads everything at once: ONE released-orders call, ONE open
# rope-items call, the parts list (cached PARTS_TTL), then every watched order's transactions in parallel.
# It refreshes the detail cache and the transactions snapshot together, so every kiosk's next poll sees the
# same data. Polls read the snapshot (no Intuiflow wait); page opens, the refresh after a submit, and every
# action still fetch live (read-before-write) and push what they fetched into the snapshot.

WATCH_SECONDS     = 120     # an order is refreshed while some portal page asked for it this recently
PARTS_TTL         = 900     # part descriptions barely change; the list is ~1 MB
TX_WORKERS        = 8       # parallel transaction lookups per refresh

_snapshot_lock = threading.Lock()
_tx_snapshot: dict[str, tuple[float, list]] = {}       # order_number → (monotonic, transactions)
_watched: dict[str, float] = {}                        # order_number → last /state request (monotonic)
_refresh = {'at': None, 'orders': 0, 'seconds': None}  # last completed refresh
_parts_cache: list = [0.0, None]                       # [monotonic, parts list]


def _poll_seconds() -> float:
    return float(Config.ROUTING_PORTAL_POLL_SECONDS or 30)


def snapshot_max_age() -> float:
    """A poll uses the snapshot only while it is this fresh; older (refresh job stalled or Intuiflow down
    for a while) → the poll fetches live, which surfaces an outage the normal way."""
    return 2.5 * _poll_seconds()


def watch(order_number: str) -> None:
    with _snapshot_lock:
        _watched[order_number] = time.monotonic()


def _store_transactions(order_number: str, transactions: list, fetched_at: float) -> None:
    """`fetched_at` = monotonic time the fetch STARTED. Older data never replaces newer: a shared refresh
    that began before an operator's submit must not overwrite the post-submit fetch that finished first."""
    with _snapshot_lock:
        hit = _tx_snapshot.get(order_number)
        if hit is None or fetched_at >= hit[0]:
            _tx_snapshot[order_number] = (fetched_at, transactions)


def _snapshot_transactions(order_number: str, max_age: float):
    with _snapshot_lock:
        hit = _tx_snapshot.get(order_number)
    if hit and time.monotonic() - hit[0] <= max_age:
        return hit[1]
    return None


def next_refresh_in():
    """Seconds until the next shared refresh is due, or None if none has run (no job — e.g. dev without
    the scheduler). Pages time their next poll just after it, so every kiosk updates together."""
    with _snapshot_lock:
        at = _refresh['at']
    if at is None:
        return None
    return max(0.0, _poll_seconds() - (time.monotonic() - at))


def _cached_parts():
    with _snapshot_lock:
        at, parts = _parts_cache
    if parts is not None and time.monotonic() - at < PARTS_TTL:
        return parts
    return None


def refresh_snapshot(card_data) -> dict:
    """The shared refresh (scheduler job). Watched orders that still have active, portal-run cards are
    fetched together. Returns {'orders': n, 'seconds': s}. Raises IntuiflowUnavailable when the bulk
    lookup fails (the previous snapshot is kept and ages out)."""
    started = time.monotonic()
    with _snapshot_lock:
        for o in [o for o, t in _watched.items() if started - t > WATCH_SECONDS]:
            _watched.pop(o, None)
            _tx_snapshot.pop(o, None)
        watched = set(_watched)
    active = {a['order_number'] for a in card_data.get_all()['assignments']
              if a['status'] == 'active' and not a.get('intuiflow_only')}
    orders = sorted(watched & active)
    if orders:
        parts = _cached_parts()
        try:
            if parts is None:
                parts = api.get_part().get('data') or []
                with _snapshot_lock:
                    _parts_cache[:] = [time.monotonic(), parts]
            resp = api.get_wo_details_by_nums(orders, parts=parts)
        except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
            raise IntuiflowUnavailable(str(e)) from e
        details = resp.get('data') or {}
        now = time.monotonic()
        with _detail_lock:
            for o in orders:
                _detail_cache[o] = (now, details.get(o) or {})

        def fetch(o):
            wo_id = (details.get(o) or {}).get('Id')
            if not wo_id:
                return
            try:
                t0 = time.monotonic()
                _store_transactions(o, get_transactions(wo_id), t0)
            except IntuiflowUnavailable as e:      # this order's polls fall back to a live fetch
                logger.warning('routing portal refresh: transactions for %s failed: %s', o, e)

        with ThreadPoolExecutor(max_workers=min(TX_WORKERS, len(orders))) as pool:
            list(pool.map(fetch, orders))
    seconds = round(time.monotonic() - started, 2)
    with _snapshot_lock:
        _refresh.update(at=time.monotonic(), orders=len(orders), seconds=seconds)
    return {'orders': len(orders), 'seconds': seconds}


def intuiflow_link(assignment: dict) -> str:
    if not Config.INTUIFLOW_WORKORDER_BASE_URL:
        return ''
    params = urlencode({
        'OrderNumber': assignment.get('order_number', ''),
        'PartNumber':  assignment.get('part_number', ''),
        'Revision':    assignment.get('revision', ''),
        'Location':    Config.INTUIFLOW_LOCATION,
    })
    return f"{Config.INTUIFLOW_WORKORDER_BASE_URL.rstrip('/')}?{params}"


def portal_link(assignment: dict) -> str:
    """
    Reference link shown on the portal: the exact Intuiflow URL pasted at assignment (so a card
    assigned from the test site links back to the test site). Falls back to the reconstructed
    link for assignments that predate stored URLs or hold something that isn't an http(s) URL.
    """
    stored = (assignment.get('work_order_url') or '').strip()
    parsed = urlparse(stored)
    if parsed.scheme in ('http', 'https') and parsed.netloc:
        return stored
    return intuiflow_link(assignment)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

_INTUIFLOW_ONLY_MSG = ('This order was already being run in Intuiflow before the portal was used, so it finishes '
                       'in Intuiflow. Nothing was recorded — scan the card again to open it there.')


class ActionError(Exception):
    """A portal action refused before anything was posted. `status` is the HTTP status to return."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _merge_wo_fields(assignment: dict, fresh: dict) -> dict:
    """Static fields come from the assignment cache when present; volatile fields always fresh."""
    merged = {}
    for k in WO_CACHE_FIELDS:
        cached = assignment.get(k)
        if k in WO_VOLATILE_FIELDS or cached in (None, '', []):
            merged[k] = fresh.get(k)
        else:
            merged[k] = cached
    return merged


def _context(card_data, portal_config, assignment: dict, *, persist: bool = False,
             detail_max_age: float | None = None, from_snapshot: bool = False) -> dict:
    """
    Fetch → reconstruct for one assignment. Reads transactions live (they drive read-before-write) unless
    from_snapshot=True (periodic polls only), which uses the shared snapshot while it is fresh and falls back
    to a live fetch otherwise. Every live fetch refreshes the snapshot for the order.
    Returns {'status': 'closed'|'missing_batch_data'|'open', ...}. Raises IntuiflowUnavailable.
    """
    cfg          = portal_config.get_all()
    order_number = assignment['order_number']
    detail = get_wo_detail(order_number, max_age=detail_max_age)
    if not detail:
        return {'status': 'closed', 'cfg': cfg}

    wo = _merge_wo_fields(assignment, portal.normalize_wo_detail(detail))
    if persist and any(assignment.get(k) != wo[k] for k in WO_CACHE_FIELDS):
        card_data.refresh_order_cache(order_number, wo)
    ctx = {'status': 'open', 'cfg': cfg, 'detail': detail, 'wo': wo}
    if portal.missing_batch_data(wo):
        ctx['status'] = 'missing_batch_data'
        return ctx

    routing        = wo['routing'] or []
    order_card_ids = card_data.order_card_ids(order_number)
    aliases        = card_data.order_aliases(order_number)
    if card_data.order_intuiflow_only(order_number):
        ctx['status'] = 'intuiflow_only'
        return ctx
    transactions   = _snapshot_transactions(order_number, snapshot_max_age()) if from_snapshot else None
    if transactions is None:
        t0 = time.monotonic()
        transactions = get_transactions(wo['wo_id'])
        _store_transactions(order_number, transactions, t0)
    # An order already being run in Intuiflow before the portal saw it finishes in Intuiflow.
    if portal.intuiflow_only(transactions=transactions, routing=routing,
                             excluded_names=cfg['excluded_operations'], order_card_ids=order_card_ids,
                             buffered_ops=wo.get('buffered_ops'), aliases=aliases):
        ctx['status'] = 'intuiflow_only'
        ctx['newly_marked'] = card_data.mark_intuiflow_only(order_number)
        return ctx
    recon = portal.reconstruct(
        transactions=transactions, routing=routing, excluded_names=cfg['excluded_operations'],
        order_qty=wo['order_quantity'] or 0, batch_size=wo['batch_size'],
        card_id=assignment['card_id'], batch_number=assignment['batch_number'],
        order_card_ids=order_card_ids, partials=card_data.partials_for(assignment['id']),
        order_batches=wo.get('order_batches'), aliases=aliases, buffered_ops=wo.get('buffered_ops'),
    )
    order_scrap = sum(portal.to_float(recon['ops'][s]['order']['scrap'])
                      for s in recon['op_order'] if not recon['ops'][s]['excluded'])
    ctx.update(transactions=transactions, recon=recon, routing=routing, order_card_ids=order_card_ids,
               order_scrap=order_scrap, aliases=aliases)
    return ctx


def _close_summary(card_data, ctx: dict, order_number: str) -> dict:
    comp = ctx['recon']['ops'].get(ctx['recon']['completion_op_seq']) or {}
    summary = portal.close_summary(
        transactions=ctx['transactions'], routing=ctx['routing'],
        excluded_names=ctx['cfg']['excluded_operations'], order_qty=ctx['wo']['order_quantity'] or 0,
        order_card_ids=ctx['order_card_ids'], order_scrap=ctx['order_scrap'],
        order_gain=portal.to_float(ctx['recon'].get('order_gain')),
        active_cards={a['card_id']: a['batch_number'] for a in card_data.active_assignments(order_number)},
        completion_accounted=bool((comp.get('order') or {}).get('all_accounted')), aliases=ctx['aliases'],
    )
    # what the Close will mark as last batch first (shown in the Close confirmation)
    summary['closeout'] = closeout_plan(ctx)
    return summary


def build_state(card_data, portal_config, card_id: str, *, persist: bool = True) -> dict:
    """
    persist=True on portal open / after a submit (live transactions; refresh the volatile cache fields on disk);
    persist=False on periodic polls (shared snapshot, derived layer only, nothing written).
    Every response carries `next_refresh_in` (seconds until the shared refresh, or None) so the page can time
    its next poll just after it. Raises IntuiflowUnavailable.
    """
    assignment = card_data.get_active_assignment(card_id)
    if assignment is None:
        return {'status': 'unassigned', 'card_id': card_id}

    order_number = assignment['order_number']
    watch(order_number)
    base = {
        'card_id':         card_id,
        'assignment_id':   assignment['id'],
        'order_number':    order_number,
        'batch_number':    assignment['batch_number'],
        'intuiflow_link':  portal_link(assignment),
        'next_refresh_in': next_refresh_in(),
    }

    ctx = _context(card_data, portal_config, assignment, persist=persist, from_snapshot=not persist)
    if ctx['status'] == 'closed':
        return {**base, 'status': 'closed'}
    if ctx['status'] == 'intuiflow_only':
        return {**base, 'status': 'intuiflow_only', 'redirect_url': intuiflow_link(assignment),
                'newly_marked': bool(ctx.get('newly_marked'))}

    wo, detail, cfg = ctx['wo'], ctx['detail'], ctx['cfg']
    header = {
        'order_number':      order_number,
        'part_number':       assignment.get('part_number') or detail.get('PartNumber') or '',
        'revision':          assignment.get('revision') or detail.get('Revision') or '',
        'part_description':  wo['part_description'],
        'order_quantity':    portal.clean_qty(wo['order_quantity'] or 0),
        'batch_size':        wo['batch_size'],
        'order_batches':     wo.get('order_batches'),
        'promise_date':      wo['promise_date'],
        'raw_material_type': wo['raw_material_type'],
        'card_id':           card_id,
        'batch_number':      assignment['batch_number'],
    }
    if ctx['status'] == 'missing_batch_data':
        return {**base, 'status': 'missing_batch_data', 'header': header}

    recon = ctx['recon']
    if recon['diagnostics']['problems']:
        logger.info('routing portal integrity: order=%s card=%s counts=%s problems=%s',
                    order_number, card_id, recon['diagnostics']['counts'],
                    recon['diagnostics']['problems'][:20])

    ops = []
    batch_scrap = 0.0
    for seq in recon['op_order']:
        op = recon['ops'][seq]
        op['fingerprint'] = portal.batch_fingerprint(op)
        if not op['excluded']:
            batch_scrap += portal.to_float(op['batch']['scrap'])
        ops.append(op)

    return {
        **base,
        'status':                      'open',
        'header':                      {**header, 'batch_initial_qty': recon['batch_initial_qty'],
                                        'order_scrap': portal.clean_qty(ctx['order_scrap']),
                                        'active_cards': card_data.active_card_count(order_number)},
        'batch_summary': {
            'initial_qty': recon['batch_initial_qty'],
            'scrap':       portal.clean_qty(batch_scrap),
            'current_qty': recon['batch_current_qty'],      # follows over-receipts, not just initial − scrap
        },
        'is_in_progress':              wo['is_in_progress'],
        'completion_op_seq':           recon['completion_op_seq'],
        'ops':                         ops,
        'entries':                     recon['entries'],
        'order_entries':               recon['order_entries'],
        'close':                       _close_summary(card_data, ctx, order_number),
        'current_op_seq':              recon['current_op_seq'],
        'current_reason':              recon['current_reason'],
        'diagnostics':                 recon['diagnostics']['counts'],
        'operators':                   cfg['operators'],
        'reason_codes':                cfg['reason_codes'],
        'notes_max_len':               portal.NOTES_MAX_LEN,
        'notes_version':               portal.NOTES_VERSION,
    }


# ---------------------------------------------------------------------------
# Actions — each runs under a per-card lock, re-fetches and re-checks before writing
# ---------------------------------------------------------------------------

_card_locks: dict[str, threading.Lock] = {}
_card_locks_guard = threading.Lock()


def _card_lock(card_id: str) -> threading.Lock:
    with _card_locks_guard:
        return _card_locks.setdefault(card_id, threading.Lock())


_order_locks: dict[str, threading.Lock] = {}


def _order_lock(order_number: str) -> threading.Lock:
    """Serialises completes across sibling cards, so the derived last batch is decided on a fresh fetch
    that already includes every other complete (two near-simultaneous finals: the second one is last).
    Always taken INSIDE a card lock, never the other way round."""
    with _card_locks_guard:
        return _order_locks.setdefault(order_number, threading.Lock())


def _messages(items) -> list[str]:
    if isinstance(items, dict):         # {"Entity": ["msg", ...]} (seen on Close)
        return [str(m) for v in items.values() for m in (v if isinstance(v, list) else [v])]
    out = []
    for e in items or []:
        if isinstance(e, dict):
            out.append(str(e.get('Message') or e.get('ErrorMessage') or e.get('Description') or e))
        else:
            out.append(str(e))
    return out


def _post(step: str, wo_id, op_seq: int, body: dict) -> dict:
    fn = {'start':    api.post_wo_start_transaction,
          'complete': api.post_wo_complete_transaction,
          'receive':  api.post_wo_receive_transaction}[step]
    try:
        resp = fn(wo_id, op_seq, body)
    except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
        raise IntuiflowUnavailable(str(e)) from e
    data = resp.get('data') or {}
    if resp.get('status') not in (200, 201, 204):
        return {'ok': False, 'errors': [resp.get('reason') or f"HTTP {resp.get('status')}"], 'warnings': []}
    return {'ok':       data.get('IsValid') is True,
            'errors':   _messages(data.get('ValidationErrors')),
            'warnings': _messages(data.get('ValidationWarnings'))}


def _open_ctx(card_data, portal_config, assignment: dict, op_seq: int) -> tuple[dict, dict]:
    ctx = _context(card_data, portal_config, assignment)
    if ctx['status'] == 'closed':
        raise ActionError('This work order is closed in Intuiflow. Nothing was recorded.')
    if ctx['status'] == 'intuiflow_only':
        raise ActionError(_INTUIFLOW_ONLY_MSG)
    if ctx['status'] != 'open':
        raise ActionError('This order is missing a valid batch size in Intuiflow — contact IT.')
    op = ctx['recon']['ops'].get(op_seq)
    if op is None:
        raise ActionError("That resource is not on this order's routing.", 400)
    if op['excluded']:
        raise ActionError(f"{op['name']} is transacted outside the portal.", 400)
    recon = ctx['recon']
    if recon['current_reason'] == 'dead' and op_seq != recon['current_op_seq']:
        # The whole batch was scrapped (completed 0): nothing exists to transact anywhere else. Only that
        # resource stays open — for Undo Completion (void path, not this one) if the scrap was a mistake.
        dead_at = recon['ops'][recon['current_op_seq']]['name']
        raise ActionError(f'This batch was entirely scrapped at {dead_at}. Nothing can be recorded at another '
                          f'resource. If the scrap was a mistake, use Undo Completion at {dead_at}.')
    return ctx, op


def _post_steps(ctx: dict, card_id: str, op_seq: int, steps: list) -> list:
    """steps: [(leg, body)]. Skips a leg already recorded for this card at this op (same qty)."""
    results = []
    for leg, body in steps:
        existing = portal.find_existing(ctx['transactions'], card_id=card_id, op_seq=op_seq, leg=leg,
                                        aliases=ctx.get('aliases'))
        if existing is not None:
            if abs(portal.to_float(existing.get('Quantity')) - float(body['Quantity'])) > 1e-9:
                results.append({'step': leg, 'result': 'failed', 'warnings': [], 'errors': [
                    f"A {leg} of {portal.clean_qty(portal.to_float(existing.get('Quantity')))} is already "
                    f"recorded for this card here. Reload the page."]})
                break
            logger.info('routing portal dedupe: %s card=%s op=%s qty=%s matched tx %s',
                        leg, card_id, op_seq, body['Quantity'], existing.get('Id'))
            results.append({'step': leg, 'result': 'duplicate', 'errors': [], 'warnings': []})
            continue
        r = _post(leg, ctx['wo']['wo_id'], op_seq, body)
        results.append({'step': leg, 'result': 'posted' if r['ok'] else 'failed',
                        'errors': r['errors'], 'warnings': r['warnings']})
        if not r['ok']:
            break
    return results


def _result(results: list, expected: int, **extra) -> dict:
    ok = len(results) == expected and all(r['result'] != 'failed' for r in results)
    return {'ok': ok, 'steps': results, **extra}


def _skipped_ops(ctx: dict, op_seq: int) -> list:
    """Earlier real resources where this batch is not completed — what a start here skips over."""
    recon, out = ctx['recon'], []
    for seq in recon['op_order']:
        if seq >= op_seq:
            break
        o = recon['ops'][seq]
        if o['excluded'] or o['batch']['phase'] == 'completed':
            continue
        b = o['batch']
        state = ('not started' if b['phase'] == 'not_started'
                 else f"started {b['started']}, not completed"
                      + (f" ({b['partial_qty']} saved so far)" if b['phase'] == 'in_progress' else ''))
        out.append({'op_seq': seq, 'name': o['name'], 'state': state})
    return out


def start(card_data, portal_config, assignment: dict, *, op_seq: int, notes: str, reason: str | None,
          over_qty: float | None) -> dict:
    """
    One start per batch per op, always the full received quantity (server-set). An over-receipt
    (`over_qty` > received) is posted only when the caller confirmed it; the result's `over_receipt` and
    `skipped` (earlier resources not completed — a start ahead of the routing) are logged as exceptions.
    At a buffered op (Completion, or a mid-routing buffer whose receives are not done in Intuiflow) the
    receive is posted right after the start, with the late reason when its buffer date has passed. The start
    carries IsLastBatch when every other live batch has already started here, the receive when every other
    live batch has already been received here (both derived under the order lock, like a complete's).
    """
    card_id = assignment['card_id']
    with _card_lock(card_id), _order_lock(assignment['order_number']):
        ctx, op = _open_ctx(card_data, portal_config, assignment, op_seq)
        b = op['batch']
        expected = portal.to_float(b['batch_qty'])
        skipped  = _skipped_ops(ctx, op_seq) if b['phase'] == 'not_started' else []
        if b['phase'] == 'not_started':
            qty = expected
            if over_qty is not None:
                if over_qty <= expected:
                    raise ActionError(f'The start quantity is fixed at {portal.clean_qty(expected)}. '
                                      'Only a larger count can be entered.', 400)
                qty = over_qty
            if qty <= 0:
                raise ActionError('Nothing to start — no parts were completed into this resource.', 400)
        else:
            qty = portal.to_float(b['started'])         # re-submit of a start that already landed
        qty = portal.clean_qty(qty)

        start_last = bool(b.get('start_would_be_last'))
        steps = [('start', {'Quantity': qty, 'IsLastBatch': start_last, 'DoBackFill': False, 'Notes': notes})]
        receive_last = False
        if op['receives_here']:
            receive_last = bool(b.get('receive_would_be_last'))
            body = {'Quantity': qty, 'IsLastBatch': receive_last, 'DoBackFill': False, 'Notes': notes}
            if reason and receive_last:          # the late reason belongs to the last batch's receive only
                body['Reason'] = reason
            steps.append(('receive', body))
        results = _post_steps(ctx, card_id, op_seq, steps)
        received_now = any(r['step'] == 'receive' and r['result'] == 'posted' for r in results)
        if received_now and receive_last:
            logger.info('routing portal: last batch received at order=%s op=%s (card %s)',
                        assignment['order_number'], op['name'], card_id)

        started_now = any(r['step'] == 'start' and r['result'] == 'posted' for r in results)
        over = None
        if over_qty is not None and started_now:
            over = {'expected': portal.clean_qty(expected), 'actual': qty}
            logger.warning('routing portal OVER-RECEIPT: order=%s card=%s op=%s expected=%s started=%s',
                           assignment['order_number'], card_id, op['name'], expected, qty)
    return _result(results, len(steps), quantity=qty, over_receipt=over,
                   skipped=skipped if started_now else [],
                   batch_qty=portal.clean_qty(expected), received=received_now,
                   start_is_last=started_now and start_last,
                   receive_is_last=received_now and receive_last)


def receive(card_data, portal_config, assignment: dict, *, op_seq: int, notes: str, reason: str | None) -> dict:
    """Retry of a buffered-op receive (Completion or mid-routing) whose start landed but whose receive did not.
    Carries IsLastBatch when every other live batch has already been received there (under the order lock)."""
    card_id = assignment['card_id']
    with _card_lock(card_id), _order_lock(assignment['order_number']):
        ctx, op = _open_ctx(card_data, portal_config, assignment, op_seq)
        if not op['receives_here']:
            raise ActionError('No receive is recorded by the portal at this resource.', 400)
        qty = portal.to_float(op['batch']['pending_receive_qty'])
        if qty <= 0:
            return _result([{'step': 'receive', 'result': 'duplicate', 'errors': [], 'warnings': []}], 1,
                           quantity=portal.clean_qty(portal.to_float(op['batch']['received'])))
        receive_last = bool(op['batch'].get('receive_would_be_last'))
        body = {'Quantity': portal.clean_qty(qty), 'IsLastBatch': receive_last, 'DoBackFill': False, 'Notes': notes}
        if reason and receive_last:              # the late reason belongs to the last batch's receive only
            body['Reason'] = reason
        results = _post_steps(ctx, card_id, op_seq, [('receive', body)])
    received_now = any(r['step'] == 'receive' and r['result'] == 'posted' for r in results)
    return _result(results, 1, quantity=portal.clean_qty(qty), receive_is_last=received_now and receive_last)


def add_partial(card_data, portal_config, assignment: dict, *, op_seq: int, qty: float,
                name: str, note: str) -> dict:
    """Portal-only: keep accumulating. Refused when it would cover everything left (must be final)."""
    with _card_lock(assignment['card_id']):
        _, op = _open_ctx(card_data, portal_config, assignment, op_seq)
        b = op['batch']
        if b['phase'] not in ('started', 'in_progress'):
            raise ActionError('This batch is not started here — reload the page.')
        remaining = portal.to_float(b['remaining_qty'])
        if qty <= 0:
            raise ActionError('Enter how many parts were completed so far.', 400)
        if qty >= remaining:
            raise ActionError(f'That covers everything still open ({portal.clean_qty(remaining)}) — '
                              'untick "Batch still in progress" and submit it as final.', 400)
        card_data.add_partial(assignment['id'], op_seq, {'qty': portal.clean_qty(qty), 'name': name,
                                                         'note': note or ''})
    return {'ok': True, 'quantity': portal.clean_qty(qty),
            'partial_total': portal.clean_qty(portal.to_float(b['partial_qty']) + qty),
            'still_open': portal.clean_qty(remaining - qty)}


def undo_partial(card_data, portal_config, assignment: dict, *, op_seq: int) -> dict:
    with _card_lock(assignment['card_id']):
        _, op = _open_ctx(card_data, portal_config, assignment, op_seq)
        if op['batch']['phase'] != 'in_progress':
            raise ActionError('There is no saved partial count to undo here — reload the page.')
        removed = card_data.pop_partial(assignment['id'], op_seq)
    return {'ok': removed is not None, 'removed': removed}


def complete(card_data, portal_config, assignment: dict, *, op_seq: int, qty: float, notes: str) -> dict:
    """
    Final: ONE complete with partials + this entry. Scrap is implied (started − completed).
    IsLastBatch is derived here — on a fresh fetch, under the order lock — never taken from the client.
    Partials are cleared only after Intuiflow accepted it.
    """
    card_id = assignment['card_id']
    with _card_lock(card_id), _order_lock(assignment['order_number']):
        ctx, op = _open_ctx(card_data, portal_config, assignment, op_seq)
        b = op['batch']
        if b['phase'] == 'completed':
            return _result([{'step': 'complete', 'result': 'duplicate', 'errors': [], 'warnings': []}], 1,
                           quantity=b['completed'], scrap=b['scrap'], is_last_batch=False, close_due=False)
        if b['phase'] not in ('started', 'in_progress'):
            raise ActionError('This batch has not been started here — start it first.')
        if op['receives_here'] and portal.to_float(b['pending_receive_qty']) > 0:
            raise ActionError('The receive for this batch is missing — record it before completing.')
        if qty < 0:
            raise ActionError('Quantity cannot be negative.', 400)
        if qty > portal.to_float(b['remaining_qty']) + 1e-9:
            raise ActionError(f"Only {b['remaining_qty']} part(s) are still open in this batch. More parts than "
                              'were started cannot be completed — contact Scheduling.', 400)
        total = portal.clean_qty(portal.to_float(b['partial_qty']) + qty)
        is_last = bool(b.get('would_be_last'))
        close_due = _close_due_after(ctx, op, is_last=is_last, dead=portal.to_float(total) == 0)
        body = {'Quantity': total, 'IsLastBatch': is_last, 'DoBackFill': False, 'Notes': notes}
        results = _post_steps(ctx, card_id, op_seq, [('complete', body)])
        res = _result(results, 1, quantity=total, is_last_batch=is_last, close_due=close_due,
                      scrap=portal.clean_qty(max(0.0, portal.to_float(b['open_start_qty']) - total)))
        if res['ok'] and is_last:
            logger.info('routing portal: last batch at order=%s op=%s (card %s; %s of %s live batches)',
                        assignment['order_number'], op['name'], card_id,
                        op['order']['batches_completed'] + 1, op['order']['live_batches'])
        if res['ok']:
            card_data.clear_partials(assignment['id'], op_seq)
    return res


def _close_due_after(ctx: dict, op: dict, *, is_last: bool, dead: bool) -> bool:
    """After this complete, is every live batch accounted for at Completion (so the Close prompt is due)?"""
    if op['is_completion']:
        return is_last
    if not dead:
        return False
    # A whole batch scrapped upstream of Completion: one fewer live batch will ever arrive there.
    comp = ctx['recon']['ops'].get(ctx['recon']['completion_op_seq'])
    if not comp or comp['order']['live_batches'] is None:
        return False
    if comp['batch']['phase'] != 'not_started':      # this batch already reached Completion (shouldn't happen)
        return False
    live_after = comp['order']['live_batches'] - 1
    return live_after >= 0 and comp['order']['batches_completed'] >= live_after


def void(card_data, portal_config, assignment: dict, *, tx_id) -> dict:
    """
    Void one step of this card's latest resource: its complete, or (once no complete is left) its start —
    with the receive the same Start action posted (Completion / buffered op). Never cascades a complete and a start together.
    Re-checks the downstream rule on a fresh fetch first. Verified by the next transactions fetch.
    """
    card_id = assignment['card_id']
    with _card_lock(card_id):
        ctx = _context(card_data, portal_config, assignment)
        if ctx['status'] == 'intuiflow_only':
            raise ActionError(_INTUIFLOW_ONLY_MSG)
        if ctx['status'] != 'open':
            raise ActionError('This work order is closed or missing batch data — nothing can be voided here.')
        ids, err = portal.void_plan(transactions=ctx['transactions'], routing=ctx['routing'],
                                    excluded_names=ctx['cfg']['excluded_operations'],
                                    order_card_ids=ctx['order_card_ids'], card_id=card_id, tx_id=tx_id,
                                    aliases=ctx['aliases'])
        if err:
            raise ActionError(err)
        target  = next(t for t in ctx['transactions'] if str(t.get('Id')) == str(tx_id))
        op_seq  = portal.to_int(target.get('OperationSequenceNumber'))
        by_id   = {str(t.get('Id')): t for t in ctx['transactions']}
        # what is about to be voided, for the log: [{id, leg, qty}] in void order
        items   = [{'id': i, 'leg': portal._LEG_OF.get(portal.entry_type(by_id.get(str(i), {}))),
                    'qty': portal.clean_qty(portal.to_float(by_id.get(str(i), {}).get('Quantity')))} for i in ids]
        op_name = next((n for sq, n in ctx['routing'] if sq == op_seq), f'Op {op_seq}')
        voided  = []
        for vid in ids:
            try:
                resp = api.post_wo_toggle_void_transaction(vid, True)
            except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
                logger.warning('routing portal void: card=%s tx=%s failed: %s (voided so far %s)',
                               card_id, vid, e, voided)
                return {'ok': False, 'voided': voided, 'op_seq': op_seq, 'op_name': op_name, 'items': items,
                        'detail': str(e),
                        'error': f'Intuiflow did not accept the void of entry {vid}. '
                                 + ('Already voided: ' + ', '.join(map(str, voided)) + '. ' if voided else '')
                                 + 'Reload and try again.'}
            if resp.get('status') not in (200, 201, 204):
                return {'ok': False, 'voided': voided, 'op_seq': op_seq, 'op_name': op_name, 'items': items,
                        'detail': f"HTTP {resp.get('status')} {resp.get('reason')}",
                        'error': f"Intuiflow refused the void of entry {vid} ({resp.get('reason')})."}
            voided.append(vid)
        # The start is gone → this op's portal-only partials belonged to it.
        if any(portal.entry_type(t) == portal.ENTRY_START for t in ctx['transactions']
               if t.get('Id') in voided):
            card_data.clear_partials(assignment['id'], op_seq)
        logger.info('routing portal void: order=%s card=%s op=%s voided=%s',
                    assignment['order_number'], card_id, op_seq, voided)
    return {'ok': True, 'voided': voided, 'op_seq': op_seq, 'op_name': op_name, 'items': items}


def closeout_plan(ctx: dict) -> list:
    """The close-out entries still needed for this order (see portal.closeout_plan), from a context."""
    return portal.closeout_plan(transactions=ctx['transactions'], routing=ctx['routing'],
                                excluded_names=ctx['cfg']['excluded_operations'],
                                buffered_ops=ctx['wo'].get('buffered_ops'))


def _post_closeout(ctx: dict, assignment: dict, name: str) -> list:
    """
    Post the 0-quantity last-batch entries (start / receive / complete) on every resource still missing a
    flag. Every planned leg is attempted even if an earlier one fails — a rejected start or receive must not
    stop the complete that matters. Returns [{op_seq, name, leg, ok, errors}].
    """
    notes = portal.build_notes(assignment['card_id'], assignment['batch_number'], name or 'Portal',
                               portal.CLOSEOUT_NOTE)
    out = []
    for item in closeout_plan(ctx):
        for leg in item['legs']:
            r = _post(leg, ctx['wo']['wo_id'], item['op_seq'],
                      {'Quantity': 0, 'IsLastBatch': True, 'DoBackFill': False, 'Notes': notes})
            out.append({'op_seq': item['op_seq'], 'name': item['name'], 'leg': leg,
                        'ok': r['ok'], 'errors': r['errors']})
    return out


def close_order(card_data, portal_config, assignment: dict, *, name: str = '') -> dict:
    """
    Order-level Close. First the close-out: every resource still missing a last-batch flag gets a 0-quantity
    start / receive / complete marked IsLastBatch (portal.closeout_plan) — the Fishbowl close job treats an
    order whose final resource has no last-batch complete as a scheduler cancel (MO deleted, no inventory),
    so the Close is NOT sent unless the final resource ends up flagged. Then Close; re-fetch immediately
    before; an order already absent from the details call is closed (success). IsValid:false or a timeout is
    arbitrated by the details call, never by parsing the error text.
    Returns {'ok', 'already_closed', 'errors', 'closeout': [...]}.
    """
    order_number = assignment['order_number']
    with _card_lock(assignment['card_id']), _order_lock(order_number):
        invalidate_detail(order_number)
        ctx = _context(card_data, portal_config, assignment, detail_max_age=0)
        if ctx['status'] == 'closed':
            card_data.close_work_order(order_number)
            return {'ok': True, 'already_closed': True, 'errors': [], 'closeout': []}
        if ctx['status'] != 'open':
            raise ActionError('This order cannot be closed from the portal — close it in Intuiflow.')
        detail = ctx['detail']

        closeout = _post_closeout(ctx, assignment, name)
        if closeout:
            t0 = time.monotonic()
            ctx['transactions'] = get_transactions(ctx['wo']['wo_id'])
            _store_transactions(order_number, ctx['transactions'], t0)
            final = next((i for i in closeout_plan(ctx) if i['is_completion'] and 'complete' in i['legs']), None)
            if final is not None:
                logger.warning('routing portal: close-out of %s failed at %s: %s', order_number, final['name'],
                               closeout)
                return {'ok': False, 'already_closed': False, 'closeout': closeout, 'closeout_blocked': True,
                        'errors': [f"Intuiflow did not accept the last-batch entry at {final['name']}, so the "
                                   'order was not closed (closing it without that would skip the inventory '
                                   'update in Fishbowl). Press Close again; if it keeps failing, contact IT.']}
        errors = []
        try:
            resp = api.post_wo_transaction(detail.get('Id'), 'Close')
            data = resp.get('data') or {}
            if data.get('IsValid') is True:
                invalidate_detail(order_number)
                card_data.close_work_order(order_number)
                logger.info('routing portal: closed order %s (card %s)', order_number, assignment['card_id'])
                return {'ok': True, 'already_closed': False, 'errors': [], 'closeout': closeout}
            errors = _messages(data.get('ValidationErrors')) or [resp.get('reason') or 'not accepted']
        except (api.ApiCallFailure, requests.RequestException, ValueError) as e:
            errors = [str(e)]
        invalidate_detail(order_number)
        if not get_wo_detail(order_number, max_age=0):          # the authority
            card_data.close_work_order(order_number)
            return {'ok': True, 'already_closed': True, 'errors': [], 'closeout': closeout}
        logger.warning('routing portal: close of %s failed: %s', order_number, errors)
        return {'ok': False, 'already_closed': False, 'errors': errors, 'closeout': closeout}
