// Aircraft identity and geometry helpers behind the ADS-B 3D map. The file is a classic
// script that hangs off window.AdsbMap3d, so it loads in a bare Node context; it has no
// shared state with other tests and mocks nothing global.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function load() {
    const window = {};
    const context = vm.createContext({ window, document: {}, console });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../apps/adsb/frontend/adsb_map3d_data.js'), 'utf8'), context);
    return window.AdsbMap3d;
}

const { identity: ID, geo } = load();
const plane = (fields) => Object.assign({ hex: 'abc123', flight: '', type: '', desc: '', ownOp: '', category: '' }, fields);

test('model class follows the ICAO type, including engine count', () => {
    const cases = {
        B738: 'narrow', A320: 'narrow', B77W: 'wide', A359: 'wide',
        B744: 'quad', A388: 'quad',                    // four engines, with the 747-style hump
        DC85: 'quadjet', B703: 'quadjet', K35R: 'quadjet', IL76: 'quadjet',   // four engines, no hump
        MD11: 'tri', DC10: 'tri', B722: 'tri', T154: 'tri',                    // three engines
        F16: 'fighter', R44: 'heli', C172: 'light', CRJ7: 'regional',
    };
    for (const [type, expected] of Object.entries(cases)) assert.equal(ID.modelClass(plane({ type })), expected, type);
});

test('gliders, balloons, airships and drones are recognized from the database text', () => {
    assert.equal(ID.special(plane({ desc: 'SCHLEICHER ASK 21' })), 'glider');
    assert.equal(ID.special(plane({ desc: 'CAMERON BALLOONS Z-90' })), 'balloon');
    assert.equal(ID.special(plane({ desc: 'LTA RESEARCH PATHFINDER 1' })), 'airship');
    assert.equal(ID.special(plane({ ownOp: 'Goodyear Tire & Rubber' })), 'airship');
    assert.equal(ID.special(plane({ desc: 'DJI MATRICE' })), 'drone');
    assert.equal(ID.special(plane({ category: 'B2' })), 'balloon');       // when a feed supplies the emitter category
    assert.equal(ID.modelClass(plane({ desc: 'LTA RESEARCH PATHFINDER 1' })), 'airship');
    assert.equal(ID.modelName(plane({ category: 'B6' })), 'DRONE (UNCREWED)');
});

test('ordinary aircraft are not mistaken for special ones', () => {
    for (const desc of ['BOEING 737-800', 'AIRBUS A320', 'CESSNA 172', 'BELL 407', 'PILATUS PC-12']) {
        assert.equal(ID.special(plane({ desc })), '', desc);
    }
});

test('airline comes from the callsign prefix and the model name from the type', () => {
    const airline = ID.airline(plane({ flight: 'UAL1830' }));
    assert.equal(airline.code, 'UAL');
    assert.equal(airline.name, 'United Airlines');
    assert.equal(ID.airline(plane({ flight: 'N79ER' })), null);
    assert.equal(ID.modelName(plane({ type: 'B738' })), 'BOEING 737-800');
});

test('service roles come from the operator code or the registered owner', () => {
    assert.equal(ID.role(plane({ flight: 'CFR123' })), 'fire');
    assert.equal(ID.role(plane({ ownOp: 'Los Angeles County Sheriff' })), 'police');
    assert.equal(ID.role(plane({ flight: 'DAL1655' })), 'standard');
});

test('silhouette separates jets, propeller aircraft and helicopters', () => {
    assert.equal(ID.silhouette(plane({ type: 'B738' })), 0);
    assert.equal(ID.silhouette(plane({ type: 'C172' })), 1);
    assert.equal(ID.silhouette(plane({ type: 'R44' })), 2);
});

test('icons show the right number of engines', () => {
    const count = (model) => (ID.iconSVG(0, 'standard', '', model).match(/<rect/g) || []).length;
    assert.equal(count('quad'), count('narrow') + 2);
    assert.equal(count('quadjet'), count('narrow') + 2);
    assert.equal(count('tri'), count('narrow') + 2);   // the tail engine and its seam
    for (const model of ['glider', 'balloon', 'airship', 'drone']) assert.match(ID.iconSVG(0, 'standard', '', model), /^<svg /, model);
});

test('compass points and distances', () => {
    assert.equal(ID.compass(0), 'N');
    assert.equal(ID.compass(100), 'E');
    assert.equal(ID.compass(359), 'N');
    geo.setHome(37, -122);
    assert.ok(Math.abs(geo.distanceMiles(37, -121) - 55.2) < 0.2);   // one degree of longitude at 37 degrees north
    assert.ok(Math.abs(geo.bearingDegrees(37, -121) - 90) < 0.5);
});
