const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const tick = () => new Promise(resolve => setImmediate(resolve));
const aircraft = { hex: 'abc123', flight: 'TEST01' };

function lab() {
    const calls = [], images = [], events = {}, tiles = [];
    const storage = new Map();
    const window = {
        localStorage: {
            getItem: k => storage.get(k),
            setItem: (k, v) => storage.set(k, v),
            removeItem: k => storage.delete(k),
        },
        addEventListener(name, fn) { events[name] = fn; },
    };
    class Element {
        set src(value) { this.url = value; images.push(this); }
        removeAttribute(name) { if (name === 'src') this.url = null; }
        getContext() { return { fillRect() {} }; }
        setAttribute() {}
        addEventListener() {}
        querySelector() { return new Element(); }
        appendChild() {}
        append() {}
        remove() {}
        contains() { return true; }
        focus() {}
    }
    const document = {
        body: new Element(), createElement: () => new Element(),
        addEventListener() {}, removeEventListener() {},
    };
    const L = window.L = {
        map: () => ({ setView() {} }),
        layerGroup: () => ({ addTo() {} }),
        tileLayer: url => ({ addTo() { tiles.push(url); } }),
    };
    const fetch = (url, { signal }) => new Promise(resolve => calls.push({ url, signal, resolve }));
    const ctx = vm.createContext({ window, document, L, fetch, Image: Element, AbortController, URL, setTimeout() {} });
    for (const file of ['map3d_net', 'map3d_data', 'map3d_scene', 'flight_modal', 'map_modal']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, '../apps/adsb/frontend/adsb_' + file + '.js'), 'utf8'), ctx);
    }
    return { window, net: window.AdsbMap3d.net, modal: window.AdsbFlightModal, calls, images, events, storage, tiles };
}

test('3D-only consent never enables lookups or map data in the other views', () => {
    const { window, modal, storage, calls, tiles, net } = lab();
    storage.set('adsb3d.ext.lookups', 'on');
    storage.set('adsb3d.ext.map', 'on');
    window.AdsbMapModal._initMap({});
    modal.show(aircraft);
    assert.equal(tiles.length, 0);
    assert.equal(calls.length, 0);
    net.preferences.choose({ map: true, lookups: false });
    window.AdsbMapModal._initMap({});
    modal.show(aircraft);
    assert.equal(tiles.length, 1);
    assert.equal(calls.length, 0);
    net.preferences.choose({ map: false, lookups: true });
    window.AdsbMapModal._initMap({});
    modal.show(aircraft);
    assert.equal(tiles.length, 1);
    assert.deepEqual(calls.map(c => new URL(c.url).hostname),
        ['api.adsbdb.com', 'api.adsbdb.com', 'api.planespotters.net']);
});

function photo(src) {
    return { ok: true, json: async () => ({ photos: [{
        thumbnail_large: { src, size: { width: 1, height: 1 } },
        link: 'https://www.planespotters.net/photo/test',
    }] }) };
}

for (const how of ['close', 'replacement', 'opt-out', 'other tab']) {
    test('cancel all three requests and ignore late photos on ' + how, async () => {
        const { net, modal, calls, storage, events, images } = lab();
        net.preferences.set('lookups', true);
        modal.show(aircraft);
        assert.equal(calls.length, 3);
        assert.ok(calls.every(c => !c.signal.aborted));
        storage.set('adsb3d.meta.v2', '{}');
        if (how === 'close') modal.close();
        if (how === 'replacement') modal.show(aircraft);
        if (how === 'opt-out') net.preferences.set('lookups', false);
        if (how === 'other tab') {
            storage.set(net.KEYS.lookups, 'off');
            events.storage({ key: net.KEYS.lookups });
        }
        assert.ok(calls.slice(0, 3).every(c => c.signal.aborted));
        if (!net.preferences.lookups) assert.ok(!storage.has('adsb3d.meta.v2'));
        calls[2].resolve(photo('https://cdn.planespotters.net/test.jpg'));
        await tick();
        assert.equal(images.length, 0);
    });
}

test('photo loads only from the disclosed HTTPS provider', async () => {
    const { net, modal, calls, images } = lab();
    net.preferences.set('lookups', true);
    for (const host of ['planespotters.net.example.invalid', 'cdn.planespotters.net']) {
        modal.show(aircraft);
        calls.at(-1).resolve(photo('https://' + host + '/test.jpg'));
        await tick();
    }
    assert.deepEqual(images.map(i => i.url), ['https://cdn.planespotters.net/test.jpg']);
});

for (const pending of ['metadata', 'tiles']) {
    test('disposing terrain while awaiting ' + pending + ' stops the six workers', async () => {
        const { window, calls, images } = lab();
        const ns = window.AdsbMap3d;
        ns.geo.setHome(1, 1);
        const { Terrain } = ns.createScene({
            Group: class { children = []; removeFromParent() {} }, Vector4: class {},
        }, null, {});
        const terrain = new Terrain({ add() {} }, null, {}, { external: true });
        const release = () => calls[0].resolve({ ok: true, json: async () =>
            ({ tiles: ['https://tiles.openfreemap.org/{z}/{x}/{y}'] }) });
        if (pending === 'tiles') { release(); await tick(); }
        assert.equal(images.length, 6);
        assert.equal(calls.length, pending === 'tiles' ? 7 : 1);
        terrain.dispose();
        if (pending === 'metadata') release();
        await tick();
        assert.equal(calls.length, pending === 'tiles' ? 7 : 1);
        assert.ok(calls.every(c => c.signal.aborted));
        assert.ok(images.every(i => i.url === null));
        assert.equal(terrain.loaded, 0);
    });
}
