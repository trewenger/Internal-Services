// ============================================================================
// Routing Portal — routing_portal.js
// Used by: templates/routing_cards/portal.html (no auth — operator-facing)
//
// Intuiflow is the ledger: every number shown here comes from /c/<card>/state, which
// reconstructs batch/op state from Intuiflow transactions. Polls only refresh the derived
// layer; a quantity field the operator is editing is never overwritten.
// ============================================================================

const PC = window.ROUTING_PORTAL_CONFIG || {};

let S            = null;    // latest state from the server
let selectedSeq  = null;    // op_seq in the resource dropdown
let formSeq      = null;    // op_seq the rendered form belongs to
let formPrint    = null;    // batch/op fingerprint when the form was rendered
let formPrefill  = null;    // prefilled quantity (to detect overwrites)
let closePending = false;   // a complete made the Close step due — ask once the success dialog is closed
let closeAfterUpstreamScrap = false;   // ...and it was due because of a whole-batch scrap before the final resource
let busy         = false;
let pollTimer    = null;
let terminal     = false;   // closed / unassigned — stop polling
let refreshPromise = null;  // post-submit refresh in flight (OK on the success modal waits on it)
let submitLabel  = 'Submit'; // submit button text for the current form

// ============================================================================
// Loading + polling
// ============================================================================

async function _fetchState(isPoll) {
    try {
        // The first successful load always persists (refreshes the cached WO fields used by submit)
        const resp = await fetch(PC.state_url + (isPoll && S ? '?poll=1' : ''), { cache: 'no-store' });
        const data = await resp.json();
        if (data && 'next_refresh_in' in data) nextRefreshIn = data.next_refresh_in;
        return data;
    } catch (e) {
        return { status: 'unavailable' };
    }
}

async function loadState(isPoll = false) {
    const data = await _fetchState(isPoll);
    _applyState(data, isPoll);
    return data;
}

/** The portal was switched off (Portal Settings) — stop and send the operator back to scanning. */
function _isDisabled(data) {
    if (!data || data.status !== 'disabled') return false;
    _setFormEnabled(false);
    _terminal('Portal turned off', 'The routing portal was turned off. Nothing was recorded — scan the card again to open the work order in Intuiflow.');
    return true;
}

function _applyState(data, isPoll) {
    if (_isDisabled(data)) return;
    if (data.status === 'intuiflow_only') {
        // Already being run in Intuiflow before the portal saw it — it finishes there.
        terminal = true;
        _setFormEnabled(false);
        _showMessage('This order is run in Intuiflow',
            'It was already in progress in Intuiflow before the portal was used, so it finishes there. Opening it in Intuiflow…');
        if (data.redirect_url) setTimeout(() => window.location.replace(data.redirect_url), 1500);
        return;
    }
    if (data.status === 'unavailable') {
        if (!S) _showMessage('Intuiflow could not be reached', 'Retrying automatically…');
        else    _banner('amber', 'Intuiflow could not be reached — numbers may be out of date. Retrying…');
        return;
    }
    if (data.status === 'unknown') {
        return _terminal('Unknown card', `Card ${_esc(PC.card_id)} is not registered.`);
    }
    if (data.status === 'unassigned') {
        return _terminal('Card not assigned',
            'This card is not assigned to a work order (the order may have been completed). Return it to staging.');
    }
    if (data.status === 'missing_batch_data') {
        return _terminal('Batch data missing',
            'This order is missing batch size / number of batches in Intuiflow. Contact IT to set it.');
    }
    if (data.status === 'closed') {
        if (!S) {
            return _terminal('Work order closed',
                `Order ${_esc(data.order_number)} is closed in the scheduler. If you did not expect this, contact Scheduling staff. Return this card.`);
        }
        terminal = true;
        _setFormEnabled(false);
        return _banner('red', 'This work order was closed in the scheduler. Nothing more can be recorded — contact Scheduling staff.');
    }

    const first = !S;
    S = data;
    if (first || !isPoll) {
        _hideBanner();
        renderAll();
        // Welcome pop-up: once per scan (page load), only when the order really opens in the portal.
        if (first && data.welcome_popup) document.getElementById('welcome-modal').classList.remove('hidden');
    } else {
        applyPoll();
    }
}

function closeWelcome() {
    document.getElementById('welcome-modal').classList.add('hidden');
}

/**
 * Polls follow the server's shared refresh: every state response says how long until the next one
 * (`next_refresh_in`), and the page asks again 1–3 s after it, so every kiosk updates together (the small
 * random spread keeps 50 kiosks from arriving in the same instant). Without that hint (no refresh job
 * running) it falls back to a plain poll every poll_seconds.
 */
let nextRefreshIn = null;

function _scheduleNextPoll() {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = null;
    if (terminal) return;
    const base = PC.poll_seconds || 30;
    let wait = base;
    if (typeof nextRefreshIn === 'number') wait = Math.min(base + 5, Math.max(2, nextRefreshIn + 1 + Math.random() * 2));
    pollTimer = setTimeout(async () => {
        if (!terminal && !busy) await loadState(true);
        _scheduleNextPoll();
    }, wait * 1000);
}

function startPolling() {
    _scheduleNextPoll();
    window.addEventListener('focus', () => { if (!terminal && !busy && S) loadState(true); });
}

/** Poll result: refresh the derived layer only; banner if the viewed batch/op moved underneath. */
function applyPoll() {
    _renderHeader();
    _renderOrderRouting();
    _renderOrderEntries();
    _renderRouting();
    _renderEntries();
    if (selectedSeq === null) return;
    const op = _op(selectedSeq);
    if (!op) return;
    _renderDerived(op);
    _renderUndo(op);
    if (formSeq === selectedSeq && formPrint !== null && op.fingerprint !== formPrint) {
        _banner('amber', 'This batch was updated elsewhere — reload to see the current state.', true);
    }
}

// ============================================================================
// Rendering
// ============================================================================

function renderAll() {
    document.getElementById('portal-message').classList.add('hidden');
    document.getElementById('portal-main').classList.remove('hidden');
    _renderHeader();
    _renderOrderRouting();
    _renderOrderEntries();
    _renderRouting();
    _renderEntries();
    _renderSelect();
    const link = S.intuiflow_link
        ? `<a href="${_esc(S.intuiflow_link)}" target="_blank" rel="noopener" class="text-blue-600 hover:underline">View order in Intuiflow</a> (reference only — do not transact there)`
        : '';
    document.getElementById('footer-link').innerHTML = link;

    // Keep the operator's pick across a full reload when it is still valid
    if (selectedSeq === null || !_op(selectedSeq) || _op(selectedSeq).excluded) {
        selectedSeq = S.current_op_seq;
    }
    // Whole batch scrapped: the card stays on the resource that scrapped it (Undo Completion is there if it
    // was a mistake). No other resource can be picked — the server refuses them too. Undo unlocks it.
    const scrappedDead = S.current_reason === 'dead';
    if (scrappedDead) selectedSeq = S.current_op_seq;
    const sel = document.getElementById('resource-select');
    sel.disabled = scrappedDead;
    sel.value = selectedSeq === null ? '' : String(selectedSeq);
    _renderSelectNote();
    renderOp();
}

function _renderHeader() {
    const h = S.header;
    document.getElementById('h-order').textContent = h.order_number;
    document.getElementById('h-batch').textContent = h.batch_number;
    document.getElementById('h-card').textContent  = h.card_id;
    document.getElementById('h-part').textContent  = h.part_number + (h.revision ? ` rev ${h.revision}` : '');
    document.getElementById('h-desc').textContent  = h.part_description || '';

    const cells = [
        ['Order Quantity',              _num(h.order_quantity)],
        ['Total Scrap',                 _num(h.order_scrap)],
        ['Total Batches',               _num(h.order_batches)],
        ['Standard Batch Size',         _num(h.batch_size)],
        ['Order Due Date',              _date(h.promise_date)],
    ];
    // Each cell stretches to the row height and pins its value to the bottom, so values line up even
    // when a label (e.g. "Standard Batch Size") wraps to two lines.
    document.getElementById('h-grid').innerHTML = cells.map(([k, v]) => `
        <div class="flex flex-col justify-between">
            <span class="text-gray-500 block text-xs uppercase tracking-wider mb-0.5">${_esc(k)}</span>
            <span class="font-semibold text-gray-800">${_esc(v)}</span>
        </div>`).join('');
    // Free text that can run long: its own full-width row, hidden when Intuiflow has none.
    const raw = String(h.raw_material_type || '').trim();
    document.getElementById('h-raw-text').textContent = raw;
    document.getElementById('h-raw').classList.toggle('hidden', !raw);

    const est = Number(h.order_batches) || 0;
    const cardsEl = document.getElementById('h-cards-warning');
    const short = est && h.active_cards < est;
    cardsEl.textContent = short
        ? `Only ${h.active_cards} of ${est} cards are assigned to this order — ${est - h.active_cards} batch(es) have no card. Let Scheduling know.`
        : '';
    cardsEl.classList.toggle('hidden', !short);

    const b = S.batch_summary || {};
    document.getElementById('b-current').textContent = _num(b.current_qty);
    const scrapEl = document.getElementById('b-scrap');
    scrapEl.textContent = _num(b.scrap);
    scrapEl.className = `font-semibold ${Number(b.scrap) > 0 ? 'text-red-700' : 'text-gray-800'}`;
}

