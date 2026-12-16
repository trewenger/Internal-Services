"""
Routing Cards activity log — routing_cards_log.json (alongside this file, gitignored, auto-created).

Three categories, each newest first:
  errors      — Intuiflow rejections/outages, failed voids/closes, application errors (with tracebacks)
  exceptions  — accepted warnings: over-receipt starts, starts ahead of the routing
  logs        — every successful action: portal transactions, undos, saved counts, closes, and admin
                actions (assign / unassign / replace / register cards / order assignment done)

Retention: entries older than RETENTION_DAYS are dropped on every write and by the daily prune job; each
category is also hard-capped at MAX_PER_CATEGORY as a safety net against runaway growth.

The same file holds the notification settings — {errors|exceptions|transactions: {enabled, recipients}} —
and the hourly transactions email's progress (`digest.covered_until`), so clearing logs never touches them.

Entry shape:
  {id, timestamp (local ISO), category, kind, title, summary, order_number, card_id, batch_number,
   op_name, operator, source, details: [str], fix: str|None, traceback: str|None}
"""

import copy
import json
import os
import threading
from datetime import datetime, timedelta

from .data import StateFileUnreadable, load_json, replace_file

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'routing_cards_log.json')
_lock = threading.Lock()

CATEGORIES       = ('errors', 'exceptions', 'logs')
NOTIFY_TYPES     = ('errors', 'exceptions', 'transactions')
RETENTION_DAYS   = 14
MAX_PER_CATEGORY = 10000

_DEFAULT = {
    'next_id':    1,
    'errors':     [],
    'exceptions': [],
    'logs':       [],
    'notify':     {t: {'enabled': False, 'recipients': []} for t in NOTIFY_TYPES},
    'digest':     {'covered_until': None},
}

_ENTRY_FIELDS = ('kind', 'title', 'summary', 'order_number', 'card_id', 'batch_number', 'op_name',
                 'operator', 'source', 'details', 'fix', 'traceback')


def _parse(ts):
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


class RoutingLog:
    """All reads and writes to routing_cards_log.json."""

    def __init__(self, filepath: str | None = None):
        self.filepath = filepath or _FILE
        self._lock    = _lock if filepath is None else threading.Lock()
        self._outage_seen: dict[str, datetime] = {}      # throttle key → last logged (in memory)

    # ------------------------------------------------------------------ io
    def _read(self, strict: bool = False) -> dict:
        """strict=True inside every locked write: an unreadable file raises (StateFileUnreadable) instead of
        returning an empty log that the write would save over the real one (entries + notify settings)."""
        data = load_json(self.filepath, strict=strict)
        if not isinstance(data, dict):
            if strict and data is not None:
                raise StateFileUnreadable(f'{os.path.basename(self.filepath)} does not hold a JSON object')
            return copy.deepcopy(_DEFAULT)
        for k, v in _DEFAULT.items():
            data.setdefault(k, copy.deepcopy(v))
        for t in NOTIFY_TYPES:
            data['notify'].setdefault(t, {'enabled': False, 'recipients': []})
        return data

    def _write(self, data: dict) -> None:
        tmp = self.filepath + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        replace_file(tmp, self.filepath)

    @staticmethod
    def _prune_data(data: dict, now: datetime | None = None) -> int:
        cutoff  = (now or datetime.now()) - timedelta(days=RETENTION_DAYS)
        removed = 0
        for cat in CATEGORIES:
            rows = data[cat]
            kept = [e for e in rows if (_parse(e.get('timestamp')) or cutoff) >= cutoff][:MAX_PER_CATEGORY]
            removed += len(rows) - len(kept)
            data[cat] = kept
        return removed

    # ------------------------------------------------------------------ entries
    def add(self, category: str, *, kind: str, title: str, summary: str = '', timestamp: str | None = None,
            **fields) -> dict:
        """Append one entry (newest first) and prune. Unknown fields are ignored."""
        if category not in CATEGORIES:
            raise ValueError(f'unknown log category {category!r}')
        entry = {f: None for f in _ENTRY_FIELDS}
        entry.update({k: v for k, v in fields.items() if k in _ENTRY_FIELDS})
        entry.update(kind=kind, title=title, summary=summary or '',
                     details=[str(d) for d in (fields.get('details') or [])])
        with self._lock:
            data = self._read(strict=True)
            entry = {'id': data['next_id'], 'timestamp': timestamp or datetime.now().isoformat(timespec='seconds'),
                     'category': category, **entry}
            data['next_id'] += 1
            data[category].insert(0, entry)
            self._prune_data(data)
            self._write(data)
        return entry

    def entries(self, category: str, limit: int = 500) -> list:
        return self._read()[category][:limit]

    def counts(self) -> dict:
        data = self._read()
        return {c: len(data[c]) for c in CATEGORIES}

    def clear(self, category: str) -> int:
        with self._lock:
            data = self._read(strict=True)
            n = len(data[category])
            data[category] = []
            self._write(data)
        return n

    def prune(self) -> int:
        with self._lock:
            data = self._read(strict=True)
            removed = self._prune_data(data)
            if removed:
                self._write(data)
        return removed

    def entries_between(self, category: str, start: datetime, end: datetime) -> list:
        """Entries with start <= timestamp < end, oldest first."""
        rows = [e for e in self._read()[category] if (t := _parse(e.get('timestamp'))) and start <= t < end]
        return list(reversed(rows))

    def should_log_outage(self, key: str, minutes: int = 15) -> bool:
        """At most one outage entry per key per `minutes` (in memory — resets on restart)."""
        now = datetime.now()
        with self._lock:
            last = self._outage_seen.get(key)
            if last and now - last < timedelta(minutes=minutes):
                return False
            self._outage_seen[key] = now
            return True

    # ------------------------------------------------------------------ notification settings
    def get_notify(self) -> dict:
        return self._read()['notify']

    def set_notify(self, notify_type: str, enabled: bool, recipients: list) -> dict:
        if notify_type not in NOTIFY_TYPES:
            raise ValueError(f'unknown notification type {notify_type!r}')
        clean = []
        for r in recipients or []:
            r = str(r).strip()
            if r and r.lower() not in {c.lower() for c in clean}:
                clean.append(r)
        with self._lock:
            data = self._read(strict=True)
            data['notify'][notify_type] = {'enabled': bool(enabled), 'recipients': clean}
            self._write(data)
            return data['notify']

    # ------------------------------------------------------------------ hourly transactions email
    def digest_covered_until(self) -> datetime | None:
        return _parse(self._read()['digest'].get('covered_until'))

    def set_digest_covered_until(self, when: datetime) -> None:
        with self._lock:
            data = self._read(strict=True)
            data['digest']['covered_until'] = when.isoformat(timespec='seconds')
            self._write(data)
