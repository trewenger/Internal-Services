// ============================================================================
// Digital Routing Card Manager — routing_cards.js
// Used by: templates/routing_cards/index.html + assign.html
// ============================================================================

const RC = window.ROUTING_CARDS_CONFIG || {};

// ============================================================================
// Index page — collapsible panels
// ============================================================================

function toggleRegister() {
    _togglePanel('register-content', 'register-arrow');
}

function toggleClose() {
    _togglePanel('close-content', 'close-arrow');
}

function _togglePanel(contentId, arrowId) {
    const content = document.getElementById(contentId);
    const arrow   = document.getElementById(arrowId);
    if (!content) return;
    const isHidden = content.classList.contains('hidden');
    content.classList.toggle('hidden', !isHidden);
    if (arrow) arrow.style.transform = isHidden ? 'rotate(180deg)' : '';
}

// ---- Register Cards --------------------------------------------------------

async function registerCards() {
    if (!RC.can_write) return;
    const input = document.getElementById('register-input');
    const result = document.getElementById('register-result');
    if (!input || !result) return;

    const raw = input.value.trim();
    if (!raw) {
        _showResult(result, 'error', 'Enter at least one card ID.');
        return;
    }

    try {
        const resp = await fetch('/routing-cards/api/cards/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ card_ids: raw }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            _showResult(result, 'error', data.error || 'Failed to register cards.');
            return;
        }
        let msg = '';
        if (data.added.length) msg += `Registered: ${data.added.join(', ')}. `;
        if (data.duplicates.length) msg += `Already registered (skipped): ${data.duplicates.join(', ')}.`;
        _showResult(result, 'success', msg.trim());
        input.value = '';
        // Reload the page after a short delay so the table updates
        setTimeout(() => location.reload(), 1200);
    } catch (e) {
        _showResult(result, 'error', 'Network error — please try again.');
    }
}

// ---- Portal Settings (index page) ------------------------------------------

function togglePortalSettings() {
    _togglePanel('portal-settings-content', 'portal-settings-arrow');
}