const PHASE_LABEL = {
    not_started: ['Not started', 'bg-gray-100 text-gray-600'],
    started:     ['Started',     'bg-blue-100 text-blue-800'],
    in_progress: ['In progress', 'bg-amber-100 text-amber-800'],
    completed:   ['Completed',   'bg-green-100 text-green-800'],
};

function _phaseBadge(op) {
    if (op.excluded) return '<span class="bg-gray-100 text-gray-500 text-xs font-bold px-2 py-0.5 rounded-full">Transacted in Intuiflow</span>';
    if (op.batch.dead) return '<span class="bg-red-100 text-red-800 text-xs font-bold px-2 py-0.5 rounded-full">Scrapped</span>';
    const [label, cls] = PHASE_LABEL[op.batch.phase] || ['—', 'bg-gray-100 text-gray-600'];
    return `<span class="${cls} text-xs font-bold px-2 py-0.5 rounded-full">${label}</span>`;
}

function _renderRouting() {
    const th = 'px-2 py-2 text-xs font-medium text-gray-500 uppercase tracking-wider';
    // This batch's numbers at each op; blank until the batch has been started there.
    const qty = (op, v) => (op.excluded || op.batch.phase === 'not_started') ? '—' : _num(v);
    // in progress: the portal-only partials so far (not yet in Intuiflow)
    const done = op => op.batch.phase === 'in_progress'
        ? `${_num(op.batch.partial_qty)} <span class="text-xs font-normal text-amber-700">so far</span>` : qty(op, op.batch.completed);
    document.getElementById('routing-list').innerHTML = `
        <table class="w-full text-sm">
            <thead class="border-b">
                <tr>
                    <th class="${th} text-left w-8">#</th>
                    <th class="${th} text-left">Resource</th>
                    <th class="${th} text-left">Status</th>
                    <th class="${th} text-right">Qty Completed</th>
                    <th class="${th} text-right">Qty Scrapped</th>
                </tr>
            </thead>
            <tbody class="divide-y divide-gray-100">
                ${S.ops.map((op, i) => `
                <tr class="${op.excluded ? 'text-gray-400' : 'text-gray-800'}">
                    <td class="px-2 py-2 text-gray-400">${i + 1}.</td>
                    <td class="px-2 py-2">${_esc(op.name)}</td>
                    <td class="px-2 py-2">
                        <span class="flex flex-wrap items-center gap-2">
                            ${_phaseBadge(op)}
                            ${op.integrity.flagged ? '<span class="text-xs text-amber-700" title="Totals are accurate, but batch tracking may be incomplete">Not tracked</span>' : ''}
                            ${op.order.closed ? '<span class="text-xs text-gray-500">Op closed</span>' : ''}
                        </span>
                    </td>
                    <td class="px-2 py-2 text-right font-semibold">${done(op)}</td>
                    <td class="px-2 py-2 text-right font-semibold ${!op.excluded && Number(op.batch.scrap) > 0 ? 'text-red-700' : ''}">${qty(op, op.batch.scrap)}</td>
                </tr>`).join('')}
            </tbody>
        </table>`;
}

const ORDER_STATUS = {
    excluded:    ['Transacted in Intuiflow', 'bg-gray-100 text-gray-500'],
    done:        ['Completed',   'bg-green-100 text-green-800'],
    in_progress: ['In progress', 'bg-amber-100 text-amber-800'],
    not_started: ['Not started', 'bg-gray-100 text-gray-600'],
};

/** Order-wide totals per resource (every card, plus entries made directly in Intuiflow). */
function _renderOrderRouting() {
    const th = 'px-2 py-2 text-xs font-medium text-gray-500 uppercase tracking-wider';
    const status = op => {
        const key = op.excluded ? 'excluded'
            : op.order.closed ? 'done'
            : (Number(op.order.started) > 0 || Number(op.order.completed) > 0) ? 'in_progress' : 'not_started';
        const [label, cls] = ORDER_STATUS[key];
        return `<span class="${cls} text-xs font-bold px-2 py-0.5 rounded-full">${label}</span>`;
    };
    const batches = op => {
        if (op.excluded) return '—';
        const live = op.order.live_batches;
        return live === null || live === undefined ? _num(op.order.batches_completed)
            : `${_num(op.order.batches_completed)} / ${_num(live)}`;
    };
    document.getElementById('order-routing-list').innerHTML = `
        <table class="w-full text-sm">
            <thead class="border-b">
                <tr>
                    <th class="${th} text-left w-8">#</th>
                    <th class="${th} text-left">Resource</th>
                    <th class="${th} text-left">Status</th>
                    <th class="${th} text-right">Total Qty Completed</th>
                    <th class="${th} text-right">Total Qty Scrapped</th>
                    <th class="${th} text-right">Total Batches Completed</th>
                </tr>
            </thead>
            <tbody class="divide-y divide-gray-100">
                ${S.ops.map((op, i) => `
                <tr class="${op.excluded ? 'text-gray-400' : 'text-gray-800'}">
                    <td class="px-2 py-2 text-gray-400">${i + 1}.</td>
                    <td class="px-2 py-2">${_esc(op.name)}</td>
                    <td class="px-2 py-2">${status(op)}</td>
                    <td class="px-2 py-2 text-right font-semibold">${_num(op.order.completed)}</td>
                    <td class="px-2 py-2 text-right font-semibold ${!op.excluded && Number(op.order.scrap) > 0 ? 'text-red-700' : ''}">${op.excluded ? '—' : _num(op.order.scrap)}</td>
                    <td class="px-2 py-2 text-right font-semibold">${batches(op)}</td>
                </tr>`).join('')}
            </tbody>
        </table>`;
}

function _renderSelect() {
    const sel = document.getElementById('resource-select');
    sel.innerHTML = '<option value="">— Select the resource you are at —</option>' +
        S.ops.map(op => `<option value="${op.op_seq}" ${op.excluded ? 'disabled' : ''}>
            ${_esc(op.name)}${op.excluded ? ' (transacted in Intuiflow)' : ''}</option>`).join('');
}

const NEW_NAME = '__new__';
let pendingName = null;     // name saved by the last submit — preselected after the refresh

/** Operators linked to this resource; an operator with no resources listed applies to every one. */
function _namesForOp(op) {
    const res = (op ? op.name : '').toLowerCase();
    return (S.operators || [])
        .filter(o => !o.resources.length || o.resources.some(r => r.toLowerCase() === res))
        .map(o => o.name);
}

/**
 * Standard dropdown of the operators linked to the selected resource, plus "My name isn't listed",
 * which reveals a text box. A typed name is title-cased, saved and linked to this resource once
 * the entry is accepted. With no names for this resource, only the text box is shown.
 */
function _renderNames(op) {
    const wrap    = document.getElementById('op-name-wrap');
    const prevSel = (document.getElementById('op-name') || {}).value || '';
    const prevNew = (document.getElementById('op-name-new') || {}).value || '';
    const names   = _namesForOp(op);
    const cls     = 'w-full border border-gray-300 rounded-lg p-3 text-lg bg-white focus:outline-none focus:ring-2 focus:ring-blue-400';
    wrap.innerHTML = `
        <select id="op-name" class="${cls} ${names.length ? '' : 'hidden'}">
            <option value="">— Select your name —</option>
            ${names.map(n => `<option value="${_esc(n)}">${_esc(n)}</option>`).join('')}
            <option value="${NEW_NAME}">+ My name isn't listed — add it</option>
        </select>
        <input id="op-name-new" type="text" autocomplete="off" maxlength="60"
               placeholder="Type your full name: 'John Doe'" class="${cls} mt-2 hidden">
        <p id="op-name-new-hint" class="hidden text-xs text-gray-500 mt-1">First and last name. It will be added to the list for this resource after you submit.</p>`;

    const sel = document.getElementById('op-name');
    const inp = document.getElementById('op-name-new');
    const match = v => names.find(n => n.toLowerCase() === String(v || '').toLowerCase());
    if (pendingName && match(pendingName)) {            // just added → select it
        sel.value = match(pendingName);
    } else if (!names.length) {
        sel.value = NEW_NAME;
        inp.value = prevNew;
    } else if (prevSel === NEW_NAME) {
        sel.value = NEW_NAME;
        inp.value = prevNew;
    } else {
        sel.value = match(prevSel) || '';
    }
    pendingName = null;

    const sync = () => {
        const isNew = sel.value === NEW_NAME;
        inp.classList.toggle('hidden', !isNew);
        inp.classList.toggle('mt-2', names.length > 0);
        document.getElementById('op-name-new-hint').classList.toggle('hidden', !isNew);
        _updateNoteBudget();
    };
    sel.addEventListener('change', () => { sync(); if (sel.value === NEW_NAME) inp.focus(); });
    inp.addEventListener('input', () => {
        if (inp.value.includes('|')) inp.value = inp.value.replace(/\|/g, '');
        _updateNoteBudget();
    });
    inp.addEventListener('blur', () => { inp.value = _titleName(inp.value); _updateNoteBudget(); });
    sync();
}

