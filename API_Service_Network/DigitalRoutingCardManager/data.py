import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone, date, timedelta
from common.Clients.Intuiflow.IntuiflowApi import get_closed_wo

_DIR  = os.path.dirname(os.path.abspath(__file__))
_FILE = os.path.join(_DIR, 'routing_cards.json')
_lock = threading.Lock()

_PORTAL_CONFIG_FILE = os.path.join(_DIR, 'routing_portal_config.json')
_portal_config_lock = threading.Lock()


def replace_file(tmp: str, path: str, attempts: int = 20, wait: float = 0.05) -> None:
    """os.replace(tmp, path), retried briefly. On Windows the replace fails (PermissionError) while any
    other handle has `path` open — an unlocked reader in another thread, antivirus or OneDrive — so a
    write retries for up to ~1 s instead of losing the change."""
    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(wait)


class StateFileUnreadable(RuntimeError):
    """A state file exists but could not be read or parsed. Raised to writers so a save never replaces
    real data with empty defaults; the action fails instead and nothing in the file is lost."""


def load_json(path: str, *, strict: bool = False):
    """Parsed JSON from `path`, or None when the file does not exist.

    A file that exists but cannot be read or parsed (held by another program, a bad disk read, corrupt)
    is retried. Display reads (strict=False) give up after ~0.15 s and return None, so the caller shows
    its defaults for that one request. Writers (strict=True — every read-modify-write under a lock) retry
    for ~1 s and then raise StateFileUnreadable: falling back to defaults there would save an empty file
    over the real one."""
    attempts, err = (20 if strict else 3), None
    for _ in range(attempts):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:     # ValueError covers JSONDecodeError
            err = e
            time.sleep(0.05)
    if strict:
        raise StateFileUnreadable(f'{os.path.basename(path)} could not be read ({type(err).__name__}: {err})')
    return None

# Work-order fields cached on each assignment from GET Work Order Detail (see portal.normalize_wo_detail)
WO_CACHE_FIELDS = (
    'wo_id', 'batch_size', 'order_batches', 'order_quantity', 'part_description',
    'promise_date', 'routing', 'raw_material_type', 'is_in_progress', 'buffered_ops',
)
# Frozen once the order has any card assignment: Y = ceil(order qty / batch size) is computed at the first
# assignment and copied to every later one (and to replacements). Never re-read while cards are assigned.
SNAPSHOT_FIELDS = ('batch_size', 'order_quantity', 'order_batches')


def order_batches(order_quantity, batch_size) -> int | None:
    """Y = ceil(order quantity / batch size); None when the batch size is missing or not positive."""
    try:
        bs = float(batch_size)
        qty = float(order_quantity or 0)
    except (TypeError, ValueError):
        return None
    if not bs or bs <= 0 or bs != bs:
        return None
    return max(0, math.ceil(qty / bs - 1e-9))
# Subset refreshed on every portal open (can change while the order is running)
WO_VOLATILE_FIELDS = ('promise_date', 'routing', 'is_in_progress', 'buffered_ops')


