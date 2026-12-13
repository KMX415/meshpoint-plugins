/**
 * ADS-B plugin -- Listener tab.
 *
 * Loaded (as <script defer>) into the dashboard by Meshpoint's plugin asset
 * injector when plugins.adsb.enabled is set. Registers an "ADS-B" tab on
 * the Listener page.
 *
 * Start/Stop dump1090 and show the live aircraft table. Unlike PagerPanel's
 * append-only decoded message log (P2000/Pagers/POCSAG/RTL433, each a
 * stream of discrete events), dump1090 hands back a full snapshot of
 * currently-tracked aircraft on every poll of its own `/data.json` (see
 * backend/listener.py), so this renders as a table keyed by ICAO hex that
 * updates in place -- the same shape every other ADS-B web UI (dump1090's
 * own bundled gmap.html, tar1090, etc) uses.
 *
 * Reuses the same panel/status-header markup and CSS classes as
 * PagerPanel (`.pager-status`, `.pager-actions`, `.pager-count`) for a
 * consistent look with the other Listener tabs, plus dedicated `.adsb-*`
 * table styles (adsb_panel.css).
 *
 * Only one of Radio/P2000/Pagers/POCSAG/RTL433/ACARS/DAB+/ADS-B can hold
 * the RTL-SDR dongle at a time -- see src/audio/sdr_registry.py.
 */