/** "jOHN  o'brien-smith" → "John O'Brien-Smith" (mirrors portal.normalize_person_name). */
function _titleName(v) {
    return _cleanName(v).split(/\s+/).filter(Boolean).join(' ').toLowerCase()
        .replace(/(^|[\s\-'])(\p{L})/gu, (m, a, b) => a + b.toUpperCase());
}

const _NAME_WORD = "\\p{L}[\\p{L}.'\\-]*";
const _FULL_NAME_RE = new RegExp(`^${_NAME_WORD}(?:\\s+${_NAME_WORD})+$`, 'u');

/**
 * { name, isNew, error } for the operator's current choice. A typed name is title-cased; one that
 * is already in this resource's list is rejected (select it instead); one listed for another
 * resource is used as stored and gets linked to this resource.
 */
function _currentName() {
    const sel = document.getElementById('op-name');
    if (!sel) return { name: '', isNew: false, error: 'Enter your name.' };
    if (sel.value !== NEW_NAME) {
        const name = _cleanName(sel.value);
        return { name, isNew: false, error: name ? '' : 'Select your name.' };
    }
    const typed = _titleName(document.getElementById('op-name-new').value);
    if (!typed) return { name: '', isNew: true, error: 'Type your first and last name.' };
    if (!_FULL_NAME_RE.test(typed)) {
        return { name: typed, isNew: true, error: "Enter your first and last name, e.g. 'John Doe'." };
    }
    const here = _namesForOp(_op(formSeq)).find(n => n.toLowerCase() === typed.toLowerCase());
    if (here) return { name: here, isNew: true, error: `${here} is already in the list — select it from the dropdown.` };
    const known = (S.operators || []).find(o => o.name.toLowerCase() === typed.toLowerCase());
    return { name: known ? known.name : typed, isNew: true, error: '' };
}

function _renderSelectNote() {
    const el = document.getElementById('select-note');
    let msg = '', cls = '';
    if (selectedSeq === null && S.current_reason === 'integrity') {
        msg = 'Batch tracking is incomplete for the next resource (entries were made outside this portal), so it was not auto-selected. Pick the resource you are at. Totals are still accurate.';
        cls = 'bg-amber-50 border border-amber-200 text-amber-800';
    } else if (S.current_reason === 'dead' && selectedSeq === S.current_op_seq) {
        msg = 'This batch was entirely scrapped at this resource — nothing moved forward, so no other resource can be selected. Return the card.';
        cls = 'bg-red-50 border border-red-200 text-red-800';
    } else if (S.current_reason === 'done' && selectedSeq === S.current_op_seq) {
        msg = 'This batch has completed every operation.';
        cls = 'bg-green-50 border border-green-200 text-green-800';
    }
    el.className = `mt-2 text-sm rounded-lg px-3 py-2 ${cls}`;
    el.textContent = msg;
    el.classList.toggle('hidden', !msg);
}

/**
 * Order progress at this resource: batches accounted for (completed or scrapped) out of the live batches
 * reaching it; parts completed against the expected quantity alongside. Blue while in progress, red with a
 * "last batch" label when this batch is the final one here, green once every batch is done.
 */
function _renderProgress(op) {
    const wrap = document.getElementById('op-progress');
    const o    = op && !op.excluded ? op.order : null;
    if (!o) { wrap.classList.add('hidden'); return; }
    wrap.classList.remove('hidden');
    const live = o.live_batches;
    const done = Number(o.batches_completed) || 0;
    const byBatch = live !== null && live !== undefined && Number(live) > 0;
    const pct = byBatch ? done / Number(live)
        : (Number(o.expected_qty) > 0 ? Number(o.completed) / Number(o.expected_qty) : 0);
    const last = !!op.batch.would_be_last;
    const full = byBatch ? done >= Number(live) : pct >= 1;

    const label = document.getElementById('op-progress-label');
    const bar   = document.getElementById('op-progress-bar');
    const where = _esc(op.name);
    if (last) {
        label.innerHTML = `Last batch at ${where}` + (byBatch ? ` — ${done} of ${_num(live)} batches done` : '');
    } else if (full) {
        label.innerHTML = `<span class="text-green-700">Every batch is done at ${where}</span>`;
    } else {
        label.innerHTML = byBatch ? `${done} of ${_num(live)} batches done at ${where}` : `Progress at ${where}`;
    }
    label.className = `font-semibold ${last ? 'text-red-700' : 'text-gray-700'}`;
    document.getElementById('op-progress-qty').textContent = `${_num(o.completed)} / ${_num(o.expected_qty)} parts`;
    document.getElementById('op-progress-qty').className = last ? 'text-red-700 font-semibold' : 'text-gray-500';
    bar.style.width = `${Math.max(0, Math.min(1, pct)) * 100}%`;
    bar.className = `h-full rounded-full transition-all duration-500 ${last ? 'bg-red-500' : full ? 'bg-green-500' : 'bg-blue-500'}`;
}

function _renderDerived(op) {
    _renderProgress(op);
    // completed / total at this resource: parts against order qty minus scrap so far (earlier + here);
    // batches finished here (incl. scrapped) against the live batches reaching it (Y minus whole batches scrapped upstream)
    document.getElementById('d-remaining').textContent = `${_num(op.order.completed)} / ${_num(op.order.expected_qty)}`;
    document.getElementById('d-batches').textContent   = op.order.live_batches === null || op.order.live_batches === undefined
        ? _num(op.order.batches_completed) : `${_num(op.order.batches_completed)} / ${_num(op.order.live_batches)}`;
    document.getElementById('d-deliver').textContent   = op.deliver_to || '—';

    const warn = [];
    if (op.integrity.flagged) {
        warn.push(['amber', 'Totals are accurate, but batch tracking for this operation may be incomplete — contact Scheduling.']);
    }
    if (op.integrity.batch_mismatch) {
        warn.push(['amber', 'Some entries for this card carry a different batch number. The card ID was used — contact Scheduling if this looks wrong.']);
    }
    if (op.order.last_batch_marked && op.batch.phase !== 'completed') {
        warn.push(['red', 'Intuiflow shows this operation already closed (last batch recorded). Intuiflow may reject new entries — contact Scheduling.']);
    }
    document.getElementById('op-warnings').innerHTML = warn.map(([c, m]) => `
        <div class="bg-${c}-50 border border-${c}-200 text-${c}-800 rounded-lg px-3 py-2 text-sm">${_esc(m)}</div>`).join('');
}

/** (Re)build the form for the selected op. Only called on load, selection change, or reload. */
function renderOp() {
    const panel = document.getElementById('op-panel');
    const area  = document.getElementById('form-area');
    const common = document.getElementById('entry-common');
    _clearSubmitError();

    const op = selectedSeq === null ? null : _op(selectedSeq);
    if (!op) {
        panel.classList.add('hidden');
        _renderUndo(null);
        formSeq = formPrint = null;
        return;
    }
    panel.classList.remove('hidden');
    _renderDerived(op);
    _renderUndo(op);
    _renderNames(op);
    formSeq   = op.op_seq;
    formPrint = op.fingerprint;

    const b = op.batch;
    const isComp = op.is_completion;
    // Start / complete steps: the order totals live in the Routing dropdowns, so the summary boxes are
    // hidden; the complete form shows its own Started / Completed so far / Deliver to boxes.
    document.getElementById('op-stats').classList.toggle('hidden', b.phase !== 'completed');
    let html = '';
    let entry = true;
    submitLabel = 'Submit';

    if (b.phase === 'completed') {
        entry = false;
        html = `
            <div class="bg-green-50 border border-green-200 rounded-lg p-4 text-sm">
                <p class="font-semibold text-green-800 mb-2">This batch has already been completed.</p>
                <p class="text-gray-700">Completed: <span class="font-bold">${_num(b.completed)}</span>
                   <span class="mx-2 text-gray-300">|</span> Scrapped: <span class="font-bold">${_num(b.scrap)}</span></p>
                ${b.dead ? '<p class="mt-2 text-red-700 font-semibold">The entire batch was scrapped here. Return the card and remove the scrapped parts from the work-order flow.</p>' : ''}
            </div>
            ${(isComp || b.dead) && S.close && S.close.ready ? `
            <div class="mt-4 bg-blue-50 border border-blue-200 rounded-lg p-4 text-sm">
                <p class="font-semibold text-blue-900">Every batch is accounted for at ${isComp ? _esc(op.name) : 'the final resource'}, but the work order is still open.</p>
                <button type="button" onclick="closeOrder()"
                        class="mt-3 bg-blue-500 hover:bg-blue-700 text-white font-bold py-2 px-4 rounded transition">Close work order</button>
            </div>` : ''}`;
    } else if (b.phase === 'started' || b.phase === 'in_progress') {
        const remaining = Number(b.remaining_qty);
        formPrefill = remaining;
        html = `
            ${op.receives_here && b.pending_receive_qty > 0 ? _missingReceiveHtml(b.pending_receive_qty, op) : ''}
            <div class="grid grid-cols-3 gap-3 text-sm mb-4">
                <div class="bg-gray-50 rounded-lg p-3"><span class="text-gray-500 block text-xs uppercase tracking-wider">Started</span><span class="text-xl font-bold">${_num(b.open_start_qty)}</span></div>
                <div class="bg-gray-50 rounded-lg p-3"><span class="text-gray-500 block text-xs uppercase tracking-wider">Completed so far</span><span class="text-xl font-bold">${_num(b.partial_qty)}</span></div>
                <div class="bg-gray-50 rounded-lg p-3"><span class="text-gray-500 block text-xs uppercase tracking-wider">Deliver to</span><span class="text-xl font-bold">${_esc(op.deliver_to || '—')}</span></div>
            </div>
            ${b.partials.length ? _partialsHtml(b.partials) : ''}
            <label for="qty-input" class="block text-sm font-semibold text-gray-700 mb-1">${b.partials.length ? 'Completed now' : 'Good Quantity'}</label>
            <div class="flex items-center gap-3">
                <input id="qty-input" type="number" min="0" max="${remaining}" step="1" inputmode="numeric" value="${remaining}"
                       class="w-40 border-2 border-blue-300 rounded-lg p-3 text-2xl font-bold focus:outline-none focus:ring-2 focus:ring-blue-400">
                <span class="text-sm text-gray-600">of <span class="font-bold">${_num(remaining)}</span> still open</span>
            </div>
            <p id="qty-warning" class="hidden mt-2 text-sm font-semibold text-red-600"></p>
            <div id="in-progress-wrap" class="hidden mt-4 space-y-3">
                <label class="flex items-start gap-3 text-sm">
                    <input id="in-progress-cb" type="checkbox" class="mt-1 w-5 h-5">
                    <span><span class="font-semibold">Batch still in progress</span> — save this count and keep the batch open (e.g. shift change). Nothing is sent to Intuiflow until the batch is finished.</span>
                </label>
            </div>
            ${_batchCountHtml(op)}`;
    } else {
        // not_started → one start at the full received quantity (fixed)
        const qty = Number(b.batch_qty);
        formPrefill = qty;
        submitLabel = `Start batch of ${_num(qty)}`;
        const from = op.predecessor_seq !== null && op.predecessor_seq !== undefined
            ? `completed at ${_esc(_op(op.predecessor_seq).name)}` : 'batch quantity for this order';
        html = `
            ${op.upstream_incomplete ? `<p class="mb-3 text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">Heads up — ${_esc(_op(op.predecessor_seq).name)} shows this batch as not yet complete.</p>` : ''}
            <div class="bg-gray-50 rounded-lg p-4">
                <p class="text-xs text-gray-500 uppercase tracking-wider">Start quantity</p>
                <p class="text-3xl font-bold text-gray-800">${_num(qty)}</p>
                <p class="text-sm text-gray-600">The whole batch (${from}).</p>
            </div>
            <button type="button" id="over-toggle" onclick="toggleOverReceipt()" class="mt-3 text-sm text-blue-600 hover:underline">I have more parts than this</button>
            <div id="over-wrap" class="hidden mt-2 bg-amber-50 border border-amber-200 rounded-lg p-3 text-sm">
                <label for="over-input" class="block font-semibold text-amber-900 mb-1">Actual number of parts</label>
                <input id="over-input" type="number" min="${qty + 1}" step="1" inputmode="numeric" oninput="_syncStartLabel()"
                       class="w-40 border-2 border-amber-300 rounded-lg p-2 text-xl font-bold focus:outline-none focus:ring-2 focus:ring-amber-400">
                <p class="mt-2 text-amber-800">More parts than were completed into this resource usually means a miscount upstream or the wrong card. It will be logged for Scheduling to review.</p>
            </div>
            <p class="mt-3 text-xs text-gray-500">Fewer parts than this? Start the full batch anyway — the missing parts become scrap at this resource when you complete it.</p>
            ${!op.receives_here ? ''
              : _reasonHtml(isComp ? 'Starting at the final resource also records the Receive into stock.'
                                   : `Starting at ${op.name} also records the Receive into its buffer.`, op)}`;
    }

    area.innerHTML = html;
    common.classList.toggle('hidden', !entry);
    _setBusy(busy);         // refresh the submit label for this form
    _wireForm(op);
    _updateNoteBudget();
}

/** Where this batch stands among the order's batches here. Last batch is decided by the server at submit. */
function _batchCountHtml(op) {
    if (!op.batch.would_be_last) return '';
    return `<p class="mt-3 text-xs text-gray-500">This is the last batch at ${_esc(op.name)} — every other batch here is completed or scrapped. It is recorded as the last batch automatically.</p>`;
}

function _partialsHtml(rows) {
    return `
        <div class="mb-4 border border-amber-200 bg-amber-50 rounded-lg p-3 text-sm">
            <p class="font-semibold text-amber-900 mb-1">Saved so far (not yet in Intuiflow)</p>
            <ul class="space-y-0.5 text-amber-900">
                ${rows.map(p => `<li><span class="font-bold">${_num(p.qty)}</span> — ${_esc(p.name)} · ${_esc(_utcDateTime(p.at))}${p.note ? ` · <span class="text-amber-700">${_esc(p.note)}</span>` : ''}</li>`).join('')}
            </ul>
            <button type="button" onclick="undoPartial()" class="mt-2 text-xs font-semibold text-red-700 hover:underline">Undo last saved count</button>
        </div>`;
}

function toggleOverReceipt() {
    const wrap = document.getElementById('over-wrap');
    const open = wrap.classList.contains('hidden');
    wrap.classList.toggle('hidden', !open);
    document.getElementById('over-toggle').textContent = open ? 'Cancel — start the normal quantity' : 'I have more parts than this';
    if (!open) document.getElementById('over-input').value = '';
    else document.getElementById('over-input').focus();
    _syncStartLabel();
}

/** Start button text: the batch quantity, or the larger over-receipt count once one is entered. */
function _syncStartLabel() {
    const wrap  = document.getElementById('over-wrap');
    const over  = parseFloat((document.getElementById('over-input') || {}).value);
    const useOver = wrap && !wrap.classList.contains('hidden') && !isNaN(over) && over > Number(formPrefill);
    submitLabel = `Start batch of ${_num(useOver ? over : formPrefill)}`;
    if (!busy) _setBusy(false);
}

/** Intro line + the late-reason picker for the receive at this op (shown only once its buffer date has passed). */
function _reasonHtml(intro, op) {
    const late = _isLate(op);
    const buf  = op.buffer_date ? _dateTime(op.buffer_date) + ' PT' : 'unknown';
    return `
        ${intro ? `<p class="mt-3 text-sm text-gray-600">${_esc(intro)}</p>` : ''}
        <div id="reason-wrap" class="${late ? '' : 'hidden'} mt-3">
            <p class="text-sm text-red-700 font-semibold mb-1">This receive at ${_esc(op.name)} is late (buffer receive date ${_esc(buf)}). Select a reason.</p>
            <select id="reason-select" class="w-full border border-gray-300 rounded-lg p-3 focus:outline-none focus:ring-2 focus:ring-blue-400">
                <option value="">— Late reason —</option>
                ${(S.reason_codes || []).map(r => `<option value="${_esc(r)}">${_esc(r)}</option>`).join('')}
            </select>
        </div>`;
}

function _missingReceiveHtml(qty, op) {
    return `
        <div class="mb-4 bg-red-50 border border-red-200 rounded-lg p-4 text-sm">
            <p class="font-semibold text-red-800">The Receive for ${_num(qty)} part(s) was not recorded.</p>
            <p class="text-red-700 mt-1">The start at ${_esc(op.name)} landed but its Receive did not. Record it before completing.</p>
            ${_reasonHtml('', op)}
            <button type="button" onclick="submitReceive(${qty})"
                    class="mt-3 bg-red-500 hover:bg-red-700 text-white font-bold py-2 px-4 rounded transition">
                Record missing Receive
            </button>
        </div>`;
}

function _wireForm(op) {
    const qty = document.getElementById('qty-input');
    if (qty && (op.batch.phase === 'started' || op.batch.phase === 'in_progress')) {
        const ip = document.getElementById('in-progress-cb');
        qty.addEventListener('input', () => _syncCompleteForm(op));
        ip.addEventListener('change', () => _syncCompleteForm(op));
        _syncCompleteForm(op);
    }
}

/** "Batch still in progress" is shown only while this count leaves parts open (less than what is still open). */
function _syncCompleteForm(op) {
    const qty = parseFloat(document.getElementById('qty-input').value);
    const ip  = document.getElementById('in-progress-cb');
    const leavesOpen = !isNaN(qty) && qty < Number(op.batch.remaining_qty);
    if (!leavesOpen && ip.checked) ip.checked = false;
    ip.disabled = !leavesOpen;
    document.getElementById('in-progress-wrap').classList.toggle('hidden', !leavesOpen);
    _updateScrapWarning(op);
}

function _updateScrapWarning(op) {
    const el  = document.getElementById('qty-warning');
    const qty = parseFloat(document.getElementById('qty-input').value);
    const ip  = document.getElementById('in-progress-cb');
    const b   = op.batch;
    let msg = '';
    if (!isNaN(qty) && qty > Number(b.remaining_qty)) {
        msg = `Only ${_num(b.remaining_qty)} part(s) are still open — you can't complete more than were started.`;
    } else if (!isNaN(qty) && !(ip && ip.checked)) {
        const total = Number(b.partial_qty) + qty;
        const scrap = Number(b.open_start_qty) - total;
        if (total === 0) {
            msg = `Completing 0 — the entire batch of ${_num(b.open_start_qty)} will be scrapped at this operation.`;
        } else if (scrap > 0) {
            msg = `${_num(scrap)} part(s) of the ${_num(b.open_start_qty)} started will be recorded as scrapped. If more are still being worked on, tick "Batch still in progress".`;
        }
    }
    el.textContent = msg;
    el.classList.toggle('hidden', !msg);
}

// ---- Resource selection (non-blocking) -------------------------------------

async function _onSelect(e) {
    const val  = e.target.value;
    const prev = selectedSeq;
    const next = val === '' ? null : parseInt(val, 10);
    const op   = next === null ? null : _op(next);
    if (op && op.upstream_incomplete && op.batch.phase === 'not_started' && next !== S.current_op_seq) {
        const up = _op(op.predecessor_seq);
        if (!await _confirmHtml(`<p>Heads up — <b>${_esc(up.name)}</b> shows this batch as incomplete.</p>` +
                                `<p>Continue at <b>${_esc(op.name)}</b>?</p>`)) {
            e.target.value = prev === null ? '' : String(prev);
            return;
        }
    }
    selectedSeq = next;
    _renderSelectNote();
    renderOp();
}

// ============================================================================
// Batch / order transactions + undo
// ============================================================================

const LEG_LABEL = { start: 'Start', receive: 'Receive', complete: 'Complete' };

function _renderEntries() {
    const el = document.getElementById('entries-list');
    const rows = S.entries || [];
    document.getElementById('entries-count').textContent = rows.length ? `(${rows.length})` : '';
    if (!rows.length) {
        el.innerHTML = '<p class="text-sm text-gray-500">Nothing recorded for this card yet.</p>';
        return;
    }
    const th = 'px-2 py-2 text-xs font-medium text-gray-500 uppercase tracking-wider';
    el.innerHTML = `
        <table class="w-full text-sm">
            <thead class="border-b"><tr>
                <th class="${th} text-left">Resource</th><th class="${th} text-left">Entry</th>
                <th class="${th} text-right">Qty</th><th class="${th} text-left">When (PT)</th>
                <th class="${th} text-left">By</th>
            </tr></thead>
            <tbody class="divide-y divide-gray-100">
                ${rows.map(e => `
                <tr>
                    <td class="px-2 py-2">${_esc(e.op_name)}</td>
                    <td class="px-2 py-2">${LEG_LABEL[e.leg] || e.leg}${e.is_last_batch ? ' <span class="text-xs text-gray-500">(last batch)</span>' : ''}${e.tracked ? '' : ' <span class="text-xs text-amber-700">not tracked</span>'}</td>
                    <td class="px-2 py-2 text-right font-semibold">${_num(e.qty)}</td>
                    <td class="px-2 py-2 text-gray-600">${_esc(_dateTime(e.date))}</td>
                    <td class="px-2 py-2 text-gray-600">${_esc(e.name)}${e.from_card ? ` <span class="text-xs text-gray-400">(card ${_esc(e.from_card)})</span>` : ''}</td>
                </tr>`).join('')}
            </tbody>
        </table>`;
}

/** Every transaction on the work order (read-only — nothing can be voided from here). */
function _renderOrderEntries() {
    const el = document.getElementById('order-entries-list');
    const rows = S.order_entries || [];
    document.getElementById('order-entries-count').textContent = rows.length ? `(${rows.length})` : '';
    if (!rows.length) {
        el.innerHTML = '<p class="text-sm text-gray-500">Nothing recorded on this work order yet.</p>';
        return;
    }
    const th = 'px-2 py-2 text-xs font-medium text-gray-500 uppercase tracking-wider';
    el.innerHTML = `
        <table class="w-full text-sm">
            <thead class="border-b"><tr>
                <th class="${th} text-left">Resource</th><th class="${th} text-left">Entry</th>
                <th class="${th} text-right">Qty</th><th class="${th} text-left">When (PT)</th>
                <th class="${th} text-left">Card / Batch</th><th class="${th} text-left">By</th>
            </tr></thead>
            <tbody class="divide-y divide-gray-100">
                ${rows.map(e => `
                <tr>
                    <td class="px-2 py-2">${_esc(e.op_name)}</td>
                    <td class="px-2 py-2">${_esc(LEG_LABEL[e.leg] || e.entry_type)}${e.is_last_batch ? ' <span class="text-xs text-gray-500">(last batch)</span>' : ''}</td>
                    <td class="px-2 py-2 text-right font-semibold">${_num(e.qty)}</td>
                    <td class="px-2 py-2 text-gray-600">${_esc(_dateTime(e.date))}</td>
                    <td class="px-2 py-2 text-gray-600 font-mono">${e.tracked
                        ? `${_esc(e.card_id)} / ${_esc(e.batch)}${e.from_card ? ` <span class="font-sans text-xs text-gray-400">(was ${_esc(e.from_card)})</span>` : ''}`
                        : '<span class="font-sans text-xs text-gray-400">Intuiflow</span>'}</td>
                    <td class="px-2 py-2 text-gray-600">${_esc(e.name)}</td>
                </tr>`).join('')}
            </tbody>
        </table>`;
}

/**
 * The selected resource's one undo step, if it is this card's latest resource: "Undo Completion" once
 * completed there, else "Undo Start". One step at a time — the start can only be undone after the completion.
 */
function _undoEntry(op) {
    if (!op || op.excluded) return null;
    const leg = op.batch.phase === 'completed' ? 'complete'
        : (op.batch.phase === 'started' || op.batch.phase === 'in_progress') ? 'start' : null;
    if (!leg) return null;
    return (S.entries || []).find(e => e.op_seq === op.op_seq && e.leg === leg && e.voidable) || null;
}

function _renderUndo(op) {
    const btn = document.getElementById('undo-btn');
    const e   = _undoEntry(op);
    btn.classList.toggle('hidden', !e || terminal);
    btn.dataset.txId = e ? String(e.id) : '';
    btn.textContent  = e ? (e.leg === 'complete' ? 'Undo Completion' : 'Undo Start') : '';
}

function undoStep() {
    const id = document.getElementById('undo-btn').dataset.txId;
    if (id) voidEntry(Number(id));
}

function toggleSection(listId, arrowId) {
    const list  = document.getElementById(listId);
    const arrow = document.getElementById(arrowId);
    const open  = list.classList.contains('hidden');
    list.classList.toggle('hidden', !open);
    arrow.style.transform = open ? 'rotate(180deg)' : '';
}

async function voidEntry(txId) {
    if (busy || terminal) return;
    const e = (S.entries || []).find(x => x.id === txId);
    if (!e) return;
    const op = _op(e.op_seq);
    const isStart = e.leg === 'start';
    const withReceive = e.void_plan.some(p => p.leg === 'receive');
    const losesPartials = isStart && op && op.batch.partials.length;
    const what = isStart ? `the Start of <b>${_num(e.qty)}</b>` : `the Completion of <b>${_num(e.qty)}</b>`;
    if (!await _confirmHtml(
            `<p>Undo ${what} at <b>${_esc(e.op_name)}</b>?</p>` +
            (withReceive ? '<p>The Receive into stock recorded with this Start is reversed too.</p>' : '') +
            (isStart ? '' : '<p>The batch goes back to started here. To undo the Start as well, undo it separately afterwards.</p>') +
            (losesPartials ? '<p class="font-bold text-red-700">The counts saved so far at this resource are discarded too.</p>' : '') +
            '<p class="font-bold">This is voided in Intuiflow and can\'t be restored — to put it back, enter it again (it will be timed now).</p>',
            isStart ? 'Undo Start' : 'Undo Completion')) return;
    _setBusy(true);
    let resp, data;
    try {
        resp = await fetch(PC.void_url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                          body: JSON.stringify({ assignment_id: S.assignment_id, tx_id: txId }) });
        data = await resp.json();
    } catch (err) {
        _setBusy(false);
        return rcAlert('Not voided — network error. Reload and check the entries.', 'Void failed');
    }
    if (_isDisabled(data)) { _setBusy(false); return; }
    if (!resp.ok || !data.success) {
        _setBusy(false);
        if (data.voided && data.voided.length) await loadState(false);
        return rcAlert(_esc(data.error || 'Not voided — please retry.'), 'Void failed');
    }
    const prev = op ? op.fingerprint : null;
    refreshPromise = _refreshAfterSubmit(e.op_seq, prev, false).finally(() => _setBusy(false));
    _openSuccess(isStart ? 'Start undone' : 'Completion undone',
        [`Voided at <b>${_esc(e.op_name)}</b>: ${e.void_plan.map(p => `${LEG_LABEL[p.leg]} ${_num(p.qty)}`).join(', ')}.`,
         'Re-enter the transaction if it should have been recorded differently.'], data);
}

// ============================================================================
// Submit
// ============================================================================

async function submitEntry() {
    if (busy || terminal) return;
    const op = _op(formSeq);
    if (!op) return;
    _clearSubmitError();

    const who = _currentName();
    if (who.error) return _submitError(who.error);
    const name = who.name;

    const body = {
        assignment_id: S.assignment_id,
        op_seq:  op.op_seq,
        name:    name,
        new_name: who.isNew,
        note:    document.getElementById('op-note').value,
    };
    const b = op.batch;
    let confirmed = false;      // a specific confirmation was already shown (no generic one needed)

    if (b.phase === 'not_started') {
        body.action = 'start';
        body.quantity = Number(b.batch_qty);
        const overOpen = !document.getElementById('over-wrap').classList.contains('hidden');
        if (overOpen) {
            const over = parseFloat(document.getElementById('over-input').value);
            if (isNaN(over) || over <= Number(b.batch_qty)) {
                return _submitError(`Enter the actual count (more than ${_num(b.batch_qty)}), or cancel "I have more parts".`);
            }
            if (!await _confirmHtml(
                    `<p class="font-bold text-amber-800">Start ${_num(over)} — more than the ${_num(b.batch_qty)} completed into this resource.</p>` +
                    '<p>This usually means a miscount upstream or a mis-scanned card. It will be logged as an exception for Scheduling to review.</p>' +
                    '<p>Start the larger quantity?</p>', 'Start ' + _num(over))) return;
            Object.assign(body, { over_receipt: true, over_receipt_confirmed: true, over_qty: over, quantity: over });
            confirmed = true;
        }
        if (op.receives_here) {
            const reason = _reasonValue(op);
            if (reason === null) return;
            body.reason = reason;
        }
    } else {
        const qtyRaw = document.getElementById('qty-input').value;
        const qty    = parseFloat(qtyRaw);
        if (qtyRaw === '' || isNaN(qty)) return _submitError('Enter a quantity.');
        if (qty < 0) return _submitError('Quantity cannot be negative.');
        if (qty > Number(b.remaining_qty)) return _submitError(`Only ${_num(b.remaining_qty)} part(s) are still open in this batch.`);
        body.quantity = qty;
        const inProgress = document.getElementById('in-progress-cb').checked;
        if (inProgress) {
            if (qty <= 0) return _submitError('Enter how many parts were completed so far.');
            if (!await _confirmHtml(
                    `<p>Save <b>${_num(qty)}</b> as completed so far — the batch stays open with <b>${_num(Number(b.remaining_qty) - qty)}</b> still to go.</p>` +
                    '<p>Nothing is sent to Intuiflow yet: the whole batch is recorded there once, when it is finished.</p>' +
                    '<p class="font-bold">Only use this when handing off (e.g. shift change). Continue?</p>', 'Save count')) return;
            body.action = 'partial';
            confirmed = true;
        } else {
            const total = Number(b.partial_qty) + qty;
            const scrap = Number(b.open_start_qty) - total;
            if (total === 0) {
                if (!await _confirmHtml(
                        `<p class="font-bold text-red-700">Completing 0 — the entire batch of ${_num(b.open_start_qty)} will be scrapped at this operation.</p>` +
                        '<p>Return the card and remove the scrapped parts from the work-order flow.</p><p>Scrap the whole batch?</p>', 'Scrap whole batch')) return;
                confirmed = true;
            } else if (scrap > 0) {
                if (!await _confirmHtml(
                        `<p class="font-bold text-red-700">${_num(scrap)} part(s) will be recorded as scrapped at ${_esc(op.name)}.</p>` +
                        `<p>Started ${_num(b.open_start_qty)}, completing ${_num(total)}${Number(b.partial_qty) ? ` (${_num(b.partial_qty)} saved earlier + ${_num(qty)} now)` : ''}. Remove the scrapped parts from the batch.</p>` +
                        '<p>If parts never arrived here (miscounted upstream), the shortfall is still recorded as scrap at this resource.</p>' +
                        '<p>If parts are still being worked on, cancel and tick <b>Batch still in progress</b> instead.</p>' +
                        `<p>Scrap ${_num(scrap)} part(s)?</p>`, 'Scrap parts')) return;
                confirmed = true;
            }
            Object.assign(body, { action: 'complete', total });
        }
    }
    if (!confirmed && !await _confirmHtml(_submitSummaryHtml(body, op), 'Submit')) return;
    await _send(body, op);
}

/**
 * Close-the-work-order confirmation. Always allowed; it lists what is still in flight. Uses a fresh
 * read so the numbers are current. thisQty: parts being completed at Completion right now (if any).
 */
async function _confirmClose() {
    _showLoading(true);
    _setLoadingText('Checking the order…');
    const fresh = await _fetchState(false);
    _showLoading(false);
    const close = fresh && fresh.status === 'open' ? fresh.close : (S.close || {});
    const comp  = _op(S.completion_op_seq) || { name: 'the final resource' };
    const others = (close.in_flight || []).filter(c => c.card_id !== S.card_id);
    const unaccounted = Math.max(0, Number(close.unaccounted || 0));
    let html = `<p>Every batch is accounted for at <b>${_esc(comp.name)}</b> (completed or scrapped).</p>`;
    html += '<p class="font-bold">Close the entire work order?</p>';
    if (others.length) {
        html += '<p class="mt-2 text-red-700 font-semibold">These cards still have parts in flight:</p><ul class="list-disc ml-5 text-red-700">' +
            others.map(c => `<li>Card ${_esc(c.card_id)} (batch ${_esc(c.batch_number)}) — ${_esc(c.where)}</li>`).join('') + '</ul>';
    }
    if (unaccounted > 0) {
        html += `<p class="text-red-700"><b>${_num(unaccounted)}</b> part(s) of the order are not accounted for (not completed at ${_esc(comp.name)} and not scrapped).</p>`;
    }
    if (others.length || unaccounted > 0) html += '<p>Closing anyway leaves those for Scheduling to sort out.</p>';
    const marks = close.closeout || [];
    if (marks.length) {
        html += '<p class="mt-2">First, the <b>last batch</b> is marked in Intuiflow (0-quantity entries) at: ' +
            marks.map(m => `<b>${_esc(m.name)}</b>`).join(', ') + '.</p>';
    }
    html += '<p class="text-gray-500">The cards on this order are released once it closes.</p>';
    return _confirmHtml(html, 'Close work order');
}

/** Declined the Close after a whole-batch scrap upstream: tell the server (logged for Scheduling). */
function _reportCloseDeclined() {
    fetch(PC.close_declined_url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                   body: JSON.stringify({ assignment_id: S.assignment_id }) }).catch(() => {});
}

async function closeOrder(opts = {}) {
    if (busy || terminal) return;
    if (!await _confirmClose()) {
        if (opts.afterUpstreamScrap) {
            _reportCloseDeclined();
            rcAlert('The work order stays open. Scheduling has been notified so it can be closed.', 'Not closed');
        }
        return;
    }
    const who = _currentName();
    _setBusy(true);
    _showLoading(true);
    _setLoadingText('Closing the work order in Intuiflow…');
    let resp, data;
    try {
        resp = await fetch(PC.close_url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                           body: JSON.stringify({ assignment_id: S.assignment_id,
                                                                  name: who.error ? '' : who.name }) });
        data = await resp.json();
    } catch (e) {
        _showLoading(false);
        _setBusy(false);
        return rcAlert('Not closed — network error. Retry.', 'Close failed');
    }
    _showLoading(false);
    _setBusy(false);
    if (_isDisabled(data)) return;
    if (!resp.ok || !data.success) {
        const why = data.error || (data.errors || []).join('; ') || 'please retry';
        return rcAlert(`The work order was not closed: ${_esc(why)}`, 'Close failed');
    }
    _openSuccess('Work order closed', ['<b>The work order is closed.</b> Return all of its cards to staging.'], data);
}

