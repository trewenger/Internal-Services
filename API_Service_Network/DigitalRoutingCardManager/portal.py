"""
Routing portal — pure logic (no Flask, no I/O).

Intuiflow is the ledger. Everything here takes the raw (already non-voided) transaction
list from Intuiflow plus the local assignment cache and *derives* per-op / per-batch state.
Nothing here is persisted; the portal-only partials are passed in by callers.

See .claude/13. routing_portal.md for the full design.
"""

import logging
import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import Config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NOTES_MAX_LEN   = 255          # Intuiflow silently cuts Notes at 255 chars (verified on the test site)
NOTES_VERSION   = 1
KNOWN_VERSIONS  = {1}
# Free-note text of the 0-quantity last-batch entries posted just before the portal closes an order
# (portal_service.close_order). They exist only to set Intuiflow's per-resource last-batch flags and are
# invisible to every portal calculation (_classify_by_op, find_existing skip them).
CLOSEOUT_NOTE   = 'Close-out: last batch'

# Intuiflow's EntryType strings, compared case-insensitively via entry_type() — the live API returns
# 'Receive quantity' (lowercase q), and casing has not been consistent across entry types.
ENTRY_START     = 'start quantity'
ENTRY_COMPLETE  = 'complete quantity'
ENTRY_RECEIVE   = 'receive quantity'


def entry_type(tx: dict) -> str:
    """Normalised (lower-case) EntryType of a transaction, for comparison with the ENTRY_* constants."""
    return str(tx.get('EntryType') or '').strip().lower()

BUCKET_VALID    = 'valid'      # valid-mine
BUCKET_DAMAGED  = 'damaged'    # damaged-mine (sentinel present, field malformed)
BUCKET_NOT_MINE = 'not_mine'   # no sentinel — direct Intuiflow / backfill entry

_SENTINEL_RE = re.compile(r'^RC(\d+)$')
_CARD_RE     = re.compile(r'^\d{5}$')
_BATCH_RE    = re.compile(r'^\d+$')


# ---------------------------------------------------------------------------
# Coercion helpers — Intuiflow returns BatchSize as a string or null
# ---------------------------------------------------------------------------

def to_int(value) -> int | None:
    if value is None:
        return None
    try:
        s = str(value).strip()
        if not s:
            return None
        return int(float(s))
    except (TypeError, ValueError):
        return None


def to_float(value) -> float:
    try:
        return float(value) if value is not None and str(value).strip() != '' else 0.0
    except (TypeError, ValueError):
        return 0.0


def clean_qty(q: float):
    """Return an int when the float is integral (for display / POST bodies)."""
    q = float(q)
    return int(q) if q.is_integer() else round(q, 4)


# Intuiflow timestamps are plant wall-clock time mislabelled as UTC: "...T08:00:00Z" is shown as 8:00 AM
# in Intuiflow, and entries made at ~1:35 PM Pacific come back as "...T13:35:..Z" (verified on the test
# site against real UTC). So the offset is discarded and the clock value is read in the plant zone. The
# portal JS applies the same rule (same zone, passed from Config) for display and the late check.
#
# Loading the zone needs the `tzdata` package on Windows (no system tz database). If it is missing, the
# app must NOT crash: PLANT_TZ is None, PLANT_TZ_ERROR says why, the blueprint falls back to the legacy
# Intuiflow redirect and refuses portal state/submit, and the admin page shows the error.
try:
    PLANT_TZ = ZoneInfo(Config.INTUIFLOW_TIMEZONE)
    PLANT_TZ_ERROR = None
except (ZoneInfoNotFoundError, ValueError) as _e:
    PLANT_TZ = None
    PLANT_TZ_ERROR = (f"Time zone '{Config.INTUIFLOW_TIMEZONE}' could not be loaded ({_e}). The routing portal "
                      "is off until the tzdata package is installed into the service's Python: "
                      r".venv\Scripts\python -m pip install -r requirements.txt — then restart the service.")
    logging.getLogger(__name__).critical(PLANT_TZ_ERROR)

_TZ_SUFFIX = re.compile(r'(Z|[+-]\d{2}:?\d{2})$')


def parse_dt(value) -> datetime | None:
    """Parse an Intuiflow date string as plant time → timezone-aware datetime (offset ignored)."""
    if not value:
        return None
    if PLANT_TZ is None:            # routes are gated on this; fail loudly rather than guess an offset
        raise RuntimeError(PLANT_TZ_ERROR)
    s = str(value).strip()
    if 'T' in s:
        s = _TZ_SUFFIX.sub('', s)
    s = re.sub(r'(\.\d{6})\d+', r'\1', s)          # .NET 7-digit fractions
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.replace(tzinfo=PLANT_TZ)


# ---------------------------------------------------------------------------
# Notes schema:  RC1|<cardId>|<batch>|<name>|<free note>
# ---------------------------------------------------------------------------

def clean_name(name: str) -> str:
    return (name or '').replace('|', '').strip()