/** Paint the on/off switch, the header status badge, the "down" banner and the settings visibility. */
function _renderPortalStatus(enabled, tzError) {
    const badge = document.getElementById('portal-status-badge');
    if (!badge) return;
    const down = enabled && tzError;
    badge.textContent = down ? 'Portal down — scans redirect to Intuiflow'
                      : enabled ? 'Portal on' : 'Portal off — scans redirect to Intuiflow';
    badge.className = 'text-xs font-bold px-3 py-1 rounded-full ' +
        (down ? 'bg-red-100 text-red-800' : enabled ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-600');
    document.getElementById('portal-down-banner').classList.toggle('hidden', !down);
    if (down) document.getElementById('portal-down-text').textContent = tzError;

    _paintSwitch('portal-enabled-toggle', 'portal-enabled-knob', enabled);
    document.getElementById('portal-settings-body').classList.toggle('hidden', !enabled);
}

function _paintSwitch(toggleId, knobId, on) {
    const toggle = document.getElementById(toggleId);
    if (!toggle) return;
    toggle.setAttribute('aria-checked', on ? 'true' : 'false');
    toggle.classList.toggle('bg-green-500', on);
    toggle.classList.toggle('bg-gray-300', !on);
    document.getElementById(knobId).style.transform = on ? 'translateX(1.5rem)' : 'translateX(0.25rem)';
}

async function togglePortalWelcome() {
    if (!RC.can_write) return;
    const result = document.getElementById('portal-welcome-result');
    try {
        const resp = await fetch('/routing-cards/api/portal-welcome', {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: !RC.portal_welcome }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        RC.portal_welcome = data.enabled;
        _paintSwitch('portal-welcome-toggle', 'portal-welcome-knob', data.enabled);
        _showResult(result, 'success', data.enabled ? 'Welcome pop-up on — shown every time a card opens the portal.'
                                                    : 'Welcome pop-up off.');
    } catch (e) {
        _showResult(result, 'error', `Not changed: ${e.message}`);
    }
}

async function togglePortalEnabled() {
    if (!RC.can_write) return;
    const turnOn = !RC.portal_enabled;
    if (!turnOn && !await rcConfirm(
            '<p class="font-bold">Turn the routing portal off?</p>' +
            '<p>Scans will redirect to the work order in Intuiflow. Operators using the portal right now are stopped ' +
            'on their next refresh or submit and must scan the card again.</p>' +
            '<p class="text-gray-500">Saved in-progress counts are kept and come back when the portal is turned on.</p>',
            'Turn off')) return;
    const result = document.getElementById('portal-enabled-result');
    try {
        const resp = await fetch('/routing-cards/api/portal-enabled', {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: turnOn }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        RC.portal_enabled  = data.enabled;
        RC.portal_tz_error = data.tz_error;
        _renderPortalStatus(data.enabled, data.tz_error);
        _showResult(result, 'success', data.enabled ? 'Portal turned on — scans now open the portal.'
                                                    : 'Portal turned off — scans now redirect to Intuiflow.');
    } catch (e) {
        _showResult(result, 'error', `Not changed: ${e.message}`);
    }
}

// ---- Operators (name → resources) table ------------------------------------

function _renderOperators(operators) {
    const tbody = document.getElementById('cfg-operators-body');
    if (!tbody) return;
    tbody.innerHTML = '';
    (operators || []).forEach(o => addOperatorRow(o.name, o.resources.join(', '), false));
    _toggleOperatorsEmpty();
}

function addOperatorRow(name = '', resources = '', focus = true) {
    const tbody = document.getElementById('cfg-operators-body');
    const dis   = RC.can_write ? '' : 'disabled';
    const cls   = 'w-full border border-gray-300 rounded px-2 py-1 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400';
    const tr = document.createElement('tr');
    tr.innerHTML = `
        <td class="px-3 py-1.5"><input type="text" class="op-name ${cls}" value="${_esc(name)}" placeholder="John Doe" ${dis}></td>
        <td class="px-3 py-1.5"><input type="text" class="op-resources ${cls}" value="${_esc(resources)}" placeholder="All resources" ${dis}></td>
        <td class="px-3 py-1.5 text-right">
            <button type="button" class="text-red-500 hover:text-red-700 font-bold" title="Remove" ${dis}
                    onclick="this.closest('tr').remove(); _toggleOperatorsEmpty();">&times;</button>
        </td>`;
    tbody.appendChild(tr);
    _toggleOperatorsEmpty();
    if (focus) tr.querySelector('.op-name').focus();
}

function _toggleOperatorsEmpty() {
    const tbody = document.getElementById('cfg-operators-body');
    document.getElementById('cfg-operators-empty')?.classList.toggle('hidden', tbody.children.length > 0);
}

function _collectOperators() {
    return [...document.querySelectorAll('#cfg-operators-body tr')].map(tr => ({
        name:      tr.querySelector('.op-name').value.trim(),
        resources: tr.querySelector('.op-resources').value.split(',').map(r => r.trim()).filter(Boolean),
    })).filter(o => o.name);
}


async function savePortalConfig() {
    if (!RC.can_write) return;
    const result = document.getElementById('portal-settings-result');
    const lines  = id => document.getElementById(id).value.split('\n').map(s => s.trim()).filter(Boolean);
    const operators = _collectOperators();
    const seen = new Set();
    const dup = operators.find(o => { const k = o.name.toLowerCase(); if (seen.has(k)) return true; seen.add(k); return false; });
    if (dup) {
        _showResult(result, 'error', `"${dup.name}" is listed more than once — combine its resources into one row.`);
        return;
    }
    const body = {
        operators:           operators,
        excluded_operations: lines('cfg-excluded-ops'),
        reason_codes:        lines('cfg-reason-codes'),
    };
    if (body.excluded_operations.some(n => n.toLowerCase() === 'completion')) {
        _showResult(result, 'error', 'Completion can never be excluded — remove it from the excluded list.');
        return;
    }
    try {
        const resp = await fetch('/routing-cards/api/portal-config', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const data = await resp.json();
        if (!resp.ok) {
            _showResult(result, 'error', data.error || 'Failed to save settings.');
            return;
        }
        _renderOperators(data.config.operators);
        document.getElementById('cfg-excluded-ops').value   = data.config.excluded_operations.join('\n');
        document.getElementById('cfg-reason-codes').value   = data.config.reason_codes.join('\n');
        _showResult(result, 'success', 'Portal settings saved.');
    } catch (e) {
        _showResult(result, 'error', 'Network error — please try again.');
    }
}

// ---- Close Work Order (index page) -----------------------------------------

async function closeWorkOrder() {
    if (!RC.can_write) return;
    const select = document.getElementById('close-order-select');
    const result = document.getElementById('close-result');
    if (!select || !result) return;

    const orderNumber = select.value.trim();
    if (!orderNumber) {
        _showResult(result, 'error', 'Select an order to close.');
        return;
    }

    if (!await rcConfirm(`<p>Close work order <b>${_esc(orderNumber)}</b>?</p>` +
                         '<p>This will release all assigned cards back to the pool.</p>', 'Close work order')) return;

    try {
        const resp = await fetch('/routing-cards/api/close', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ order_number: orderNumber }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            _showResult(result, 'error', data.error || 'Failed to close order.');
            return;
        }
        const n = data.closed_count;
        _showResult(result, 'success', `Order ${orderNumber} closed — ${n} card${n !== 1 ? 's' : ''} returned to pool.`);
        select.value = '';
        setTimeout(() => location.reload(), 1400);
    } catch (e) {
        _showResult(result, 'error', 'Network error — please try again.');
    }
}


// ---- QR code row toggle ----------------------------------------------------

function toggleCardQR(cardId) {
    const row     = document.getElementById(`qr-row-${cardId}`);
    const chevron = document.getElementById(`chevron-${cardId}`);
    if (!row) return;

    const opening = row.classList.contains('hidden');
    row.classList.toggle('hidden', !opening);
    if (chevron) chevron.style.transform = opening ? 'rotate(180deg)' : '';

    if (opening) {
        const qrEl = document.getElementById(`qr-${cardId}`);
        if (qrEl && qrEl.dataset.qrRendered === 'false') {
            new QRCode(qrEl, {
                text:   qrEl.dataset.url,
                width:  128,
                height: 128,
            });
            qrEl.dataset.qrRendered = 'true';
        }
    }
}

// ---- Refresh card table ----------------------------------------------------

function refreshCards() {
    location.reload();
}

// ---- Search / filter card table ---------------------------------------------

function filterCardTable(inputId, tbodyId, emptyRowId) {
    const input = document.getElementById(inputId);
    const tbody = document.getElementById(tbodyId);
    if (!input || !tbody) return;

    const query = input.value.trim().toLowerCase();
    const rows  = tbody.querySelectorAll('tr.card-row');
    let visibleCount = 0;

    rows.forEach(row => {
        const haystack = (row.dataset.search || '').toLowerCase();
        const matches  = !query || haystack.includes(query);
        row.classList.toggle('hidden', !matches);

        const qrRow = document.getElementById(`qr-row-${row.dataset.cardId}`);
        if (!matches && qrRow) {
            qrRow.classList.add('hidden');
            const chevron = document.getElementById(`chevron-${row.dataset.cardId}`);
            if (chevron) chevron.style.transform = '';
        }
        if (matches) visibleCount++;
    });

    const emptyRow = document.getElementById(emptyRowId);
    if (emptyRow) emptyRow.classList.toggle('hidden', visibleCount !== 0);
}

// ============================================================================
// Assign page — two-stage scan workflow
// ============================================================================

let _confirmedOrder = null; // { order_number, part_number, revision }
let _scannedCards   = [];   // [{ card_id, batch_number, id, existing }]
let _woBatchInfo    = null; // { batches } = Y, the required card count (frozen once the order has cards)

// ---- Stage 1: Parse URL ----------------------------------------------------

async function parseWorkOrderUrl() {
    const input  = document.getElementById('wo-url-input');
    const errEl  = document.getElementById('parse-error');
    if (!input) return;

    const raw = input.value.trim();
    clearParseResult();

    let parsed;
    try {
        parsed = new URL(raw);
    } catch (e) {
        _showInline(errEl, 'Invalid URL — paste the full URL from the Intuiflow browser tab.');
        return;
    }

    const params      = new URLSearchParams(parsed.search);
    const orderNumber = params.get('OrderNumber');
    const partNumber  = params.get('PartNumber') || '';
    const revision    = params.get('Revision')   || '';

    if (!orderNumber) {
        _showInline(errEl, 'Could not find OrderNumber in that URL. Make sure you copied the full address bar URL.');
        return;
    }

    const pending = { order_number: orderNumber, part_number: partNumber, revision: revision,
                      work_order_url: raw, detail: null };

    // The button spinner is the only loading indicator; results stay hidden until the lookup ends.
    const btn = document.getElementById('parse-btn');
    btn.disabled = true;
    btn.innerHTML = `${_SPINNER}Checking Intuiflow…`;
    let res;
    try {
        res = await _lookupWorkOrder(orderNumber);
    } finally {
        btn.disabled = false;
        btn.innerHTML = 'Parse URL';
    }
    // The URL was edited while the lookup ran — that result is stale.
    if (input.value.trim() !== raw) return;

    pending.detail   = res.detail;
    pending.existing = res.existing;
    _fillWoDetails('parsed', pending);
    document.getElementById('parse-result').classList.remove('hidden');
    if (res.ok) {
        window._pendingOrder = pending;
        document.getElementById('confirm-wrap').classList.remove('hidden');
        btn.classList.add('hidden');            // nothing left to parse
    }
}

const _SPINNER = '<span class="inline-block w-4 h-4 border-2 border-current border-t-transparent rounded-full animate-spin mr-2 align-middle"></span>';

/**
 * Look the order up in Intuiflow. Returns { ok, detail }: ok is false when assignment must be
 * blocked (portal enabled and the order is missing / has no valid BatchSize).
 * Problems are written to #wo-info; a clean lookup leaves it hidden.
 */
async function _lookupWorkOrder(orderNumber) {
    const info     = document.getElementById('wo-info');
    const blocking = !!RC.portal_enabled;
    _woBatchInfo = null;
    info.className = 'hidden';
    info.textContent = '';

    let ok = true, detail = null, existing = [];
    try {
        const resp = await fetch(`/routing-cards/api/wo-detail?order_number=${encodeURIComponent(orderNumber)}`);
        const data = await resp.json();
        existing = data.assignments || [];
        if (!resp.ok) {
            ok = !blocking;
            _woInfo(info, blocking ? 'error' : 'warn', data.error || 'Intuiflow lookup failed.');
        } else if (!data.found) {
            ok = !blocking;
            _woInfo(info, blocking ? 'error' : 'warn',
                    `Order ${orderNumber} was not found in Intuiflow as an open, released work order.`);
        } else {
            detail = data.detail;
            if (data.missing_batch_data) {
                ok = !blocking;
                _woInfo(info, blocking ? 'error' : 'warn', data.missing_batch_msg);
            } else {
                _woBatchInfo = { batches: Number(detail.order_batches) || 0 };
            }
        }
    } catch (e) {
        ok = !blocking;
        _woInfo(info, blocking ? 'error' : 'warn', 'Network error checking Intuiflow — please retry.');
    }
    return { ok, detail, existing };
}

/** Fill the order-details grid (prefix 'parsed' on step 1, 'confirmed' on step 2). */
function _fillWoDetails(prefix, order) {
    const d   = order.detail || {};
    const set = (id, v) => {
        document.getElementById(`${prefix}-${id}`).textContent =
            (v === null || v === undefined || v === '') ? '—' : String(v);
    };
    set('order',      order.order_number);
    set('part',       order.part_number);
    set('rev',        order.revision);
    set('desc',       d.part_description);
    set('qty',        d.order_quantity);
    set('batch-size', d.batch_size);
    set('batches',    d.order_batches);
}

function _woInfo(el, kind, msg) {
    const cls = {
        warn:  'text-amber-800 bg-amber-50 border border-amber-200',
        error: 'text-red-700 bg-red-50 border border-red-200',
    }[kind];
    el.className = `mt-3 text-sm font-medium rounded-lg px-3 py-2 ${cls}`;
    el.textContent = msg;
}

function clearParseResult() {
    const err = document.getElementById('parse-error');
    document.getElementById('parse-result')?.classList.add('hidden');
    document.getElementById('confirm-wrap')?.classList.add('hidden');
    document.getElementById('parse-btn')?.classList.remove('hidden');
    if (err) { err.textContent = ''; err.classList.add('hidden'); }
    window._pendingOrder = null;
}

function confirmWorkOrder() {
    if (!window._pendingOrder) return;
    _confirmedOrder = window._pendingOrder;
    const existing  = _confirmedOrder.existing || [];
    _scannedCards   = existing.map(a => ({ card_id: a.card_id, batch_number: a.batch_number, id: a.id,
                                           existing: true, submitted: a.submitted !== false }));

    _fillWoDetails('confirmed', _confirmedOrder);
    const banner = document.getElementById('existing-banner');
    banner.classList.toggle('hidden', existing.length === 0);
    document.getElementById('existing-banner-sub').textContent = existing.length
        ? `${existing.length} card(s) already assigned are listed below. You can remove or replace them, or add more.`
        : '';

    document.getElementById('stage-1').classList.add('hidden');
    document.getElementById('stage-2').classList.remove('hidden');

    _renderScanList();
    document.getElementById('scan-input').focus();
}

/** Every required card is on the order (exactly Y when Y is known; otherwise at least one). */
function _allCardsAssigned() {
    const n = _scannedCards.length;   // includes cards that were already assigned
    return _woBatchInfo && _woBatchInfo.batches ? n >= _woBatchInfo.batches : n > 0;
}

/** Leave the wizard. Only reachable once every required card is assigned (the button is hidden before). */
async function completeAssign() {
    if (!_allCardsAssigned()) return;
    try {
        // Logs "work order assigned" — a failure here must not keep the user in the wizard.
        await fetch('/routing-cards/api/assign/complete', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ order_number: _confirmedOrder && _confirmedOrder.order_number }),
        });
    } catch (e) { /* logged server-side when it can be; leave anyway */ }
    window.location.href = '/routing-cards/';
}