/** Generic "check before you submit" summary, used when no specific confirmation was shown. */
function _submitSummaryHtml(body, op) {
    const lines = [];
    if (body.action === 'start') {
        lines.push(`<p>Start the batch of <b>${_num(body.quantity)}</b> at <b>${_esc(op.name)}</b>?</p>`);
        if (op.receives_here) lines.push(`<p>This also receives <b>${_num(body.quantity)}</b> ${_receiveWhere(op)}.</p>`);
    } else {
        lines.push(`<p>Complete <b>${_num(body.total)}</b> part(s) at <b>${_esc(op.name)}</b>${Number(op.batch.partial_qty) ? ` (${_num(op.batch.partial_qty)} saved earlier + ${_num(body.quantity)} now)` : ''}?</p>`);
        if (op.batch.would_be_last) lines.push(`<p>This is the <b>last batch</b> at ${_esc(op.name)} — recorded as such automatically.</p>`);
        if (op.deliver_to) lines.push(`<p>Then deliver this batch to <b>${_esc(op.deliver_to)}</b>.</p>`);
    }
    lines.push(`<p class="text-gray-500">Card ${_esc(S.card_id)} · Batch ${_esc(S.batch_number)} · ${_esc(body.name)}</p>`);
    return lines.join('');
}

async function undoPartial() {
    if (busy || terminal) return;
    const op = _op(formSeq);
    if (!op || !op.batch.partials.length) return;
    const last = op.batch.partials[op.batch.partials.length - 1];
    if (!await _confirmHtml(`<p>Remove the last saved count — <b>${_num(last.qty)}</b> by ${_esc(last.name)}?</p>` +
                            '<p class="text-gray-500">It was only saved in the portal; nothing changes in Intuiflow.</p>', 'Remove')) return;
    await _send({ assignment_id: S.assignment_id, op_seq: op.op_seq, action: 'undo_partial' }, op);
}