(function () {
    'use strict';

    class AdsbPanel {
        constructor() {
            this._apiPrefix = '/api/adsb';
            this._root = null;
            this._statusTimer = null;
            this._aircraft = [];
            this._metric = true;
            this._metricSynced = false;
        }

        mount(root) {
            this._root = root;
            this._root.innerHTML = `
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">ADS-B</div>
                        <div class="panel__body pager-controls">
                            <div class="pager-status" data-adsb-status>
                                <span class="pager-status__dot" data-adsb-dot></span>
                                <span data-adsb-status-text>idle</span>
                            </div>
                            <div class="pager-actions">
                                <label class="adsb-metric-toggle">
                                    <input type="checkbox" data-adsb-metric checked>
                                    Metric units
                                </label>
                                <label class="adsb-metric-toggle"
                                       title="Keep tracking with this tab closed (no 10-minute auto-stop). Holds the RTL-SDR dongle until you press Stop.">
                                    <input type="checkbox" data-adsb-keep-running>
                                    Keep running
                                </label>
                                <button class="terminal-button" type="button" data-adsb-start>Start listening</button>
                                <button class="terminal-button" type="button" data-adsb-stop>Stop</button>
                                <button class="terminal-button" type="button" data-adsb-map title="Show aircraft on a map" disabled>
                                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align: -2px; margin-right: 4px;">
                                        <polygon points="1 6 1 22 8 18 16 22 23 18 23 2 16 6 8 2 1 6"/>
                                        <line x1="8" y1="2" x2="8" y2="18"/>
                                        <line x1="16" y1="6" x2="16" y2="22"/>
                                    </svg>Map
                                </button>
                                <button class="terminal-button" type="button" data-adsb-map3d title="Show aircraft on a 3D terrain map" disabled>
                                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align: -2px; margin-right: 4px;">
                                        <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>
                                        <polyline points="3.27 6.96 12 12.01 20.73 6.96"/>
                                        <line x1="12" y1="22.08" x2="12" y2="12"/>
                                    </svg>3D map
                                </button>
                            </div>
                            <details data-adsb-privacy>
                                <summary>Outside data</summary>
                                <p>These choices apply to this browser across the aircraft table and both maps.</p>
                                <label><input type="checkbox" data-adsb-opt="map"> Map data</label>
                                <p>OpenStreetMap (2D), AWS and OpenFreeMap (3D) receive requests for tiles in the area you view. This can reveal the approximate receiver area.</p>
                                <label><input type="checkbox" data-adsb-opt="lookups"> Aircraft lookups</label>
                                <p>Send aircraft hex codes to adsbdb.com and planespotters.net for identification and photos, and callsigns to adsbdb.com for routes.</p>
                            </details>
                        </div>
                    </div>
                </section>
                <section class="lsn-section">
                    <div class="panel">
                        <div class="panel__header">Aircraft <span class="pager-count" data-adsb-count></span></div>
                        <div class="panel__body lsn-panel-body">
                            <div class="adsb-table-wrap">
                                <table class="adsb-table">
                                    <thead>
                                        <tr>
                                            <th>ICAO</th>
                                            <th>Flight</th>
                                            <th>Squawk</th>
                                            <th>Altitude</th>
                                            <th>Speed</th>
                                            <th>Track</th>
                                            <th>Position</th>
                                            <th>Msgs</th>
                                            <th>Seen</th>
                                        </tr>
                                    </thead>
                                    <tbody data-adsb-body>
                                        <tr class="adsb-table__empty"><td colspan="9">No aircraft yet.</td></tr>
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </div>
                </section>
            `;
            this._syncPrivacy = () => {
                for (const input of root.querySelectorAll('[data-adsb-opt]')) {
                    input.checked = !!window.AdsbMap3d?.net?.preferences?.[input.dataset.adsbOpt];
                }
            };
            for (const input of root.querySelectorAll('[data-adsb-opt]')) {
                input.addEventListener('change', () => {
                    window.AdsbMapModal?.close();
                    window.AdsbMap3dModal?.close();
                    window.AdsbMap3d.net.preferences.set(input.dataset.adsbOpt, input.checked);
                });
            }
            this._root.querySelector('[data-adsb-start]').addEventListener('click', () => this._start());
            this._root.querySelector('[data-adsb-stop]').addEventListener('click', () => this._stop());
            this._root.querySelector('[data-adsb-keep-running]')
                .addEventListener('change', (e) => this._setKeepRunning(e.target));
        this._root.querySelector('[data-adsb-keep-running]').disabled = !!window.meshpointReadOnly;
            this._root.querySelector('[data-adsb-map]').addEventListener('click', () => window.AdsbMapModal.show());
            this._root.querySelector('[data-adsb-map3d]').addEventListener('click', () => window.AdsbMap3dModal.show());
            this._root.querySelector('[data-adsb-body]').addEventListener('click', (e) => this._onRowClick(e));
        }

        show() {
            this._syncPrivacy();
            window.addEventListener('adsb-privacy-change', this._syncPrivacy);
            this._refresh();
            this._statusTimer = setInterval(() => this._refresh(), 2000);
        }

        hide() {
            window.removeEventListener('adsb-privacy-change', this._syncPrivacy);
            window.AdsbMapModal?.close();
            window.AdsbMap3dModal?.close();
            window.AdsbFlightModal?.close();
            clearInterval(this._statusTimer);
            this._statusTimer = null;
        }

        async _start() {
            const btn = this._root.querySelector('[data-adsb-start]');
            const metric = this._root.querySelector('[data-adsb-metric]').checked;
            btn.disabled = true;
            try {
                const res = await fetch(`${this._apiPrefix}/start`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ metric }),
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    this._showError(err.detail || `HTTP ${res.status}`);
                }
            } catch (e) {
                this._showError(e.message);
            } finally {
                btn.disabled = false;
                this._refresh();
            }
        }

        async _stop() {
            try {
                await fetch(`${this._apiPrefix}/stop`, { method: 'POST' });
            } catch (_e) { /* ignore -- status poll will reflect reality */ }
            this._refresh();
        }

        async _setKeepRunning(box) {
        if (window.meshpointReadOnly) return;
            box.disabled = true;
            try {
                const res = await fetch(`${this._apiPrefix}/keep-running`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ keep_running: box.checked }),
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    box.checked = !box.checked;
                    this._showError(err.detail || `HTTP ${res.status}`);
                }
            } catch (e) {
                box.checked = !box.checked;
                this._showError(e.message);
            } finally {
                box.disabled = !!window.meshpointReadOnly;
                this._refresh();
            }
        }

        async _refresh() {
            try {
                const res = await fetch(`${this._apiPrefix}/status`);
                if (!res.ok) return;
                const status = await res.json();
                this._render(status);
            } catch (_e) { /* transient network hiccup -- next poll retries */ }
        }

        _render(status) {
            const dot = this._root.querySelector('[data-adsb-dot]');
            const text = this._root.querySelector('[data-adsb-status-text]');
            const startBtn = this._root.querySelector('[data-adsb-start]');
            // Only the RTL-SDR dongle's ACTUAL owner can be "busy" from this
            // tab's point of view -- if dongle_owner === 'adsb', that's just
            // us running, not something else in the way.
            const busyOwner = (status.dongle_owner && status.dongle_owner !== 'adsb')
                ? status.dongle_owner : null;

            if (dot) {
                dot.classList.toggle('pager-status__dot--on', !!status.running);
                dot.classList.toggle('pager-status__dot--busy', !!busyOwner);
            }
            if (text) {
                if (status.running) {
                    text.textContent = 'tracking 1090 MHz';
                } else if (status.restarting) {
                    text.textContent = 'dump1090 stopped unexpectedly -- restarting…';
                } else if (busyOwner) {
                    const labels = { p2000: 'P2000', pagers: 'Pagers', pocsag: 'POCSAG', rtl433: 'RTL433', acars: 'ACARS', dab: 'DAB+', radio: 'Radio' };
                    text.textContent = `busy -- in use by ${labels[busyOwner] || busyOwner}`;
                } else if (status.last_error) {
                    text.textContent = `stopped -- ${status.last_error}`;
                } else {
                    text.textContent = 'idle';
                }
            }
            if (startBtn) startBtn.disabled = !!status.running || !!busyOwner || !!status.restarting;
            const metricCb = this._root.querySelector('[data-adsb-metric]');
            if (metricCb) {
                // Only meaningful before Start -- dump1090's units are fixed
                // for the life of the process, so don't let the checkbox
                // imply toggling it live would do anything.
                metricCb.disabled = !!status.running || !!busyOwner;
                // Show the saved preference once, then leave the box to the user until
                // Start; while running it shows the units dump1090 was started with.
                if (status.running || !this._metricSynced) metricCb.checked = !!status.metric;
                this._metricSynced = true;
            }

            const keepBox = this._root.querySelector('[data-adsb-keep-running]');
            if (keepBox && !keepBox.disabled) keepBox.checked = !!status.keep_running;

            const countEl = this._root.querySelector('[data-adsb-count]');
            if (countEl) countEl.textContent = status.aircraft_count ? `(${status.aircraft_count})` : '';
            const mapBtn = this._root.querySelector('[data-adsb-map]');
            if (mapBtn) mapBtn.disabled = !status.aircraft_count;
            const map3dBtn = this._root.querySelector('[data-adsb-map3d]');
            if (map3dBtn) map3dBtn.disabled = !status.aircraft_count;

            const body = this._root.querySelector('[data-adsb-body]');
            if (!body) return;
            const aircraft = status.aircraft || [];
            this._aircraft = aircraft;
            this._metric = !!status.metric;
            if (aircraft.length === 0) {
                body.innerHTML = '<tr class="adsb-table__empty"><td colspan="9">No aircraft yet.</td></tr>';
                return;
            }
            body.innerHTML = aircraft.map((a) => this._rowHtml(a, !!status.metric)).join('');
        }

        _onRowClick(e) {
            const row = e.target.closest('tr[data-adsb-hex]');
            if (!row || !window.AdsbFlightModal) return;
            const hex = row.getAttribute('data-adsb-hex');
            const aircraft = this._aircraft.find((a) => a.hex === hex);
            if (aircraft) window.AdsbFlightModal.show(aircraft, this._metric);
        }

        _rowHtml(a, metric) {
            const pos = (a.lat != null && a.lon != null)
                ? `${a.lat.toFixed(3)}, ${a.lon.toFixed(3)}` : '';
            const alt = a.altitude != null ? `${a.altitude} ${metric ? 'm' : 'ft'}` : '';
            const speed = a.speed != null ? `${a.speed} ${metric ? 'km/h' : 'kt'}` : '';
            const track = a.track != null ? `${a.track}°` : '';
            return `
                <tr class="adsb-table__row" data-adsb-hex="${this._esc(a.hex || '')}">
                    <td class="adsb-table__hex">${this._esc(a.hex || '')}</td>
                    <td>${this._esc(a.flight || '')}</td>
                    <td>${this._esc(a.squawk || '')}</td>
                    <td>${this._esc(alt)}</td>
                    <td>${this._esc(speed)}</td>
                    <td>${this._esc(track)}</td>
                    <td>${this._esc(pos)}</td>
                    <td>${this._esc(a.messages != null ? a.messages : '')}</td>
                    <td>${this._esc(a.seen != null ? `${a.seen}s` : '')}</td>
                </tr>
            `;
        }

        _showError(msg) {
            const text = this._root.querySelector('[data-adsb-status-text]');
            if (text) text.textContent = msg;
        }

        _esc(str) {
            const el = document.createElement('span');
            el.textContent = str == null ? '' : String(str);
            return el.innerHTML;
        }
    }

    if (typeof window.registerPageHook !== 'function') {
        console.warn('ADS-B plugin: page hook registry missing');
        return;
    }

    // Lives on the RTL-SDR Plugins page (plugins/apps/rtlsdr/) via the
    // "hook" seam, not the built-in Listener page's tabbar. The map/
    // flight-detail modals are unaffected either way -- both are
    // singletons appending directly to document.body, independent of
    // wherever AdsbPanel itself is mounted.
    window.registerPageHook({
        host: 'rtlsdr',
        label: 'ADS-B',
        make: () => new AdsbPanel(),
    });
})();