function handleBack() {
    const stage2 = document.getElementById('stage-2');
    if (stage2 && !stage2.classList.contains('hidden')) {
        resetToStage1();
    } else {
        window.location.href = '/routing-cards/';
    }
}

async function resetToStage1() {
    // Only cards added in this session are undone — cards that were already on the order stay.
    const added = _scannedCards.filter(c => !c.existing);
    if (added.length > 0) {
        const n = added.length;
        const kept = _scannedCards.length - n;
        if (!await rcConfirm(`<p>This will remove the <b>${n}</b> card${n !== 1 ? 's' : ''} you scanned from this order.</p>` +
                             (kept ? `<p>The ${kept} card(s) that were already assigned stay assigned.</p>` : '') +
                             '<p>Continue?</p>', 'Remove cards')) {
            return;
        }
        for (const c of added) {
            const res = await _unassignCard(c.card_id);
            if (!res.ok) {
                await rcAlert(`Failed to remove card <b>${_esc(c.card_id)}</b> — stopped before resetting. Please try again.`,
                              'Could not remove card');
                return;
            }
        }
    }

    _confirmedOrder = null;
    _scannedCards   = [];
    document.getElementById('stage-2').classList.add('hidden');
    document.getElementById('stage-1').classList.remove('hidden');
    clearParseResult();
    document.getElementById('wo-url-input').value = '';
}

