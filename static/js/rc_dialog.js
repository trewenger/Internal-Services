// ============================================================================
// Routing cards — shared in-page dialogs (replaces the browser's confirm()/alert())
// Used by: routing_cards/index.html, assign.html, portal.html
//
//   await rcConfirm(html, okLabel?)  → true / false
//   await rcAlert(html)              → resolves when dismissed
//   await rcPrompt(html, placeholder?, okLabel?) → trimmed text, or null when cancelled (Enter = OK)
//
// `html` is inserted as HTML — escape any user/Intuiflow data before passing it in.
// ============================================================================

(function () {
    let _resolve = null;

    function _ensureModal() {
        let modal = document.getElementById('rc-dialog');
        if (modal) return modal;
        modal = document.createElement('div');
        modal.id = 'rc-dialog';
        modal.className = 'hidden fixed inset-0 bg-black/50 z-[60] flex items-center justify-center p-4';
        modal.innerHTML = `
            <div class="bg-white rounded-lg shadow-xl max-w-md w-full p-6" role="dialog" aria-modal="true" aria-labelledby="rc-dialog-title">
                <h2 id="rc-dialog-title" class="text-lg font-bold text-gray-800 mb-2"></h2>
                <div id="rc-dialog-body" class="text-sm text-gray-700 space-y-2"></div>
                <input id="rc-dialog-input" type="text" autocomplete="off"
                       class="hidden mt-3 w-full border-2 border-blue-300 rounded-lg p-2 font-mono text-lg focus:outline-none focus:ring-2 focus:ring-blue-400">
                <div class="flex gap-3 mt-5">
                    <button type="button" id="rc-dialog-cancel"
                            class="flex-1 bg-gray-200 hover:bg-gray-300 text-gray-800 font-bold py-2 px-4 rounded transition">Cancel</button>
                    <button type="button" id="rc-dialog-ok"
                            class="flex-1 bg-blue-500 hover:bg-blue-700 text-white font-bold py-2 px-4 rounded transition">Continue</button>
                </div>
            </div>`;
        document.body.appendChild(modal);
        modal.querySelector('#rc-dialog-ok').addEventListener('click', () => _close(true));
        modal.querySelector('#rc-dialog-input').addEventListener('keydown', e => {
            if (e.key === 'Enter') { e.preventDefault(); _close(true); }
        });
        modal.querySelector('#rc-dialog-cancel').addEventListener('click', () => _close(false));
        document.addEventListener('keydown', e => {
            if (e.key === 'Escape' && !modal.classList.contains('hidden')) _close(false);
        });
        return modal;
    }

    function _close(value) {
        const modal = document.getElementById('rc-dialog');
        const input = modal.querySelector('#rc-dialog-input');
        if (!input.classList.contains('hidden')) value = value ? input.value.trim() : null;
        modal.classList.add('hidden');
        const r = _resolve;
        _resolve = null;
        if (r) r(value);
    }

    function _open({ title, html, okLabel, showCancel, input }) {
        const modal = _ensureModal();
        if (_resolve) _close(false);             // never stack dialogs
        const inp = modal.querySelector('#rc-dialog-input');
        inp.classList.toggle('hidden', input === undefined);
        inp.value = '';
        inp.placeholder = input || '';
        modal.querySelector('#rc-dialog-title').textContent = title;
        modal.querySelector('#rc-dialog-body').innerHTML = html;
        const ok = modal.querySelector('#rc-dialog-ok');
        ok.textContent = okLabel;
        modal.querySelector('#rc-dialog-cancel').classList.toggle('hidden', !showCancel);
        modal.classList.remove('hidden');
        (input === undefined ? ok : inp).focus();
        return new Promise(resolve => { _resolve = resolve; });
    }

    window.rcConfirm = (html, okLabel = 'Continue') =>
        _open({ title: 'Please confirm', html, okLabel, showCancel: true });

    window.rcPrompt = (html, placeholder = '', okLabel = 'OK') =>
        _open({ title: 'Please confirm', html, okLabel, showCancel: true, input: placeholder });

    window.rcAlert = (html, title = 'Notice') =>
        _open({ title, html, okLabel: 'OK', showCancel: false }).then(() => undefined);
})();
