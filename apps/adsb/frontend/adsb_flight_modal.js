/**
 * Modal showing everything known about one aircraft row clicked in the
 * ADS-B table -- the raw ADS-B fields already in hand (no extra call for
 * those), plus three enrichment lookups dump1090 itself never does. A
 * check of the bundled dump1090 web UI (dump1090/public_html/planeObject.js,
 * script.js) turned up no registration/type/route/photo lookup at all --
 * it only builds plain outbound links to fr24/flightstats/flightaware for
 * the human to click. This modal fetches the same category of data
 * client-side instead, from two free no-auth-required public APIs that
 * allow cross-origin browser requests:
 *   - adsbdb.com -- registration/type/manufacturer/operator by hex, and
 *     the usual route (origin/destination airports) by callsign. (hexdb.io
 *     was used here before; it sends no Access-Control-Allow-Origin header,
 *     so browsers blocked every lookup.)
 *   - planespotters.net -- a real photo of the airframe by hex, when one
 *     of their contributors has one.
 * All three are independent and best-effort: a 404 (aircraft/route/photo
 * not in that service's database, which is common for GA/military/older
 * aircraft) just renders as "not found", not an error.
 */
class AdsbFlightModal {
    constructor() {
        this._overlay = null;
        this._onKeyDown = this._onKeyDown.bind(this);
    }

    show(aircraft, metric) {
        this.close();

        const overlay = document.createElement('div');
        overlay.className = 'pdm-overlay';
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.setAttribute('aria-label', 'Flight detail');

        const modal = document.createElement('div');
        modal.className = 'pdm-modal';
        modal.addEventListener('click', (e) => e.stopPropagation());

        const label = aircraft.flight || aircraft.hex || 'Aircraft';
        modal.innerHTML = `
            <header class="pdm-modal__header">
                <div>
                    <h2 class="pdm-modal__title">${this._esc(label)}</h2>
                    <div class="pdm-modal__meta">${this._esc(aircraft.hex || '')}</div>
                </div>
                <button type="button" class="pdm-modal__close" aria-label="Close">&times;</button>
            </header>
            <div class="pdm-modal__body"></div>
        `;

        const body = modal.querySelector('.pdm-modal__body');
        body.appendChild(this._buildLayer('Flight', this._flightRows(aircraft, !!metric)));
        modal.querySelector('.pdm-modal__close').addEventListener('click', () => this.close());
        overlay.addEventListener('click', () => this.close());
        overlay.appendChild(modal);
        document.body.appendChild(overlay);
        this._overlay = overlay;

        document.addEventListener('keydown', this._onKeyDown);
        modal.querySelector('.pdm-modal__close').focus();

        if (window.AdsbMap3d?.net?.preferences?.lookups === true) {
            this._requests = new AbortController();
            const { signal } = this._requests;
            for (const [label, key, load, value] of [
                ['Aircraft', 'Registration', this._loadAircraft, aircraft.hex],
                ['Route', 'Route', this._loadRoute, aircraft.flight],
                ['Photo', 'Photo', this._loadPhoto, aircraft.hex],
            ]) {
                const layer = this._buildLayer(label, [{ key, val: 'Looking up...' }]);
                body.appendChild(layer);
                load.call(this, value, layer, signal);
            }
        } else {
            body.appendChild(this._buildLayer('Aircraft lookups', [
                { key: 'Off', val: 'Enable aircraft lookups under ADS-B > Outside data to see registration, route and photos.' },
            ]));
        }
    }

    close() {
        this._requests?.abort();
        this._requests = null;
        this._overlay?.querySelector('img.adsb-photo')?.removeAttribute('src');
        document.removeEventListener('keydown', this._onKeyDown);
        if (this._overlay) {
            this._overlay.remove();
            this._overlay = null;
        }
    }

