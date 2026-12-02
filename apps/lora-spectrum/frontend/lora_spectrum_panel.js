/*
 * LoRa Spectrum plugin -- RTL-SDR page tab.
 *
 * Polls the plugin's /api/lora-spectrum endpoints: a scrolling waterfall of the
 * region's LoRa allocation, a log of detected bursts, and survey reports with a
 * fixed row per channel slot. Detection is energy-based; protocol labels come from
 * the channel plan and the concentrator's decodes, with their evidence on hover.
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
            this._slotRows = null;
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
                                    <option value="survey">Survey (occupancy report)</option>
                                </select></label>
                            <div class="lsp-survey-fields" data-lsp-survey-fields hidden>
                                <label class="lsn-field">Duration (minutes, blank = until stopped)
                                    <input type="number" min="1" max="10080" step="1" data-lsp-duration></label>
                                <label class="lsn-field">Label
                                    <input type="text" maxlength="80" data-lsp-label></label>
                                <label class="lsn-field">Location
                                    <input type="text" maxlength="120" data-lsp-location></label>
                                <label class="lsn-field">Antenna
                                    <input type="text" maxlength="120" data-lsp-antenna></label>
                                <label class="lsn-field">Notes
                                    <textarea maxlength="1000" rows="2" data-lsp-notes></textarea></label>
                            </div>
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
                        <div class="panel__header">Survey</div>
                        <div class="panel__body">
                            <div data-lsp-survey>No survey run yet.</div>
                            <div data-lsp-surveys></div>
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
            `;
            this._canvas = root.querySelector('[data-lsp-canvas]');
            this._ctx = this._canvas.getContext('2d');
            this._q = (sel) => root.querySelector(sel);
            this._q('[data-lsp-start]').addEventListener('click', () => this._start());
            this._q('[data-lsp-stop]').addEventListener('click', () => this._post('/stop'));
            this._q('[data-lsp-clear]').addEventListener('click', () => this._post('/clear'));
            this._q('[data-lsp-cal-reset]').addEventListener('click', () => this._post('/calibration/reset'));
            this._q('[data-lsp-mode]').addEventListener('change', () => this._syncMode());
            this._q('[data-lsp-surveys]').addEventListener('click', (ev) => this._surveyAction(ev));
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

        _syncMode() {
            this._q('[data-lsp-survey-fields]').hidden = this._q('[data-lsp-mode]').value !== 'survey';
        }

        _start() {
            const num = (sel) => Number(this._q(sel).value);
            const text = (sel) => this._q(sel).value.trim();
            const survey = this._q('[data-lsp-mode]').value === 'survey';
            const minutes = text('[data-lsp-duration]');
            this._seq = 0;
            this._post('/start', {
                ...(survey ? {
                    duration_min: minutes === '' ? null : Number(minutes),
                    label: text('[data-lsp-label]'), location: text('[data-lsp-location]'),
                    antenna: text('[data-lsp-antenna]'), notes: text('[data-lsp-notes]'),
                } : {}),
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
                const [status, events, cal, current, saved] = await Promise.all([
                    this._get('/status'), this._get('/events?limit=25'),
                    this._get('/calibration'), this._get('/survey/current'), this._get('/surveys')]);
                this._renderStatus(status);
                this._renderSurvey(current, saved.surveys);
                this._renderCalibration(cal);
                this._renderEvents(events.events);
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
            const verb = {calibrate: 'Calibrating', survey: 'Surveying'}[s.mode] || 'Sweeping';
            const text = s.running
                ? `${verb} ${s.band.name}: ${s.sweeps} sweeps, noise floor ${s.noise_floor_db ?? '--'} dB`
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

        _duration(sec) {
            const m = Math.round(sec / 60);
            return m < 120 ? `${m} min` : `${(m / 60).toFixed(1)} h`;
        }

        _slotTable(el, channels) {
            // Every slot has a row, in slot order, for as long as the panel is open; each poll only rewrites
            // the cells whose values changed. Occupied slots are bold.
            if (!this._slotRows || !el.querySelector('tbody')) {
                el.innerHTML = '<div class="lsp-scroll"><table class="lsp-table"><thead><tr><th>Slot</th><th>MHz</th>'
                    + '<th>Duty %</th><th>Bursts</th><th>Mean peak dB</th><th>Max dB</th><th>Protocol</th></tr></thead>'
                    + '<tbody></tbody></table></div>'
                    + '<div class="lsp-note">All slots of the 250 kHz Meshtastic grid. Hover a protocol for its evidence: '
                    + '"confirmed" means the concentrator decoded a packet there; "likely" and "guess" come from the '
                    + 'channel plan only.</div>';
                this._slotRows = new Map();
            }
            const body = el.querySelector('tbody');
            const set = (cell, text) => { if (cell.textContent !== text) cell.textContent = text; };
            for (const c of channels) {
                let row = this._slotRows.get(c.slot);
                if (!row) {
                    row = {tr: document.createElement('tr'), cells: []};
                    for (let i = 0; i < 7; i++) row.cells.push(row.tr.appendChild(document.createElement('td')));
                    this._slotRows.set(c.slot, row);
                    body.appendChild(row.tr);
                }
                const [slot, mhz, duty, bursts, mean, max, proto] = row.cells;
                set(slot, String(c.slot));
                set(mhz, this._mhz(c.freq_hz));
                set(duty, (c.duty * 100).toFixed(1));
                set(bursts, String(c.bursts));
                set(mean, String(c.mean_peak_db));
                set(max, String(c.max_db));
                set(proto, c.confidence === 'confirmed' ? c.protocol : `${c.protocol} (${c.confidence})`);
                const cls = `lsp-proto lsp-proto--${c.confidence}`;
                if (proto.className !== cls) proto.className = cls;
                const why = (c.why || []).join('\n');
                if (proto.title !== why) proto.title = why;
                const rowCls = c.occupied ? 'lsp-occupied' : '';
                if (row.tr.className !== rowCls) row.tr.className = rowCls;
            }
        }

        _channelTable(channels) {
            const flagged = channels.some((c) => 'occupied' in c);    // surveys saved before 0.4.1 have no flag
            const top = channels.filter((c) => (flagged ? c.occupied : c.active_sweeps > 0))
                .sort((a, b) => b.duty - a.duty).slice(0, 15);
            if (!top.length) {
                const best = channels.reduce((m, c) => (c.duty > m ? c.duty : m), 0);
                return `<div>No channel was busier than noise alone would make it (busiest: ${(best * 100).toFixed(1)}% of sweeps).</div>`;
            }
            const slotted = top.some((c) => c.slot);
            return `<table class="lsp-table"><tr>${slotted ? '<th>Slot</th>' : ''}<th>MHz</th><th>Duty %</th><th>Bursts</th>`
                + '<th>Mean peak dB</th><th>Max dB</th><th>Protocol</th></tr>'
                + top.map((c) => `<tr>${slotted ? `<td>${c.slot || ''}</td>` : ''}<td>${this._mhz(c.freq_hz)}</td><td>${(c.duty * 100).toFixed(1)}</td>`
                    + `<td>${c.bursts}</td><td>${c.mean_peak_db}</td><td>${c.max_db}</td>`
                    + `${this._protocolCell(c, c.why)}</tr>`).join('')
                + '</table>';
        }

        _groupTable(groups) {
            if (!groups || !groups.length) return '';
            return '<div>Channel-plan groups: where energy was, not what sent it.</div>'
                + '<table class="lsp-table"><tr><th>Group</th><th>Occupancy %</th><th>Busiest channel</th></tr>'
                + groups.map((g) => `<tr><td>${this._esc(g.name)}</td><td>${g.occupancy_pct.toFixed(1)}</td>`
                    + `<td>${this._mhz(g.busiest_mhz * 1e6)} (${g.busiest_pct.toFixed(1)}%)</td></tr>`).join('')
                + '</table>';
        }

        _protocolCell(item, evidence) {
            const why = (evidence || []).join('\n');
            const tag = item.confidence === 'confirmed' ? '' : ` (${item.confidence})`;
            return `<td class="lsp-proto lsp-proto--${this._esc(item.confidence)}" title="${this._esc(why)}">`
                + `${this._esc(item.protocol)}${this._esc(tag)}</td>`;
        }

        _metaLine(meta) {
            return [meta.label, meta.location, meta.antenna].filter(Boolean).map((v) => this._esc(v)).join(' / ');
        }

        _renderSurvey(current, saved) {
            const el = this._q('[data-lsp-survey]');
            if (!el.querySelector('[data-lsp-sv-head]')) {
                el.innerHTML = '<div data-lsp-sv-head>No survey run yet.</div><div data-lsp-sv-slots></div>'
                    + '<div data-lsp-sv-groups></div>';
                this._slotRows = null;
            }
            const run = current.running ? current : current.last;
            let head = 'No survey run yet.';
            if (current.running) {
                const total = current.requested_duration_s;
                const left = total ? `, ${this._duration(Math.max(0, total - current.elapsed_s))} left` : '';
                head = `Running: ${this._duration(current.elapsed_s)} elapsed${left}, `
                    + `${current.sweeps} sweeps. ${this._metaLine(current.meta)}`;
            } else if (current.last) {
                const r = current.last;
                head = `Last survey: ${this._esc(r.id)} (${this._esc(r.stopped_reason)}), `
                    + `${this._duration(r.duration_s)}, ${r.sweeps} sweeps, ${r.occupied_buckets} occupied channels`
                    + `${r.occupied_cutoff ? ` (duty at least ${(r.occupied_cutoff * 100).toFixed(1)}%)` : ''}. `
                    + this._metaLine(r.meta);
            }
            const headEl = el.querySelector('[data-lsp-sv-head]');
            if (headEl.innerHTML !== head) headEl.innerHTML = head;
            const channels = run ? run.channels : [];
            const slots = el.querySelector('[data-lsp-sv-slots]');
            if (channels.some((c) => c.slot)) {
                this._slotTable(slots, channels);
            } else {
                this._slotRows = null;
                const html = run ? this._channelTable(channels) : '';
                if (slots.innerHTML !== html) slots.innerHTML = html;
            }
            const groups = el.querySelector('[data-lsp-sv-groups]');
            const ghtml = run ? this._groupTable(run.groups) : '';
            if (groups.innerHTML !== ghtml) groups.innerHTML = ghtml;
            const list = this._q('[data-lsp-surveys]');
            list.innerHTML = saved.length
                ? '<table class="lsp-table"><tr><th>Started</th><th>Label</th><th>Length</th><th>Sweeps</th>'
                    + '<th>Active</th><th></th></tr>'
                    + saved.map((r) => `<tr><td>${this._esc(new Date(r.started_at * 1000).toLocaleString())}</td>`
                        + `<td>${this._esc(r.label)}</td><td>${this._duration(r.duration_s)}</td>`
                        + `<td>${r.sweeps}</td><td>${r.occupied_buckets}</td><td>`
                        + `<a href="${API}/surveys/${encodeURIComponent(r.id)}/csv">CSV</a> `
                        + `<a href="${API}/surveys/${encodeURIComponent(r.id)}" target="_blank" rel="noopener">JSON</a> `
                        + `<button class="terminal-button" type="button" data-lsp-del="${this._esc(r.id)}">Delete</button>`
                        + '</td></tr>').join('')
                    + '</table>'
                : '';
        }

        async _surveyAction(ev) {
            const id = ev.target.getAttribute && ev.target.getAttribute('data-lsp-del');
            if (!id || !window.confirm(`Delete ${id}?`)) return;
            try {
                const res = await fetch(`${API}/surveys/${encodeURIComponent(id)}`, {method: 'DELETE'});
                this._showError(res.ok ? '' : `HTTP ${res.status}`);
            } catch (e) {
                this._showError(e.message);
            }
            this._refreshSlow();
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
