// 3D map: outside-service settings, lookup cleanup when the map closes, and failure handling.
// adsb_map3d_net.js runs in a Node vm with the fetch and storage it is given -- no globals are replaced.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const frontend = path.join(__dirname, '../apps/adsb/frontend');
const read = (name) => fs.readFileSync(path.join(frontend, name), 'utf8');

function loadNet() {
    const window = {};
    vm.runInContext(read('adsb_map3d_net.js'), vm.createContext({ window, AbortController, console }));
    return window.AdsbMap3d.net;
}
const net = loadNet();

function memoryStorage(initial = {}, { failWrites = false } = {}) {
    const data = { ...initial }, writes = [];
    return {
        data, writes,
        getItem: (k) => (k in data ? data[k] : null),
        setItem: (k, v) => { if (failWrites) throw new Error('blocked'); writes.push(k); data[k] = String(v); },
        removeItem: (k) => { delete data[k]; },
    };
}
const json = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const aircraftBody = { response: { aircraft: { registration: 'n12345', icao_type: 'B738', manufacturer: 'Boeing', type: '737-800', registered_owner: 'Example Air' } } };
const tick = () => new Promise((resolve) => setImmediate(resolve));

test('both outside services are off until the user turns them on', () => {
    const p = net.privacy(memoryStorage());
    assert.equal(p.map, false);
    assert.equal(p.lookups, false);
    assert.equal(p.asked, false);
});

test('the first-open answer is saved per service, and each can change on its own', () => {
    const storage = memoryStorage();
    const p = net.privacy(storage);
    p.choose({ map: true, lookups: false });
    const again = net.privacy(storage);
    assert.deepEqual([again.asked, again.map, again.lookups], [true, true, false]);
    again.set('lookups', true);
    assert.deepEqual([net.privacy(storage).map, net.privacy(storage).lookups], [true, true]);
    again.set('map', false);
    assert.deepEqual([net.privacy(storage).map, net.privacy(storage).lookups], [false, true]);
});

test('a blocked or full browser store keeps the choice for the session and never throws', () => {
    const p = net.privacy(memoryStorage({}, { failWrites: true }));
    p.choose({ map: true, lookups: true });
    assert.deepEqual([p.asked, p.map, p.lookups], [true, true, true]);
});

test('no request is made while lookups are not allowed', async () => {
    const calls = [];
    const meta = net.createMeta({ fetch: async (u) => { calls.push(u); return json(aircraftBody); }, storage: memoryStorage(), allowed: () => false });
    assert.equal(meta.get('abc123'), null);
    await tick();
    assert.deepEqual(calls, []);
});

test('an allowed lookup asks adsbdb.com once, caches the answer and cleans the text', async () => {
    const calls = [], storage = memoryStorage();
    const meta = net.createMeta({ fetch: async (u) => { calls.push(u); return json(aircraftBody); }, storage, allowed: () => true });
    assert.equal(meta.get('abc123'), null);
    await tick(); await tick();
    assert.deepEqual(calls, ['https://api.adsbdb.com/v0/aircraft/ABC123']);
    const m = meta.get('abc123');
    assert.equal(m.r, 'N12345');
    assert.equal(m.own, 'Example Air');
    assert.equal(calls.length, 1);
    assert.ok(storage.writes.includes('adsb3d.meta.v2'));
});

test('turning lookups off forgets the saved identities', () => {
    const storage = memoryStorage({ 'adsb3d.meta.v2': '{"abc123":{"at":1}}' });
    net.forgetIdentities(storage);
    assert.equal(storage.getItem('adsb3d.meta.v2'), null);
});

test('closing the map cancels what is in flight, drops the queue and writes nothing afterwards', async () => {
    const started = [], storage = memoryStorage(), release = [];
    const fetch = (url, opts) => new Promise((resolve, reject) => {
        started.push({ url, signal: opts && opts.signal });
        release.push(() => resolve(json(aircraftBody)));
        if (opts && opts.signal) opts.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    });
    const meta = net.createMeta({ fetch, storage, allowed: () => true });
    for (const hex of ['aaaaa1', 'aaaaa2', 'aaaaa3', 'aaaaa4', 'aaaaa5', 'aaaaa6']) meta.get(hex);
    await tick();
    assert.equal(started.length, 2, 'two lookups run at a time');
    assert.equal(meta.queued, 4);

    meta.stop();
    assert.equal(meta.queued, 0, 'the queue is emptied');
    assert.ok(started.every((s) => s.signal.aborted), 'requests in flight are aborted');
    release.forEach((r) => r());   // even an answer that still arrives is ignored
    await tick(); await tick();
    assert.equal(started.length, 2, 'nothing queued starts after close');
    assert.deepEqual(storage.writes, [], 'nothing is written to browser storage after close');
    assert.equal(meta.get('aaaaa7'), null);
    await tick();
    assert.equal(started.length, 2, 'a stopped store starts no new lookups');
});

