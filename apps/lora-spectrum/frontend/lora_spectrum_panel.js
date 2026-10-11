/*
 * LoRa Spectrum plugin -- RTL-SDR page tab.
 *
 * Polls the plugin's /api/lora-spectrum endpoints: a scrolling waterfall of the
 * region's LoRa allocation, a log of detected bursts, and a history of the
 * frequencies where activity was seen. Experimental: detection is energy-based and
 * does not identify protocols yet (every entry reads "unknown").
 */
(function () {
    'use strict';

    if (typeof window.registerPageHook !== 'function') {
        console.warn('LoRa Spectrum plugin: page hook registry missing');
        return;
    }

    const API = '/api/lora-spectrum';
    const HEIGHT = 200;
    const DYNAMIC_RANGE_DB = 40;

    function palette(t) {
        // navy -> blue -> cyan -> yellow -> red
        const stops = [[0, 0, 40], [0, 60, 200], [0, 220, 220], [255, 230, 0], [255, 40, 0]];
        const x = Math.min(1, Math.max(0, t)) * (stops.length - 1);
        const i = Math.min(stops.length - 2, Math.floor(x));
        const f = x - i;
        return stops[i].map((c, k) => Math.round(c + (stops[i + 1][k] - c) * f));
    }

    class LoraSpectrumPanel {
        constructor() {
            this._root = null;
            this._fastTimer = null;
            this._slowTimer = null;
            this._seq = 0;
            this._cols = 0;
            this._band = null;
            this._bandsLoaded = false;
            this._settingsLoaded = false;
        }

        mount(root) {
            this._root = root;
            root.innerHTML = `
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">LoRa Spectrum (experimental)</div>
                        <div class="panel__body lsp-controls">
                            <div data-lsp-status>idle</div>
                            <label class="lsn-field">Mode
                                <select data-lsp-mode>
                                    <option value="sweep">Sweep the whole band</option>
                                    <option value="calibrate">Calibrate on the concentrator channel</option>
                                </select></label>
                            <label class="lsn-field">Region
                                <select data-lsp-region></select></label>
                            <label class="lsn-field">Sweep time (s)
                                <input type="number" min="0.5" max="60" step="0.5" data-lsp-interval></label>
                            <label class="lsn-field">Gain (dB, 0 = auto)
                                <input type="number" min="0" max="50" step="1" data-lsp-gain></label>
                            <label class="lsn-field">Threshold (dB)
                                <input type="number" min="3" max="30" step="1" data-lsp-threshold></label>
                            <button class="terminal-button" type="button" data-lsp-start>Start</button>
                            <button class="terminal-button" type="button" data-lsp-stop>Stop</button>
                            <button class="terminal-button" type="button" data-lsp-clear>Clear history</button>
                            <div class="lsp-error" data-lsp-error></div>
                        </div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Waterfall <span data-lsp-hover></span></div>
                        <div class="panel__body">
                            <canvas class="lsp-waterfall" height="${HEIGHT}" data-lsp-canvas
                                aria-label="LoRa band waterfall"></canvas>
                            <div class="lsp-axis"><span data-lsp-lo></span><span data-lsp-mid></span><span data-lsp-hi></span></div>
                        </div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Dongle calibration</div>
                        <div class="panel__body">
                            <div data-lsp-cal>Waiting for decoded packets to compare against.</div>
                            <button class="terminal-button" type="button" data-lsp-cal-reset>Reset calibration</button>
                        </div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Recent bursts</div>
                        <div class="panel__body"><div data-lsp-events>No activity detected yet.</div></div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Frequencies seen</div>
                        <div class="panel__body"><div data-lsp-history>Nothing recorded yet.</div></div>
                    </div>
                </section>
            `;
            this._canvas = root.querySelector('[data-lsp-canvas]');
            this._ctx = this._canvas.getContext('2d');
            this._q = (sel) => root.querySelector(sel);
            this._q('[data-lsp-start]').addEventListener('click', () => this._start());
            this._q('[data-lsp-stop]').addEventListener('click', () => this._post('/stop'));
            this._q('[data-lsp-clear]').addEventListener('click', () => this._post('/clear'));
            this._q('[data-lsp-cal-reset]').addEventListener('click', () => this._post('/calibration/reset'));
            this._canvas.addEventListener('mousemove', (ev) => this._hover(ev));
            this._canvas.addEventListener('mouseleave', () => { this._q('[data-lsp-hover]').textContent = ''; });
        }

        show() {
            this._refreshSlow();
            this._refreshFast();
            this._fastTimer = setInterval(() => this._refreshFast(), 1000);
            this._slowTimer = setInterval(() => this._refreshSlow(), 3000);
        }

        hide() {
            clearInterval(this._fastTimer);
            clearInterval(this._slowTimer);
            this._fastTimer = this._slowTimer = null;
        }

        _esc(value) {
            return String(value).replace(/[&<>"']/g, (c) => (
                {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
        }

        _mhz(hz) { return (hz / 1e6).toFixed(3); }

        async _get(path) {
            const res = await fetch(API + path);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            return res.json();
        }

        async _post(path, body) {
            const options = {method: 'POST'};
            if (body) {
                options.headers = {'Content-Type': 'application/json'};
                options.body = JSON.stringify(body);
            }
            try {
                const res = await fetch(API + path, options);
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    this._showError(err.detail || `HTTP ${res.status}`);
                } else {
                    this._showError('');
                }
            } catch (e) {
                this._showError(e.message);
            }
            this._refreshSlow();
        }

        _showError(text) {
            this._q('[data-lsp-error]').textContent = typeof text === 'string' ? text : JSON.stringify(text);
        }

        _start() {
            const num = (sel) => Number(this._q(sel).value);
            this._seq = 0;
            this._post('/start', {
                mode: this._q('[data-lsp-mode]').value,
                region: this._q('[data-lsp-region]').value,
                interval_s: num('[data-lsp-interval]'),
                gain_db: num('[data-lsp-gain]'),
                threshold_db: num('[data-lsp-threshold]'),
            });
        }

        async _refreshSlow() {
            try {
                if (!this._bandsLoaded) await this._loadBands();
                const [status, events, history, cal] = await Promise.all([
                    this._get('/status'), this._get('/events?limit=25'), this._get('/history'),
                    this._get('/calibration')]);
                this._renderStatus(status);
                this._renderCalibration(cal);
                this._renderEvents(events.events);
                this._renderHistory(history.channels);
            } catch (e) {
                this._showError(e.message);
            }
        }

        async _loadBands() {
            const data = await this._get('/bands');
            this._q('[data-lsp-region]').innerHTML = data.bands.map(
                (b) => `<option value="${this._esc(b.region)}">${this._esc(b.name)}</option>`).join('');
            this._bandsLoaded = true;
        }

        _renderStatus(s) {
            const text = s.running
                ? `${s.mode === 'calibrate' ? 'Calibrating' : 'Sweeping'} ${s.band.name}: ${s.sweeps} sweeps, noise floor ${s.noise_floor_db ?? '--'} dB`
                : (s.owner ? `Stopped (dongle in use by ${s.owner})` : 'Stopped');
            this._q('[data-lsp-status]').textContent = text;
            if (s.last_error) this._showError(s.last_error);
            if (!this._settingsLoaded) {
                this._q('[data-lsp-region]').value = s.settings.region;
                this._q('[data-lsp-interval]').value = s.settings.interval_s;
                this._q('[data-lsp-gain]').value = s.settings.gain_db;
                this._q('[data-lsp-threshold]').value = s.settings.threshold_db;
                this._settingsLoaded = true;
            }
            this._setBand(s.band);
        }

        _setBand(band) {
            this._band = band;
            this._q('[data-lsp-lo]').textContent = `${this._mhz(band.lo_hz)} MHz`;
            this._q('[data-lsp-mid]').textContent = `${this._mhz((band.lo_hz + band.hi_hz) / 2)}`;
            this._q('[data-lsp-hi]').textContent = `${this._mhz(band.hi_hz)} MHz`;
        }

        _renderCalibration(cal) {
            const el = this._q('[data-lsp-cal]');
            if (!cal.packets_settled && !cal.channel_samples) {
                el.textContent = 'Waiting for decoded packets to compare against.';
                return;
            }
            const sign = (v) => `${v > 0 ? '+' : ''}${v}`;
            let ppm = cal.ppm === null
                ? `Not enough samples yet (${cal.n} raw, ${cal.referenced_n || 0} referenced).`
                : `Dongle reads ${sign(cal.ppm)} ppm (spread ${cal.spread_ppm} ppm, ${cal.n} samples, `
                    + (cal.source === 'referenced' ? 'referenced to the concentrator).' : 'raw: includes the transmitters\' own error).');
            if (cal.source === 'referenced' && cal.raw_ppm !== null) {
                ppm += ` Raw, without the reference: ${sign(cal.raw_ppm)} ppm.`;
            }
            const rows = cal.curve.map((r) => `<tr><td>${r.rssi_from === null ? 'unknown'
                : `${r.rssi_from} to ${r.rssi_from + 5}`}</td><td>${r.packets}</td><td>${r.seen}</td>`
                + `<td>${Math.round(r.rate * 100)}%</td></tr>`).join('');
            el.innerHTML = `<div>${this._esc(ppm)}</div><table class="lsp-table"><tr><th>RSSI dBm</th>`
                + `<th>Packets</th><th>Seen by dongle</th><th>Rate</th></tr>${rows}</table>`;
        }

        _renderEvents(events) {
            const el = this._q('[data-lsp-events]');
            if (!events.length) { el.textContent = 'No activity detected yet.'; return; }
            el.innerHTML = '<table class="lsp-table"><tr><th>Time</th><th>MHz</th><th>Width kHz</th><th>Peak dB</th><th>SNR dB</th></tr>'
                + events.map((e) => `<tr><td>${this._esc(new Date(e.t * 1000).toLocaleTimeString())}</td>`
                    + `<td>${this._mhz(e.freq_hz)}</td><td>${Math.round(e.width_hz / 1000)}</td>`
                    + `<td>${e.peak_db}</td><td>${e.snr_db}</td></tr>`).join('')
                + '</table>';
        }

        _renderHistory(channels) {
            const el = this._q('[data-lsp-history]');
            if (!channels.length) { el.textContent = 'Nothing recorded yet.'; return; }
            el.innerHTML = '<table class="lsp-table"><tr><th>MHz</th><th>Region</th><th>Bursts</th><th>Last seen</th><th>Protocol</th></tr>'
                + channels.slice(0, 100).map((c) => `<tr><td>${this._mhz(c.freq_hz)}</td><td>${this._esc(c.region)}</td>`
                    + `<td>${c.count}</td><td>${this._esc(new Date(c.last_seen * 1000).toLocaleString())}</td>`
                    + `<td>${this._esc(c.protocol)}</td></tr>`).join('')
                + '</table>';
        }

        async _refreshFast() {
            try {
                const data = await this._get(`/waterfall?since=${this._seq}`);
                if (data.seq < this._seq) { this._seq = 0; return; }
                this._seq = data.seq;
                this._setBand(data.band);
                this._draw(data.rows, data.columns, data.noise_floor_db);
            } catch (_e) { /* the slow poll surfaces errors */ }
        }

        _draw(rows, cols, floor) {
            if (!rows.length) return;
            if (this._canvas.width !== cols) {
                this._canvas.width = cols;
                this._ctx.fillStyle = '#000028';
                this._ctx.fillRect(0, 0, cols, HEIGHT);
            }
            const base = typeof floor === 'number' ? floor : -60;
            for (const row of rows) {
                this._ctx.drawImage(this._canvas, 0, 1);
                const image = this._ctx.createImageData(cols, 1);
                for (let x = 0; x < cols; x++) {
                    const [r, g, b] = palette((row.v[x] - base) / DYNAMIC_RANGE_DB);
                    image.data.set([r, g, b, 255], x * 4);
                }
                this._ctx.putImageData(image, 0, 0);
            }
        }

        _hover(ev) {
            if (!this._band) return;
            const rect = this._canvas.getBoundingClientRect();
            const frac = Math.min(1, Math.max(0, (ev.clientX - rect.left) / rect.width));
            const hz = this._band.lo_hz + frac * (this._band.hi_hz - this._band.lo_hz);
            this._q('[data-lsp-hover]').textContent = `${this._mhz(hz)} MHz`;
        }
    }

    window.registerPageHook({
        host: 'rtlsdr',
        label: 'LoRa Spectrum',
        make: () => new LoraSpectrumPanel(),
    });
})();
