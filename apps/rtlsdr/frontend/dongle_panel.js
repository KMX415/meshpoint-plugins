/*
 * Dongle status in the RTL-SDR page's title row: which dongle is plugged in, what is using it, and Reset USB.
 *
 * It sits outside the receiver tabs because the dongle is shared by all of them. A reset can take up to a
 * minute on a dongle that has stopped answering, so the request returns at once and the panel polls.
 */
(function () {
    'use strict';

    const API = '/api/rtlsdr/dongle';
    const SUCCESS_SHOWN_MS = 10000;
    const OWNER_LABELS = {
        radio: 'Radio', p2000: 'P2000', pagers: 'Pagers', pocsag: 'POCSAG', rtl433: 'RTL433', adsb: 'ADS-B',
        dab: 'DAB+', dab_scan: 'DAB+ scan', acars: 'ACARS', rtltcp: 'SDR Server', 'lora-spectrum': 'LoRa Spectrum',
    };

    window.RtlSdrDonglePanel = class RtlSdrDonglePanel {
        constructor() {
            this._root = null;
            this._timer = null;
            this._busy = false;
            this._error = '';
            this._successUntil = 0;
        }

        mount(root) {
            this._root = root;
            root.innerHTML = `
                <div class="rtlsdr-dongle__list" data-dongle-list></div>
                <span class="rtlsdr-dongle__message" data-dongle-message role="status"></span>`;
        }

        show() {
            this.hide();
            this._refresh();
            this._timer = setInterval(() => this._refresh(), 2000);
        }

        hide() {
            clearInterval(this._timer);
            this._timer = null;
        }

        async _refresh() {
            if (this._busy) return;
            try {
                const res = await fetch(API);
                if (res.ok && !this._busy) this._render(await res.json());
            } catch (_e) { /* the next poll retries */ }
        }

        async _reset(id) {
            if (this._busy) return;
            this._busy = true;
            this._setMessage('Resetting...');
            this._root.querySelectorAll('button').forEach((b) => { b.disabled = true; });
            let error = '';
            try {
                const res = await fetch(`${API}/reset`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ dongle: id }),
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) error = typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`;
            } catch (e) {
                error = e.message || String(e);
            }
            this._busy = false;
            this._error = error;
            this._awaiting = !error;
            await this._refresh();
        }

        _setMessage(text, failed) {
            const el = this._root.querySelector('[data-dongle-message]');
            el.textContent = text;
            el.classList.toggle('rtlsdr-dongle__message--error', !!failed);
        }

        _render(status) {
            const working = status.state !== 'idle';
            const owner = status.owner && status.owner !== 'dongle-reset' ? status.owner : null;
            const list = this._root.querySelector('[data-dongle-list]');
            list.textContent = '';
            if (!status.dongles.length) {
                list.textContent = working ? 'Waiting for the dongle...' : 'No RTL-SDR dongle found on USB.';
            }
            for (const dongle of status.dongles) {
                const row = document.createElement('div');
                row.className = 'rtlsdr-dongle__row';
                const name = document.createElement('span');
                const use = owner ? `in use by ${OWNER_LABELS[owner] || owner}` : working ? 'being reset' : 'free';
                const serial = status.dongles.length > 1 && dongle.serial ? ` (serial ${dongle.serial})` : '';
                name.textContent = `${dongle.name}${serial} -- ${use}`;
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'terminal-button';
                button.textContent = 'Reset USB';
                button.disabled = !!window.meshpointReadOnly || working || !!owner;
                button.title = owner ? 'Stop the receiver that is using the dongle first'
                    : 'Like unplugging the dongle and plugging it back in. Try it when a receiver starts but gets no signal.';
                button.addEventListener('click', () => this._reset(dongle.id));
                row.append(name, button);
                list.append(row);
            }
            if (status.state === 'resetting') this._setMessage('Resetting... (up to a minute)');
            else if (status.state === 'checking') this._setMessage('Checking...');
            else if (this._error) this._setMessage(this._error, true);
            else if (status.last_reset && !status.last_reset.ok) this._setMessage(status.last_reset.message, true);
            else {
                // A failure stays until the next reset; a success only needs to be seen once.
                if (status.last_reset && this._awaiting) this._successUntil = Date.now() + SUCCESS_SHOWN_MS;
                this._awaiting = false;
                this._setMessage(Date.now() < this._successUntil ? status.last_reset.message : '');
            }
        }
    };
})();