test('an unreachable or failing service leaves the map working and is retried later, not in a loop', async () => {
    let calls = 0, time = 1e12;
    const meta = net.createMeta({ fetch: async () => { calls++; throw new Error('offline'); }, storage: memoryStorage(), allowed: () => true, now: () => time });
    assert.equal(meta.get('abc123'), null);
    await tick(); await tick();
    assert.equal(calls, 1);
    assert.equal(meta.get('abc123'), null);
    await tick();
    assert.equal(calls, 1, 'no immediate retry');
    time += 6 * 60e3;
    meta.get('abc123');
    await tick();
    assert.equal(calls, 2, 'tries again after the wait');

    const serverError = net.createMeta({ fetch: async () => json({}, 503), storage: memoryStorage(), allowed: () => true });
    assert.equal(serverError.get('abc123'), null);
    await tick(); await tick();
    assert.equal(serverError.get('abc123'), null);
});

test('an aircraft adsbdb does not know is remembered as a miss for a while', async () => {
    let calls = 0;
    const meta = net.createMeta({ fetch: async () => { calls++; return json({}, 404); }, storage: memoryStorage(), allowed: () => true });
    meta.get('abc123');
    await tick(); await tick();
    assert.equal(meta.get('abc123').miss, true);
    assert.equal(calls, 1);
});

test('the 3D map files load no code from a CDN and ship the libraries they use', () => {
    for (const name of ['adsb_map3d_modal.js', 'adsb_map3d_scene.js', 'adsb_map3d_net.js', 'adsb_map3d_data.js']) {
        const text = read(name);
        assert.doesNotMatch(text, /cdn\.jsdelivr\.net|unpkg\.com|import\(\s*['"`]https?:/, `${name} must not load remote code`);
    }
    const manifest = fs.readFileSync(path.join(__dirname, '../apps/adsb/plugin.toml'), 'utf8');
    const scripts = manifest.match(/scripts\s*=\s*\[([^\]]*)\]/)[1];
    const order = ['adsb_map3d_vendor.js', 'adsb_map3d_net.js', 'adsb_map3d_data.js', 'adsb_map3d_scene.js', 'adsb_map3d_modal.js'];
    const positions = order.map((n) => scripts.indexOf(n));
    assert.ok(positions.every((p) => p >= 0), 'every 3D map script is declared');
    assert.deepEqual([...positions].sort((a, b) => a - b), positions, 'scripts are listed in load order');
    const vendor = read('adsb_map3d_vendor.js');
    for (const licence of ['three.js 0.187.0 (MIT)', '@mapbox/vector-tile 2.0.3 (BSD-3-Clause)', 'pbf 4.0.1 (BSD-3-Clause)']) assert.ok(vendor.includes(licence), `${licence} notice`);
});

test('the vendored bundle exposes what the map needs without touching the network', () => {
    const window = {};
    const fetched = [];
    vm.runInContext(read('adsb_map3d_vendor.js'), vm.createContext({ window, document: {}, self: {}, console, fetch: (u) => fetched.push(u) }));
    const v = window.AdsbMap3d.vendor;
    for (const key of ['THREE', 'OrbitControls', 'EffectComposer', 'RenderPass', 'UnrealBloomPass', 'OutputPass', 'ShaderPass', 'SMAAPass', 'CSS2DRenderer', 'mergeGeometries', 'mvt']) assert.ok(v[key], key);
    assert.equal(typeof v.mvt.VectorTile, 'function');
    assert.deepEqual(fetched, []);
});

test('without outside map data the terrain asks nothing of the network', () => {
    const scene = read('adsb_map3d_scene.js');
    // Both the elevation/street tile fetch and the vector TileJSON request sit behind the external switch.
    assert.match(scene, /this\.vector = this\.external\s*\?/);
    assert.match(scene, /this\.external\s*\n?\s*\? await Promise\.all\(\[loadImage/);
});

test('without receiver coordinates the map shows no receiver marker, rings, distances or bearings', () => {
    const modal = read('adsb_map3d_modal.js');
    assert.match(modal, /const shown = !hideRx && homeKnown;/);
    assert.match(modal, /beacon\.visible = beaconLabel\.visible = shown;/);
    assert.match(modal, /a\.rel = homeKnown && a\.pos;/);
    assert.match(modal, /sort = homeKnown \? 'dist' : 'alt'/);
    assert.match(modal, /homeKnown && positioned\.length \? U\.dist/);
});
