const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class El {
    constructor() { this.children = []; this.listeners = {}; this.classes = new Set(); this._text = '';
        this.classList = { toggle: (n, on) => { if (on) this.classes.add(n); else this.classes.delete(n); } }; }
    set textContent(v) { this._text = v; this.children = []; }
    get textContent() { return this._text + this.children.map((c) => c.textContent).join('|'); }
    append(...els) { this.children.push(...els); }
    addEventListener(name, fn) { this.listeners[name] = fn; }
}

function setup(responses, readOnly = false) {
    const list = new El();
    const message = new El();
    const root = { querySelector: (s) => (s.includes('list') ? list : message),
        querySelectorAll: () => list.children.map((row) => row.children[1]).filter(Boolean) };
    const requests = [];
    const window = { meshpointReadOnly: readOnly };
    const context = { window, console, setInterval: () => 1, clearInterval() {},
        document: { createElement: () => new El() },
        fetch: async (url, options) => {
            requests.push({ url, options });
            const r = responses.shift();
            return { ok: (r.status || 200) < 400, status: r.status || 200, json: async () => r.body };
        } };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../apps/rtlsdr/frontend/dongle_panel.js'), 'utf8'), context);
    const panel = new window.RtlSdrDonglePanel();
    panel.mount(root);
    return { panel, list, message, requests, button: () => list.children[0].children[1] };
}

const status = (extra = {}) => ({ body: { dongles: [{ id: '1-1.2', name: 'Blog V4', serial: '1' }], owner: null,
    state: 'idle', last_reset: null, ...extra } });

test('free dongle can be reset and the outcome is shown', async () => {
    const t = setup([status(), { status: 202, body: {} }, status({ state: 'resetting', owner: 'dongle-reset' }),
        status({ last_reset: { ok: false, message: 'Still silent.' } })]);
    await t.panel._refresh();
    assert.match(t.list.textContent, /Blog V4 -- free/);
    assert.equal(t.button().disabled, false);
    await t.panel._reset('1-1.2');
    assert.deepEqual(JSON.parse(t.requests[1].options.body), { dongle: '1-1.2' });
    assert.equal(t.button().disabled, true);
    assert.match(t.message.textContent, /up to a minute/);
    await t.panel._refresh();
    assert.equal(t.message.textContent, 'Still silent.');
    assert.equal(t.message.classes.has('rtlsdr-dongle__message--error'), true);
});

test('success is shown after a reset, but not on a later page load', async () => {
    const done = status({ last_reset: { ok: true, message: 'Reset done.' } });
    const t = setup([{ status: 202, body: {} }, done]);
    await t.panel._reset('1-1.2');
    assert.equal(t.message.textContent, 'Reset done.');
    t.panel._successUntil = 0;
    t.panel._render(done.body);
    assert.equal(t.message.textContent, '');
    const later = setup([done]);
    await later.panel._refresh();
    assert.equal(later.message.textContent, '');
});

test('a running receiver or a viewer session disables the button', async () => {
    const busy = setup([status({ owner: 'rtltcp' })]);
    await busy.panel._refresh();
    assert.match(busy.list.textContent, /in use by SDR Server/);
    assert.equal(busy.button().disabled, true);
    const viewer = setup([status()], true);
    await viewer.panel._refresh();
    assert.equal(viewer.button().disabled, true);
});

test('a refused reset shows why, and a missing dongle is reported', async () => {
    const t = setup([{ status: 409, body: { detail: 'in use' } }, status(), { body: { ...status().body, dongles: [] } }]);
    await t.panel._reset('1-1.2');
    assert.equal(t.message.textContent, 'in use');
    await t.panel._refresh();
    assert.match(t.list.textContent, /No RTL-SDR dongle found/);
});