    _onKeyDown(e) {
        // stopImmediatePropagation -- this modal can open on top of another
        // (e.g. AdsbMapModal, when opened from a marker click), and both
        // bind their own Escape handler to `document`; without this, one
        // Escape press would close both instead of just the top one.
        if (e.key === 'Escape') {
            e.stopImmediatePropagation();
            this.close();
        }
    }

    _flightRows(a, metric) {
        const pos = (a.lat != null && a.lon != null) ? `${a.lat.toFixed(3)}, ${a.lon.toFixed(3)}` : 'n/a';
        const alt = a.altitude != null ? `${a.altitude} ${metric ? 'm' : 'ft'}` : 'n/a';
        const speed = a.speed != null ? `${a.speed} ${metric ? 'km/h' : 'kt'}` : 'n/a';
        const track = a.track != null ? `${a.track}°` : 'n/a';
        return [
            { key: 'ICAO hex', val: a.hex || 'n/a' },
            { key: 'Squawk', val: a.squawk || 'n/a' },
            { key: 'Altitude', val: alt },
            { key: 'Speed', val: speed },
            { key: 'Track', val: track },
            { key: 'Position', val: pos },
            { key: 'Messages', val: a.messages != null ? String(a.messages) : 'n/a' },
            { key: 'Seen', val: a.seen != null ? `${a.seen}s ago` : 'n/a' },
        ];
    }

    async _loadAircraft(hex, layer, signal) {
        if (!hex) return this._replaceLayer(layer, [{ key: 'Registration', val: 'no hex' }]);
        try {
            const res = await fetch(`https://api.adsbdb.com/v0/aircraft/${encodeURIComponent(hex.toUpperCase())}`, { signal });
            if (!res.ok) return this._replaceLayer(layer, [{ key: 'Registration', val: 'not found in adsbdb.com' }]);
            const data = ((await res.json()).response || {}).aircraft || {};
            this._replaceLayer(layer, [
                { key: 'Registration', val: data.registration || 'n/a' },
                { key: 'Type', val: data.type || data.icao_type || 'n/a' },
                { key: 'Manufacturer', val: data.manufacturer || 'n/a' },
                { key: 'Operator', val: data.registered_owner || 'n/a' },
            ]);
        } catch (_e) {
            this._replaceLayer(layer, [{ key: 'Registration', val: 'lookup failed' }]);
        }
    }

    async _loadRoute(flight, layer, signal) {
        const callsign = (flight || '').trim();
        if (!callsign) return this._replaceLayer(layer, [{ key: 'Route', val: 'no callsign' }]);
        try {
            const res = await fetch(`https://api.adsbdb.com/v0/callsign/${encodeURIComponent(callsign)}`, { signal });
            if (!res.ok) return this._replaceLayer(layer, [{ key: 'Route', val: 'not found in adsbdb.com' }]);
            const route = ((await res.json()).response || {}).flightroute || {};
            const airport = (a) => (a && a.icao_code ? `${a.icao_code} : ${a.name || a.municipality || ''}` : 'n/a');
            const rows = [
                { key: 'Origin', val: airport(route.origin) },
                { key: 'Destination', val: airport(route.destination) },
            ];
            if (route.airline && route.airline.name) rows.unshift({ key: 'Airline', val: route.airline.name });
            // A callsign is reused across days and legs, so this is the
            // usual route for the callsign, not a confirmed one for this flight.
            rows.push({ key: 'Note', val: 'usual route for this callsign; may not match this flight' });
            this._replaceLayer(layer, rows);
        } catch (_e) {
            this._replaceLayer(layer, [{ key: 'Route', val: 'lookup failed' }]);
        }
    }

