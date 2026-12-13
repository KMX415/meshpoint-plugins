/**
 * ADS-B plugin -- "3D map": a full-window three.js view of the tracked
 * aircraft over real terrain.
 *
 *   - Ground: Terrarium elevation tiles displaced into a mesh with contour
 *     lines; major roads and water from OpenStreetMap vector tiles on top.
 *   - Aircraft: procedural hologram models picked by ICAO type class, each
 *     trailing an altitude-colored flight-path ribbon.
 *   - Sidebar list + detail panel; click a row or an aircraft to select it.
 *   - Three color schemes (settings panel or C), remembered per browser.
 *
 * Same data and lifetime rules as AdsbMapModal: polls /api/adsb/status while
 * open (which also counts as activity for the listener's idle watchdog) and
 * tears everything down on close(). Trails only cover what was observed
 * while the map was open.
 *
 * Nothing heavy loads with the dashboard: three.js and its addons are
 * imported from jsDelivr the first time the map is opened (pinned version;
 * the "/+esm" builds all resolve the same three instance). Terrain tiles
 * and vector street tiles come straight from their public hosts.
 * Registration/type come from adsbdb.com (looked up by ICAO hex only; it
 * allows cross-origin browser requests) and can be switched off in the settings panel.
 */
(function (NS) {
    'use strict';

    const BLOOM = 0.3;   // bloom strength at Glow 1.0
    const MILE = 1.609344, STALE_HIDE_SECONDS = 60, POLL_MS = 1000;
    const HOLO = { standard: '#2fe6ff', military: '#c3ff7a', police: '#4f9bff', rescue: '#ffb348', fire: '#ff5a36', news: '#c77dff' };
    const EMERGENCY = { 7500: 'HIJACK', 7600: 'RADIO FAIL', 7700: 'EMERGENCY' };

    // Color schemes. `css` feeds the stylesheet's variables; the rest drives the
    // WebGL scene. Terrain triples are linear RGB, used as-is by the shader.
    // Service-role aircraft colors (military, police, ...) stay the same in all.
    const THEME_KEY = 'adsb3d.theme';
    const THEMES = {
        night: {
            label: 'NIGHT CITY',
            css: { onhi: '#000000', pri: '#00f0ff', sec: '#ff2bd6', hi: '#fcee0a', bg: '#04070d', bg2: '#060d17', glow: '#0a1830', text: '#cfeaf2', muted: '#7f9fac', dim: '#2b4651' },
            sky: '#03060b', stars: '#5f8aa8', holo: '#2fe6ff',
            terrain: { uLow: [0.012, 0.035, 0.055], uMid: [0.085, 0.03, 0.13], uHigh: [0.16, 0.05, 0.17], uSlope: [0, 0.10, 0.13], uMinor: [0, 0.55, 0.62], uMajor: [0.1, 0.6, 0.75],
                uSea: [0.004, 0.016, 0.03], uSeaGrid: [0, 0.14, 0.2], uSeaWave: [0, 0.05, 0.08], uStreet: [0, 0.5, 0.62], uMotorway: [0.95, 0.18, 0.62] },
            stops: [[0, [252, 238, 10]], [6000, [255, 122, 60]], [14000, [255, 43, 214]], [26000, [140, 90, 255]], [38000, [0, 240, 255]], [45000, [190, 255, 255]]],
        },
        // Sodium-lamp amber and warning red over scorched ground; teal for water and selection.
        ember: {
            label: 'EMBER',
            css: { onhi: '#000000', pri: '#ffb000', sec: '#ff3b2f', hi: '#3ff5e0', bg: '#0a0604', bg2: '#140c07', glow: '#2e1606', text: '#f4e3cc', muted: '#b39a80', dim: '#4d3a28' },
            sky: '#070403', stars: '#a8835f', holo: '#ffc14d',
            terrain: { uLow: [0.05, 0.022, 0.008], uMid: [0.12, 0.04, 0.012], uHigh: [0.2, 0.075, 0.02], uSlope: [0.13, 0.06, 0], uMinor: [0.62, 0.34, 0.05], uMajor: [0.8, 0.45, 0.1],
                uSea: [0.008, 0.022, 0.026], uSeaGrid: [0.02, 0.17, 0.16], uSeaWave: [0.01, 0.06, 0.06], uStreet: [0.7, 0.38, 0.04], uMotorway: [0.98, 0.14, 0.08] },
            stops: [[0, [63, 245, 224]], [6000, [255, 236, 130]], [14000, [255, 176, 0]], [26000, [255, 96, 40]], [38000, [255, 44, 84]], [45000, [255, 176, 196]]],
        },
        // Green phosphor terminal; amber marks the motorways.
        ghost: {
            label: 'GHOST',
            css: { onhi: '#000000', pri: '#3dff9a', sec: '#ffa62e', hi: '#f4ff5a', bg: '#020805', bg2: '#06110b', glow: '#08301c', text: '#d5f5e3', muted: '#84a894', dim: '#274536' },
            sky: '#010503', stars: '#5fa884', holo: '#5dffb0',
            terrain: { uLow: [0.008, 0.04, 0.024], uMid: [0.014, 0.085, 0.05], uHigh: [0.05, 0.15, 0.08], uSlope: [0.02, 0.13, 0.07], uMinor: [0.08, 0.62, 0.32], uMajor: [0.2, 0.8, 0.45],
                uSea: [0.003, 0.018, 0.02], uSeaGrid: [0, 0.2, 0.14], uSeaWave: [0, 0.07, 0.05], uStreet: [0.06, 0.6, 0.3], uMotorway: [0.95, 0.5, 0.08] },
            stops: [[0, [244, 255, 90]], [6000, [165, 255, 84]], [14000, [61, 255, 154]], [26000, [0, 224, 196]], [38000, [84, 176, 255]], [45000, [214, 236, 255]]],
        },
        // Graphite and bone white: everything is a shade of one cool gray, with red as the single
        // bold exception (selection, and the low end of the altitude scale).
        mono: {
            label: 'MONO',
            css: { pri: '#e4eaee', sec: '#8f9ba3', hi: '#ff2a1f', onhi: '#ffffff', bg: '#06080a', bg2: '#0b0e11', glow: '#1a2127', text: '#e4eaee', muted: '#8d979e', dim: '#363e44' },
            sky: '#040506', stars: '#7d8a93', holo: '#e4eaee',
            terrain: { uLow: [0.018, 0.021, 0.024], uMid: [0.045, 0.052, 0.058], uHigh: [0.1, 0.11, 0.12], uSlope: [0.05, 0.055, 0.06], uMinor: [0.34, 0.37, 0.4], uMajor: [0.55, 0.59, 0.63],
                uSea: [0.004, 0.005, 0.007], uSeaGrid: [0.07, 0.08, 0.09], uSeaWave: [0.03, 0.035, 0.04], uStreet: [0.12, 0.135, 0.15], uMotorway: [0.5, 0.53, 0.56] },
            stops: [[0, [255, 42, 31]], [6000, [120, 130, 138]], [14000, [160, 170, 177]], [26000, [196, 204, 210]], [38000, [228, 234, 238]], [45000, [255, 255, 255]]],
        },
    };
    const savedTheme = () => { try { const t = localStorage.getItem(THEME_KEY); return THEMES[t] ? t : 'night'; } catch (_e) { return 'night'; } };
    HOLO.standard = THEMES[savedTheme()].holo;   // aircraft made before the first applyTheme must already use the saved scheme

    const ENDPOINTS = { status: '/api/adsb/status', device: '/api/device' };

    // three.js, its add-ons and the vector-tile decoders ship with the plugin (adsb_map3d_vendor.js),
    // so the map loads no code from anywhere else.
    function loadLibs() {
        const v = NS.vendor;
        if (!v || !NS.net) return Promise.reject(new Error('The 3D map files are incomplete.'));
        return Promise.resolve({ ...v, scene: NS.createScene(v.THREE, v.mergeGeometries, v.mvt) });
    }

    // localStorage that never throws (blocked storage just means nothing is remembered).
    const browserStorage = {
        getItem(key) { try { return localStorage.getItem(key); } catch (_e) { return null; } },
        setItem(key, value) { try { localStorage.setItem(key, value); } catch (_e) { /* ignore */ } },
        removeItem(key) { try { localStorage.removeItem(key); } catch (_e) { /* ignore */ } },
    };

    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const num = (n) => (n == null ? '--' : Math.round(n).toLocaleString('en-US'));
    const trend = (vr) => (vr == null || Math.abs(vr) <= 150 ? '' : vr > 0 ? '▲' : '▼');

    const TEMPLATE = `
        <div class="a3d">
            <aside class="a3d-side">
                <header>
                    <div class="a3d-brand">
                        <h2>AIR<span>//</span>TRAFFIC</h2>
                        <div class="a3d-status" data-a3d="status" data-state="waiting"><i></i><span>CONNECTING</span></div>
                    </div>
                    <div class="a3d-subline"><span>ADS-B · 1090 MHZ</span><span data-a3d="status-msg"></span></div>
                    <div class="a3d-stats">
                        <div><b data-a3d="stat-total">0</b><label>AIRCRAFT</label></div>
                        <div><b data-a3d="stat-pos">0</b><label>ON MAP</label></div>
                        <div><b data-a3d="stat-max">--</b><label data-a3d="stat-max-label">MAX RANGE</label></div>
                    </div>
                    <div class="a3d-sort" data-a3d="sort"><label>SORT</label><button type="button" data-sort="dist" data-a3d="sort-dist" class="on">DISTANCE</button><button type="button" data-sort="alt">ALTITUDE</button><button type="button" data-sort="call">CALLSIGN</button></div>
                </header>
                <ul class="a3d-list" data-a3d="list"></ul>
                <div class="a3d-empty" data-a3d="empty" hidden>NO AIRCRAFT IN RANGE</div>
                <div class="a3d-grip" data-a3d="grip" role="separator" aria-orientation="vertical" aria-label="Resize the aircraft list" tabindex="0" title="Drag to resize the list (double-click to reset)"></div>
                <footer data-a3d="credits"></footer>
            </aside>
            <main class="a3d-view" data-a3d="view">
                <div class="a3d-gate" data-a3d="gate" hidden>
                    <div class="a3d-gate-card">
                        <h3>OUTSIDE DATA</h3>
                        <p>Both choices start off. They apply to the aircraft table and both maps in this browser. Change them later under Outside data.</p>
                        <label><input type="checkbox" data-a3d="g-map"><span><b>MAP DATA</b> OpenStreetMap tiles in 2D, AWS terrain and OpenFreeMap tiles in 3D. Your browser asks for the tiles around the map, so those services can see roughly where the receiver is.</span></label>
                        <label><input type="checkbox" data-a3d="g-lookups"><span><b>AIRCRAFT LOOKUPS</b> Registration, type, operator, route and photo, from adsbdb.com and planespotters.net. Your browser sends each aircraft's ICAO hex code (and callsign for the route).</span></label>
                        <button type="button" data-a3d="g-go">OPEN MAP</button>
                    </div>
                </div>
                <div class="a3d-hud">
                    <div><span class="a3d-clock" data-a3d="clock"></span><span data-a3d="cam"></span></div>
                    <div class="a3d-loading" data-a3d="loading"><span>TERRAIN</span><div><i></i></div></div>
                </div>
                <button type="button" class="a3d-close" data-a3d="close" aria-label="Close 3D map" title="Close (Esc)">&times;</button>
                <div class="a3d-tools">
                    <button type="button" data-a3d="t-home" title="Reset camera (H)">HOME</button>
                    <button type="button" class="a3d-gear" data-a3d="t-settings" aria-expanded="false" aria-controls="a3d-settings" aria-label="Map settings" title="Map settings">
                        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                            <circle cx="12" cy="12" r="3"/>
                            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
                        </svg>
                    </button>
                </div>
                <div class="a3d-settings" id="a3d-settings" data-a3d="settings" hidden>
                    <div class="a3d-set-head">SHOW</div>
                    <div class="a3d-set-toggles">
                        <button type="button" data-a3d="t-labels" class="on" title="Callsign labels (L)">LABELS</button>
                        <button type="button" data-a3d="t-trails" class="on" title="Flight path trails (T)">TRAILS</button>
                        <button type="button" data-a3d="t-streets" class="on" title="Street overlay (S)">STREETS</button>
                        <button type="button" data-a3d="t-rings" class="on" title="Range rings (R)">RINGS</button>
                        <button type="button" data-a3d="t-places" class="on" title="City names and airports (P)">PLACES</button>
                        <button type="button" data-a3d="t-hiderx" title="Hide the receiver marker and range rings, for screenshots and recordings (X)">HIDE RX</button>
                    </div>
                    <div class="a3d-set-head">OUTSIDE DATA</div>
                    <div class="a3d-set-toggles">
                        <button type="button" data-a3d="t-extmap" title="OpenStreetMap tiles in 2D, AWS terrain and OpenFreeMap tiles in 3D. Your browser asks for the tiles around the map, so those services can see roughly where the receiver is. Changing this reloads the map.">MAP DATA</button>
                        <button type="button" data-a3d="t-extlookups" title="Registration, type, operator, route and photo by aircraft, from adsbdb.com and planespotters.net. Applies across ADS-B views. Your browser sends aircraft hex codes and callsigns for routes. Changing this reloads the map.">LOOKUPS</button>
                    </div>
                    <p class="a3d-set-note">Both are off until you turn them on. HIDE RX only hides the marker and rings: map tile requests can still show the receiver's area to the services that serve them.</p>
                    <div class="a3d-set-head">VIEW</div>
                    <label title="Vertical exaggeration of terrain and altitude"><span>ALT ×</span><input data-a3d="t-exag" type="range" min="1" max="8" step="0.5" value="3"><b data-a3d="t-exag-v">3</b></label>
                    <label title="Glow around aircraft, trails and streets"><span>GLOW</span><input data-a3d="t-glow" type="range" min="0" max="1.5" step="0.1" value="1"><b data-a3d="t-glow-v">1.0</b></label>
                    <label title="Tilt-shift blur with color fringing: sharp across the middle, blurred toward the top and bottom (0 is off)"><span>TILT</span><input data-a3d="t-tilt" type="range" min="0" max="10" step="0.5" value="0"><b data-a3d="t-tilt-v">0.0</b></label>
                    <label class="a3d-set-wide" title="Smooths shimmering lines and jagged edges. SMAA is a cheap edge filter; HIGH also renders 1.5× larger and shrinks it down, MAX 2× (steadiest, needs a stronger GPU)."><span>SMOOTH</span><input data-a3d="t-smooth" type="range" min="0" max="3" step="1" value="1"><b data-a3d="t-smooth-v">SMAA</b></label>
                    <label title="Brightness of the 3D scene (labels and panels are not affected)"><span>BRIGHT</span><input data-a3d="t-bright" type="range" min="0.6" max="1.5" step="0.05" value="1"><b data-a3d="t-bright-v">1.0</b></label>
                    <div class="a3d-set-head">COLORS</div>
                    <button type="button" class="a3d-set-theme" data-a3d="t-theme" title="Switch color scheme (C)">NIGHT CITY</button>
                </div>
                <div class="a3d-legend"><span>0</span><i></i><span data-a3d="legend-max"></span></div>
                <div class="a3d-msg" data-a3d="msg">LOADING 3D ENGINE…</div>
                <section class="a3d-detail" data-a3d="detail" hidden>
                    <div class="a3d-d-head">
                        <div><div class="a3d-d-call" data-a3d="d-call"></div><div class="a3d-d-owner" data-a3d="d-owner"></div><div class="a3d-d-model" data-a3d="d-model"></div></div>
                        <button type="button" class="a3d-d-close" data-a3d="d-close" aria-label="Close detail" title="Deselect (Esc)">&times;</button>
                    </div>
                    <div class="a3d-d-tags" data-a3d="d-tags"></div>
                    <div class="a3d-d-visual"><div class="a3d-rings"><div class="a3d-d-icon" data-a3d="d-icon"></div></div></div>
                    <div class="a3d-d-grid" data-a3d="d-grid"></div>
                    <div class="a3d-d-profile"><label data-a3d="d-profile-label">ALTITUDE</label><canvas data-a3d="d-profile"></canvas></div>
                    <div class="a3d-d-actions">
                        <button type="button" data-a3d="d-follow" title="Camera follows this aircraft (F)">FOLLOW</button>
                        <button type="button" data-a3d="d-more" title="Route, photo and database details">ROUTE &amp; PHOTO</button>
                    </div>
                </section>
            </main>
        </div>`;

    // ------------------------------------------------------------ one open map
    // opts: { map, lookups, homeKnown } -- which outside services the user allowed, and whether the
    // receiver's own position is known (when it is not, the map centers on the aircraft and shows
    // nothing measured from the receiver).
    function startSession(root, libs, first, opts) {
        const { THREE, OrbitControls, EffectComposer, RenderPass, UnrealBloomPass, OutputPass, ShaderPass, SMAAPass, CSS2DRenderer, CSS2DObject } = libs;
        const { Terrain, createAircraftModel, Trail, TRAIL_INTERVAL } = libs.scene;
        const { toX, toZ, distanceMiles, bearingDegrees, FT2KM, KT2KMS, D2R, altitudeCSS } = NS.geo;
        const ID = NS.identity;
        const { homeKnown } = opts;
        const meta = NS.net.createMeta({ fetch: (...args) => window.fetch(...args), storage: browserStorage, allowed: () => opts.lookups && NS.net.preferences.lookups });
        const q = (name) => root.querySelector(`[data-a3d="${name}"]`);
        const view = q('view');
        const shared = { uTime: { value: 0 }, uExag: { value: 3 }, uStreets: { value: 1 }, palette: {} };
        for (const key of Object.keys(THEMES.night.terrain)) shared.palette[key] = { value: new THREE.Vector3() };
        for (const [key, value] of Object.entries(THEMES[savedTheme()].terrain)) shared.palette[key].value.set(value[0], value[1], value[2]);
        let themeName = savedTheme();
        const show = { labels: true, trails: true, places: true };
        const disposers = [];
        let metric = !!first.metric, destroyed = false;

        // Display units follow the listener's Metric setting; internals stay ft / kt / km.
        const U = {
            alt: (ft) => (ft == null ? '--' : num(metric ? ft * 0.3048 : ft)),
            altUnit: () => (metric ? 'M' : 'FT'),
            speed: (kt) => (kt == null ? '--' : num(metric ? kt * 1.852 : kt)),
            speedUnit: () => (metric ? 'KM/H' : 'KT'),
            dist: (km) => (metric ? km : km / MILE).toFixed(1),
            distUnit: () => (metric ? 'KM' : 'MI'),
            vr: (fpm) => (fpm == null ? '--' : `${fpm > 0 ? '+' : ''}${metric ? (fpm * 0.00508).toFixed(1) : num(fpm)}`),
            vrUnit: () => (metric ? 'M/S' : 'FPM'),
        };

        // ---- renderer
        const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
        renderer.domElement.className = 'a3d-gl';
        view.prepend(renderer.domElement);
        const labelLayer = document.createElement('div'); labelLayer.className = 'a3d-labels'; view.append(labelLayer);
        const labelRenderer = new CSS2DRenderer({ element: labelLayer });
        const scene = new THREE.Scene();
        scene.background = new THREE.Color('#03060b');
        const camera = new THREE.PerspectiveCamera(48, 1, 0.05, 5000);
        const HOME_VIEW = { position: new THREE.Vector3(-22, 46, 74), target: new THREE.Vector3(0, 2, 0) };
        camera.position.copy(HOME_VIEW.position);
        const controls = new OrbitControls(camera, renderer.domElement);
        controls.target.copy(HOME_VIEW.target);
        Object.assign(controls, { enableDamping: true, dampingFactor: 0.08, maxPolarAngle: Math.PI * 0.49, minDistance: 0.5, maxDistance: 650, zoomSpeed: 1.2, screenSpacePanning: false });
        const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: 4 }));
        composer.addPass(new RenderPass(scene, camera));
        const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), BLOOM, 0.3, 0.85);
        // The glow is a heavy blur, so it can be computed at three quarters of its usual (already
        // reduced) resolution without a visible difference.
        const bloomSetSize = bloom.setSize.bind(bloom);
        bloom.setSize = (w, h) => bloomSetSize(Math.max(2, Math.round(w * 0.75)), Math.max(2, Math.round(h * 0.75)));
        composer.addPass(bloom);
        // Tilt-shift: the band across the middle of the view stays sharp and the top and
        // bottom blur, which makes the terrain read as a miniature. Off at 0.
        // Two passes of a 32-tap spiral, the second turned and slightly tighter, so the
        // taps of the first are blended away instead of showing as ghost copies of lines.
        // Only the second pass pulls red and blue apart (radially, growing with the blur).
        const tiltPass = (turn, spread, fringe) => new ShaderPass({
            uniforms: { tDiffuse: { value: null }, uRadius: { value: 0 }, uTexel: { value: new THREE.Vector2(1, 1) } },
            vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
            fragmentShader: `uniform sampler2D tDiffuse; uniform float uRadius; uniform vec2 uTexel; varying vec2 vUv;
                void main() {
                    float r = smoothstep(0.1, 0.5, abs(vUv.y - 0.5)) * uRadius * ${spread};
                    vec2 fringe = normalize(vUv - 0.5 + 1e-4) * r * ${fringe} * uTexel;
                    vec3 sum = vec3(0.0);
                    for (int i = 0; i < 32; i++) {
                        float a = float(i) * 2.39996 + ${turn}, d = sqrt((float(i) + 0.5) / 32.0) * r;
                        vec2 uv = vUv + vec2(cos(a), sin(a)) * d * uTexel;
                        sum += vec3(texture2D(tDiffuse, uv + fringe).r, texture2D(tDiffuse, uv).g, texture2D(tDiffuse, uv - fringe).b);
                    }
                    gl_FragColor = vec4(sum / 32.0, 1.0);
                }`,
        });
        const tiltPasses = [tiltPass('0.0', '0.8', '0.0'), tiltPass('1.1', '0.65', '0.7')];
        for (const pass of tiltPasses) { pass.enabled = false; composer.addPass(pass); }
        // Linear tone mapping is a plain multiply in the output pass, so exposure 1
        // leaves colors untouched and the Bright slider scales the scene only.
        renderer.toneMapping = THREE.LinearToneMapping;
        composer.addPass(new OutputPass());
        // Smoothing: thin shader-drawn lines (streets, contours, the sea grid) are not touched by
        // the hardware multisampling, so they crawl when the camera drifts. SMAA cleans up their
        // edges after tone mapping, and the higher levels also render at a larger size and
        // shrink it down (supersampling), which steadies sub-pixel detail.
        const smaaPass = new SMAAPass(1, 1);
        composer.addPass(smaaPass);
        const SMOOTH_LEVELS = [{ name: 'OFF', smaa: false, scale: 1 }, { name: 'SMAA', smaa: true, scale: 1 },
                               { name: 'HIGH', smaa: true, scale: 1.5 }, { name: 'MAX', smaa: true, scale: 2 }];
        let smoothLevel = 1;
        function applySmooth() {
            const level = SMOOTH_LEVELS[smoothLevel];
            const w = view.clientWidth || 1, h = view.clientHeight || 1;
            // Never more than about 14 million pixels, whatever the screen and level.
            // On a very large screen a pixel ratio above 1.5 is hard to tell apart once SMAA runs.
            const dpr = Math.max(window.devicePixelRatio, 1), base = Math.max(w, h) * dpr > 2560 ? Math.min(dpr, 1.5) : dpr;
            const ratio = Math.min(base * level.scale, 3, Math.sqrt(14e6 / (w * h)));
            renderer.setPixelRatio(Math.max(1, ratio)); composer.setPixelRatio(Math.max(1, ratio));
            // SMAA already smooths the thin lines, so 2 samples of hardware multisampling are enough
            // for the aircraft edges; without SMAA keep 4.
            const samples = level.smaa ? 2 : 4;
            if (composer.renderTarget1.samples !== samples) {
                for (const target of [composer.renderTarget1, composer.renderTarget2]) { target.samples = samples; target.dispose(); }
            }
            smaaPass.enabled = level.smaa;
            resize();
        }
        function resize() {
            const w = view.clientWidth, h = view.clientHeight;
            if (!w || !h) return;
            renderer.setSize(w, h); composer.setSize(w, h); labelRenderer.setSize(w, h);
            for (const pass of tiltPasses) pass.uniforms.uTexel.value.set(1 / w, 1 / h);
            camera.aspect = w / h; camera.updateProjectionMatrix();
        }
        const observer = new ResizeObserver(resize); observer.observe(view); resize();

        // ---- adjustable list width (desktop): drag the handle, or focus it and use the arrow keys
        const shell = root.querySelector('.a3d'), grip = q('grip');
        const SIDE_DEFAULT = 340, SIDE_MIN = 300;
        const sideMax = () => Math.max(SIDE_MIN, Math.min(760, Math.round(window.innerWidth * 0.5)));
        let sideWidth = SIDE_DEFAULT;
        const setSide = (px, save) => {
            sideWidth = Math.round(Math.min(sideMax(), Math.max(SIDE_MIN, px)));
            shell.style.setProperty('--a3d-side-w', `${sideWidth}px`);
            grip.setAttribute('aria-valuemin', SIDE_MIN); grip.setAttribute('aria-valuemax', sideMax()); grip.setAttribute('aria-valuenow', sideWidth);
            if (save) { try { localStorage.setItem('adsb3d.sidew', String(sideWidth)); } catch (_e) { /* ignore */ } }
        };
        let savedSide = NaN;
        try { savedSide = parseFloat(localStorage.getItem('adsb3d.sidew')); } catch (_e) { /* ignore */ }
        setSide(Number.isFinite(savedSide) ? savedSide : SIDE_DEFAULT, false);
        grip.addEventListener('pointerdown', (e) => {
            if (e.button !== 0) return;
            grip.setPointerCapture(e.pointerId); root.classList.add('a3d-resizing'); e.preventDefault();
        });
        grip.addEventListener('pointermove', (e) => {
            if (grip.hasPointerCapture(e.pointerId)) setSide(e.clientX - shell.getBoundingClientRect().left, false);
        });
        const endDrag = (e) => {
            if (!grip.hasPointerCapture(e.pointerId)) return;
            grip.releasePointerCapture(e.pointerId); root.classList.remove('a3d-resizing'); setSide(sideWidth, true);
        };
        grip.addEventListener('pointerup', endDrag); grip.addEventListener('pointercancel', endDrag);
        grip.addEventListener('dblclick', () => setSide(SIDE_DEFAULT, true));
        grip.addEventListener('keydown', (e) => {
            const step = e.shiftKey ? 60 : 20;
            if (e.key === 'ArrowLeft') setSide(sideWidth - step, true);
            else if (e.key === 'ArrowRight') setSide(sideWidth + step, true);
            else if (e.key === 'Home') setSide(SIDE_MIN, true);
            else if (e.key === 'End') setSide(sideMax(), true);
            else return;
            e.preventDefault(); e.stopPropagation();
        });
        const reclamp = () => { setSide(sideWidth, false); applySmooth(); };
        window.addEventListener('resize', reclamp);
        disposers.push(() => window.removeEventListener('resize', reclamp));

        // ---- world
        const terrain = new Terrain(scene, renderer, shared, { external: opts.map });
        const loading = q('loading');
        terrain.onProgress = (done, total) => {
            loading.querySelector('i').style.width = `${done / total * 100}%`;
            if (done % 12 === 0 || done === total) drape();
            if (done === total) loading.style.opacity = 0;
        };
        const groundY = (x, z) => terrain.height(x, z) * 0.001 * shared.uExag.value;

        const stars = new THREE.PointsMaterial({ color: '#5f8aa8', size: 1.6, sizeAttenuation: false, transparent: true, opacity: 0.6 });
        {
            const n = 900, p = new Float32Array(n * 3);
            for (let i = 0; i < n; i++) {
                const a = Math.random() * Math.PI * 2, e = Math.random() * 0.9 + 0.04, r = 2600;
                p[i * 3] = Math.cos(a) * Math.cos(e) * r; p[i * 3 + 1] = Math.sin(e) * r; p[i * 3 + 2] = Math.sin(a) * Math.cos(e) * r;
            }
            const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(p, 3));
            scene.add(new THREE.Points(g, stars));
        }
        const geoLabel = (text, cls) => {
            const el = document.createElement('div'); el.className = `a3d-geo ${cls}`; el.textContent = text;
            return new CSS2DObject(el);
        };
        const rings = new THREE.Group(); scene.add(rings);
        const ringItems = (metric ? [10, 25, 50, 100, 200] : [5, 15, 30, 60, 120]).map((range, i) => {
            const segs = 256, g = new THREE.BufferGeometry();
            g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(segs * 3), 3));
            const line = new THREE.LineLoop(g, new THREE.LineBasicMaterial({ color: i === 1 ? '#ff2bd6' : '#00d5ff', transparent: true, opacity: i === 1 ? 0.55 : 0.22, depthTest: false, blending: THREE.AdditiveBlending }));
            line.renderOrder = 1; line.frustumCulled = false;
            const label = geoLabel(`${range} ${U.distUnit()}`, ''); rings.add(line, label);
            return { km: metric ? range : range * MILE, line, label, segs };
        });
        const beacon = new THREE.Group(); scene.add(beacon);
        const beam = new THREE.Mesh(new THREE.CylinderGeometry(0.03, 0.03, 1, 6, 1, true), new THREE.MeshBasicMaterial({ color: '#fcee0a', transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false }));
        const pulseRing = new THREE.Mesh(new THREE.RingGeometry(0.95, 1, 64), new THREE.MeshBasicMaterial({ color: '#fcee0a', transparent: true, opacity: 0.8, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false }));
        pulseRing.rotation.x = -Math.PI / 2;
        const beaconLabel = geoLabel('◆ RECEIVER', 'home');
        beacon.add(beam, pulseRing, beaconLabel);

        const places = [];   // filled by terrain.onPlaces below
        function drape() {
            for (const { km, line, label, segs } of ringItems) {
                const p = line.geometry.attributes.position;
                for (let i = 0; i < segs; i++) {
                    const t = i / segs * Math.PI * 2, x = Math.sin(t) * km, z = -Math.cos(t) * km;
                    p.setXYZ(i, x, groundY(x, z) + 0.06, z);
                }
                p.needsUpdate = true;
                label.position.set(0, groundY(0, -km) + 0.3, -km);
            }
            for (const p of places) p.label.position.y = groundY(p.x, p.z) + 0.25;
            beacon.position.y = groundY(0, 0);
            beam.scale.y = 2.2 * shared.uExag.value; beam.position.y = 1.1 * shared.uExag.value;
            beaconLabel.position.y = 2.2 * shared.uExag.value + 0.4;
        }
        drape();

        // ---- place names and airports (from the same vector tiles as the streets)
        // Shown by importance and camera distance so the map never fills with text.
        const PLACE_RANGE = { city: 520, town: 42, airport: 34, hub: 300 };
        terrain.onPlaces = (found) => {
            for (const p of found) {
                if (places.length >= 600) return;
                // Neighbouring detail levels repeat the same point: keep the first.
                if (places.some((o) => o.kind === p.kind && o.name === p.name && Math.hypot(o.x - p.x, o.z - p.z) < 6)) continue;
                const airport = p.kind === 'airport';
                const text = airport ? (p.code || p.name.replace(/ (International |Municipal |Regional |Executive )?Airport$/i, '')).toUpperCase() : p.name.toUpperCase();
                const el = document.createElement('div');
                el.className = `a3d-geo a3d-place ${airport ? (p.major ? 'apt hub' : 'apt') : p.kind}`;
                el.textContent = text; el.title = p.name;
                const label = new CSS2DObject(el);
                label.position.set(p.x, groundY(p.x, p.z) + 0.25, p.z); label.visible = false;
                scene.add(label);
                places.push({ ...p, label, range: PLACE_RANGE[airport ? (p.major ? 'hub' : 'airport') : p.kind] });
            }
        };
        function showPlaces() {
            for (const p of places) p.label.visible = show.places && camera.position.distanceTo(p.label.position) < p.range;
            for (const { label } of ringItems) label.visible = rings.visible;
        }

        // ---- aircraft
        const crafts = new Map();
        let latest = [], selected = null, following = false, lostRecord = null, sort = homeKnown ? 'dist' : 'alt';
        // The pulsing brackets sit inside a wrapper: CSS2DRenderer owns the wrapper's
        // transform, and animating the same element would scale its screen offset too.
        const reticleEl = document.createElement('div');
        reticleEl.append(Object.assign(document.createElement('div'), { className: 'a3d-reticle' }));
        const reticle = new CSS2DObject(reticleEl);
        const dropMaterial = new THREE.LineBasicMaterial({ color: '#00f0ff', transparent: true, opacity: 0.28, blending: THREE.AdditiveBlending, depthWrite: false });
        const padGeometry = new THREE.RingGeometry(0.75, 1, 24); padGeometry.rotateX(-Math.PI / 2);

        class Craft {
            constructor(a) {
                this.hex = a.hex; this.data = a;
                this.anchor = new THREE.Group(); scene.add(this.anchor);
                this.pos = this.anchor.position;
                this.bx = toX(a.lon); this.bz = toZ(a.lat); this.lat = a.lat; this.lon = a.lon;
                this.alt = a.alt == null ? 0 : a.alt;
                this.pos.set(this.bx, Math.max(0, this.alt) * FT2KM * shared.uExag.value, this.bz);
                this.heading = a.track == null ? 0 : a.track; this.turn = 0; this.roll = 0; this.pitch = 0; this.opacity = 0;
                this.posAt = this.trackAt = performance.now(); this.lastTrack = a.track; this.sampleAt = 0;

                const wrap = document.createElement('div');
                this.labelEl = document.createElement('div'); this.labelEl.className = 'a3d-lbl'; wrap.append(this.labelEl);
                this.labelEl.addEventListener('click', () => select(this.hex, false));
                this.label = new CSS2DObject(wrap); this.anchor.add(this.label);

                const dg = new THREE.BufferGeometry(); dg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(6), 3));
                this.drop = new THREE.Line(dg, dropMaterial); this.drop.frustumCulled = false; scene.add(this.drop);
                this.pad = new THREE.Mesh(padGeometry, new THREE.MeshBasicMaterial({ color: THEMES[themeName].css.pri, transparent: true, opacity: 0.3, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
                scene.add(this.pad);
                this.trail = new Trail(scene, shared);
                this.trail.rebuild(Date.now());
                this.update(a, performance.now());
            }

            update(a, now) {
                this.data = a;
                if (a.lat !== this.lat || a.lon !== this.lon) {
                    this.lat = a.lat; this.lon = a.lon; this.bx = toX(a.lon); this.bz = toZ(a.lat); this.posAt = now;
                }
                if (a.alt != null) this.alt = a.alt;
                if (a.track != null && this.lastTrack != null && a.track !== this.lastTrack) {
                    const dt = (now - this.trackAt) / 1000;
                    if (dt > 0.4 && dt < 6) this.turn += ((((a.track - this.lastTrack + 540) % 360) - 180) / dt - this.turn) * 0.35;
                    this.trackAt = now;
                } else if (now - this.trackAt > 5000) this.turn *= 0.6;
                if (a.track != null) this.lastTrack = a.track;

                const key = `${a.cls}|${a.role}|${themeName}`;
                if (this.modelKey !== key) {
                    if (this.model) { this.anchor.remove(this.model.group); this.model.skin.dispose(); this.model.wire.dispose(); }
                    this.model = createAircraftModel(a.cls, HOLO[a.role], shared.uTime);
                    this.model.group.rotation.order = 'YXZ';
                    this.anchor.add(this.model.group); this.modelKey = key;
                }
                const level = a.alt == null ? '---' : U.alt(a.alt);
                const text = `${a.callsign}|${level}`;
                if (this.labelText !== text) { this.labelText = text; this.labelEl.innerHTML = `${esc(a.callsign)}<small>${level}</small>`; }
                this.labelEl.style.setProperty('--c', altitudeCSS(a.alt));
            }

            frame(dt, now) {
                const a = this.data, exag = shared.uExag.value;
                // Dead-reckon between reports so motion stays smooth at 1 Hz data.
                let ahead = Math.min((now - this.posAt) / 1000, 4);
                if (a.speed == null || a.track == null) ahead = 0;
                const th = (a.track || 0) * D2R, v = (a.speed || 0) * KT2KMS;
                const tx = this.bx + Math.sin(th) * v * ahead, tz = this.bz - Math.cos(th) * v * ahead;
                const ty = Math.max(0, this.alt + (a.vr || 0) / 60 * Math.min(ahead, 2)) * FT2KM * exag;
                const k = 1 - Math.exp(-dt * 2.5);
                this.pos.x += (tx - this.pos.x) * k; this.pos.z += (tz - this.pos.z) * k; this.pos.y += (ty - this.pos.y) * k;
                const ground = groundY(this.pos.x, this.pos.z);
                if (this.pos.y < ground + 0.02) this.pos.y = ground + 0.02;

                if (a.track != null) this.heading += (((a.track - this.heading + 540) % 360) - 180) * (1 - Math.exp(-dt * 3));
                const heli = this.model.kind === 'heli';
                const rollTarget = THREE.MathUtils.clamp(this.turn * (heli ? 3 : 9), -40, 40);
                const pitchTarget = a.speed && a.vr != null && !heli ? THREE.MathUtils.clamp(Math.atan2(a.vr / 101.27, a.speed) / D2R * 1.6, -18, 18) : 0;
                this.roll += (rollTarget - this.roll) * (1 - Math.exp(-dt * 1.5));
                this.pitch += (pitchTarget - this.pitch) * (1 - Math.exp(-dt * 1.5));
                const g = this.model.group;
                g.rotation.set(this.pitch * D2R, -this.heading * D2R, -this.roll * D2R);
                if (this.model.rotor) this.model.rotor.rotation.y -= dt * 22;

                // Near-constant apparent size, with a floor when the camera flies in close.
                const dist = camera.position.distanceTo(this.pos), isSel = selected === this.hex;
                const scale = THREE.MathUtils.clamp(dist * 0.03, 0.1, 22) * this.model.size * (isSel ? 1.15 : 1);
                g.scale.setScalar(scale);
                this.label.position.y = scale * 0.25;

                this.opacity = Math.min(1, this.opacity + dt * 1.5);
                const stale = a.seen > 20 ? 0.45 : 1;
                this.model.uniforms.uOpacity.value = this.opacity * stale;
                this.model.wire.opacity = (isSel ? 0.9 : 0.5) * this.opacity * stale;
                this.model.uniforms.uBoost.value += ((isSel ? 0.9 : 0) - this.model.uniforms.uBoost.value) * 0.15;
                this.trail.uniforms.uBoost.value = isSel ? 1 : 0;
                this.trail.uniforms.uOpacity.value = selected && !isSel ? 0.45 : 1;

                const d = this.drop.geometry.attributes.position;
                d.setXYZ(0, this.pos.x, this.pos.y, this.pos.z); d.setXYZ(1, this.pos.x, ground, this.pos.z); d.needsUpdate = true;
                this.pad.position.set(this.pos.x, ground + 0.04, this.pos.z);
                this.pad.scale.setScalar(THREE.MathUtils.clamp(dist * 0.006, 0.08, 4));

                // Trail samples the smoothed display position so the ribbon has no kinks.
                const t = Date.now();
                if (t - this.sampleAt >= TRAIL_INTERVAL) {
                    const last = this.trail.points[this.trail.points.length - 1];
                    if (!last || Math.hypot(last.x - this.pos.x, last.z - this.pos.z) > 0.03 || Math.abs(last.alt - this.alt) > 50) this.trail.add(this.pos.x, this.pos.z, this.pos.y / (FT2KM * exag), t);
                    this.sampleAt = t; this.trail.rebuild(t);
                }
                this.trail.head(this.pos, this.alt);
                this.trail.visible = show.trails;
                this.label.visible = show.labels || isSel;
                this.labelEl.classList.toggle('sel', isSel);
            }

            dispose() {
                scene.remove(this.anchor, this.drop, this.pad);
                this.label.element.remove(); this.trail.dispose();
                this.drop.geometry.dispose(); this.pad.material.dispose(); this.model.skin.dispose(); this.model.wire.dispose();
            }
        }

        // ---- sidebar list
        const rows = new Map(), list = q('list');
        list.addEventListener('click', (e) => { const li = e.target.closest('li[data-hex]'); if (li) select(li.dataset.hex, true); });
        q('sort').addEventListener('click', (e) => {
            const b = e.target.closest('button[data-sort]'); if (!b) return;
            sort = b.dataset.sort;
            q('sort').querySelectorAll('button').forEach((x) => x.classList.toggle('on', x === b));
            renderList();
        });
        function renderList() {
            const key = { dist: (a) => (a.rel ? a.dist : 1e6 + (a.alt || 0)), alt: (a) => -(a.alt == null ? -1e6 : a.alt), call: (a) => a.callsign }[sort];
            const sorted = [...latest].sort((a, b) => (a.pos === b.pos ? 0 : a.pos ? -1 : 1) || (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0));
            const live = new Set();
            for (const a of sorted) {
                live.add(a.hex);
                let row = rows.get(a.hex);
                if (!row) {
                    row = { el: document.createElement('li'), sig: '' };
                    row.el.dataset.hex = a.hex;
                    row.el.innerHTML = '<div class="a3d-ico"></div><div class="a3d-mid"><div class="a3d-cs"></div><div class="a3d-sub" data-f="model"></div></div><div class="a3d-num"><div class="a3d-alt"></div><div class="a3d-sub" data-f="where"></div></div>';
                    rows.set(a.hex, row);
                }
                const el = row.el, iconSig = `${a.kind}|${a.cls}|${a.role}|${a.airline ? a.airline.code : ''}`;
                if (row.iconSig !== iconSig) {
                    row.iconSig = iconSig;
                    el.querySelector('.a3d-ico').innerHTML = ID.iconSVG(a.kind, a.role, 'tilt', a.cls);
                }
                const emergency = EMERGENCY[a.squawk];
                const sig = [a.callsign, a.name, a.role, a.alt, a.vr, a.speed, a.rel ? a.dist.toFixed(1) : '', a.rel ? ID.compass(a.bearing) : '', emergency, metric, themeName].join('|');
                if (row.sig !== sig) {
                    row.sig = sig;
                    const tag = emergency ? `<span class="a3d-tag alert">${emergency}</span>` : a.role !== 'standard' ? `<span class="a3d-tag" style="--c:${ID.ROLE_COLOR[a.role]}">${a.role.toUpperCase()}</span>` : '';
                    el.querySelector('.a3d-cs').innerHTML = esc(a.callsign) + tag;
                    const badge = ID.badgeSVG(a), wordmark = badge.includes('a3d-wordmark');
                    el.querySelector('[data-f="model"]').innerHTML = badge + `<span>${esc(a.airline && !wordmark ? `${a.airline.name} · ${a.name}` : a.name)}</span>`;
                    el.querySelector('.a3d-alt').innerHTML = `${U.alt(a.alt)}<small> ${U.altUnit()}</small> <i>${trend(a.vr)}</i>`;
                    el.querySelector('[data-f="where"]').textContent = a.rel ? `${U.speed(a.speed)} ${U.speedUnit()} · ${U.dist(a.dist)} ${U.distUnit()} ${ID.compass(a.bearing)}` : a.pos ? `${U.speed(a.speed)} ${U.speedUnit()}` : 'NO POSITION';
                    el.style.setProperty('--alt', altitudeCSS(a.alt));
                }
                el.classList.toggle('nopos', !a.pos);
                el.classList.toggle('sel', a.hex === selected);
                el.classList.toggle('alert', !!emergency);
            }
            for (const [hex, row] of rows) if (!live.has(hex)) { row.el.remove(); rows.delete(hex); }
            let node = list.firstElementChild;   // re-order only when needed so hover/scroll stay stable
            for (const a of sorted) {
                const el = rows.get(a.hex).el;
                if (el !== node) list.insertBefore(el, node); else node = node.nextElementSibling;
            }
            q('empty').hidden = sorted.length > 0;
        }

        // ---- detail panel
        function renderDetail() {
            const panel = q('detail');
            const record = selected && latest.find((a) => a.hex === selected);
            if (record) lostRecord = record;
            const a = record || (selected && lostRecord);
            if (!a) { panel.hidden = true; return; }
            panel.hidden = false;
            panel.classList.toggle('lost', !record);
            q('d-follow').classList.toggle('on', following);
            const iconSig = `${a.hex}|${a.kind}|${a.cls}|${a.role}`;
            if (panel.dataset.icon !== iconSig) { panel.dataset.icon = iconSig; q('d-icon').innerHTML = ID.iconSVG(a.kind, a.role, '', a.cls); }
            q('d-icon').style.setProperty('--track', `${a.track == null ? 32 : a.track}deg`);
            q('d-call').textContent = a.callsign;
            q('d-model').textContent = a.name;
            const emergency = EMERGENCY[a.squawk];
            q('d-tags').innerHTML = [
                !record ? '<span class="a3d-tag alert">SIGNAL LOST</span>' : '<span class="a3d-tag" style="--c:#39ffb0">LIVE</span>',
                emergency ? `<span class="a3d-tag alert">${emergency}</span>` : '',
                a.role !== 'standard' ? `<span class="a3d-tag" style="--c:${ID.ROLE_COLOR[a.role]}">${a.role.toUpperCase()}</span>` : '',
                !a.pos ? '<span class="a3d-tag" style="--c:#8aa4b0">NO POSITION</span>' : '',
            ].join('');
            const ownerSig = `${a.hex}|${a.role}|${a.airline ? a.airline.code : ''}|${a.ownOp}`;
            if (panel.dataset.owner !== ownerSig) {
                panel.dataset.owner = ownerSig;
                const operator = a.airline ? a.airline.name : (a.ownOp || '');
                const badge = ID.badgeSVG(a);
                q('d-owner').innerHTML = badge.includes('a3d-wordmark') ? badge : (operator ? badge + `<span>${esc(operator)}</span>` : '');
            }
            const cell = (label, value, unit, cls) => `<div class="a3d-cell ${cls || ''}"><label>${label}</label><b>${value}</b>${unit ? `<small>${unit}</small>` : ''}</div>`;
            q('d-grid').innerHTML = [
                cell('ALTITUDE', `<span style="color:${altitudeCSS(a.alt)}">${U.alt(a.alt)}</span>`, U.altUnit(), 'big'),
                cell('DISTANCE', a.rel ? U.dist(a.dist) : '--', U.distUnit(), 'big accent'),
                cell('SPEED', U.speed(a.speed), U.speedUnit()),
                cell('LOOK', a.rel ? `${ID.compass(a.bearing)} <em>${Math.round(a.bearing)}°</em>` : '--', '', 'accent'),
                cell('VERT RATE', `${U.vr(a.vr)} ${trend(a.vr)}`, U.vrUnit()),
                cell('TRACK', a.track == null ? '--' : `${Math.round(a.track)}° <em>${ID.compass(a.track)}</em>`),
                cell('SQUAWK', esc(a.squawk || '--'), '', emergency ? 'alert' : ''),
                cell('ICAO HEX', esc(a.hex.toUpperCase())),
                cell('REGISTRATION', esc(a.reg || '--')),
                cell('TYPE', esc(a.type || '--')),
                cell('POSITION', a.pos ? `${a.lat.toFixed(4)}, ${a.lon.toFixed(4)}` : '--', '', 'wide'),
                cell('LAST MSG', `${Math.round(a.seen)}s`), cell('MESSAGES', num(a.messages)),
            ].join('');
            profile((crafts.get(a.hex) || { trail: { points: [] } }).trail.points, a);
        }
        function profile(history, a) {
            const canvas = q('d-profile'), dpr = window.devicePixelRatio || 1;
            const w = canvas.clientWidth, h = canvas.clientHeight;
            if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
            const c = canvas.getContext('2d'); c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, w, h);
            const pts = history.filter((p) => p.alt != null);
            q('d-profile-label').textContent = pts.length > 1 ? `ALTITUDE · LAST ${Math.max(1, Math.round((pts[pts.length - 1].t - pts[0].t) / 60000))} MIN` : 'ALTITUDE · COLLECTING';
            if (pts.length < 2) return;
            const t0 = pts[0].t, t1 = pts[pts.length - 1].t, max = Math.max(2000, ...pts.map((p) => p.alt)) * 1.1;
            const X = (t) => 2 + (t - t0) / Math.max(1, t1 - t0) * (w - 4), Y = (alt) => h - 3 - Math.max(0, alt) / max * (h - 8);
            c.lineWidth = 1.6;
            for (let i = 1; i < pts.length; i++) { c.beginPath(); c.strokeStyle = altitudeCSS(pts[i].alt); c.moveTo(X(pts[i - 1].t), Y(pts[i - 1].alt)); c.lineTo(X(pts[i].t), Y(pts[i].alt)); c.stroke(); }
        }
        q('d-close').addEventListener('click', () => select(null));
        q('d-follow').addEventListener('click', () => { following = !following; renderDetail(); });
        q('d-more').hidden = !window.AdsbFlightModal || !opts.lookups;
        q('d-more').addEventListener('click', () => {
            const a = latest.find((x) => x.hex === selected) || lostRecord;
            if (a && window.AdsbFlightModal) window.AdsbFlightModal.show(a.raw, metric);
        });

        // ---- selection + camera
        const flight = { active: false, t: 0, fromT: new THREE.Vector3(), toT: new THREE.Vector3(), fromP: new THREE.Vector3(), toP: new THREE.Vector3() };
        function flyTo(target, position) {
            flight.active = true; flight.t = 0;
            flight.fromT.copy(controls.target); flight.fromP.copy(camera.position); flight.toT.copy(target); flight.toP.copy(position);
        }
        function focus(hex) {
            const craft = crafts.get(hex); if (!craft) return;
            const offset = camera.position.clone().sub(controls.target);
            offset.setLength(THREE.MathUtils.clamp(offset.length(), 12, 55));
            if (offset.y < offset.length() * 0.3) offset.y = offset.length() * 0.3;
            flyTo(craft.pos, craft.pos.clone().add(offset));
        }
        function select(hex, fly) {
            if (hex && hex === selected) { if (fly) focus(hex); return; }
            // Follow stays on across a change of aircraft until the user turns it off (or
            // deselects); the camera then glides to the new one before it starts tracking.
            selected = hex; lostRecord = null; following = following && !!hex;
            reticle.removeFromParent();
            const craft = hex && crafts.get(hex);
            if (craft) { craft.anchor.add(reticle); if (fly || following) focus(hex); }
            renderList();
            if (hex && rows.get(hex)) rows.get(hex).el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
            renderDetail();
        }
        const projected = new THREE.Vector3();
        function pick(cx, cy) {   // screen-space: nearest aircraft within a finger's width
            const rect = renderer.domElement.getBoundingClientRect();
            let best = null, bestD = 30;
            for (const craft of crafts.values()) {
                projected.copy(craft.pos).project(camera);
                if (projected.z > 1) continue;
                const d = Math.hypot((projected.x + 1) / 2 * rect.width + rect.left - cx, (1 - projected.y) / 2 * rect.height + rect.top - cy);
                if (d < bestD) { bestD = d; best = craft.hex; }
            }
            return best;
        }
        let down = null;
        const canvas = renderer.domElement;
        canvas.addEventListener('pointerdown', (e) => { down = { x: e.clientX, y: e.clientY }; flight.active = false; if (!q('settings').hidden) q('t-settings').click(); });
        canvas.addEventListener('pointerup', (e) => {
            if (!down || Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5) return;
            const hit = pick(e.clientX, e.clientY);
            if (hit) select(hit, false); else if (selected) select(null);
        });
        canvas.addEventListener('dblclick', (e) => { const hit = pick(e.clientX, e.clientY); if (hit) { select(hit, false); focus(hit); } });
        canvas.addEventListener('pointermove', (e) => { canvas.style.cursor = e.buttons ? 'grabbing' : pick(e.clientX, e.clientY) ? 'pointer' : 'grab'; });

        // ---- settings panel + keys
        // Hide RX: take the receiver marker and the range rings (centered on it) off the scene so a
        // screenshot or recording does not show where the antenna is. The RINGS button keeps its own state.
        let ringsOn = true, hideRx = false;
        function applyRx() {
            // Also hidden when the receiver's position is unknown: they would be centered on a guess.
            const shown = !hideRx && homeKnown;
            beacon.visible = beaconLabel.visible = shown;
            rings.visible = ringsOn && shown;
            showPlaces();
        }
        const toggle = (name, fn) => { const b = q(name); b.addEventListener('click', () => fn(b.classList.toggle('on'))); return b; };
        const keys = {
            l: toggle('t-labels', (on) => { show.labels = on; }),
            t: toggle('t-trails', (on) => { show.trails = on; }),
            s: toggle('t-streets', (on) => { shared.uStreets.value = on ? 1 : 0; }),
            r: toggle('t-rings', (on) => { ringsOn = on; applyRx(); }),
            x: toggle('t-hiderx', (on) => { hideRx = on; applyRx(); try { localStorage.setItem('adsb3d.hiderx', on ? 'on' : 'off'); } catch (_e) { /* ignore */ } }),
            p: toggle('t-places', (on) => { show.places = on; showPlaces(); }),
        };
        // The old IDENT button is gone; drop what it saved.
        browserStorage.removeItem('adsb3d.ident');
        if (!homeKnown) {
            q('sort-dist').hidden = true; q('sort').querySelector('[data-sort="alt"]').classList.add('on');
            q('t-rings').hidden = true; q('t-hiderx').hidden = true;
        }
        // Outside data: the choice is saved, then the map reloads so it starts again with it.
        const priv = NS.net.preferences;
        const outside = (name, button) => {
            q(button).classList.toggle('on', priv[name]);
            q(button).addEventListener('click', () => {
                const on = !priv[name];
                priv.set(name, on);
                root.dispatchEvent(new CustomEvent('a3d-reopen'));
            });
        };
        outside('map', 't-extmap'); outside('lookups', 't-extlookups');
        q('credits').innerHTML = (opts.map
            ? 'Streets &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors, <a href="https://openmaptiles.org/" target="_blank" rel="noopener">OpenMapTiles</a>, <a href="https://openfreemap.org/" target="_blank" rel="noopener">OpenFreeMap</a> · Terrain: Mapzen Terrarium'
            : 'Map data off')
            + (opts.lookups ? ' · Identity: adsbdb.com' : ' · Lookups off');
        try { if (localStorage.getItem('adsb3d.hiderx') === 'on') { q('t-hiderx').classList.add('on'); hideRx = true; applyRx(); } } catch (_e) { /* ignore */ }
        applyRx();   // also hides the marker and rings at once when the receiver position is unknown
        // Glow and brightness act on the rendered scene only, and are remembered.
        const dial = (name, key, apply, fallback = 1, format = (v) => v.toFixed(1)) => {
            const input = q(name), out = q(`${name}-v`);
            const set = (value) => { input.value = value; out.textContent = format(+input.value); apply(+input.value); };
            let saved = null;
            try { saved = parseFloat(localStorage.getItem(key)); } catch (_e) { /* ignore */ }
            set(Number.isFinite(saved) ? saved : fallback);
            input.addEventListener('input', () => {
                set(input.value);
                try { localStorage.setItem(key, input.value); } catch (_e) { /* ignore */ }
            });
        };
        dial('t-glow', 'adsb3d.glow', (v) => { bloom.strength = BLOOM * v; bloom.enabled = v > 0; });
        dial('t-tilt', 'adsb3d.tilt', (v) => { for (const pass of tiltPasses) { pass.uniforms.uRadius.value = v * 1.6; pass.enabled = v > 0; } }, 0);
        dial('t-smooth', 'adsb3d.smooth', (v) => { smoothLevel = Math.max(0, Math.min(SMOOTH_LEVELS.length - 1, Math.round(v))); applySmooth(); }, 1,
            (v) => SMOOTH_LEVELS[Math.max(0, Math.min(SMOOTH_LEVELS.length - 1, Math.round(v)))].name);
        dial('t-bright', 'adsb3d.bright', (v) => { renderer.toneMappingExposure = v; });
        // The settings panel stays closed until asked for; the keys work either way.
        const settings = q('settings'), gear = q('t-settings');
        const openSettings = (open) => { settings.hidden = !open; gear.setAttribute('aria-expanded', String(open)); gear.classList.toggle('on', open); };
        gear.addEventListener('click', () => openSettings(settings.hidden));
        const goHome = () => { following = false; flyTo(HOME_VIEW.target, HOME_VIEW.position); renderDetail(); };
        q('t-home').addEventListener('click', goHome);
        q('t-exag').addEventListener('input', (e) => {
            const before = shared.uExag.value, value = +e.target.value;
            shared.uExag.value = value; q('t-exag-v').textContent = value;
            for (const c of crafts.values()) { c.pos.y *= value / before; c.trail.rebuild(Date.now()); }
            drape();
        });
        // Returns true when the key was used, so the modal's Esc only closes it when nothing is selected.
        function onKey(e) {
            wake();
            if (e.target.tagName === 'INPUT' || e.ctrlKey || e.metaKey || e.altKey) return false;
            const k = e.key.toLowerCase();
            if (k === 'escape' && !settings.hidden) { openSettings(false); gear.focus(); return true; }
            if (k === 'escape') { if (!selected) return false; select(null); return true; }
            if (k === 'f' && selected) { following = !following; renderDetail(); return true; }
            if (k === 'h') { goHome(); return true; }
            if (k === 'c') { cycleTheme(); return true; }
            if (k === 'g') { perf.hidden = !perf.hidden; return true; }
            if (keys[k]) { keys[k].click(); return true; }
            return false;
        }

        // ---- data
        function apply(status) {
            metric = !!status.metric;
            const toFt = metric ? 3.28084 : 1, toKt = metric ? 1 / 1.852 : 1;
            latest = (status.aircraft || []).filter((r) => r && r.hex && (r.seen || 0) <= STALE_HIDE_SECONDS).map((r) => {
                const m = meta.get(r.hex) || {};
                const a = {
                    raw: r, hex: r.hex, flight: String(r.flight || '').trim().toUpperCase(), squawk: String(r.squawk || ''),
                    alt: typeof r.altitude === 'number' ? r.altitude * toFt : null, speed: typeof r.speed === 'number' ? r.speed * toKt : null,
                    track: typeof r.track === 'number' ? r.track : null, vr: typeof r.vert_rate === 'number' ? r.vert_rate : null,
                    seen: r.seen || 0, messages: r.messages || 0,
                    pos: typeof r.lat === 'number' && typeof r.lon === 'number' && !(r.lat === 0 && r.lon === 0),
                    reg: m.r || '', type: m.t || '', desc: m.desc || '', ownOp: m.own || '',
                };
                a.callsign = ID.callsign(a); a.name = ID.modelName(a); a.kind = ID.silhouette(a); a.role = ID.role(a);
                a.airline = ID.airline(a); a.cls = ID.modelClass(a);
                a.rel = homeKnown && a.pos;
                if (a.pos) { a.lat = r.lat; a.lon = r.lon; }
                if (a.rel) { a.dist = distanceMiles(a.lat, a.lon) * MILE; a.bearing = bearingDegrees(a.lat, a.lon); }
                return a;
            });
            const now = performance.now(), live = new Set();
            for (const a of latest) {
                if (!a.pos) continue;
                live.add(a.hex);
                const craft = crafts.get(a.hex);
                if (craft) craft.update(a, now); else {
                    const made = new Craft(a); crafts.set(a.hex, made);
                    if (selected === a.hex) made.anchor.add(reticle);
                }
            }
            for (const [hex, craft] of crafts) if (!live.has(hex)) {
                if (hex === selected) { reticle.removeFromParent(); following = false; }
                craft.dispose(); crafts.delete(hex);
            }
            const positioned = latest.filter((a) => a.pos);
            const state = q('status'), running = !!status.running;
            state.dataset.state = running ? 'live' : 'offline';
            state.querySelector('span').textContent = running ? 'LIVE' : 'STOPPED';
            q('status-msg').textContent = running ? '' : (status.last_error ? String(status.last_error).slice(0, 40).toUpperCase() : 'RECEIVER NOT RUNNING');
            q('stat-total').textContent = latest.length; q('stat-pos').textContent = positioned.length;
            q('stat-max').textContent = homeKnown && positioned.length ? U.dist(Math.max(...positioned.map((a) => a.dist))).replace(/\.\d$/, '') : '--';
            q('stat-max-label').textContent = `MAX RANGE ${U.distUnit()}`;
            q('legend-max').textContent = metric ? '13,700 M' : '45,000 FT';
            renderList(); renderDetail();
        }
        apply(first);

        // ---- color scheme
        function applyTheme(name) {
            const theme = THEMES[name];
            themeName = name;
            for (const [key, value] of Object.entries(theme.css)) root.style.setProperty(`--a3d-${key === 'onhi' ? 'on-hi' : key}`, value);
            const ramp = theme.stops.map(([ft, c]) => `rgb(${c.join(',')}) ${Math.round(ft / 450)}%`).join(', ');
            root.style.setProperty('--a3d-ramp', `linear-gradient(90deg, ${ramp})`);
            for (const [key, value] of Object.entries(theme.terrain)) shared.palette[key].value.set(value[0], value[1], value[2]);
            NS.geo.setAltitudeStops(theme.stops);
            HOLO.standard = theme.holo;
            scene.background.set(theme.sky);
            stars.color.set(theme.stars);
            ringItems.forEach(({ line }, i) => line.material.color.set(i === 1 ? theme.css.sec : theme.css.pri));
            beam.material.color.set(theme.css.hi); pulseRing.material.color.set(theme.css.hi);
            dropMaterial.color.set(theme.css.pri);
            const now = performance.now(), t = Date.now();
            for (const craft of crafts.values()) {   // models are re-made through the theme-keyed modelKey
                craft.pad.material.color.set(theme.css.pri);
                craft.update(craft.data, now);
                craft.trail.rebuild(t);
            }
            q('t-theme').textContent = theme.label;
            renderList(); renderDetail();
        }
        const cycleTheme = () => {
            const names = Object.keys(THEMES), next = names[(names.indexOf(themeName) + 1) % names.length];
            applyTheme(next);
            try { localStorage.setItem(THEME_KEY, next); } catch (_e) { /* ignore */ }
        };
        q('t-theme').addEventListener('click', cycleTheme);
        applyTheme(themeName);

        // ---- frame loop
        // The map redraws at full speed while you move the camera or follow a plane, and at about
        // 30 frames a second once it has been still for a moment. Aircraft positions only arrive
        // about once a second and are smoothed, so the slower rate looks the same but costs half.
        const delta = new THREE.Vector3();
        let last = performance.now(), hudAt = 0, lastDraw = 0, lastInput = performance.now(), labelTick = 0;
        const wake = () => { lastInput = performance.now(); };
        controls.addEventListener('change', wake);
        for (const type of ['pointerdown', 'wheel', 'touchstart', 'pointermove']) view.addEventListener(type, wake, { passive: true });

        // Performance readout (press G): frame rate, how long the browser spends submitting a frame,
        // GPU time when the browser allows timer queries, draw calls, triangles and render size.
        const perf = document.createElement('div'); perf.className = 'a3d-perf'; perf.hidden = true; view.append(perf);
        renderer.info.autoReset = false;
        const gl = renderer.getContext(), timer = gl.getExtension('EXT_disjoint_timer_query_webgl2');
        let query = null, gpuMs = null, frames = 0, perfAt = performance.now(), cpuMs = 0, mode = 'FULL';
        function sampleGpu(begin) {
            if (!timer || perf.hidden) return;
            if (begin) {
                if (!query) { query = gl.createQuery(); gl.beginQuery(timer.TIME_ELAPSED_EXT, query); query.open = true; }
            } else if (query && query.open) { gl.endQuery(timer.TIME_ELAPSED_EXT); query.open = false; query.done = true; }
        }
        function pollGpu() {
            if (!query || !query.done) return;
            if (gl.getParameter(timer.GPU_DISJOINT_EXT)) { gl.deleteQuery(query); query = null; return; }
            if (gl.getQueryParameter(query, gl.QUERY_RESULT_AVAILABLE)) {
                gpuMs = gl.getQueryParameter(query, gl.QUERY_RESULT) / 1e6; gl.deleteQuery(query); query = null;
            }
        }
        function showPerf(now) {
            if (perf.hidden || now - perfAt < 500) return;
            const info = renderer.info.render, size = renderer.getDrawingBufferSize(new THREE.Vector2());
            perf.textContent = `${Math.round(frames * 1000 / (now - perfAt))} FPS · ${mode} · CPU ${cpuMs.toFixed(1)} MS · GPU ${gpuMs == null ? 'N/A' : `${gpuMs.toFixed(1)} MS`}` +
                ` · ${info.calls} CALLS · ${Math.round(info.triangles / 1000)}K TRIS · ${size.x}×${size.y} · MSAA ${composer.renderTarget1.samples} · ${SMOOTH_LEVELS[smoothLevel].name}`;
            frames = 0; perfAt = now;
        }
        renderer.setAnimationLoop(() => {
            const gate = performance.now();
            const busy = gate - lastInput < 1200 || flight.active || (following && selected);
            // Moving: at most 60 frames a second (a 120 or 144 Hz screen gains little on a map).
            // Idle: about 30. The 2 ms allowance keeps a 60 Hz display from skipping every other frame.
            if (gate - lastDraw < (busy ? 14.5 : 30)) return;
            mode = busy ? 'FULL' : 'ECO'; lastDraw = gate;
            const now = gate, dt = Math.min((now - last) / 1000, 0.1); last = now;
            shared.uTime.value += dt;
            for (const craft of crafts.values()) craft.frame(dt, now);
            const craft = selected && crafts.get(selected);
            if (flight.active) {
                flight.t = Math.min(1, flight.t + dt / 1.1);
                const e = flight.t < 0.5 ? 4 * flight.t ** 3 : 1 - (-2 * flight.t + 2) ** 3 / 2;
                controls.target.lerpVectors(flight.fromT, flight.toT, e); camera.position.lerpVectors(flight.fromP, flight.toP, e);
                if (flight.t >= 1) flight.active = false;
            } else if (following && craft) {
                delta.copy(craft.pos).sub(controls.target);
                controls.target.add(delta); camera.position.add(delta);
            }
            controls.update();
            const pulse = (shared.uTime.value * 0.5) % 1;
            pulseRing.scale.setScalar(0.3 + pulse * 2.2); pulseRing.material.opacity = 0.6 * (1 - pulse);
            renderer.info.reset(); pollGpu(); sampleGpu(true);
            const t0 = performance.now();
            composer.render();
            sampleGpu(false);
            cpuMs = cpuMs * 0.8 + (performance.now() - t0) * 0.2; frames++;
            // Labels are page elements: when idle, move them every other frame.
            if (busy || (++labelTick & 1) === 0) labelRenderer.render(scene, camera);
            showPerf(now);
            if (now - hudAt > 250) {
                hudAt = now;
                showPlaces();
                q('clock').textContent = new Date().toLocaleTimeString('en-GB');
                const az = (THREE.MathUtils.radToDeg(controls.getAzimuthalAngle()) * -1 + 360) % 360;
                q('cam').textContent = `VIEW ${String(Math.round(az)).padStart(3, '0')}° · TILT ${Math.round(90 - THREE.MathUtils.radToDeg(controls.getPolarAngle()))}° · RANGE ${U.dist(camera.position.distanceTo(controls.target))} ${U.distUnit()}`;
            }
        });

        return {
            apply, onKey,
            destroy() {
                if (destroyed) return; destroyed = true;
                meta.stop();
                renderer.setAnimationLoop(null); observer.disconnect(); controls.dispose();
                for (const craft of crafts.values()) craft.dispose();
                crafts.clear(); terrain.dispose(); composer.dispose();
                renderer.dispose(); renderer.forceContextLoss();
                for (const fn of disposers) fn();
            },
        };
    }

    // ------------------------------------------------------------ modal shell
    class AdsbMap3dModal {
        constructor() {
            this._overlay = null; this._session = null; this._timer = null; this._token = 0;
            this._onKeyDown = this._onKeyDown.bind(this);
        }

        show() {
            if (this._overlay) return;
            const overlay = document.createElement('div');
            overlay.className = 'a3d-overlay';
            overlay.setAttribute('role', 'dialog');
            overlay.setAttribute('aria-modal', 'true');
            overlay.setAttribute('aria-label', 'ADS-B 3D aircraft map');
            overlay.innerHTML = TEMPLATE;
            for (const [key, value] of Object.entries(THEMES[savedTheme()].css)) overlay.style.setProperty(`--a3d-${key === 'onhi' ? 'on-hi' : key}`, value);
            document.body.appendChild(overlay);
            this._overlay = overlay;
            const closeBtn = overlay.querySelector('[data-a3d="close"]');
            closeBtn.addEventListener('click', () => this.close());
            overlay.addEventListener('a3d-reopen', () => { this.close(); this.show(); });
            document.addEventListener('keydown', this._onKeyDown);
            closeBtn.focus();
            this._requests = new AbortController();
            this._open(++this._token);
        }

        // The first time the map opens: what outside services it may use. Resolves false if the map is closed first.
        _askOutsideData(priv) {
            const gate = this._overlay.querySelector('[data-a3d="gate"]');
            const box = (name) => gate.querySelector(`[data-a3d="${name}"]`);
            gate.hidden = false;
            box('g-go').focus();
            return new Promise((resolve) => {
                this._gateResolve = resolve;
                box('g-go').addEventListener('click', () => {
                    priv.choose({ map: box('g-map').checked, lookups: box('g-lookups').checked });
                    gate.hidden = true; this._gateResolve = null; resolve(true);
                });
            });
        }

        async _open(token) {
            const msg = (text) => { const el = this._overlay && this._overlay.querySelector('[data-a3d="msg"]'); if (el) { el.textContent = text; el.hidden = !text; } };
            let libs;
            try { libs = await loadLibs(); } catch (_e) {
                if (token === this._token) msg('THE 3D MAP FILES DID NOT LOAD — REFRESH THE PAGE');
                return;
            }
            if (token !== this._token || !this._overlay) return;
            const priv = NS.net.preferences;
            if (!priv.asked) {
                msg('');
                if (!(await this._askOutsideData(priv)) || token !== this._token || !this._overlay) return;
            }
            msg('WAITING FOR A POSITION…');
            const device = await this._fetchJson(ENDPOINTS.device);
            let home = device && typeof device.latitude === 'number' && typeof device.longitude === 'number'
                && (device.latitude || device.longitude) ? [device.latitude, device.longitude] : null;
            const homeKnown = !!home;
            const opts = { map: priv.map, lookups: priv.lookups, homeKnown };
            const tick = async () => {
                if (token !== this._token || !this._overlay) return;
                const status = await this._fetchJson(ENDPOINTS.status);
                if (token !== this._token || !this._overlay) return;
                if (status) {
                    if (!this._session) {
                        // No receiver location configured: centre on the first aircraft heard.
                        if (!home) {
                            const fixes = (status.aircraft || []).filter((a) => typeof a.lat === 'number' && typeof a.lon === 'number');
                            if (fixes.length) home = [fixes.reduce((s, a) => s + a.lat, 0) / fixes.length, fixes.reduce((s, a) => s + a.lon, 0) / fixes.length];
                        }
                        if (home) {
                            NS.geo.setHome(home[0], home[1]);
                            try {
                                this._session = startSession(this._overlay, libs, status, opts); msg('');
                            } catch (err) {
                                console.warn('ADS-B 3D map could not start.', err);
                                msg('THIS BROWSER COULD NOT START WEBGL'); return;
                            }
                        } else msg(status.running ? 'WAITING FOR AN AIRCRAFT POSITION…' : 'RECEIVER NOT RUNNING — PRESS START LISTENING');
                    } else this._session.apply(status);
                }
                this._timer = setTimeout(tick, POLL_MS);
            };
            tick();
        }

        async _fetchJson(url) {
            try {
                const res = await fetch(url, { credentials: 'same-origin', signal: this._requests.signal });
                return res.ok ? await res.json() : null;
            } catch (_e) { return null; }   // transient hiccup -- next poll retries
        }

        close() {
            if (this._overlay) window.AdsbFlightModal?.close();
            this._token++;
            this._requests?.abort();
            if (this._gateResolve) { this._gateResolve(false); this._gateResolve = null; }
            document.removeEventListener('keydown', this._onKeyDown);
            if (this._timer) { clearTimeout(this._timer); this._timer = null; }
            if (this._session) { this._session.destroy(); this._session = null; }
            if (this._overlay) { this._overlay.remove(); this._overlay = null; }
        }

        _onKeyDown(e) {
            // The flight detail modal stacks on top and handles its own Escape.
            if (window.AdsbFlightModal && window.AdsbFlightModal._overlay) return;
            if (this._session && this._session.onKey(e)) return;
            if (e.key === 'Escape') this.close();
        }
    }

    window.AdsbMap3dModal = new AdsbMap3dModal();
})(window.AdsbMap3d = window.AdsbMap3d || {});
