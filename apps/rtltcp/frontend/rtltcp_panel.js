/*
 * rtltcp plugin -- "SDR Server" tab on the RTL-SDR page.
 *
 * Start/Stop an rtl_tcp I/Q server and choose who can connect to it:
 *   localhost  -- this device only; reach it through an SSH tunnel (default)
 *   tailscale  -- devices on your Tailscale network
 *   all        -- anyone who can reach this device on the network
 * The choice is saved (PUT /api/rtltcp/bind) and can only change while stopped.
 *
 * Antenna power (bias tee) is a setting for the next start (PUT /api/rtltcp/bias-tee); the server
 * switches it off again at every stop.
 */
(function () {
    'use strict';

    const API = '/api/rtltcp';
    const BIND_LABELS = {
        localhost: 'This device only (SSH tunnel)',
        tailscale: 'My Tailscale network',
        all: 'Anyone on the local network',
    };
    const OWNER_LABELS = {
        radio: 'Radio', p2000: 'P2000', pagers: 'Pagers', pocsag: 'POCSAG', rtl433: 'RTL433', adsb: 'ADS-B',
        dab: 'DAB+', dab_scan: 'DAB+ scan', acars: 'ACARS', 'lora-spectrum': 'LoRa spectrum',
    };

    function esc(value) {
        const el = document.createElement('span');
        el.textContent = value == null ? '' : String(value);
        return el.innerHTML;
    }

    function fmtRate(sps) {
        return sps >= 1e6 ? `${(sps / 1e6).toFixed(3)} MS/s` : `${(sps / 1e3).toFixed(0)} kS/s`;
    }

    function fmtSince(epoch) {
        if (!epoch) return '';
        const secs = Math.max(0, Math.round(Date.now() / 1000 - epoch));
        if (secs < 90) return `${secs} s`;
        if (secs < 5400) return `${Math.round(secs / 60)} min`;
        return `${(secs / 3600).toFixed(1)} h`;
    }

    class RtlTcpPanel {
        constructor() {
            this._root = null;
            this._timer = null;
            this._status = null;
            this._busy = false;
        }

        mount(root) {
            this._root = root;
            root.innerHTML = `
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">SDR Server <span class="pager-count">(rtl_tcp I/Q)</span></div>
                        <div class="panel__body pager-controls">
                            <div class="pager-status">
                                <span class="pager-status__dot" data-rt-dot></span>
                                <span data-rt-status>idle</span>
                            </div>
                            <div class="pager-actions">
                                <label class="lsn-field">Who can connect
                                    <select data-rt-bind>
                                        <option value="localhost">${esc(BIND_LABELS.localhost)}</option>
                                        <option value="tailscale">${esc(BIND_LABELS.tailscale)}</option>
                                        <option value="all">${esc(BIND_LABELS.all)}</option>
                                    </select>
                                </label>
                                <label class="pager-idle-toggle"
                                       title="Put DC power on the antenna connector (bias tee) for an LNA or active antenna. Applied at start; switched off at every stop.">
                                    <input type="checkbox" data-rt-bias> Antenna power (bias tee)
                                </label>
                                <label class="pager-idle-toggle"
                                       title="Keep serving with this tab closed and no client connected (no 10-minute auto-stop). Holds the RTL-SDR dongle until you press Stop.">
                                    <input type="checkbox" data-rt-keep> Keep running
                                </label>
                                <button class="terminal-button" type="button" data-rt-start>Start server</button>
                                <button class="terminal-button" type="button" data-rt-stop>Stop</button>
                            </div>
                            <div class="pager-actions">
                                <span data-rt-dongle>Dongle: checking...</span>
                            </div>
                            <p data-rt-warning style="display:none; color: var(--color-warning, #e0a030)"></p>
                        </div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Spectrum <span class="pager-count">(what the server is receiving)</span></div>
                        <div class="panel__body lsn-panel-body" data-rt-waterfall></div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">How to connect</div>
                        <div class="panel__body lsn-panel-body" data-rt-howto></div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Connected clients <span class="pager-count" data-rt-count></span></div>
                        <div class="panel__body lsn-panel-body">
                            <div class="pager-log" data-rt-clients><div class="pager-log__empty">No client connected.</div></div>
                        </div>
                    </div>
                </section>
            `;
            const readOnly = !!window.meshpointReadOnly;
            root.querySelector('[data-rt-start]').addEventListener('click', () => this._post('start'));
            root.querySelector('[data-rt-stop]').addEventListener('click', () => this._post('stop'));
            const bind = root.querySelector('[data-rt-bind]');
            bind.disabled = readOnly;
            bind.addEventListener('change', () => this._setBind(bind));
            const bias = root.querySelector('[data-rt-bias]');
            bias.disabled = readOnly;
            bias.addEventListener('change', () => this._setBias(bias));
            const keep = root.querySelector('[data-rt-keep]');
            keep.disabled = readOnly;
            keep.addEventListener('change', () => this._put('keep-running', { keep_running: keep.checked }));
        }

        show() {
            this._refresh();
            this._timer = setInterval(() => this._refresh(), 2000);
            this._iqTimer = setInterval(() => this._pollIq(), 250);
        }

        hide() {
            clearInterval(this._timer);
            clearInterval(this._iqTimer);
            this._timer = this._iqTimer = null;
        }

        _waterfallView() {
            if (!this._waterfall && window.RtlTcpWaterfall) {
                this._waterfall = new window.RtlTcpWaterfall(this._root.querySelector('[data-rt-waterfall]'));
                this._waterfall.clear('Start the server to see the spectrum.');
            }
            return this._waterfall;
        }

        async _pollIq() {
            const wf = this._waterfallView();
            if (!wf || this._iqBusy || !(this._status && this._status.running)) return;
            this._iqBusy = true;
            try {
                const res = await fetch(`${API}/iq?since=${this._iqSeq || 0}`);
                if (!res.ok) return;
                const body = await res.json();
                if (!body.running) return;
                // A restart (even one done from another browser between our polls) starts a new
                // sequence under a new session id. Reset so we ask from 0 and never stall waiting
                // for the new session to climb past the old session's last sequence number.
                if (body.session != null && body.session !== this._iqSession) {
                    this._iqSession = body.session;
                    this._iqSeq = 0;
                    return;                                 // next poll fetches the new session from 0
                }
                const rows = body.rows || [];
                if (rows.length) {
                    if (rows[rows.length - 1].seq < (this._iqSeq || 0)) this._iqSeq = 0;
                    wf.feed(rows);
                    this._iqSeq = rows[rows.length - 1].seq;
                }
            } catch (_e) { /* next poll retries */ } finally {
                this._iqBusy = false;
            }
        }

        async _refresh() {
            if (this._busy) return;
            try {
                const res = await fetch(`${API}/status`);
                if (res.ok) this._render(await res.json());
            } catch (_e) { /* next poll retries */ }
        }

        async _post(action) {
            this._busy = true;
            const btn = this._root.querySelector(action === 'start' ? '[data-rt-start]' : '[data-rt-stop]');
            btn.disabled = true;
            this._setText(action === 'start' ? 'starting...' : 'stopping...');
            try {
                const res = await fetch(`${API}/${action}`, { method: 'POST' });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    this._busy = false;
                    this._render(this._status || {}, body.detail || `HTTP ${res.status}`);
                    return;
                }
                this._busy = false;
                this._render(body);
            } catch (e) {
                this._busy = false;
                this._setText(`error -- ${e.message || e}`);
            } finally {
                btn.disabled = false;
            }
        }

        async _put(path, payload) {
            try {
                const res = await fetch(`${API}/${path}`, {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    this._render(this._status || {}, body.detail || `HTTP ${res.status}`);
                    return false;
                }
                this._render(body);
                return true;
            } catch (e) {
                this._setText(`error -- ${e.message || e}`);
                return false;
            }
        }

        async _setBind(select) {
            const previous = this._status ? this._status.bind : 'localhost';
            const value = select.value;
            if (value === 'all' && !window.confirm(
                'Anyone who can reach this device on the network will be able to listen through the RTL-SDR, ' +
                'retune it, and switch on antenna power (bias tee). The SDR Server has no password and no encryption.\n\n' +
                'Allow connections from the whole local network?')) {
                select.value = previous;
                return;
            }
            if (!(await this._put('bind', { bind: value }))) select.value = previous;
        }

        async _setBias(box) {
            if (box.checked && !window.confirm(
                'Antenna power puts DC voltage (about 4.5 V) on the antenna connector at the next start.\n\n' +
                'Use it only with an LNA or active antenna that needs it. It can damage equipment that ' +
                'does not expect DC, and a short on the antenna side can damage the dongle.\n\nTurn it on?')) {
                box.checked = false;
                return;
            }
            if (!(await this._put('bias-tee', { bias_tee: box.checked }))) box.checked = !box.checked;
        }

        _setText(text) {
            const el = this._root.querySelector('[data-rt-status]');
            if (el) el.textContent = text;
        }

        _render(status, error) {
            const wasRunning = !!(this._status && this._status.running);
            this._status = status;
            const wf = this._waterfallView();
            if (wf && wasRunning && !status.running) {
                wf.clear('Server stopped.');
                this._iqSeq = 0;
                this._iqSession = null;
            } else if (wf && !wasRunning && status.running) {
                wf.clear('Waiting for data...');
                this._iqSeq = 0;
                this._iqSession = null;
            }
            const busyOwner = status.dongle_owner && status.dongle_owner !== 'rtltcp' ? status.dongle_owner : null;
            const dot = this._root.querySelector('[data-rt-dot]');
            dot.classList.toggle('pager-status__dot--on', !!status.running);
            dot.classList.toggle('pager-status__dot--busy', !!busyOwner);

            let text = 'idle';
            if (error) text = `error -- ${error}`;
            else if (status.running) {
                text = `serving on ${status.address}:${status.port} -- ${BIND_LABELS[status.bind] || status.bind}`;
                if (status.tuned_hz) text += ` -- tuned ${(status.tuned_hz / 1e6).toFixed(4)} MHz`;
                if (status.bias_tee_active) text += ' -- antenna power ON';
                // Distinguish the configured setting from what a client last asked for.
                if (status.bias_tee_client_request != null) {
                    text += ` -- client requested antenna power ${status.bias_tee_client_request ? 'ON' : 'OFF'}`;
                }
            }
            else if (busyOwner) text = `busy -- the dongle is in use by ${OWNER_LABELS[busyOwner] || busyOwner}`;
            else if (status.last_error) text = `stopped -- ${status.last_error}`;
            this._setText(text);

            const readOnly = !!window.meshpointReadOnly;
            this._root.querySelector('[data-rt-start]').disabled = readOnly || !!status.running || !!busyOwner;
            this._root.querySelector('[data-rt-stop]').disabled = readOnly || !status.running;

            const bind = this._root.querySelector('[data-rt-bind]');
            if (status.bind && document.activeElement !== bind) bind.value = status.bind;
            bind.disabled = readOnly || !!status.running;
            bind.title = status.running ? 'Stop the server to change who can connect' : '';
            const tsOption = bind.querySelector('option[value="tailscale"]');
            tsOption.textContent = status.tailscale_address
                ? `${BIND_LABELS.tailscale} (${status.tailscale_address})`
                : `${BIND_LABELS.tailscale} (Tailscale is not running)`;

            const keep = this._root.querySelector('[data-rt-keep]');
            if (document.activeElement !== keep) keep.checked = !!status.keep_running;

            const dongle = status.dongle || {};
            const capable = !!dongle.bias_tee_capable;
            const dongleEl = this._root.querySelector('[data-rt-dongle]');
            if (!dongle.found) dongleEl.textContent = 'Dongle: no RTL-SDR found on USB';
            else {
                const more = dongle.count > 1 ? ` (+${dongle.count - 1} more)` : '';
                dongleEl.textContent = `Dongle: ${dongle.name}${more} -- antenna power ${capable ? 'available' : 'not available'}`;
            }
            dongleEl.title = dongle.reason || '';

            // Shown only when this dongle can switch antenna power, or when the saved setting is on
            // (so it can be turned off even after swapping to a dongle that cannot).
            const bias = this._root.querySelector('[data-rt-bias]');
            bias.parentElement.style.display = capable || status.bias_tee ? '' : 'none';
            if (document.activeElement !== bias) bias.checked = !!status.bias_tee;
            bias.disabled = readOnly || !!status.running || (!capable && !status.bias_tee);
            bias.parentElement.title = status.running
                ? 'Stop the server to change antenna power'
                : !capable
                    ? `Ignored: ${dongle.reason || 'this dongle has no switchable bias tee'}. Untick to clear the setting.`
                    : 'Put DC power on the antenna connector (bias tee) for an LNA or active antenna. Applied at start; switched off at every stop.';

            const warning = this._root.querySelector('[data-rt-warning]');
            const warnings = [];
            if (status.bind === 'all') {
                // A client can switch antenna power only when the dongle is capable and it is enabled here.
                warnings.push('Open to the local network: anyone who can reach this device can listen and retune' +
                    (capable && status.bias_tee ? ', and switch on antenna power' : '') +
                    '. The SDR Server has no password and no encryption.');
            }
            // Antenna power may still be on: show the backend's note so the operator knows to check.
            const note = status.bias_tee_note || '';
            if (note.includes('may still be on') || note.indexOf('could not switch antenna power off') === 0) {
                warnings.push(`Antenna power: ${note}. Check the antenna connector before attaching equipment.`);
            }
            if (warnings.length) {
                warning.style.display = '';
                warning.textContent = warnings.join(' ');
            } else {
                warning.style.display = 'none';
            }

            this._renderHowTo(status);
            this._renderClients(status);
        }

        _renderHowTo(status) {
            const el = this._root.querySelector('[data-rt-howto]');
            const port = status.port || 1234;
            const host = window.location.hostname;
            const rate = status.sample_rate ? fmtRate(status.sample_rate) : '';
            let target;
            let steps = '';
            if (status.bind === 'tailscale') {
                target = `${status.tailscale_address || '<tailscale address>'}:${port}`;
                steps = '<p>From a computer signed in to the same Tailscale network:</p>';
            } else if (status.bind === 'all') {
                target = `${host}:${port}`;
                steps = '<p>From a computer on the same network:</p>';
            } else {
                target = `localhost:${port}`;
                steps = `<p>Open an SSH tunnel from your computer, and keep it open while you listen:</p>
                         <pre>ssh -N -L ${port}:127.0.0.1:${port} &lt;user&gt;@${esc(host)}</pre>
                         <p>Then, on that computer:</p>`;
            }
            el.innerHTML = `${steps}
                <ul>
                    <li>SDR++: source <b>RTL-TCP</b>, host and port <code>${esc(target)}</code></li>
                    <li>GQRX / GNU Radio (osmosdr): device string <code>rtl_tcp=${esc(target)}</code></li>
                    <li>SDR#: source <b>RTL-SDR (TCP)</b>, <code>${esc(target)}</code></li>
                </ul>
                <p>The client sets frequency, gain and sample rate. Starting values: ${esc(Number(status.frequency_mhz || 0).toFixed(3))} MHz,
                   ${esc(rate)}, gain ${status.gain_db == null ? 'auto' : esc(status.gain_db) + ' dB'}, ppm ${esc(status.ppm || 0)}.
                   One client at a time; about ${esc(((status.sample_rate || 0) * 16 / 1e6).toFixed(0))} Mbit/s at this rate.</p>`;
        }

        _renderClients(status) {
            const clients = status.clients || [];
            this._root.querySelector('[data-rt-count]').textContent = clients.length ? `(${clients.length})` : '';
            const log = this._root.querySelector('[data-rt-clients]');
            if (!status.running) {
                log.innerHTML = '<div class="pager-log__empty">Server stopped.</div>';
            } else if (!clients.length) {
                log.innerHTML = '<div class="pager-log__empty">No client connected.</div>';
            } else {
                log.innerHTML = clients.map((c) => `
                    <div class="pager-row">
                        <span class="pager-row__time">${esc(fmtSince(c.since))}</span>
                        <span class="pager-row__msg">${esc(c.address)}</span>
                    </div>`).join('');
            }
        }
    }

    if (typeof window.registerPageHook !== 'function') {
        console.warn('SDR Server plugin: page hook registry missing');
        return;
    }
    window.registerPageHook({ host: 'rtlsdr', label: 'SDR Server', make: () => new RtlTcpPanel() });
})();