    async _loadPhoto(hex, layer, signal) {
        if (!hex) return this._replaceLayer(layer, [{ key: 'Photo', val: 'no hex' }]);
        try {
            const res = await fetch(`https://api.planespotters.net/pub/photos/hex/${encodeURIComponent(hex.toUpperCase())}`, { signal });
            if (!res.ok) return this._replaceLayer(layer, [{ key: 'Photo', val: 'lookup failed' }]);
            const data = await res.json();
            // A late response must never start a thumbnail request after close or replacement.
            if (signal?.aborted) return;
            const photo = (data.photos || [])[0];
            if (!photo || !this._photoUrl(photo.thumbnail_large?.src) || !this._photoUrl(photo.link)) return this._replaceLayer(layer, [{ key: 'Photo', val: 'no photo found' }]);
            this._replaceLayer(layer, [{ el: this._photoRow(photo) }]);
        } catch (_e) {
            this._replaceLayer(layer, [{ key: 'Photo', val: 'lookup failed' }]);
        }
    }

    _photoUrl(value) {
        try {
            const url = new URL(value);
            return url.protocol === 'https:' && (url.hostname === 'planespotters.net'
                || url.hostname.endsWith('.planespotters.net'));
        } catch (_e) { return false; }
    }

    /**
     * A hotlinked photo's thumbnail can fail to load in the browser even
     * when the lookup itself succeeded (CDN hiccup, ad-blocker, extension)
     * -- shown live: registration/route/credit all resolved but the <img>
     * still came up broken. Built with real DOM nodes (not an HTML string)
     * so an `error` listener can swap in a text fallback instead of
     * leaving the ugly broken-image glyph on screen.
     */
    _photoRow(photo) {
        const wrap = document.createElement('div');
        wrap.className = 'pdm-row';

        const link = document.createElement('a');
        link.href = photo.link;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';

        const img = document.createElement('img');
        img.className = 'adsb-photo';
        img.src = photo.thumbnail_large.src;
        img.alt = 'Aircraft photo';
        img.width = photo.thumbnail_large.size.width;
        img.height = photo.thumbnail_large.size.height;
        img.addEventListener('error', () => {
            link.textContent = 'Photo unavailable. View on planespotters.net';
        }, { once: true });

        link.appendChild(img);
        wrap.appendChild(link);

        const credit = this._row('Credit', photo.photographer || 'unknown');
        const source = document.createElement('a');
        source.href = photo.link;
        source.target = '_blank';
        source.rel = 'noopener noreferrer';
        source.textContent = 'planespotters.net';
        credit.append(' ', source);

        const group = document.createElement('div');
        group.appendChild(wrap);
        group.appendChild(credit);
        return group;
    }

    _replaceLayer(layer, rows) {
        if (!this._overlay || !this._overlay.contains(layer)) return; // modal closed/replaced meanwhile
        const rowsEl = layer.querySelector('.pdm-layer__rows');
        rowsEl.innerHTML = '';
        for (const row of rows) {
            if (row.el) {
                rowsEl.appendChild(row.el);
            } else if (row.html) {
                rowsEl.insertAdjacentHTML('beforeend', row.html);
            } else {
                rowsEl.appendChild(this._row(row.key, row.val));
            }
        }
    }

    _buildLayer(label, rows) {
        const layer = document.createElement('section');
        layer.className = 'pdm-layer';
        layer.innerHTML = `<div class="pdm-layer__label">${this._esc(label)}</div>`;
        const rowsEl = document.createElement('div');
        rowsEl.className = 'pdm-layer__rows';
        for (const row of rows) {
            rowsEl.appendChild(this._row(row.key, row.val));
        }
        layer.appendChild(rowsEl);
        return layer;
    }

    _row(key, val) {
        const row = document.createElement('div');
        row.className = 'pdm-row';
        row.innerHTML = `
            <span class="pdm-row__key">${this._esc(key)}:</span>
            <span class="pdm-row__val">${this._esc(val)}</span>
        `;
        return row;
    }

    _esc(str) {
        const el = document.createElement('span');
        el.textContent = str == null ? '' : String(str);
        return el.innerHTML;
    }
}

window.AdsbFlightModal = new AdsbFlightModal();