/** Where a receive lands: stock at Completion, otherwise the resource's buffer. */
function _receiveWhere(op) {
    return op.is_completion ? 'into stock' : `into the ${_esc(op.name)} buffer`;
}

async function submitReceive(qty) {
    if (busy || terminal) return;
    const op   = _op(formSeq);
    const who  = _currentName();
    if (who.error) return _submitError(`${who.error} (below) — needed before recording the Receive.`);
    const reason = _reasonValue(op);
    if (reason === null) return;
    await _send({ assignment_id: S.assignment_id, op_seq: op.op_seq, name: who.name, new_name: who.isNew, quantity: qty,
                  reason, note: document.getElementById('op-note').value, action: 'receive' }, op);
}

/** Returns the reason ('' when on time), or null when one is required but missing. */
function _reasonValue(op) {
    if (!_isLate(op)) return '';
    const sel = document.getElementById('reason-select');
    if (!sel || !sel.value) {
        _submitError(`This receive at ${op.name} is late — select a late reason.`);
        return null;
    }
    return sel.value;
}

async function _send(body, op) {
    _setBusy(true);
    let resp, data;
    try {
        resp = await fetch(PC.submit_url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        data = await resp.json();
    } catch (e) {
        _setBusy(false);
        return _submitError('Not recorded — network error. Nothing was saved; please retry.');
    }
    if (_isDisabled(data)) { _setBusy(false); return; }

    if (resp.ok && data.success) {
        if (body.new_name) pendingName = data.operator_name || body.name;
        // Start refreshing right away (busy stays on, so polling is held off); OK waits on it.
        const local  = body.action === 'partial' || body.action === 'undo_partial';
        const allDup = (data.steps || []).length > 0 && data.steps.every(s => s.result === 'duplicate');
        refreshPromise = _refreshAfterSubmit(op.op_seq, formPrint, local || allDup || data.wo_closed)
            .finally(() => _setBusy(false));
        return _showSuccess(body, op, data);
    }
    _setBusy(false);
    if (resp.status === 422 && data.steps) {
        const failed = data.steps.find(s => s.result === 'failed');
        const errs   = failed && failed.errors.length ? failed.errors.join('; ') : 'no reason given';
        const landed = data.steps.filter(s => s.result !== 'failed').map(s => s.step);
        if (landed.includes('start') && failed && failed.step === 'receive') {
            await loadState(false);     // re-render: the batch is now "started" with a pending receive
            return _submitError(`The Start was recorded, but Intuiflow rejected the Receive: ${errs}. Use "Record missing Receive" to finish.`);
        }
        return _submitError(`Not recorded — Intuiflow rejected it: ${errs}`);
    }
    _submitError(data.error || 'Not recorded — please retry.');
}

function _showSuccess(body, op, data) {
    const lines = [];
    let title = 'Recorded in Intuiflow';
    const dup = (data.steps || []).some(s => s.result === 'duplicate');
    if (body.action === 'start') {
        lines.push(`Started <b>${_num(data.quantity)}</b> at <b>${_esc(op.name)}</b>.`);
        if (op.receives_here) lines.push(`Received <b>${_num(data.quantity)}</b> ${_receiveWhere(op)}.`);
        if (body.over_receipt) lines.push('<span class="text-amber-700">Logged as an exception for Scheduling (more parts than expected).</span>');
    } else if (body.action === 'receive') {
        lines.push(`Received <b>${_num(data.quantity)}</b> ${_receiveWhere(op)}.`);
    } else if (body.action === 'partial') {
        title = 'Count saved';
        lines.push(`Saved <b>${_num(data.quantity)}</b> as completed so far at <b>${_esc(op.name)}</b> (${_num(data.partial_total)} in total).`);
        lines.push('The batch stays open — the next person continues from here. Nothing is in Intuiflow until it is finished.');
    } else if (body.action === 'undo_partial') {
        title = 'Count removed';
        lines.push('The last saved count was removed.');
    } else {
        lines.push(`Completed <b>${_num(data.quantity)}</b> at <b>${_esc(op.name)}</b>.`);
        if (Number(data.scrap) > 0) lines.push(`<span class="text-red-700">${_num(data.scrap)} part(s) scrapped — remove them from the batch.</span>`);
        if (Number(data.quantity) === 0) lines.push('<span class="text-amber-700">The whole batch was scrapped — logged as an exception for Scheduling.</span>');
        if (op.deliver_to) lines.push(`Deliver to: <b>${_esc(op.deliver_to)}</b>.`);
        if (data.is_last_batch) lines.push(`Recorded as the <b>last batch</b> at ${_esc(op.name)}.`);
        if (data.close_due) {
            closePending = true;
            // Due because a whole batch was scrapped upstream (not a last complete at the final resource):
            // nobody will reach the final resource again, so declining is logged for Scheduling.
            closeAfterUpstreamScrap = !op.is_completion;
            lines.push('<b>Every batch of this order is now accounted for at the final resource.</b> Next you will be asked to close the work order.');
        }
    }
    if (dup) lines.push('<span class="text-gray-500">Part of this was already recorded, so it was not posted twice.</span>');
    if (data.wo_closed) lines.push('<b>The work order is closed.</b> Return all of its cards to staging.');
    _openSuccess(title, lines, data);
}

function _openSuccess(title, lines, data) {
    document.getElementById('success-title').textContent = title;
    document.getElementById('success-body').innerHTML = lines.map(l => `<p>${l}</p>`).join('');
    document.getElementById('success-link').innerHTML = data.intuiflow_link
        ? `<a href="${_esc(data.intuiflow_link)}" target="_blank" rel="noopener" class="text-blue-600 hover:underline">View order in Intuiflow</a> — reference only, do not transact there.`
        : '';
    document.getElementById('success-modal').classList.remove('hidden');
}

/**
 * Intuiflow can take a moment to return a just-posted transaction. Re-fetch until the
 * submitted op's fingerprint moves (or give up after ~20 s), then render once.
 * singleFetch: nothing new is expected (all-duplicate / WO closed) — one fetch is enough.
 */
const REFRESH_DELAYS_MS = [0, 1000, 1500, 2000, 3000, 3000, 4000, 5000];

async function _refreshAfterSubmit(seq, prevPrint, singleFetch) {
    let data = null;
    const delays = singleFetch ? [0] : REFRESH_DELAYS_MS;
    for (let i = 0; i < delays.length; i++) {
        if (delays[i]) await new Promise(r => setTimeout(r, delays[i]));
        if (i > 0) _setLoadingText('Waiting for Intuiflow to show the new entry…');
        data = await _fetchState(false);
        if (data.status !== 'open') break;
        const op = (data.ops || []).find(o => o.op_seq === seq);
        if (!op || op.fingerprint !== prevPrint) break;
    }
    _hideBanner();
    _applyState(data, false);
    if (!singleFetch && data.status === 'open') {
        const op = (data.ops || []).find(o => o.op_seq === seq);
        if (op && op.fingerprint === prevPrint) {
            _banner('amber', 'Intuiflow has not shown the new entry yet. It was recorded — reload in a moment to see it.', true);
        }
    }
}

async function closeSuccess() {
    document.getElementById('success-modal').classList.add('hidden');
    document.getElementById('op-note').value = '';
    _updateNoteBudget();
    if (refreshPromise) {
        _showLoading(true);
        try { await refreshPromise; } finally { _showLoading(false); refreshPromise = null; }
    } else {
        _hideBanner();
        _showLoading(true);
        try { await loadState(false); } finally { _showLoading(false); }
    }
    if (closePending) {
        closePending = false;
        const upstream = closeAfterUpstreamScrap;
        closeAfterUpstreamScrap = false;
        // Always asked, never automatic: declining leaves the "Close work order" button on the final resource.
        if (S && S.status === 'open') await closeOrder({ afterUpstreamScrap: upstream });
    }
}

function _showLoading(on) {
    if (on) _setLoadingText('Refreshing from Intuiflow…');
    document.getElementById('loading-overlay').classList.toggle('hidden', !on);
}

function _setLoadingText(t) { document.getElementById('loading-text').textContent = t; }

/** Shared in-page confirm (static/js/rc_dialog.js). Resolves true/false. */
function _confirmHtml(html, okLabel = 'Continue') { return rcConfirm(html, okLabel); }

// ============================================================================
// Helpers
// ============================================================================

function _op(seq) {
    return S && seq !== null && seq !== undefined ? S.ops.find(o => o.op_seq === seq) : null;
}

/**
 * A late reason is needed only for the order's LAST batch receive at this op (the one sent with IsLastBatch),
 * once the buffer date has passed (no date → never late). Earlier batches' receives never ask for one.
 */
function _isLate(op) {
    if (!op || !op.buffer_date || !op.batch || !op.batch.receive_would_be_last) return false;
    const t = _wallMs(op.buffer_date);
    return !isNaN(t) && _pacificNowWallMs() > t;      // live, at the moment of submit
}

// ---- Plant (Pacific) time ------------------------------------------------------
// Intuiflow dates carry a "Z" but their clock value is plant wall-clock time — Intuiflow shows
// "2026-09-29T08:00:00Z" as 8:00 AM. ONE rule for display AND the late check: ignore the offset,
// read the clock value as plant time, and compare it with plant "now" (never the device's zone or
// real UTC). The server (portal.parse_dt) uses the same rule and zone (Config.INTUIFLOW_TIMEZONE).

const PT_ZONE = PC.timezone || 'America/Los_Angeles';

/** Wall-clock value of an ISO-ish string as a UTC epoch (offset ignored); NaN if unparseable. */
function _wallMs(v) {
    const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(String(v || ''));
    if (!m) return NaN;
    return Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0));
}