// ---- Stage 2: Scan loop ----------------------------------------------------

let _scanQueue   = Promise.resolve();
let _scanPending = 0;

function _setScanLoading(cardId) {
    const el = document.getElementById('scan-loading');
    if (!el) return;
    const on = _scanPending > 0;
    el.classList.toggle('hidden', !on);
    el.classList.toggle('flex', on);
    if (on && cardId) {
        document.getElementById('scan-loading-text').textContent =
            `Assigning ${cardId}…` + (_scanPending > 1 ? ` (${_scanPending - 1} more queued)` : '');
    }
}

function _initScanInput() {
    const input = document.getElementById('scan-input');
    if (!input) return;

    // Scans are queued and assigned one at a time (a fast scanner can send the next card before the
    // server has answered); the spinner stays up while any are pending.
    input.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        const cardId = _extractCardId(input.value.trim());
        input.value  = '';
        if (!cardId) return;
        _scanPending++;
        _setScanLoading(cardId);
        _scanQueue = _scanQueue.then(async () => {
            _setScanLoading(cardId);
            try { await _assignCard(cardId); }
            finally {
                _scanPending--;
                _setScanLoading(null);
                input.focus();
            }
        });
    });

    // Re-focus if user accidentally clicks elsewhere on the page
    document.addEventListener('click', (e) => {
        if (!document.getElementById('stage-2').classList.contains('hidden')) {
            const tag = e.target.tagName.toLowerCase();
            if (!['button', 'a', 'input', 'textarea', 'select'].includes(tag)) {
                input.focus();
            }
        }
    });
}