_NAME_WORD = r"[^\W\d_][^\W\d_.'\-]*(?:[.'\-][^\W\d_]*)*\.?"
_FULL_NAME_RE = re.compile(rf"^{_NAME_WORD}(?:\s+{_NAME_WORD})+$")


def normalize_person_name(name: str) -> str:
    """Collapse whitespace and title-case: "jOHN  o'brien-smith" → "John O'Brien-Smith"."""
    name = ' '.join(clean_name(name).split()).lower()
    return re.sub(r"(^|[\s\-'])([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), name)


def valid_full_name(name: str) -> bool:
    """Basic check: at least a first and a last name, letters only (plus . ' -)."""
    return bool(_FULL_NAME_RE.match(normalize_person_name(name)))


def notes_prefix(card_id: str, batch_number, name: str) -> str:
    return f'RC{NOTES_VERSION}|{card_id}|{batch_number}|{clean_name(name)}|'


def note_budget(card_id: str, batch_number, name: str) -> int:
    return max(0, NOTES_MAX_LEN - len(notes_prefix(card_id, batch_number, name)))


def build_notes(card_id: str, batch_number, name: str, note: str) -> str:
    """Always emits all four delimiters; truncates the free note to the dynamic budget."""
    note = (note or '').replace('\r', ' ').replace('\n', ' ').strip()
    return notes_prefix(card_id, batch_number, name) + note[:note_budget(card_id, batch_number, name)]


def parse_notes(notes) -> dict:
    """
    Returns {'bucket': ..., 'version', 'card_id', 'batch', 'name', 'note', 'problem'}.
    Bucket here is provisional: BUCKET_VALID still has to pass the "card belongs to this WO"
    check in classify_transaction().
    """
    out = {'bucket': BUCKET_NOT_MINE, 'version': None, 'card_id': None,
           'batch': None, 'name': None, 'note': None, 'problem': None}
    s = notes if isinstance(notes, str) else ''
    if not (s.startswith('RC') and '|' in s):
        return out

    parts = s.split('|', 4)
    m = _SENTINEL_RE.match(parts[0])
    if not m:
        out.update(bucket=BUCKET_DAMAGED, problem=f'bad sentinel {parts[0]!r}')
        return out
    version = int(m.group(1))
    out['version'] = version
    if version not in KNOWN_VERSIONS:
        out.update(bucket=BUCKET_DAMAGED, problem=f'unknown schema version {version}')
        return out
    if len(parts) != 5:
        out.update(bucket=BUCKET_DAMAGED, problem=f'expected 5 fields, got {len(parts)}')
        return out

    _, card_id, batch, name, note = parts
    out.update(card_id=card_id, batch=batch, name=name, note=note)
    if not _CARD_RE.match(card_id):
        out.update(bucket=BUCKET_DAMAGED, problem=f'malformed card id {card_id!r}')
    elif not _BATCH_RE.match(batch):
        out.update(bucket=BUCKET_DAMAGED, problem=f'malformed batch {batch!r}')
    elif not name.strip():
        out.update(bucket=BUCKET_DAMAGED, problem='missing name')
    else:
        out['bucket'] = BUCKET_VALID
    return out


def is_closeout(tx: dict) -> bool:
    """A 0-quantity last-batch entry the portal posted while closing the order (see CLOSEOUT_NOTE)."""
    s = tx.get('Notes')
    return isinstance(s, str) and s.startswith('RC') and s.endswith('|' + CLOSEOUT_NOTE)


def classify_transaction(tx: dict, order_card_ids: set, aliases: dict | None = None) -> dict:
    """
    aliases — {old card id: replacement card id}: a replacement card inherits the lost card's entries, so
    `card_id` is the canonical (current) card and `noted_card_id` what the Notes actually say.
    """
    p = parse_notes(tx.get('Notes'))
    p['noted_card_id'] = p['card_id']
    if p['bucket'] == BUCKET_VALID and p['card_id'] not in order_card_ids:
        p.update(bucket=BUCKET_DAMAGED,
                 problem=f"card {p['card_id']} is not assigned to this work order")
    if p['card_id'] and aliases:
        p['card_id'] = aliases.get(p['card_id'], p['card_id'])
    return p


# ---------------------------------------------------------------------------
# Work order detail normalisation (GET Work Order Detail → local cache fields)
# ---------------------------------------------------------------------------

def normalize_wo_detail(detail: dict) -> dict:
    """Map the Intuiflow detail response onto the snake_case fields cached on assignments."""
    routing = []
    for item in detail.get('Routing') or []:
        try:
            seq, name = item[0], item[1]
        except (TypeError, IndexError, KeyError):
            continue
        seq = to_int(seq)
        if seq is not None:
            routing.append([seq, name or ''])
    routing.sort(key=lambda r: r[0])
    buffered = buffered_ops_of(detail.get('BufferedOps'))
    return {
        'wo_id':                       detail.get('Id'),
        'batch_size':                  to_int(detail.get('BatchSize')),
        'order_quantity':              to_float(detail.get('OrderQuantity')),
        'part_description':            detail.get('PartDescription') or detail.get('Description') or '',
        'promise_date':                detail.get('PromiseDate'),
        'routing':                     routing,
        'buffered_ops':                buffered,      # [{op_seq, buffer_date}] — ops with a receive step, incl. Completion
        'raw_material_type':          detail.get('RawMaterialType'),
        'is_in_progress':              detail.get('IsInProgress'),
    }


def buffered_ops_of(raw) -> list:
    """
    BufferedOps → [{'op_seq': int, 'buffer_date': str | None}] sorted by op seq. Accepts the current shape
    ([{OperationSequenceNumber, ScheduledReceiptAtBuffer}]) and the earlier plain list of op seqs (no dates).
    """
    out: dict[int, str | None] = {}
    for item in raw or []:
        if isinstance(item, dict):
            seq  = to_int(item.get('OperationSequenceNumber', item.get('op_seq')))
            date = item.get('ScheduledReceiptAtBuffer', item.get('buffer_date'))
        else:
            seq, date = to_int(item), None
        if seq is not None:
            out[seq] = date or out.get(seq)
    return [{'op_seq': s, 'buffer_date': out[s]} for s in sorted(out)]


def missing_batch_data(wo: dict) -> bool:
    """BatchSize is the only required Intuiflow field (null or 0 blocks assignment and the portal)."""
    bs = wo.get('batch_size')
    return not bs or bs <= 0


def initial_batch_qty(order_qty: float, batch_size: int | None, batch_number: int) -> float:
    """Remainder-aware: order 250 @ 100 → 100 / 100 / 50."""
    if not batch_size:
        return 0.0
    return max(0.0, min(float(batch_size), float(order_qty) - (batch_number - 1) * batch_size))


# ---------------------------------------------------------------------------
# Routing helpers
# ---------------------------------------------------------------------------

def completion_op_seq(routing: list) -> int | None:
    """The Completion op is the last tuple by op-sequence *value* (MAXINT in practice)."""
    return max((r[0] for r in routing), default=None)


def is_excluded(name: str, op_seq: int, completion_seq: int | None, excluded_names: list) -> bool:
    if op_seq == completion_seq:
        return False            # Completion is never excludable
    target = (name or '').strip().lower()
    return any(target == (e or '').strip().lower() for e in excluded_names)


# ---------------------------------------------------------------------------
# Reconstruction
# ---------------------------------------------------------------------------
# Model: per batch per resource Intuiflow holds ONE start and ONE complete (plus ONE receive at
# Completion). Partial completions live only in the portal (passed in as `partials`) until the batch is
# finished, then reach Intuiflow as a single complete; scrap is implied by start − complete.
# Legs are paired by entry TYPE, never by date: a re-entered transaction is stamped "now" and can sort
# after its partner. Orders transacted before this model can hold several pairs — their quantities add up.

LEG_START, LEG_RECEIVE, LEG_COMPLETE = 'start', 'receive', 'complete'
_LEG_OF   = {ENTRY_START: LEG_START, ENTRY_RECEIVE: LEG_RECEIVE, ENTRY_COMPLETE: LEG_COMPLETE}
_LEG_RANK = {LEG_START: 0, LEG_RECEIVE: 1, LEG_COMPLETE: 2}     # voids run from the highest rank down


def _sort_key(tx):
    dt = parse_dt(tx.get('EntryDate'))
    ts = dt.timestamp() if dt else 0.0
    return (ts, to_int(tx.get('Id')) or 0)


def _legs() -> dict:
    return {LEG_START: [], LEG_RECEIVE: [], LEG_COMPLETE: []}


def partial_total(entries) -> float:
    return sum(to_float(e.get('qty')) for e in entries or [])


def _batch_op_state(legs: dict, partials: list, batch_qty: float) -> dict:
    starts, completes, receives = legs[LEG_START], legs[LEG_COMPLETE], legs[LEG_RECEIVE]
    started   = sum(to_float(t.get('Quantity')) for t in starts)
    completed = sum(to_float(t.get('Quantity')) for t in completes)
    received  = sum(to_float(t.get('Quantity')) for t in receives)
    n_s, n_c  = len(starts), len(completes)

    if not n_s and not n_c:
        phase = 'not_started'
    elif n_c and n_c >= n_s:
        phase = 'completed'
    else:
        phase = 'in_progress' if partials else 'started'

    active     = phase in ('started', 'in_progress')
    open_start = max(0.0, started - completed) if active else 0.0
    done_local = partial_total(partials) if active else 0.0
    return {
        'phase':               phase,
        'started':             clean_qty(started),
        'completed':           clean_qty(completed),
        'scrap':               clean_qty(max(0.0, started - completed) if phase == 'completed' else 0.0),
        'open_start_qty':      clean_qty(open_start),      # started and not yet completed in Intuiflow
        'partial_qty':         clean_qty(done_local),       # portal-only partials so far
        'remaining_qty':       clean_qty(max(0.0, open_start - done_local)),
        'partials':            list(partials or []) if active else [],
        'batch_qty':           clean_qty(batch_qty),        # server-set start quantity (received qty)
        'received':            clean_qty(received),
        'pending_receive_qty': clean_qty(max(0.0, started - received)),
        'dead':                phase == 'completed' and completed == 0,
    }


def _classify_by_op(transactions: list, order_card_ids: set, aliases: dict | None = None) -> dict:
    by_op: dict[int, list] = {}
    for tx in sorted(transactions, key=_sort_key):
        seq = to_int(tx.get('OperationSequenceNumber'))
        if seq is None or is_closeout(tx):
            continue
        by_op.setdefault(seq, []).append((tx, classify_transaction(tx, order_card_ids, aliases)))
    return by_op


def _ops_meta(routing: list, excluded_names: list, buffered_ops=None) -> list:
    """
    buffered: the op has a buffer, so Intuiflow expects a receive there (Completion always does).
    buffer_date: its ScheduledReceiptAtBuffer (Intuiflow wall-clock) — a receive after it needs a late reason.
    """
    comp_seq = completion_op_seq(routing)
    dates = {b['op_seq']: b['buffer_date'] for b in buffered_ops_of(buffered_ops)}
    return [{'op_seq': seq, 'name': name, 'is_completion': seq == comp_seq,
             'buffered': seq == comp_seq or seq in dates, 'buffer_date': dates.get(seq),
             'excluded': is_excluded(name, seq, comp_seq, excluded_names)} for seq, name in routing]


def reconstruct(*, transactions: list, routing: list, excluded_names: list,
                order_qty: float, batch_size: int | None, card_id: str, batch_number: int,
                order_card_ids: set, partials: dict | None = None, order_batches: int | None = None,
                aliases: dict | None = None, buffered_ops: list | None = None) -> dict:
    """
    Build the full derived state for one card's batch on one work order.

    buffered_ops    — [{op_seq, buffer_date}] ops with a buffer (Intuiflow expects a receive there);
                      Completion always is.
                      At a buffered op other than Completion, a receive entered directly in Intuiflow is
                      ignored (no integrity flag) and from then on the portal posts no receives there
                      (`receives_here` False). Otherwise the portal posts the receive with each start.

    transactions    — non-voided Intuiflow transactions for the WO
    routing         — [[op_seq, name], ...] sorted by op_seq
    order_card_ids  — every card id with an assignment (any status) on this order
    partials        — {op_seq(int): [{qty, name, note, at}, ...]} — this card's portal-only partials
    order_batches   — Y, the frozen batch count (ceil(order qty / batch size) at assignment)
    aliases         — {lost card id: replacement card id}

    Last batch is derived, never operator-set: the live batches reaching a real op are Y minus the batches
    scrapped dead (completed 0) at an earlier real op, counted across ALL sibling cards. The completion that
    leaves every live batch at the op accounted for (completed, including zero-completes) is the last batch.
    """
    partials = partials or {}
    comp_seq = completion_op_seq(routing)
    ops_meta = _ops_meta(routing, excluded_names, buffered_ops)
    real_seqs = [o['op_seq'] for o in ops_meta if not o['excluded']]
    by_op = _classify_by_op(transactions, order_card_ids, aliases)
    dead_upstream: set = set()         # batches (canonical card ids) scrapped dead at an earlier real op
    diagnostics = {BUCKET_VALID: 0, BUCKET_DAMAGED: 0, BUCKET_NOT_MINE: 0}
    problems = []

    batch_initial = initial_batch_qty(order_qty, batch_size, batch_number)

    ops = {}
    prev_qty = None          # this batch's quantity leaving the nearest upstream REAL op (excluded ops skipped)
    upstream_scrap = 0.0
    # Over-receipt: a batch started with MORE parts than reached it ("I have more parts than this"). The
    # extra parts are real from then on, so order-wide expected / remaining quantities grow by them.
    upstream_gain = 0.0
    carried: dict[str, float] = {}     # canonical card id → qty it carried out of its latest real op
    batch_of: dict[str, int] = {}      # canonical card id → batch number (from its Notes)
    for meta in ops_meta:
        seq   = meta['op_seq']
        rows  = by_op.get(seq, [])
        counts = {BUCKET_VALID: 0, BUCKET_DAMAGED: 0, BUCKET_NOT_MINE: 0}
        mismatches = 0
        order_started = order_completed = order_received = 0.0
        closed = marked_last = False
        unattr_started = unattr_completed = 0.0
        groups: dict[str, dict] = {}      # card_id → legs
        # A mid-routing buffer whose receive was done in Intuiflow: that receive is expected, not a problem.
        tolerate_receive = meta['buffered'] and not meta['is_completion']
        intuiflow_receives = 0

        for tx, cls in rows:
            qty  = to_float(tx.get('Quantity'))
            leg  = _LEG_OF.get(entry_type(tx))
            if leg == LEG_RECEIVE and tolerate_receive and cls['bucket'] != BUCKET_VALID:
                intuiflow_receives += 1
                order_received += qty
                continue
            counts[cls['bucket']] += 1
            if not meta['excluded']:
                diagnostics[cls['bucket']] += 1
                if cls['bucket'] != BUCKET_VALID:
                    problems.append({'op_seq': seq, 'tx_id': tx.get('Id'), 'bucket': cls['bucket'],
                                     'problem': cls.get('problem'), 'entry_type': entry_type(tx)})
            if leg == LEG_START:
                order_started += qty
            elif leg == LEG_COMPLETE:
                order_completed += qty
                if tx.get('IsLastBatch'):
                    closed = marked_last = True
            elif leg == LEG_RECEIVE:
                order_received += qty

            if cls['bucket'] == BUCKET_VALID:
                if leg:
                    groups.setdefault(cls['card_id'], _legs())[leg].append(tx)
                    batch_of.setdefault(cls['card_id'], to_int(cls['batch']) or 1)
                if cls['card_id'] == card_id and str(cls['batch']) != str(batch_number):
                    mismatches += 1
            elif leg == LEG_START:
                unattr_started += qty
            elif leg == LEG_COMPLETE:
                unattr_completed += qty

        batch_qty = prev_qty if prev_qty is not None else batch_initial
        mine  = groups.get(card_id, _legs())
        batch = _batch_op_state(mine, partials.get(seq, []), batch_qty)
        # The portal records the receive here (with the start) unless receiving moved to Intuiflow.
        receives_here = meta['buffered'] and not intuiflow_receives
        if not receives_here:
            batch['pending_receive_qty'] = 0

        # order-wide scrap at this op: attributed finished batches (start − complete), plus the
        # unattributed delta only once the op is closed (until then it may be WIP).
        op_scrap = 0.0
        op_gain = 0.0
        batches_completed = 0
        batches_received = 0           # portal-tracked batches with a receive here (buffered ops)
        batches_started = 0            # portal-tracked batches started here (any phase past not_started)
        dead_here = set()
        carried_here: dict[str, float] = {}
        for cid, g in groups.items():
            st = _batch_op_state(g, [], 0)
            op_scrap += to_float(st['scrap'])
            if st['phase'] != 'not_started' and not meta['excluded']:
                incoming = carried.get(cid)
                if incoming is None:
                    incoming = initial_batch_qty(order_qty, batch_size, batch_of.get(cid, 1))
                op_gain += max(0.0, to_float(st['started']) - to_float(incoming))
                carried_here[cid] = to_float(st['completed'] if st['phase'] == 'completed' else st['started'])
            if to_float(st['received']) > 0:
                batches_received += 1
            if st['phase'] != 'not_started':
                batches_started += 1
            if st['phase'] == 'completed':
                batches_completed += 1
                if st['dead']:
                    dead_here.add(cid)

        # Live batches reaching this op, and whether every one is accounted for (completed or scrapped).
        live = None if order_batches is None or meta['excluded'] else max(0, order_batches - len(dead_upstream))
        all_accounted = live is not None and batches_completed >= live
        # This batch's completion here would be the last one: every OTHER live batch is already accounted for.
        batch['would_be_last'] = (live is not None and batch['phase'] != 'completed'
                                  and batches_completed + 1 >= live)
        # Same rule for the receive the portal posts at a buffered op (with the start, or a missing-receive
        # retry): it is the last batch's receive when every OTHER live batch has already been received here.
        others_received = batches_received - (1 if to_float(batch['received']) > 0 else 0)
        batch['receive_would_be_last'] = (live is not None and receives_here and others_received + 1 >= live)
        # ...and for the start: the last live batch to start here.
        others_started = batches_started - (1 if batch['phase'] != 'not_started' else 0)
        batch['start_would_be_last'] = live is not None and others_started + 1 >= live
        closed = closed or all_accounted

        if closed:
            op_scrap += max(0.0, unattr_started - unattr_completed)

        gain = upstream_gain + op_gain
        remaining = 0.0 if closed else max(0.0, order_qty + gain - upstream_scrap - order_completed - op_scrap)

        ops[seq] = {
            **meta,
            'receives_here':         receives_here,
            'receives_in_intuiflow': intuiflow_receives > 0,
            'order': {
                'started':           clean_qty(order_started),
                'completed':         clean_qty(order_completed),
                'received':          clean_qty(order_received),
                'scrap':             clean_qty(op_scrap),
                'remaining':         clean_qty(remaining),
                'batches_remaining': (math.ceil(remaining / batch_size) if batch_size else None),
                'batches_completed': batches_completed,      # = batches accounted for here (incl. scrapped)
                'batches_received':  batches_received,       # portal-tracked batches received here
                'live_batches':      live,
                'all_accounted':     all_accounted,
                'last_batch_marked': marked_last,
                # order qty minus all scrap so far (earlier ops + this op) — a finished op shows completed = total
                'expected_qty':      clean_qty(max(0.0, order_qty + gain - upstream_scrap - op_scrap)),
                'gain':              clean_qty(op_gain),          # extra parts started here (over-receipt)
                'closed':            closed,
            },
            'batch': batch,
            'integrity': {
                'flagged':        (not meta['excluded']) and (counts[BUCKET_DAMAGED] + counts[BUCKET_NOT_MINE]) > 0,
                'valid':          counts[BUCKET_VALID],
                'damaged':        counts[BUCKET_DAMAGED],
                'not_mine':       counts[BUCKET_NOT_MINE],
                'batch_mismatch': mismatches,
            },
        }

        if not meta['excluded']:
            upstream_scrap += op_scrap
            upstream_gain  += op_gain
            carried.update(carried_here)
            dead_upstream |= dead_here
            if batch['phase'] == 'completed':
                prev_qty = to_float(batch['completed'])
            elif batch['phase'] != 'not_started':
                prev_qty = to_float(batch['started'])      # still running here — it holds what it started

    # --- chain links (excluded ops are transparent) ------------------------
    for i, seq in enumerate(real_seqs):
        prev_seq = real_seqs[i - 1] if i > 0 else None
        next_seq = real_seqs[i + 1] if i + 1 < len(real_seqs) else None
        op = ops[seq]
        op['predecessor_seq'] = prev_seq
        op['deliver_to'] = ('Stock' if op['is_completion']
                            else (ops[next_seq]['name'] if next_seq is not None else 'Stock'))
        op['upstream_incomplete'] = (prev_seq is not None
                                     and ops[prev_seq]['batch']['phase'] != 'completed')
    for meta in ops_meta:
        if meta['excluded']:
            ops[meta['op_seq']].update(predecessor_seq=None, deliver_to=None, upstream_incomplete=False)

    current_seq, current_reason = _current_resource(ops, real_seqs)

    return {
        'completion_op_seq': comp_seq,
        'batch_initial_qty': clean_qty(batch_initial),
        # what this batch holds now: completed out of its latest op, or started where it is running
        'batch_current_qty': clean_qty(prev_qty if prev_qty is not None else batch_initial),
        'order_gain':        clean_qty(upstream_gain),
        'ops':               ops,
        'op_order':          [o['op_seq'] for o in ops_meta],
        'current_op_seq':    current_seq,
        'current_reason':    current_reason,
        'order_batches':     order_batches,
        'entries':           card_entries(by_op, ops_meta, card_id),
        'order_entries':     order_entries(by_op, ops_meta),
        'diagnostics':       {'counts': diagnostics, 'problems': problems},
    }


def _current_resource(ops: dict, real_seqs: list) -> tuple[int | None, str | None]:
    """
    Current = the real op immediately after the last real op where this batch is completed.
    Returns (op_seq | None, reason). reason ∈ {None, 'dead', 'integrity', 'done', 'no_ops'}.
    """
    if not real_seqs:
        return None, 'no_ops'
    last_done_idx = -1
    for i, seq in enumerate(real_seqs):
        if ops[seq]['batch']['phase'] == 'completed':
            last_done_idx = i

    if last_done_idx >= 0 and ops[real_seqs[last_done_idx]]['batch']['dead']:
        return real_seqs[last_done_idx], 'dead'      # nothing moved forward — no phantom advance
    if last_done_idx == len(real_seqs) - 1:
        return real_seqs[-1], 'done'

    candidate = real_seqs[last_done_idx + 1]
    if ops[candidate]['integrity']['flagged']:
        return None, 'integrity'
    return candidate, None


def batch_fingerprint(op: dict) -> str:
    """Compact signature of a batch/op used by the client to detect changes made elsewhere."""
    b, o = op['batch'], op['order']
    return (f"{b['phase']}|{b['started']}|{b['completed']}|{b['received']}|{b['partial_qty']}|{o['closed']}"
            f"|{op.get('receives_here')}")


# ---------------------------------------------------------------------------
# This card's entries + voiding
# ---------------------------------------------------------------------------
# A transaction is voidable only while THIS card has nothing at any later op-sequence (sibling batches
# are independent; "later" means any later op, not just the next one). Within that frontier op the legs
# unwind top-down — complete, then receive, then start — so voiding a leg first voids every leg above it.
# Intuiflow itself does NOT enforce this (verified: it voids a start and leaves its receive/complete
# orphaned), so the portal must. Only valid-mine transactions are voidable; excluded ops never are.

def card_entries(by_op: dict, ops_meta: list, card_id: str) -> list:
    meta_by_seq = {m['op_seq']: m for m in ops_meta}
    rows = []
    for seq, items in by_op.items():
        for tx, cls in items:
            leg = _LEG_OF.get(entry_type(tx))
            if leg and cls.get('card_id') == card_id:
                rows.append((seq, tx, cls, leg))
    frontier = max((seq for seq, *_ in rows), default=None)

    out = []
    for seq, tx, cls, leg in sorted(rows, key=lambda r: (r[0], _LEG_RANK[r[3]], to_int(r[1].get('Id')) or 0)):
        meta = meta_by_seq.get(seq, {'name': f'Op {seq}', 'excluded': False})
        # One step at a time: the complete is undone on its own; the start only once no complete is left
        # at this op. A receive (Completion or another buffered op) is never undone alone — it goes with its
        # start (one Start action posted both), receive first so nothing is left half-recorded.
        has_complete = any(r[0] == seq and r[3] == LEG_COMPLETE for r in rows)
        voidable = (seq == frontier and not meta['excluded'] and cls['bucket'] == BUCKET_VALID
                    and (leg == LEG_COMPLETE or (leg == LEG_START and not has_complete)))
        cascade = []
        if voidable and leg == LEG_START:
            cascade = [{'id': r[1].get('Id'), 'leg': r[3], 'qty': clean_qty(to_float(r[1].get('Quantity')))}
                       for r in rows if r[0] == seq and r[3] == LEG_RECEIVE and r[2]['bucket'] == BUCKET_VALID]
        out.append({
            'id':            tx.get('Id'),
            'op_seq':        seq,
            'op_name':       meta['name'],
            'leg':           leg,
            'qty':           clean_qty(to_float(tx.get('Quantity'))),
            'date':          tx.get('EntryDate'),
            'name':          cls.get('name') or '',
            # entered under a card this one replaced (lost/damaged card's history)
            'from_card':     cls.get('noted_card_id') if cls.get('noted_card_id') != card_id else None,
            'is_last_batch': bool(tx.get('IsLastBatch')),
            'tracked':       cls['bucket'] == BUCKET_VALID,
            'voidable':      voidable,
            # everything voided, in order, when this entry is voided (legs above it first, then it)
            'void_plan':     cascade + [{'id': tx.get('Id'), 'leg': leg,
                                         'qty': clean_qty(to_float(tx.get('Quantity')))}] if voidable else [],
        })
    return out


def order_entries(by_op: dict, ops_meta: list) -> list:
    """Every (non-voided) transaction on the work order, in routing order — read-only."""
    names = {m['op_seq']: m['name'] for m in ops_meta}
    rank  = {m['op_seq']: i for i, m in enumerate(ops_meta)}
    out = []
    for seq, items in by_op.items():
        for tx, cls in items:
            leg   = _LEG_OF.get(entry_type(tx))
            valid = cls['bucket'] == BUCKET_VALID
            out.append({
                'id':            tx.get('Id'),
                'op_seq':        seq,
                'op_name':       names.get(seq, f'Op {seq}'),
                'leg':           leg,
                'entry_type':    tx.get('EntryType') or '',
                'qty':           clean_qty(to_float(tx.get('Quantity'))),
                'date':          tx.get('EntryDate'),
                'name':          (cls.get('name') or '') if valid else '',
                'card_id':       cls.get('card_id') if valid else None,
                'from_card':     cls.get('noted_card_id') if valid and cls.get('noted_card_id') != cls.get('card_id') else None,
                'batch':         cls.get('batch') if valid else None,
                'is_last_batch': bool(tx.get('IsLastBatch')),
                'tracked':       valid,
            })
    out.sort(key=lambda e: rank.get(e['op_seq'], 10**9))      # stable: by_op is already date-ordered
    return out


def intuiflow_only(*, transactions: list, routing: list, excluded_names: list, order_card_ids: set,
                   buffered_ops=None, aliases: dict | None = None) -> bool:
    """
    True when the order was already being run directly in Intuiflow: it has NO portal (RC1) entry at all,
    and at least one Intuiflow-entered start / complete at a portal-tracked resource, or receive at the final
    (Completion) resource. These do NOT count (they are expected without the portal): anything at an excluded
    resource, and receives at a mid-routing buffered resource. Damaged RC entries count for neither side.
    """
    meta  = {m['op_seq']: m for m in _ops_meta(routing, excluded_names, buffered_ops)}
    found = False
    for seq, items in _classify_by_op(transactions, order_card_ids, aliases).items():
        m = meta.get(seq)
        for tx, cls in items:
            if cls['bucket'] == BUCKET_VALID:
                return False                    # the portal has already transacted this order
            if found or m is None or m['excluded'] or cls['bucket'] != BUCKET_NOT_MINE:
                continue
            leg = _LEG_OF.get(entry_type(tx))
            if leg is None or (leg == LEG_RECEIVE and m['buffered'] and not m['is_completion']):
                continue
            found = True
    return found


def void_plan(*, transactions: list, routing: list, excluded_names: list, order_card_ids: set,
              card_id: str, tx_id, aliases: dict | None = None) -> tuple[list, str | None]:
    """Re-check against a fresh fetch: ([ids to void, in order], None) or ([], reason)."""
    ops_meta = _ops_meta(routing, excluded_names)
    entries  = card_entries(_classify_by_op(transactions, order_card_ids, aliases), ops_meta, card_id)
    target = next((e for e in entries if str(e['id']) == str(tx_id)), None)
    if target is None:
        return [], 'That entry is no longer in Intuiflow (already voided?). Reload the page.'
    if not target['voidable']:
        return [], ('This entry can no longer be voided here — something was recorded on this card after it. '
                    'Contact IT to correct it in Intuiflow.')
    return [p['id'] for p in target['void_plan']], None


# ---------------------------------------------------------------------------
# Work-order close summary (shown in the Close confirmation)
# ---------------------------------------------------------------------------

def close_summary(*, transactions: list, routing: list, excluded_names: list, order_qty: float,
                  order_card_ids: set, active_cards: dict, order_scrap: float,
                  completion_accounted: bool = False, aliases: dict | None = None,
                  order_gain: float = 0.0) -> dict:
    """
    active_cards — {card_id: batch_number} for the order's active assignments.
    last_batch_marked: a last-batch complete exists at Completion.
    ready: the Close step is due — a last-batch complete exists at Completion, or every live batch is
           accounted for there (e.g. the final batch was scrapped dead upstream, so no complete carried it).
    in_flight: active cards whose batch has not finished Completion (nor been fully scrapped).
    unaccounted: order qty − completed at Completion − scrap so far.
    """
    comp_seq = completion_op_seq(routing)
    ops_meta = _ops_meta(routing, excluded_names)
    names    = {m['op_seq']: m['name'] for m in ops_meta}
    by_op    = _classify_by_op(transactions, order_card_ids, aliases)

    comp_completed = 0.0
    last_marked = False
    per_card: dict[str, dict[int, dict]] = {}
    for seq, items in by_op.items():
        for tx, cls in items:
            leg = _LEG_OF.get(entry_type(tx))
            if seq == comp_seq and leg == LEG_COMPLETE:
                comp_completed += to_float(tx.get('Quantity'))
                last_marked = last_marked or bool(tx.get('IsLastBatch'))
            if leg and cls['bucket'] == BUCKET_VALID:
                per_card.setdefault(cls['card_id'], {}).setdefault(seq, _legs())[leg].append(tx)

    in_flight = []
    for cid, batch in sorted(active_cards.items(), key=lambda kv: (kv[1] or 0, kv[0])):
        legs_by_op = per_card.get(cid, {})
        states = {seq: _batch_op_state(l, [], 0) for seq, l in legs_by_op.items()}
        if comp_seq in states and states[comp_seq]['phase'] == 'completed':
            continue
        if any(s['dead'] for s in states.values()):
            continue
        if states:
            last = max(states)
            where = f"{'completed' if states[last]['phase'] == 'completed' else 'started'} at {names.get(last, last)}"
        else:
            where = 'not started'
        in_flight.append({'card_id': cid, 'batch_number': batch, 'where': where})

    return {
        'last_batch_marked':    last_marked,
        'ready':                last_marked or bool(completion_accounted),
        'completion_completed': clean_qty(comp_completed),
        'in_flight':            in_flight,
        # order_gain: extra parts started via over-receipt — they must be accounted for too
        'unaccounted':          clean_qty(max(0.0, float(order_qty) + float(order_gain) - comp_completed - float(order_scrap))),
    }


def closeout_plan(*, transactions: list, routing: list, excluded_names: list, buffered_ops=None) -> list:
    """
    The 0-quantity last-batch entries to post before the portal closes the order, so every resource ends
    with Intuiflow's last-batch flags set — above all the final (Completion/Shipping) resource, whose
    `ActualEndOperation_LastBatch` the Fishbowl close job uses to tell a real completion (inventory cycled)
    from a scheduler cancel (MO deleted, no inventory).

    Per portal-tracked (non-excluded) resource, in routing order: a start, a receive (only where the portal
    records receives: Completion, or a buffered op whose receives are not done in Intuiflow) and a complete,
    each only when no non-voided entry of that kind there already carries IsLastBatch (anyone's, including an
    earlier close-out). Returns [{op_seq, name, is_completion, legs: ['start', 'receive', 'complete']}].
    """
    out = []
    for m in _ops_meta(routing, excluded_names, buffered_ops):
        if m['excluded']:
            continue
        here = [t for t in transactions if not t.get('Voided') and to_int(t.get('OperationSequenceNumber')) == m['op_seq']]
        flagged = {_LEG_OF.get(entry_type(t)) for t in here if t.get('IsLastBatch')}
        foreign_receive = any(_LEG_OF.get(entry_type(t)) == LEG_RECEIVE and not is_closeout(t)
                              and parse_notes(t.get('Notes'))['bucket'] != BUCKET_VALID for t in here)
        receives_here = m['buffered'] and (m['is_completion'] or not foreign_receive)
        legs = [leg for leg in (LEG_START, LEG_RECEIVE, LEG_COMPLETE)
                if leg not in flagged and (leg != LEG_RECEIVE or receives_here)]
        if legs:
            out.append({'op_seq': m['op_seq'], 'name': m['name'], 'is_completion': m['is_completion'], 'legs': legs})
    return out


# ---------------------------------------------------------------------------
# Dedupe — read-before-write against Intuiflow
# ---------------------------------------------------------------------------

def find_existing(transactions: list, *, card_id: str, op_seq: int, leg: str,
                  aliases: dict | None = None) -> dict | None:
    """
    One start / receive / complete per batch per op: any non-voided one already recorded for this card
    at this op (however old) means the post must not be repeated.
    """
    for tx in transactions:
        if tx.get('Voided') or is_closeout(tx) or to_int(tx.get('OperationSequenceNumber')) != op_seq:
            continue
        if _LEG_OF.get(entry_type(tx)) != leg:
            continue
        noted = parse_notes(tx.get('Notes'))['card_id']
        if noted and (aliases or {}).get(noted, noted) == card_id:
            return tx
    return None