function _pacificNowWallMs() {
    const p = {};
    new Intl.DateTimeFormat('en-US', {
        timeZone: PT_ZONE, hourCycle: 'h23',
        year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit',
    }).formatToParts(new Date()).forEach(x => { p[x.type] = x.value; });
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second);
}

function _cleanName(v) { return (v || '').replace(/\|/g, '').trim(); }

/**
 * Intuiflow keeps only 255 characters of Notes (and cuts the rest silently), so the free note gets
 * 255 − len("RC1|card|batch|name|"). No maxlength attribute: a browser would silently drop pasted
 * text past it. Instead the note is trimmed here and the operator is told.
 */
function _updateNoteBudget() {
    if (!S) return;
    const name   = _currentName().name;
    const prefix = `RC${S.notes_version}|${S.card_id}|${S.batch_number}|${name}|`;
    const max    = Math.max(0, S.notes_max_len - prefix.length);
    const note   = document.getElementById('op-note');
    const trim   = document.getElementById('op-note-trim');
    if (note.value.length > max) {
        const cut = note.value.length - max;
        note.value = note.value.slice(0, max);
        trim.textContent = `Note shortened by ${cut} character(s) — the limit is ${max} with your name.`;
        trim.classList.remove('hidden');
    } else if (note.value.length < max) {
        trim.classList.add('hidden');
    }
    document.getElementById('op-note-count').textContent = note.value.length;
    document.getElementById('op-note-max').textContent   = max;
}