async function _assignCard(cardId) {
    const errEl = document.getElementById('scan-error');
    _showInline(errEl, '');

    if (!_confirmedOrder) return;

    if (_scannedCards.some(c => c.card_id === cardId)) {
        _showInline(errEl, `${cardId}: This card is already assigned to this work order.`);
        return;
    }
    if (_woBatchInfo && _woBatchInfo.batches && _scannedCards.length >= _woBatchInfo.batches) {
        _showInline(errEl, `${cardId}: All ${_woBatchInfo.batches} cards for this order are already assigned. ` +
                           'To swap a lost or damaged card, use Replace on its row.');
        return;
    }

    let resp, data;
    try {
        resp = await fetch('/routing-cards/api/assign', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                card_id:        cardId,
                order_number:   _confirmedOrder.order_number,
                part_number:    _confirmedOrder.part_number,
                revision:       _confirmedOrder.revision,
                work_order_url: _confirmedOrder.work_order_url,
            }),
        });
        data = await resp.json();
    } catch (e) {
        _showInline(errEl, 'Network error — please try again.');
        return;
    }

    if (!resp.ok) {
        // A card on another order is refused outright: cards stay with their order until it closes.
        _showInline(errEl, data.conflict ? data.error : `${cardId}: ${data.error || 'Unknown error'}`);
        return;
    }


    // Update in place if card already in list (handles idempotent re-scans),
    // otherwise push a new entry.
    const entry = {
        card_id:          cardId,
        batch_number:     data.batch_number,
        id:               data.id,
    };
    const idx = _scannedCards.findIndex(c => c.card_id === cardId);
    if (idx >= 0 && _scannedCards[idx].id === entry.id) {
        // Re-scan of a card already in the list (same assignment) — keep its flag.
        entry.existing = _scannedCards[idx].existing;
    }
    if (idx >= 0) _scannedCards[idx] = entry;
    else          _scannedCards.push(entry);
    _renderScanList();
}

/** Wizard only: unassign a card that has not been submitted yet. Returns { ok, error }. */
async function _unassignCard(cardId) {
    try {
        const resp = await fetch(`/routing-cards/api/cards/${encodeURIComponent(cardId)}/unassign`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ source: 'Assign wizard' }),
        });
        if (resp.ok) return { ok: true };
        const data = await resp.json().catch(() => ({}));
        return { ok: false, error: data.error };
    } catch (e) {
        return { ok: false };
    }
}

async function removeScannedCard(cardId) {
    const errEl = document.getElementById('scan-error');
    _showInline(errEl, '');

    const card = _scannedCards.find(c => c.card_id === cardId);
    if (card && card.submitted) return;     // submitted cards can only be replaced
    if (card && card.existing) {
        // A card already on the order from an earlier, unfinished wizard session (not yet submitted).
        if (!await rcConfirm(`<p>Unassign card <b>${_esc(cardId)}</b> from order <b>${_esc(_confirmedOrder.order_number)}</b>?</p>` +
                             '<p>The card will return to the unassigned pool.</p>', 'Unassign')) {
            document.getElementById('scan-input').focus();
            return;
        }
    }

    const res = await _unassignCard(cardId);
    if (!res.ok) {
        _showInline(errEl, res.error || `Failed to remove "${cardId}" — please try again.`);
        return;
    }

    _scannedCards = _scannedCards.filter(c => c.card_id !== cardId);
    _renderScanList();
    document.getElementById('scan-input').focus();
}

