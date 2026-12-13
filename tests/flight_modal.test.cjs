// The flight detail modal's aircraft and route lookups use adsbdb.com. Only the lookup
// methods are exercised; the DOM building is replaced by a recorder.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function modal(fetch) {
    const window = {};
    const context = vm.createContext({ window, fetch, document: { addEventListener() {}, removeEventListener() {} }, console });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../apps/adsb/frontend/adsb_flight_modal.js'), 'utf8'), context);
    const instance = window.AdsbFlightModal;
    const layers = [];
    instance._replaceLayer = (layer, rows) => layers.push({ layer, rows });
    return { instance, layers };
}

const json = (body, ok = true) => ({ ok, json: async () => body });

test('aircraft lookup reads the adsbdb response and uses the adsbdb URL', async () => {
    const urls = [];
    const { instance, layers } = modal(async (url) => {
        urls.push(url);
        return json({ response: { aircraft: { registration: 'N12345', type: 'Boeing 737-800', icao_type: 'B738', manufacturer: 'Boeing', registered_owner: 'Example Air' } } });
    });
    await instance._loadAircraft('abc123', 'layer');
    assert.deepEqual(urls, ['https://api.adsbdb.com/v0/aircraft/ABC123']);
    const rows = Object.fromEntries(layers[0].rows.map((r) => [r.key, r.val]));
    assert.deepEqual(rows, { Registration: 'N12345', Type: 'Boeing 737-800', Manufacturer: 'Boeing', Operator: 'Example Air' });
});

test('route lookup shows origin, destination and says the route is the usual one', async () => {
    const urls = [];
    const { instance, layers } = modal(async (url) => {
        urls.push(url);
        return json({ response: { flightroute: { airline: { name: 'Example Air' }, origin: { icao_code: 'KSFO', name: 'San Francisco' }, destination: { icao_code: 'KLAX', name: 'Los Angeles' } } } });
    });
    await instance._loadRoute('EXA123', 'layer');
    assert.deepEqual(urls, ['https://api.adsbdb.com/v0/callsign/EXA123']);
    const rows = Object.fromEntries(layers[0].rows.map((r) => [r.key, r.val]));
    assert.equal(rows.Origin, 'KSFO : San Francisco');
    assert.equal(rows.Destination, 'KLAX : Los Angeles');
    assert.match(rows.Note, /usual route/);
});

test('unknown aircraft, missing hex and network failure are reported without throwing', async () => {
    const unknown = modal(async () => json({}, false));
    await unknown.instance._loadAircraft('abc123', 'layer');
    assert.equal(unknown.layers[0].rows[0].val, 'not found in adsbdb.com');

    const noHex = modal(async () => { throw new Error('unused'); });
    await noHex.instance._loadAircraft('', 'layer');
    assert.equal(noHex.layers[0].rows[0].val, 'no hex');

    const offline = modal(async () => { throw new Error('offline'); });
    await offline.instance._loadAircraft('abc123', 'layer');
    assert.equal(offline.layers[0].rows[0].val, 'lookup failed');
    await offline.instance._loadRoute('EXA123', 'layer');
    assert.equal(offline.layers[1].rows[0].val, 'lookup failed');
});