function _setBusy(on) {
    busy = on;
    const btn = document.getElementById('submit-btn');
    btn.disabled = on || terminal;
    btn.innerHTML = on
        ? '<span class="inline-block w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin mr-2 align-middle"></span>Recording in Intuiflow…'
        : _esc(submitLabel);
    document.querySelectorAll('#form-area button, #undo-btn').forEach(b => { b.disabled = on; });
}

function _setFormEnabled(on) {
    document.querySelectorAll('#portal-main input, #portal-main select, #portal-main textarea, #portal-main button')
        .forEach(el => { el.disabled = !on; });
}

function _submitError(msg) {
    const el = document.getElementById('submit-error');
    el.textContent = msg;
    el.classList.remove('hidden');
}

function _clearSubmitError() {
    const el = document.getElementById('submit-error');
    el.textContent = '';
    el.classList.add('hidden');
}

function _banner(color, msg, withReload = false) {
    const el = document.getElementById('portal-banner');
    el.className = `rounded-lg px-4 py-3 mb-4 text-sm font-medium bg-${color}-50 border border-${color}-300 text-${color}-800 flex items-center justify-between gap-3`;
    el.innerHTML = `<span>${_esc(msg)}</span>` + (withReload
        ? '<button type="button" onclick="reloadNow()" class="bg-amber-500 hover:bg-amber-700 text-white font-bold py-1 px-3 rounded transition text-xs whitespace-nowrap">Reload</button>'
        : '');
}