function _renderScanList() {
    const empty  = document.getElementById('scan-list-empty');
    const table  = document.getElementById('scan-list-table');
    const tbody  = document.getElementById('scan-list-body');
    const badge  = document.getElementById('scan-count-badge');

    if (!empty || !table || !tbody) return;

    badge.textContent = _scannedCards.length;
    _renderCardCountNote();
    document.getElementById('complete-wrap')?.classList.toggle('hidden', !_allCardsAssigned());

    if (_scannedCards.length === 0) {
        empty.classList.remove('hidden');
        table.classList.add('hidden');
        return;
    }

    empty.classList.add('hidden');
    table.classList.remove('hidden');

    tbody.innerHTML = _scannedCards.map(c => `
        <tr class="hover:bg-gray-50">
            <td class="px-4 py-2 font-mono text-sm font-semibold text-gray-800">${_esc(c.card_id)}
                ${c.existing ? '<span class="ml-2 font-sans text-xs font-medium text-gray-500 bg-gray-100 px-2 py-0.5 rounded-full">already assigned</span>' : ''}
            </td>
            <td class="px-4 py-2 text-sm text-gray-700">${c.batch_number}</td>
            <td class="px-4 py-2 whitespace-nowrap">
                ${RC.can_write ? `<button onclick="replaceScannedCard('${_esc(c.card_id)}')"
                        class="text-xs text-blue-600 hover:text-blue-800 hover:underline transition mr-3"
                        title="Lost / damaged card: a new card takes over this batch and all its history">
                    Replace
                </button>` : ''}
                ${c.submitted ? '' : `<button onclick="removeScannedCard('${_esc(c.card_id)}')"
                        class="text-xs text-red-500 hover:text-red-700 hover:underline transition">
                    Remove
                </button>`}
            </td>
        </tr>
    `).join('');
}

// ============================================================================
// Shared utilities
// ============================================================================

/** "X of Y assigned" next to the list — the order needs exactly Y cards. */
function _renderCardCountNote() {
    const el = document.getElementById('card-count-note');
    if (!el) return;
    if (!_woBatchInfo || !_woBatchInfo.batches) { el.textContent = ''; return; }
    const total = _scannedCards.length;
    const y     = _woBatchInfo.batches;
    if (total >= y) {
        el.className   = 'text-sm font-semibold text-green-700';
        el.textContent = `${total} of ${y} assigned — complete`;
    } else {
        el.className   = 'text-sm font-semibold text-amber-700';
        el.textContent = `${total} of ${y} assigned — ${y - total} more needed`;
    }
}

// ---- Replace a lost / damaged card (shared by the wizard and the admin page) ----

/**
 * Prompt for the new card, then move the old card's assignment (batch, history, saved counts) onto it.
 * Returns the server result on success, else null. Same checks as a fresh assignment.
 */
async function _replaceCard(oldCardId, orderNumber, source = 'Admin page') {
    const raw = await rcPrompt(
        `<p>Replace card <b>${_esc(oldCardId)}</b> on order <b>${_esc(orderNumber)}</b>?</p>` +
        '<p>Use this only when the card is lost, stuck or damaged — not for scrapped batches. The new card takes over ' +
        'its batch number and all of its history; the old card is released from this order and can\'t be used on it again.</p>' +
        '<p class="font-semibold">Scan or type the new card:</p>', 'New card id', 'Replace');
    if (raw === null) return null;
    const newId = _extractCardId(raw);
    if (!newId) return null;
    try {
        const resp = await fetch(`/routing-cards/api/cards/${encodeURIComponent(oldCardId)}/replace`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ new_card_id: newId, order_number: orderNumber, source }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            await rcAlert(_esc(data.error || 'The card was not replaced.'), 'Could not replace card');
            return null;
        }
        return data;
    } catch (e) {
        await rcAlert('Network error — the card was not replaced. Please try again.', 'Could not replace card');
        return null;
    }
}

async function replaceScannedCard(oldCardId) {
    if (!_confirmedOrder) return;
    const data = await _replaceCard(oldCardId, _confirmedOrder.order_number, 'Assign wizard');
    if (data) {
        const idx = _scannedCards.findIndex(c => c.card_id === oldCardId);
        if (idx >= 0) {
            _scannedCards[idx] = { ..._scannedCards[idx], card_id: data.card_id, id: data.id,
                                   batch_number: data.batch_number };
        }
        _renderScanList();
    }
    document.getElementById('scan-input').focus();
}