class CardData:
    """All reads and writes to routing_cards.json."""

    def __init__(self):
        self.filepath = _FILE
        self._lock    = _lock

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _read(self, strict: bool = False) -> dict:
        """strict=True inside every locked read-modify-write: an unreadable file raises instead of
        returning an empty store that the write would then save over the real one."""
        data = load_json(self.filepath, strict=strict)
        if strict and data is not None and not isinstance(data, dict):
            raise StateFileUnreadable(f'{os.path.basename(self.filepath)} does not hold a JSON object')
        return self._migrate(data if isinstance(data, dict) else {})

    @staticmethod
    def _migrate(data: dict) -> dict:
        """In-memory upgrades of older files; persisted on the next write."""
        data.setdefault('cards', {})
        data.setdefault('assignments', [])
        # Portal-only partial completions: {assignment_id: {op_seq: [{qty, name, note, at}]}}. The old
        # `handoffs` (complete-ordinal flags) belonged to the multi-complete model and are dropped.
        data.setdefault('partials', {})
        data.pop('handoffs', None)
        for a in data['assignments']:
            # number_of_batches (the Intuiflow UDF) → order_batches, derived from the cached snapshot
            if 'order_batches' not in a and a.get('batch_size'):
                a['order_batches'] = order_batches(a.get('order_quantity'), a.get('batch_size'))
            a.pop('number_of_batches', None)
            # The operator-set last-batch / last-traveler flags are retired (last batch is derived).
            a.pop('is_last_batch', None)
            a.pop('is_last_traveler', None)
            # Completion's buffer date now lives in buffered_ops with every other buffered op's.
            a.pop('scheduled_receipt_at_buffer', None)
        return data

    @staticmethod
    def _prune_closed(data: dict, per_card: int = 5) -> None:
        """Drop oldest closed assignments per card, keeping the most recent `per_card`.
        Replacement rows (`replaces` / `replaced_by`) are never pruned: they are the only record of an
        old→new card alias, and Intuiflow keeps the old card id in its transactions forever."""
        closed_by_card: dict[str, list] = {}
        for a in data['assignments']:
            if a['status'] == 'closed' and not a.get('replaces') and not a.get('replaced_by'):
                closed_by_card.setdefault(a['card_id'], []).append(a)

        to_remove: set[int] = set()
        for closed in closed_by_card.values():
            if len(closed) > per_card:
                oldest = sorted(closed, key=lambda x: x['id'])[:len(closed) - per_card]
                to_remove.update(a['id'] for a in oldest)

        if to_remove:
            data['assignments'] = [a for a in data['assignments'] if a['id'] not in to_remove]
            for aid in to_remove:
                data.get('partials', {}).pop(str(aid), None)

    def _write(self, data: dict) -> None:
        tmp = self.filepath + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        replace_file(tmp, self.filepath)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    # ------------------------------------------------------------------
    # Read operations (no lock needed — atomic reads, replace-safe writes)
    # ------------------------------------------------------------------

    def get_all(self) -> dict:
        return self._read()

    def lookup_card(self, card_id: str) -> dict | None:
        return self._read()['cards'].get(card_id)

    def get_active_assignment(self, card_id: str) -> dict | None:
        actives = [
            a for a in self._read()['assignments']
            if a['card_id'] == card_id and a['status'] == 'active'
        ]
        return actives[-1] if actives else None

    def list_cards_with_assignments(self) -> list:
        data = self._read()
        active_by_card = {}
        closed_by_card: dict[str, list] = {}
        for a in data['assignments']:
            if a['status'] == 'active':
                active_by_card[a['card_id']] = a
            elif a['status'] == 'closed':
                closed_by_card.setdefault(a['card_id'], []).append(a)
        result = []
        for card_id, card in sorted(data['cards'].items()):
            history = sorted(closed_by_card.get(card_id, []), key=lambda a: a['id'], reverse=True)
            result.append({
                'card_id':    card_id,
                'card_status': card['status'],
                'created_at': card['created_at'],
                'assignment': active_by_card.get(card_id),
                'history':    history,
            })
        return result

    def order_card_ids(self, order_number: str) -> set:
        """Every card that has (or had, within retained history) an assignment on this order, plus any card
        a replacement took over from (its Intuiflow entries still carry the old card id)."""
        ids = set()
        for a in self._read()['assignments']:
            if a['order_number'] == order_number:
                ids.add(a['card_id'])
                ids.update(a.get('replaces') or [])
        return ids

    def order_aliases(self, order_number: str) -> dict:
        """{old card id: card that replaced it} for this order — a replacement inherits the old card's history."""
        out = {}
        rows = sorted((a for a in self._read()['assignments'] if a['order_number'] == order_number),
                      key=lambda a: a['id'])
        for a in rows:                       # later replacements win (chains A→B→C resolve to C)
            for old in a.get('replaces') or []:
                out[old] = a['card_id']
        return {k: v for k, v in out.items() if k != v}

    def order_snapshot(self, order_number: str) -> dict | None:
        """The frozen batch snapshot of an order that has active cards, else None."""
        actives = self.active_assignments(order_number)
        return self._snapshot_of(actives) if actives else None

    @staticmethod
    def _snapshot_of(actives: list) -> dict:
        first = min(actives, key=lambda a: a['id'])
        snap = {k: first.get(k) for k in SNAPSHOT_FIELDS}
        if snap.get('order_batches') is None:
            snap['order_batches'] = order_batches(snap.get('order_quantity'), snap.get('batch_size'))
        return snap

    def active_assignments(self, order_number: str) -> list:
        """Active assignments on this order, by batch number (for the assign wizard)."""
        rows = [a for a in self._read()['assignments']
                if a['order_number'] == order_number and a['status'] == 'active']
        return sorted(rows, key=lambda a: (a.get('batch_number') or 0, a['id']))

    def active_card_count(self, order_number: str) -> int:
        """Cards currently assigned (active) to this order."""
        return sum(1 for a in self._read()['assignments']
                   if a['order_number'] == order_number and a['status'] == 'active')

    def partials_for(self, assignment_id: int) -> dict:
        """{op_seq(int): [{qty, name, note, at}, ...]} — this assignment's portal-only partials."""
        ops = self._read()['partials'].get(str(assignment_id), {})
        return {int(k): list(v) for k, v in ops.items() if v}

    # ------------------------------------------------------------------
    # Write operations — all guarded by _lock, written atomically
    # ------------------------------------------------------------------

    def add_partial(self, assignment_id: int, op_seq: int, entry: dict) -> None:
        """Record one portal-only partial completion (never sent to Intuiflow on its own)."""
        with self._lock:
            data = self._read(strict=True)
            data['partials'].setdefault(str(assignment_id), {}).setdefault(str(op_seq), []).append(
                {**entry, 'at': self._now()})
            self._write(data)

    def pop_partial(self, assignment_id: int, op_seq: int) -> dict | None:
        """Remove and return the most recent partial at this op (undo), or None."""
        with self._lock:
            data = self._read(strict=True)
            rows = data['partials'].get(str(assignment_id), {}).get(str(op_seq)) or []
            if not rows:
                return None
            last = rows.pop()
            self._write(data)
            return last

    def clear_partials(self, assignment_id: int, op_seq: int) -> None:
        """Drop this op's partials — after the single complete landed, or the start was voided."""
        with self._lock:
            data = self._read(strict=True)
            ops = data['partials'].get(str(assignment_id), {})
            if ops.pop(str(op_seq), None) is not None:
                if not ops:
                    data['partials'].pop(str(assignment_id), None)
                self._write(data)

    def pop_legacy_exceptions(self) -> list:
        """Remove and return the old Portal Exceptions list (moved into the activity log once)."""
        with self._lock:
            data = self._read(strict=True)
            rows = data.pop('exceptions', None) or []
            if rows:
                self._write(data)
            return rows

    def refresh_order_cache(self, order_number: str, fields: dict) -> None:
        """Update cached WO fields on all active assignments for the order; writes only on change."""
        fields = {k: v for k, v in fields.items() if k in WO_CACHE_FIELDS}
        with self._lock:
            data = self._read(strict=True)
            changed = False
            for a in data['assignments']:
                if a['order_number'] == order_number and a['status'] == 'active':
                    for k, v in fields.items():
                        if a.get(k) != v:
                            a[k] = v
                            changed = True
            if changed:
                self._write(data)

    def assign_card(self, card_id: str, order_number: str, part_number: str,
                    revision: str, assigned_by: str, work_order_url: str = '',
                    wo_fields: dict | None = None) -> dict:
        """
        Returns {'ok': True, 'batch_number': N, 'id': M} on success.
        Returns {'ok': False, 'error': '...'} on unknown card.
        Returns {'ok': False, 'conflict': True, 'current_order': '...'} when the card is on another order —
        cards are never moved between orders; they return to the pool when their order closes.
        Returns {'ok': False, 'already_on_order': True, ...} when the card is already active on this order.
        """
        with self._lock:
            data = self._read(strict=True)

            if card_id not in data['cards']:
                return {'ok': False, 'error': 'Unknown card — not in pool'}

            actives_for_card = [
                a for a in data['assignments']
                if a['card_id'] == card_id and a['status'] == 'active'
            ]
            if actives_for_card:
                existing = actives_for_card[-1]
                if existing['order_number'] == order_number:
                    return {'ok': False, 'already_on_order': True,
                            'batch_number': existing['batch_number'], 'id': existing['id'],
                            'error': 'This card is already assigned to this work order.'}
                card = card_id
                return {'ok': False, 'conflict': True, 'current_order': existing['order_number'],
                        'error': f"Card {card} is assigned to order {existing['order_number']}. A card stays with its order until that order closes — use a card from the unassigned pool."}

            active_for_order = [
                a for a in data['assignments']
                if a['order_number'] == order_number and a['status'] == 'active'
            ]
            if card_id in self._aliases_in(data, order_number):
                return {'ok': False, 'error': 'This card was replaced on this work order (reported lost) and '
                                              'can\'t be assigned to it again.'}

            # Batch snapshot: frozen at the order's first assignment, copied to every later one.
            fields = {k: v for k, v in (wo_fields or {}).items() if k in WO_CACHE_FIELDS}
            if active_for_order:
                fields.update(self._snapshot_of(active_for_order))
            elif fields.get('batch_size'):
                fields['order_batches'] = order_batches(fields.get('order_quantity'), fields.get('batch_size'))
            y = fields.get('order_batches')

            used = {a['batch_number'] for a in active_for_order}
            if y is not None:
                if len(active_for_order) >= y:
                    return {'ok': False, 'full': True, 'order_batches': y,
                            'error': f'All {y} card(s) for this order are already assigned '
                                     f'({y} batch(es) of {fields.get("batch_size")}).'}
                next_batch = next(n for n in range(1, y + 1) if n not in used)
            else:
                next_batch = max(used, default=0) + 1
            next_id    = max((a['id'] for a in data['assignments']), default=0) + 1

            data['assignments'].append({
                'id':             next_id,
                'card_id':        card_id,
                'order_number':   order_number,
                'part_number':    part_number,
                'revision':       revision,
                'work_order_url': work_order_url,
                'batch_number':   next_batch,
                'status':         'active',
                'assigned_by':    assigned_by,
                'assigned_at':    self._now(),
                'closed_at':      None,
                # False until the assign wizard's Complete submits the order's cards. Only an unsubmitted card
                # can be unassigned; a submitted one can only be replaced (cards never move between orders).
                'submitted':      False,
                **fields,
            })
            self._prune_closed(data)
            self._write(data)
            return {'ok': True, 'batch_number': next_batch, 'id': next_id, 'order_batches': y,
                    'assigned': len(active_for_order) + 1}

    @staticmethod
    def _aliases_in(data: dict, order_number: str) -> set:
        return {old for a in data['assignments'] if a['order_number'] == order_number
                for old in (a.get('replaces') or [])}

    def replace_card(self, old_card_id: str, new_card_id: str, order_number: str, assigned_by: str) -> dict:
        """
        Lost / damaged card: move its active assignment on `order_number` to `new_card_id`. The new card
        takes over the same batch number and frozen snapshot; its Intuiflow history (entries still noted
        with the old card id) is inherited via `replaces`, and its portal-only partials move with it.
        Same checks as a fresh assignment: the new card must be in the pool and not already on this order;
        active on another order → refused (cards are never moved between orders).
        """
        with self._lock:
            data = self._read(strict=True)
            old = next((a for a in data['assignments'] if a['card_id'] == old_card_id
                        and a['status'] == 'active' and a['order_number'] == order_number), None)
            if old is None:
                return {'ok': False, 'error': f'Card {old_card_id} is not assigned to order {order_number}.'}
            if new_card_id == old_card_id:
                return {'ok': False, 'error': 'Scan a different card than the one being replaced.'}
            if new_card_id not in data['cards']:
                return {'ok': False, 'error': 'Unknown card — not in pool'}
            if new_card_id in self._aliases_in(data, order_number):
                return {'ok': False, 'error': 'That card was itself replaced on this work order and can\'t be reused on it.'}
            if any(a['order_number'] == order_number and a['card_id'] == new_card_id
                   for a in data['assignments']):
                return {'ok': False, 'error': 'That card already has history on this work order — use a card '
                                              'that has never been on it.'}
            actives_new = [a for a in data['assignments']
                           if a['card_id'] == new_card_id and a['status'] == 'active']
            if actives_new:
                existing = actives_new[-1]
                card = new_card_id
                return {'ok': False, 'conflict': True, 'current_order': existing['order_number'],
                        'error': f"Card {card} is assigned to order {existing['order_number']}. A card stays with its order until that order closes — use a card from the unassigned pool."}

            now = self._now()
            next_id = max((a['id'] for a in data['assignments']), default=0) + 1
            new = {k: v for k, v in old.items() if k not in ('id', 'card_id', 'assigned_by', 'assigned_at',
                                                             'closed_at', 'status', 'replaced_by')}
            new.update({
                'id':           next_id,
                'card_id':      new_card_id,
                'status':       'active',
                'assigned_by':  assigned_by,
                'assigned_at':  now,
                'closed_at':    None,
                'replaces':     list(old.get('replaces') or []) + [old_card_id],
                'replaced_assignment_id': old['id'],
            })
            old['status']      = 'closed'
            old['closed_at']   = now
            old['replaced_by'] = new_card_id
            data['assignments'].append(new)
            moved = data['partials'].pop(str(old['id']), None)
            if moved:
                data['partials'][str(next_id)] = moved
            self._prune_closed(data)
            self._write(data)
            return {'ok': True, 'id': next_id, 'batch_number': new['batch_number'], 'card_id': new_card_id}

    def order_intuiflow_only(self, order_number: str) -> bool:
        """The order was mid-flight in Intuiflow when the portal first saw it — its cards keep redirecting."""
        return any(a.get('intuiflow_only') for a in self._read()['assignments']
                   if a['order_number'] == order_number and a['status'] == 'active')

    def mark_intuiflow_only(self, order_number: str) -> bool:
        """Flag every active card on the order. Returns True if this newly marked it."""
        with self._lock:
            data = self._read(strict=True)
            rows = [a for a in data['assignments'] if a['order_number'] == order_number and a['status'] == 'active']
            new  = not any(a.get('intuiflow_only') for a in rows)
            changed = False
            for a in rows:
                if not a.get('intuiflow_only'):
                    a['intuiflow_only'] = True
                    changed = True
            if changed:
                self._write(data)
            return new and changed

    @staticmethod
    def is_submitted(assignment: dict) -> bool:
        """Submitted by the wizard's Complete. Assignments from before the flag existed count as submitted."""
        return assignment.get('submitted', True) is not False

    def submit_order(self, order_number: str) -> int:
        """The wizard's Complete: mark every active card on the order submitted. Returns how many changed."""
        with self._lock:
            data = self._read(strict=True)
            n = 0
            for a in data['assignments']:
                if a['order_number'] == order_number and a['status'] == 'active' and not self.is_submitted(a):
                    a['submitted'] = True
                    n += 1
            if n:
                self._write(data)
            return n

    def unassign_card(self, card_id: str) -> dict:
        """Only a card not yet submitted (still being assigned in the wizard) can be unassigned."""
        with self._lock:
            data = self._read(strict=True)
            now  = self._now()
            for a in data['assignments']:
                if a['card_id'] == card_id and a['status'] == 'active':
                    if self.is_submitted(a):
                        return {'ok': False, 'submitted': True, 'order_number': a['order_number'],
                                'error': f"Card {card_id} is already submitted on order {a['order_number']} and "
                                         'can\'t be unassigned. It stays with the order until the order closes; use Replace '
                                         'if it is lost or damaged.'}
                    a['status']    = 'closed'
                    a['closed_at'] = now
                    info = {'order_number': a['order_number'], 'batch_number': a['batch_number']}
                    self._prune_closed(data)
                    self._write(data)
                    return {'ok': True, **info}
            return {'ok': False, 'error': 'No active assignment found for this card'}

    @property
    def backup_path(self) -> str:
        return os.path.splitext(self.filepath)[0] + '.backup.json'

    def backup(self) -> dict:
        """Copy routing_cards.json to routing_cards.backup.json — ONE file, overwritten each run (nightly job).

        Taken under the write lock, so it is a consistent snapshot. Refuses to replace a backup that holds
        cards with a store that has none (the file was emptied or lost during the day): the last good copy
        is kept for restoring. Restore = stop the service, copy the backup over routing_cards.json, start it.
        Returns {'ok', 'skipped': reason | None, 'cards', 'assignments'}."""
        with self._lock:
            data = load_json(self.filepath, strict=True)
            if data is None:
                return {'ok': False, 'skipped': 'no routing_cards.json yet', 'cards': 0, 'assignments': 0}
            if not isinstance(data, dict):
                raise StateFileUnreadable(f'{os.path.basename(self.filepath)} does not hold a JSON object')
            cards, rows = len(data.get('cards') or {}), len(data.get('assignments') or [])
            old = load_json(self.backup_path)
            if not cards and isinstance(old, dict) and old.get('cards'):
                return {'ok': False, 'skipped': 'routing_cards.json has no cards; the existing backup was kept',
                        'cards': 0, 'assignments': rows}
            tmp = self.backup_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            replace_file(tmp, self.backup_path)
        return {'ok': True, 'skipped': None, 'cards': cards, 'assignments': rows}

    def close_work_order(self, order_number: str) -> dict:
        with self._lock:
            data  = self._read(strict=True)
            now   = self._now()
            count = 0
            for a in data['assignments']:
                if a['order_number'] == order_number and a['status'] == 'active':
                    a['status']    = 'closed'
                    a['closed_at'] = now
                    count += 1
            self._prune_closed(data)
            self._write(data)
            return {'ok': True, 'closed_count': count}

    def register_cards(self, card_ids: list) -> dict:
        with self._lock:
            data       = self._read(strict=True)
            now        = self._now()
            added      = []
            duplicates = []
            for card_id in card_ids:
                card_id = card_id.strip()
                if not card_id:
                    continue
                if card_id in data['cards']:
                    duplicates.append(card_id)
                else:
                    data['cards'][card_id] = {'status': 'in_pool', 'created_at': now}
                    added.append(card_id)
            if added:
                self._write(data)
            return {'ok': True, 'added': added, 'duplicates': duplicates}

    def auto_close_wos(self) -> dict:
        """
        Close open work orders based on recently closed work orders
        in Intuiflow - checked via the Intuiflow API.
        Returns {'closed': {order_number: cards released}, 'error': str | None} for the activity log.
        """
        released = {}
        try:
            # get orders closed since yesterday
            yesterday = (date.today() - timedelta(days=1)).strftime("%m-%d-%Y")
            closed_wos = dict(get_closed_wo(str(yesterday))).get("data")
            closed_wos = [x.get("OrderNumber") for x in closed_wos]

            # find matches and unassign
            assignments = self.list_cards_with_assignments()
            matches = set()
            for y in assignments:
                data = y.get("assignment")
                if data:
                    order_num = data.get("order_number")
                    if order_num in closed_wos:
                        matches.add(order_num)

            # close the matched orders
            for wo in sorted(matches):
                released[wo] = self.close_work_order(wo)['closed_count']
        except Exception as e:
            return {'closed': released, 'error': f'{type(e).__name__}: {e}'}
        return {'closed': released, 'error': None}


