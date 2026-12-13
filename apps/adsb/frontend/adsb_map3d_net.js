/**
 * ADS-B plugin -- 3D map, outside-service controls.
 *
 * The table and both maps share two choices for outside data. Both are off until the
 * user turns them on (the map asks the first time it opens, and the settings panel keeps
 * both switches):
 *
 *   map data  -- 2D OpenStreetMap tiles, 3D terrain elevation, roads, water and place-name tiles. The browser asks
 *                for the tiles around the map, so those services can see roughly where
 *                the receiver is. Off: a flat grid with aircraft, trails and range rings.
 *   lookups   -- registration, type, operator, route and photo by aircraft. The browser
 *                sends each aircraft's ICAO hex (and callsign) to adsbdb.com and
 *                planespotters.net. Off: aircraft show with what the receiver heard.
 *
 * NS.net.privacy(storage)           the saved choices (nothing is on by default)
 * NS.net.createMeta({...})          the aircraft identity lookup queue, with stop()
 * NS.net.forgetIdentities(storage)  drop the cached lookup results
 *
 * Loaded as a classic <script>; everything hangs off window.AdsbMap3d.
 */
(function (NS) {
    'use strict';

    const KEYS = { map: 'adsb.ext.map', lookups: 'adsb.ext.lookups', asked: 'adsb.ext.asked' };
    const META_KEY = 'adsb3d.meta.v2', META_TTL = 7 * 86400e3, META_MISS_TTL = 6 * 3600e3, RETRY_MS = 5 * 60e3;
    const AIRCRAFT_URL = 'https://api.adsbdb.com/v0/aircraft/';

    function privacy(storage, changed = () => {}) {
        const read = (key) => { try { return storage.getItem(key) === 'on'; } catch (_e) { return false; } };
        const write = (key, on) => { try { storage.setItem(key, on ? 'on' : 'off'); } catch (_e) { /* storage blocked: the choice lasts until the page closes */ } };
        const memory = {};
        return {
            get asked() { return key('asked'); },
            get map() { return key('map'); },
            get lookups() { return key('lookups'); },
            // Records the user's answer to the first-open question (and marks it answered).
            choose({ map, lookups }) { put('map', !!map); put('lookups', !!lookups); put('asked', true); changed(); },
            set(name, on) { put(name, !!on); put('asked', true); changed(); },
        };
        function key(name) { return name in memory ? memory[name] : read(KEYS[name]); }
        function put(name, on) { memory[name] = on; write(KEYS[name], on); }
    }

    function forgetIdentities(storage) {
        try { storage.removeItem(META_KEY); } catch (_e) { /* ignore */ }
    }

    // Aircraft identity by ICAO hex from adsbdb.com. Results are cached in the browser. Nothing is
    // requested while `allowed()` is false, and stop() cancels requests in flight, empties the queue
    // and keeps late answers from being stored (the map calls it when it closes).
    function createMeta({ fetch, storage, allowed, now = Date.now, concurrency = 2 }) {
        let store = {};
        try { store = JSON.parse(storage.getItem(META_KEY)) || {}; } catch (_e) { store = {}; }
        const queue = [], pending = new Set(), retryAt = new Map(), inFlight = new Set();
        let active = 0, stopped = false;

        const save = () => {
            const t = now();
            for (const k of Object.keys(store)) if (t - store[k].at > META_TTL) delete store[k];
            try { storage.setItem(META_KEY, JSON.stringify(store)); } catch (_e) { /* storage full or blocked */ }
        };
        const clean = (v, n) => String(v || '').replace(/[^ -~]/g, '').trim().slice(0, n);

        async function lookup(hex) {
            const controller = typeof AbortController === 'function' ? new AbortController() : null;
            if (controller) inFlight.add(controller);
            try {
                const res = await fetch(AIRCRAFT_URL + encodeURIComponent(hex.toUpperCase()), controller ? { signal: controller.signal } : undefined);
                if (stopped) return;
                if (res.ok) {
                    const body = await res.json();
                    if (stopped) return;
                    const d = (body.response || {}).aircraft || {};
                    store[hex] = { at: now(), r: clean(d.registration, 12).toUpperCase(), t: clean(d.icao_type, 6).toUpperCase(),
                        desc: clean(`${d.manufacturer || ''} ${d.type || ''}`, 40).toUpperCase(), own: clean(d.registered_owner, 44) };
                    save();
                } else if (res.status === 404) {
                    store[hex] = { at: now(), miss: true }; save();
                } else retryAt.set(hex, now() + RETRY_MS);
            } catch (_e) {
                if (!stopped) retryAt.set(hex, now() + RETRY_MS);   // offline or blocked: positions keep working without identity
            } finally {
                if (controller) inFlight.delete(controller);
                pending.delete(hex);
            }
        }

        async function pump() {
            while (!stopped && allowed() && active < concurrency && queue.length) {
                const hex = queue.shift();
                active++;
                try { await lookup(hex); } finally { active--; }
            }
        }

        return {
            // The saved identity for a hex, or null; starts a lookup when it is allowed and none is saved.
            get(hex) {
                if (stopped || !allowed()) return null;
                const m = store[hex];
                if (m && now() - m.at < (m.miss ? META_MISS_TTL : META_TTL)) return m;
                if (!pending.has(hex) && !(retryAt.get(hex) > now()) && /^[0-9a-f]{6}$/i.test(hex)) { pending.add(hex); queue.push(hex); pump(); }
                return m || null;
            },
            // Cancel what is in flight, forget what is queued, and ignore anything that arrives late.
            stop() {
                stopped = true;
                queue.length = 0; pending.clear();
                for (const controller of inFlight) controller.abort();
                inFlight.clear();
            },
            get queued() { return queue.length; },
            get active() { return active; },
        };
    }

    // The expanded permissions cover all ADS-B views. Do not inherit a 3D-only opt-in.
    const storage = {
        getItem(key) { return window.localStorage.getItem(key); },
        setItem(key, value) { window.localStorage.setItem(key, value); },
        removeItem(key) { window.localStorage.removeItem(key); },
    };
    function changed() {
        if (!preferences.lookups) {
            window.AdsbFlightModal?.close();
            forgetIdentities(storage);
        }
        window.dispatchEvent?.(new Event('adsb-privacy-change'));
    }
    let preferences = privacy(storage, changed);
    window.addEventListener?.('storage', (event) => {
        if (event.key !== null && !Object.values(KEYS).includes(event.key)) return;
        preferences = privacy(storage, changed);
        // A session in another tab may still be using the previous permissions.
        window.AdsbMap3dModal?.close();
        window.AdsbMapModal?.close();
        changed();
    });
    NS.net = { privacy, createMeta, forgetIdentities, KEYS, get preferences() { return preferences; } };
})(window.AdsbMap3d = window.AdsbMap3d || {});