async function replaceCard(oldCardId, orderNumber) {
    if (!RC.can_write) return;
    if (await _replaceCard(oldCardId, orderNumber)) location.reload();
}

function _extractCardId(raw) {
    try {
        const url   = new URL(raw);
        const match = url.pathname.match(/\/routing-cards\/c\/(.+)/);
        if (match) return match[1].trim();
    } catch (_) {}
    return raw;
}

function _showResult(el, type, message) {
    if (!el) return;
    el.classList.remove('hidden');
    if (type === 'success') {
        el.className = 'mt-3 text-sm font-medium text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-2';
    } else {
        el.className = 'mt-3 text-sm font-medium text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2';
    }
    el.textContent = message;
}

function _showInline(el, message) {
    if (!el) return;
    el.textContent = message;
    if (message) el.classList.remove('hidden');
    else         el.classList.add('hidden');
}

// ============================================================================
// Logs and Notifications card (index page)
// ============================================================================

const LOG_CATS   = ['errors', 'exceptions', 'logs'];
const LOG_STYLE  = {
    errors:     { badge: 'bg-red-100 text-red-800',       empty: 'No errors in the last 2 weeks.' },
    exceptions: { badge: 'bg-yellow-100 text-yellow-800', empty: 'No exceptions in the last 2 weeks.' },
    logs:       { badge: 'bg-green-100 text-green-800',   empty: 'No logs in the last 2 weeks.' },
};
const LOGS_OPEN_KEY = 'rc-logs-card-open';
let _logsLoaded = false;

function _initLogsCard() {
    if (!document.getElementById('logs-card')) return;
    switchLogsTab('logs');
    // The page reloads itself every 10 minutes — keep the card open across that.
    if (sessionStorage.getItem(LOGS_OPEN_KEY) === '1') toggleLogsCard();
}

function toggleLogsCard() {
    _togglePanel('logs-card-content', 'logs-card-arrow');
    const open = !document.getElementById('logs-card-content').classList.contains('hidden');
    sessionStorage.setItem(LOGS_OPEN_KEY, open ? '1' : '0');
    if (open && !_logsLoaded) refreshActivityLogs();
}

function switchLogsTab(tab) {
    ['logs', 'notifications'].forEach(t => {
        document.getElementById(`logs-tab-${t}`).classList.toggle('hidden', t !== tab);
        const btn = document.getElementById(`logs-tab-btn-${t}`);
        btn.classList.toggle('border-blue-500', t === tab);
        btn.classList.toggle('text-blue-600', t === tab);
        btn.classList.toggle('font-semibold', t === tab);
        btn.classList.toggle('border-transparent', t !== tab);
        btn.classList.toggle('text-gray-500', t !== tab);
    });
}

async function refreshActivityLogs() {
    LOG_CATS.forEach(c => {
        document.getElementById(`log-entries-${c}`).innerHTML = '<p class="text-sm text-gray-400 italic">Loading…</p>';
    });
    try {
        const resp = await fetch('/routing-cards/api/logs');
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        _logsLoaded = true;
        _setLogCounts(data.counts);
        LOG_CATS.forEach(c => _renderLogList(c, data[c] || []));
    } catch (e) {
        LOG_CATS.forEach(c => {
            document.getElementById(`log-entries-${c}`).innerHTML =
                `<p class="text-sm text-red-600">Could not load logs: ${_esc(e.message)}</p>`;
        });
    }
}

function _setLogCounts(counts) {
    LOG_CATS.forEach(c => {
        const n = (counts || {})[c] ?? 0;
        const bubble = document.getElementById(`log-bubble-${c}`);
        const badge  = document.getElementById(`log-count-${c}`);
        if (bubble) bubble.textContent = n;
        if (badge)  badge.textContent  = n;
    });
}

function _logContext(e) {
    const parts = [];
    if (e.order_number) parts.push(e.order_number);
    if (e.card_id) parts.push(`Card ${e.card_id}` + (e.batch_number ? ` (Batch ${e.batch_number})` : ''));
    if (e.op_name) parts.push(e.op_name);
    if (e.operator) parts.push(e.operator);
    return parts.join(' · ');
}