function _hideBanner() { document.getElementById('portal-banner').classList.add('hidden'); }

function reloadNow() { _hideBanner(); loadState(false); }

function _showMessage(title, body) {
    document.getElementById('portal-main').classList.add('hidden');
    const el = document.getElementById('portal-message');
    el.classList.remove('hidden');
    el.innerHTML = `<h1 class="text-2xl font-bold text-gray-800 mb-2">${_esc(title)}</h1><p class="text-gray-600">${body}</p>`;
}

function _terminal(title, body) {
    terminal = true;
    _hideBanner();
    _showMessage(title, body);
}

function _num(v) {
    if (v === null || v === undefined || v === '') return '—';
    const n = Number(v);
    return isNaN(n) ? String(v) : n.toLocaleString();
}

function _date(v) {
    if (!v) return '—';
    const t = _wallMs(v);
    return isNaN(t) ? String(v) : new Date(t).toLocaleDateString('en-US', { timeZone: 'UTC' });
}

/** A real-UTC timestamp written by this server (e.g. a saved partial), shown in plant time. */
function _utcDateTime(v) {
    const d = new Date(v);
    return isNaN(d) ? String(v || '') : d.toLocaleString('en-US', {
        timeZone: PT_ZONE, month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit',
    });
}

function _dateTime(v) {
    const t = _wallMs(v);
    return isNaN(t) ? String(v) : new Date(t).toLocaleString('en-US', {
        timeZone: 'UTC', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit',
    });
}

function _esc(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

// ============================================================================
// Init
// ============================================================================

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('resource-select').addEventListener('change', _onSelect);
    document.getElementById('op-note').addEventListener('input', _updateNoteBudget);
    loadState(false).then(startPolling);
});