class PortalConfig:
    """
    The routing portal's configurable settings (routing_portal_config.json):
      - enabled             — the portal on/off switch (Portal Settings card). Off = scans redirect to
                              Intuiflow. Seeded once from the retired ROUTING_PORTAL_ENABLED env var.
      - welcome_popup       — show the "transactions are done here now" pop-up every time a card opens the
                              portal (default off).
      - operators           — [{name, resources: [resource names]}]. An operator shows in the portal's
                              name dropdown for the listed resources; an empty list means every resource.
                              (Older files held a flat `operator_names` list — migrated on read.)
      - excluded_operations — resource names transacted outside the portal (matched by name, not position)
      - reason_codes        — late-receive reason codes offered at Completion
    Resource names are matched case-insensitively, like excluded_operations.
    """

    LISTS = ('excluded_operations', 'reason_codes')
    _DEFAULTS = {
        'excluded_operations': ['Kitting'],
        'reason_codes':        ['Machine', 'Manpower', 'Manpower/Absent', 'Materials', 'Method'],
    }

    def __init__(self):
        self.filepath = _PORTAL_CONFIG_FILE
        self._lock    = _portal_config_lock

    def get_all(self, strict: bool = False) -> dict:
        """strict=True inside the locked writes (see load_json): an unreadable file raises instead of
        handing back defaults that would be saved over the real settings."""
        data = load_json(self.filepath, strict=strict)
        if not isinstance(data, dict):
            if strict and data is not None:
                raise StateFileUnreadable(f'{os.path.basename(self.filepath)} does not hold a JSON object')
            data = {}
        out = {k: list(data.get(k, self._DEFAULTS[k])) for k in self.LISTS}
        out['enabled'] = bool(data['enabled']) if 'enabled' in data else self._legacy_enabled()
        out['welcome_popup'] = bool(data.get('welcome_popup', False))
        if 'operators' in data:
            out['operators'] = self._clean_operators(data['operators'])
        else:   # migrate the old flat list: every existing name applies to every resource
            out['operators'] = self._clean_operators(
                [{'name': n, 'resources': []} for n in data.get('operator_names', [])])
        return out

    @staticmethod
    def _legacy_enabled() -> bool:
        """Before the switch existed the portal was turned on by ROUTING_PORTAL_ENABLED=True in .env."""
        return os.getenv('ROUTING_PORTAL_ENABLED', 'False') == 'True'

    def is_enabled(self) -> bool:
        return self.get_all()['enabled']

    def seed_enabled(self) -> None:
        """Store the switch once (from the old env var) so it no longer depends on .env."""
        with self._lock:
            data = load_json(self.filepath, strict=True)   # unreadable → raise, never overwrite settings
            if isinstance(data, dict) and 'enabled' in data:
                return
            self._write(self.get_all(strict=True))

    def set_enabled(self, enabled: bool) -> dict:
        return self._set_flag('enabled', enabled)

    def set_welcome_popup(self, on: bool) -> dict:
        return self._set_flag('welcome_popup', on)

    def _set_flag(self, key: str, value: bool) -> dict:
        with self._lock:
            current = self.get_all(strict=True)
            current[key] = bool(value)
            self._write(current)
            return current

    @staticmethod
    def _clean(values) -> list:
        out, seen = [], set()
        for v in values or []:
            v = ' '.join(str(v).replace('|', '').split())
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    @classmethod
    def _clean_operators(cls, operators) -> list:
        """De-duplicate by name (case-insensitive); duplicate rows merge their resources."""
        out, index = [], {}
        for op in operators or []:
            if isinstance(op, str):
                op = {'name': op, 'resources': []}
            if not isinstance(op, dict):
                continue
            names = cls._clean([op.get('name')])
            if not names:
                continue
            name = names[0]
            res  = cls._clean(op.get('resources') or [])
            key  = name.lower()
            if key in index:
                existing = out[index[key]]
                # an empty list means "all resources" and wins over any specific list
                if existing['resources'] and res:
                    existing['resources'] = cls._clean(existing['resources'] + res)
                else:
                    existing['resources'] = []
            else:
                index[key] = len(out)
                out.append({'name': name, 'resources': res})
        return out

    def _write(self, current: dict) -> None:
        tmp = self.filepath + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(current, f, indent=2, ensure_ascii=False)
        replace_file(tmp, self.filepath)

    def update(self, updates: dict) -> dict:
        with self._lock:
            current = self.get_all(strict=True)
            for k in self.LISTS:
                if k in updates:
                    current[k] = self._clean(updates[k])
            if 'operators' in updates:
                current['operators'] = self._clean_operators(updates['operators'])
            self._write(current)
            return current

    def add_operator(self, name: str, resource: str) -> str:
        """
        Called when an operator adds their name on the portal (already normalized/validated).
        A new name is linked to `resource`; an existing name (any case) gains `resource` unless it
        already applies to every resource. Returns 'added', 'linked' or 'exists'.
        """
        name = ' '.join(str(name or '').replace('|', '').split())
        resource = ' '.join(str(resource or '').split())
        if not name:
            return 'exists'
        with self._lock:
            current = self.get_all(strict=True)
            for op in current['operators']:
                if op['name'].lower() == name.lower():
                    if not op['resources'] or not resource or \
                            resource.lower() in {r.lower() for r in op['resources']}:
                        return 'exists'
                    op['resources'].append(resource)
                    self._write(current)
                    return 'linked'
            current['operators'].append({'name': name, 'resources': [resource] if resource else []})
            self._write(current)
            return 'added'