function _logTime(ts) {
    const d = new Date(ts);      // naive ISO → read as local (server and plant share a clock)
    if (isNaN(d)) return _esc(ts || '');
    return d.toLocaleDateString('en-US') + ' ' + d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

function _renderLogList(cat, rows) {
    const box = document.getElementById(`log-entries-${cat}`);
    if (!rows.length) {
        box.innerHTML = `<p class="text-sm text-gray-400 italic">${LOG_STYLE[cat].empty}</p>`;
        return;
    }
    box.innerHTML = rows.map(e => {
        const ctx = _logContext(e);
        const body = [
            e.summary ? `<div class="text-gray-800 mb-1">${_esc(e.summary)}</div>` : '',
            (e.details || []).map(d => `<div class="text-gray-600 whitespace-pre-wrap">${_esc(d)}</div>`).join(''),
            e.fix ? `<div class="mt-2"><span class="font-bold text-gray-800">What to do:</span> <span class="text-gray-700">${_esc(e.fix)}</span></div>` : '',
            e.traceback ? `<div class="mt-2 font-bold text-gray-800">Traceback</div><pre class="mt-1 p-2 bg-gray-900 text-gray-100 rounded overflow-x-auto whitespace-pre text-[11px]">${_esc(e.traceback)}</pre>` : '',
            `<div class="mt-2 text-gray-400">#${_esc(e.id)}${e.source ? ' · ' + _esc(e.source) : ''}</div>`,
        ].join('');
        return `
        <div class="border rounded-lg mb-3 overflow-hidden">
            <div class="flex items-center gap-3 px-4 py-2 bg-gray-50 border-b cursor-pointer" onclick="toggleActivityEntry(this)">
                <span class="text-xs text-gray-500 whitespace-nowrap">${_logTime(e.timestamp)}</span>
                <span class="${LOG_STYLE[cat].badge} text-xs font-bold px-2 py-0.5 rounded-full whitespace-nowrap">${_esc(e.title)}</span>
                <span class="text-xs text-gray-700 truncate min-w-0">${_esc(ctx)}${ctx && e.summary ? ' — ' : ''}<span class="text-gray-500">${_esc(e.summary || '')}</span></span>
                <svg class="w-4 h-4 text-gray-400 ml-auto shrink-0 transition-transform" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"/>
                </svg>
            </div>
            <div class="hidden px-4 py-3 bg-gray-50 font-mono text-xs">${body}</div>
        </div>`;
    }).join('');
}

function toggleActivityEntry(headerEl) {
    headerEl.nextElementSibling.classList.toggle('hidden');
    headerEl.querySelector('svg').classList.toggle('rotate-180');
}

async function clearActivityLogs(cat) {
    if (!RC.can_write) return;
    const label = { errors: 'errors', exceptions: 'exceptions', logs: 'logs' }[cat];
    if (!await rcConfirm(`<p>Clear all <b>${label}</b>?</p><p class="text-gray-500">This cannot be undone.</p>`, 'Clear All')) return;
    try {
        const resp = await fetch(`/routing-cards/api/logs/${cat}`, { method: 'DELETE' });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        _setLogCounts(data.counts);
        _renderLogList(cat, []);
    } catch (e) {
        rcAlert(`Could not clear: ${_esc(e.message)}`, 'Error');
    }
}

function addNotifyRecipient(type) {
    const input = document.getElementById(`notify-input-${type}`);
    const email = (input.value || '').trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
        return _notifyResult(type, 'Enter a valid email address.', false);
    }
    const chips = document.getElementById(`notify-chips-${type}`);
    if ([...chips.querySelectorAll('[data-email]')].some(c => c.dataset.email.toLowerCase() === email.toLowerCase())) {
        input.value = '';
        return;
    }
    const chip = document.createElement('span');
    chip.dataset.email = email;
    chip.className = 'inline-flex items-center gap-1 bg-blue-100 text-blue-800 text-xs font-semibold px-3 py-1 rounded-full';
    chip.innerHTML = `${_esc(email)}<button type="button" onclick="this.parentElement.remove()" class="ml-1 text-blue-500 hover:text-red-500 font-bold leading-none">×</button>`;
    chips.appendChild(chip);
    input.value = '';
    _notifyResult(type, 'Added — press Save to keep it.', true);
}

async function saveNotify(type) {
    if (!RC.can_write) return;
    const enabled    = document.getElementById(`notify-enabled-${type}`).checked;
    const recipients = [...document.querySelectorAll(`#notify-chips-${type} [data-email]`)].map(c => c.dataset.email);
    if (enabled && !recipients.length) return _notifyResult(type, 'Add at least one recipient before switching this email on.', false);
    try {
        const resp = await fetch(`/routing-cards/api/notifications/${type}`, {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled, recipients }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        _notifyResult(type, enabled ? 'Saved — emails are on.' : 'Saved — emails are off.', true);
    } catch (e) {
        _notifyResult(type, `Not saved: ${e.message}`, false);
    }
}

function _notifyResult(type, msg, ok) {
    const el = document.getElementById(`notify-result-${type}`);
    el.textContent = msg;
    el.className = `mt-2 text-sm ${ok ? 'text-green-700' : 'text-red-600'}`;
}

function _esc(str) {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

// ============================================================================
// Init
// ============================================================================

document.addEventListener('DOMContentLoaded', () => {
    _initScanInput();
    if (RC.operators) _renderOperators(RC.operators);
    if (document.getElementById('portal-status-badge')) _renderPortalStatus(!!RC.portal_enabled, RC.portal_tz_error);
    _paintSwitch('portal-welcome-toggle', 'portal-welcome-knob', !!RC.portal_welcome);
    _initLogsCard();
});
