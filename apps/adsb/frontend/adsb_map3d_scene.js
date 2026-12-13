/**
 * ADS-B plugin -- 3D map scene building blocks.
 *
 * AdsbMap3d.createScene(THREE, mergeGeometries) returns:
 *   Terrain              elevation tiles displaced into a mesh, shaded with
 *                        contour lines, with major roads and water drawn
 *                        from OpenStreetMap vector tiles draped on top
 *   createAircraftModel  procedural hologram aircraft per type class
 *   Trail                altitude-colored flight-path ribbon + light curtain
 *
 * three.js is only fetched when the 3D map is first opened (see
 * adsb_map3d_modal.js), so nothing here may touch THREE at script-load time;
 * that is why it is all inside a factory.
 */
(function (NS) {
    'use strict';

    NS.createScene = function (THREE, mergeGeometries, mvt) {
        const terrain = (function () {
            const { EARTH, D2R, FT2KM, KT2KMS, home, setHome, toX, toZ, toLon, toLat, distanceMiles, bearingDegrees, tileX, tileY, tileLon, tileLat, altitudeRGB, altitudeCSS } = NS.geo;
            // 3D topographic ground: elevation tiles displace a mesh, the shader draws
            // contour lines + hillshade, and a street basemap is draped on top as neon lines.
    
            // Three nested levels of detail, coarse to fine. Each coarser level cuts a
            // hole where the next finer one sits.
            const LEVELS = [
              { z: 7, radius: 380, segments: 64 },
              { z: 10, radius: 78, segments: 64 },
              { z: 12, radius: 23, segments: 64 },
            ];
            const DEM = 256;
            // Sends Access-Control-Allow-Origin: *, which the elevation decode (canvas
            // getImageData) requires.
            const DEM_TILES = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium';
            // Vector tiles (OpenMapTiles schema, OpenStreetMap data), no key needed. The
            // tile URL carries a dataset version, so it is read from the TileJSON.
            const VECTOR_TILEJSON = 'https://tiles.openfreemap.org/planet';
            const MAJOR_ROADS = new Set(['motorway', 'trunk']);
            const OTHER_ROADS = new Set(['primary', 'secondary', 'tertiary']);
            const RAMP = 6, RAMP_STEPS = 12;       // distance-ramp radius in texels, and its resolution
            const ROAD_HALF_WIDTH = [16, 9];       // metres: motorway/trunk, other roads
    
            const vertex = /* glsl */`
              attribute float aH;
              uniform float uExag;
              varying vec2 vUv; varying float vH; varying vec3 vPos;
              void main() {
                vUv = uv; vH = aH;
                vec3 p = vec3(position.x, max(aH, 0.0) * 0.001 * uExag, position.z);
                vPos = p;
                gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
              }`;
            const fragment = /* glsl */`
              #define RAMP ${RAMP.toFixed(1)}
              uniform sampler2D uMap; uniform float uTime, uFar, uHasHole, uStreets, uTex; uniform vec4 uHole; uniform vec2 uRoadW;
              // Color scheme (shared uniform objects, so a theme switch is instant).
              uniform vec3 uLow, uMid, uHigh, uSlope, uMinor, uMajor, uSea, uSeaGrid, uSeaWave, uStreet, uMotorway;
              varying vec2 vUv; varying float vH; varying vec3 vPos;
              float contour(float h, float interval, float width) {
                float f = h / interval, df = max(fwidth(f), 1e-6);
                float l = 1.0 - smoothstep(0.0, width * df, abs(fract(f - 0.5) - 0.5));
                return l * (1.0 - smoothstep(0.25, 0.7, df));
              }
              // Cut a line of half-width w0 texels out of a distance ramp. The width never
              // drops below about a screen pixel, so distant roads stay visible as hairlines.
              float line(float m, float w0, float fpx) {
                float w = clamp(max(w0, 0.8 * fpx), 0.0, RAMP * 0.85);
                float th = 1.0 - w / RAMP;
                float aa = min(clamp(0.7 * fpx / RAMP, 0.02, 0.5), th * 0.9);
                return smoothstep(th - aa, th + aa, m);
              }
              void main() {
                if (uHasHole > 0.5 && vPos.x > uHole.x && vPos.x < uHole.z && vPos.z > uHole.y && vPos.z < uHole.w) discard;
                vec3 t = texture2D(uMap, vUv).rgb;
                // Mask texture from Terrain.streets(): R motorway ramp, G road ramp, B water.
                float fpx = max(length(fwidth(vUv)) * uTex * 0.7071, 1e-4);   // texels per screen pixel
                float water = smoothstep(0.35, 0.65, t.b);
                float motorway = line(t.r, uRoadW.x, fpx);
                float road = max(line(t.g, uRoadW.y, fpx), motorway);
    
                vec3 n = cross(dFdx(vPos), dFdy(vPos));
                n = length(n) > 1e-12 ? normalize(n) : vec3(0.0, 1.0, 0.0);
                if (n.y < 0.0) n = -n;
                float shade = clamp(dot(n, normalize(vec3(-0.55, 0.62, -0.55))), 0.0, 1.0);
                float slope = 1.0 - n.y;
    
                float e = clamp(vH / 1300.0, 0.0, 1.0);
                vec3 col = mix(uLow, uMid, smoothstep(0.0, 0.7, e));
                col = mix(col, uHigh, smoothstep(0.6, 1.0, e));
                col *= 0.3 + 1.0 * shade;
                col += uSlope * slope * 0.5;
    
                float minor = contour(vH, 100.0, 1.2), major = contour(vH, 500.0, 1.8);
                float land = step(1.5, vH);
                float near = 1.0 - smoothstep(40.0, 140.0, length(vPos.xz - cameraPosition.xz) + cameraPosition.y);
                col += uMinor * minor * 0.11 * land * near;
                col += uMajor * major * 0.2 * land;
    
                vec3 sea = uSea;
                vec2 g = abs(fract(vPos.xz / 2.0 - 0.5) - 0.5) / max(fwidth(vPos.xz / 2.0), vec2(1e-6));
                float grid = (1.0 - min(min(g.x, g.y), 1.0)) * (1.0 - smoothstep(0.02, 0.2, fwidth(vPos.x / 2.0)));
                sea += uSeaGrid * grid * 0.35;
                sea += uSeaWave * (0.5 + 0.5 * sin(vPos.z * 1.7 + uTime * 0.6)) * 0.25;
                col = mix(col, sea, water);
    
                vec3 street = mix(uStreet, uMotorway, motorway);
                col += street * road * uStreets;
    
                float d = length(vPos.xz);
                col *= 1.0 - smoothstep(uFar * 0.45, uFar, d);
                gl_FragColor = vec4(clamp(col, 0.0, 4.0), 1.0);
              }`;
    
            // Neutral stand-in so terrain still renders if a vector tile is unavailable.
            const BLANK = Object.assign(document.createElement('canvas'), { width: 2, height: 2 });
            BLANK.getContext('2d').fillRect(0, 0, 2, 2);
            // Mask for a map with no outside data: all water, so the floor draws as the flat sea grid.
            const FLAT = Object.assign(document.createElement('canvas'), { width: 2, height: 2 });
            { const f = FLAT.getContext('2d'); f.fillStyle = '#0000ff'; f.fillRect(0, 0, 2, 2); }
            function loadImage(url, signal) {
              return new Promise((resolve, reject) => {
                const img = new Image();
                img.crossOrigin = 'anonymous';
                const clear = () => {
                  signal.removeEventListener('abort', cancel);
                  img.onload = img.onerror = null;
                };
                const cancel = () => {
                  clear();
                  img.removeAttribute('src');
                  reject(signal.reason);
                };
                if (signal.aborted) return cancel();
                signal.addEventListener('abort', cancel, { once: true });
                img.onload = () => { clear(); resolve(img); };
                img.onerror = (err) => { clear(); reject(err); };
                img.src = url;
              });
            }
    
            class Terrain {
              // options.external: may the browser ask outside services for terrain, roads and places?
              // Off (the default): one flat grid tile set, and no request of any kind is made.
              constructor(scene, renderer, uniforms, options = {}) {
                this.group = new THREE.Group(); scene.add(this.group);
                this.renderer = renderer; this.shared = uniforms; this.external = !!options.external;
                this.heights = LEVELS.map(() => new Map());
                this.loaded = 0; this.total = 0; this.onProgress = null; this.onPlaces = null;
                this.canvas = document.createElement('canvas'); this.canvas.width = this.canvas.height = DEM;
                this.ctx = this.canvas.getContext('2d', { willReadFrequently: true });
                this.requests = new AbortController();
                this.vector = this.external
                  ? fetch(VECTOR_TILEJSON, { signal: this.requests.signal }).then((r) => (r.ok ? r.json() : null)).then((j) => (j && j.tiles && j.tiles[0]) || null).catch(() => null)
                  : Promise.resolve(null);
                this.build();
              }
    
              build() {
                const jobs = [];
                this.bounds = LEVELS.map((level) => {
                  const { z, radius } = level;
                  const x0 = Math.floor(tileX(toLon(-radius), z)), x1 = Math.floor(tileX(toLon(radius), z));
                  const y0 = Math.floor(tileY(toLat(-radius), z)), y1 = Math.floor(tileY(toLat(radius), z));
                  return { x0, x1, y0, y1, rect: new THREE.Vector4(toX(tileLon(x0, z)), toZ(tileLat(y0, z)), toX(tileLon(x1 + 1, z)), toZ(tileLat(y1 + 1, z))) };
                });
                LEVELS.forEach((level, i) => {
                  if (!this.external && i > 0) return;   // flat floor: the widest level is enough
                  const b = this.bounds[i], hole = this.external ? this.bounds[i + 1]?.rect : null;
                  const tiles = [];
                  for (let y = b.y0; y <= b.y1; y++) for (let x = b.x0; x <= b.x1; x++) {
                    // Skip coarse tiles entirely hidden by the finer level.
                    if (hole) {
                      const r = [toX(tileLon(x, level.z)), toZ(tileLat(y, level.z)), toX(tileLon(x + 1, level.z)), toZ(tileLat(y + 1, level.z))];
                      if (r[0] >= hole.x && r[2] <= hole.z && r[1] >= hole.y && r[3] <= hole.w) continue;
                    }
                    const cx = toX(tileLon(x + 0.5, level.z)), cz = toZ(tileLat(y + 0.5, level.z));
                    tiles.push({ x, y, d: Math.hypot(cx, cz) });
                  }
                  tiles.sort((p, q) => p.d - q.d);
                  for (const t of tiles) jobs.push({ i, level, hole, ...t });
                });
                // Finest (nearest) first so the area around home appears quickly.
                jobs.sort((p, q) => q.i - p.i || p.d - q.d);
                this.total = jobs.length;
                let next = 0;
                const worker = async () => {
                  while (next < jobs.length && !this.disposed) {
                    const job = jobs[next++];
                    try { await this.tile(job); } catch { /* leave a gap; other tiles still load */ }
                    if (this.disposed) return;
                    this.loaded++; this.onProgress?.(this.loaded, this.total);
                  }
                };
                for (let k = 0; k < 6; k++) worker();
              }
    
              async tile({ i, level, hole, x, y, d }) {
                const { z, segments: N } = level;
                const km = Math.abs(toX(tileLon(x + 1, z)) - toX(tileLon(x, z)));
                const [dem, map] = this.external
                  ? await Promise.all([loadImage(`${DEM_TILES}/${z}/${x}/${y}.png`, this.requests.signal),
                    this.streets(z, x, y, d, km).catch(() => ({ canvas: BLANK, size: 2, widths: [1, 1] }))])
                  : [null, { canvas: FLAT, size: 2, widths: [1, 1] }];
                if (this.disposed) return;
                const h = new Float32Array(DEM * DEM);
                if (dem) {
                  this.ctx.drawImage(dem, 0, 0, DEM, DEM);
                  const px = this.ctx.getImageData(0, 0, DEM, DEM).data;
                  for (let k = 0; k < h.length; k++) h[k] = px[k * 4] * 256 + px[k * 4 + 1] + px[k * 4 + 2] / 256 - 32768;
                }
                this.heights[i].set(`${x}/${y}`, h);
    
                const count = (N + 1) * (N + 1);
                const position = new Float32Array(count * 3), uv = new Float32Array(count * 2), aH = new Float32Array(count);
                const xs = new Float32Array(N + 1), zs = new Float32Array(N + 1);
                for (let k = 0; k <= N; k++) { xs[k] = toX(tileLon(x + k / N, z)); zs[k] = toZ(tileLat(y + k / N, z)); }
                for (let r = 0, v = 0; r <= N; r++) for (let c = 0; c <= N; c++, v++) {
                  position[v * 3] = xs[c]; position[v * 3 + 2] = zs[r];
                  uv[v * 2] = c / N; uv[v * 2 + 1] = r / N;
                  aH[v] = h[Math.min(DEM - 1, Math.round(r / N * (DEM - 1))) * DEM + Math.min(DEM - 1, Math.round(c / N * (DEM - 1)))];
                }
                const index = new Uint32Array(N * N * 6);
                for (let r = 0, k = 0; r < N; r++) for (let c = 0; c < N; c++) {
                  const a = r * (N + 1) + c, b = a + 1, d = a + N + 1, e = d + 1;
                  index[k++] = a; index[k++] = d; index[k++] = b; index[k++] = b; index[k++] = d; index[k++] = e;
                }
                const geometry = new THREE.BufferGeometry();
                geometry.setAttribute('position', new THREE.BufferAttribute(position, 3));
                geometry.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
                geometry.setAttribute('aH', new THREE.BufferAttribute(aH, 1));
                geometry.setIndex(new THREE.BufferAttribute(index, 1));
    
                const texture = new THREE.Texture(map.canvas);
                // Once uploaded the GPU holds the only copy needed; release the canvas pixels.
                if (map.canvas !== BLANK && map.canvas !== FLAT) texture.onUpdate = () => { map.canvas.width = map.canvas.height = 0; texture.onUpdate = null; };
                texture.flipY = false; texture.colorSpace = THREE.NoColorSpace;
                texture.anisotropy = this.renderer.capabilities.getMaxAnisotropy();
                texture.wrapS = texture.wrapT = THREE.ClampToEdgeWrapping;
                texture.needsUpdate = true;
                const material = new THREE.ShaderMaterial({
                  vertexShader: vertex, fragmentShader: fragment,
                  uniforms: {
                    uMap: { value: texture }, uTex: { value: map.size }, uRoadW: { value: new THREE.Vector2(map.widths[0], map.widths[1]) }, uTime: this.shared.uTime, uExag: this.shared.uExag, uStreets: this.shared.uStreets, ...this.shared.palette,
                    uFar: { value: LEVELS[0].radius }, uHasHole: { value: hole ? 1 : 0 }, uHole: { value: hole || new THREE.Vector4() },
                  },
                });
                const mesh = new THREE.Mesh(geometry, material);
                mesh.frustumCulled = false; mesh.renderOrder = -10 + i;
                this.group.add(mesh);
              }
    
              // City/town names and airports in one vector tile, as scene positions.
              // Points in the tile's buffer zone belong to a neighbour and are skipped.
              places(tile, z, x, y) {
                const out = [];
                const each = (name, visit) => {
                  const layer = tile.layers[name];
                  if (!layer) return;
                  for (let f = 0; f < layer.length; f++) {
                    const feature = layer.feature(f);
                    if (feature.type !== 1) continue;
                    const p = feature.loadGeometry()[0][0], e = layer.extent;
                    if (p.x < 0 || p.x >= e || p.y < 0 || p.y >= e) continue;
                    const props = feature.properties, label = props['name:latin'] || props.name_en || props.name;
                    if (label) visit(props, String(label), toX(tileLon(x + p.x / e, z)), toZ(tileLat(y + p.y / e, z)));
                  }
                };
                each('place', (props, name, px, pz) => {
                  if (props.class === 'city' || props.class === 'town') out.push({ kind: props.class, name, x: px, z: pz, rank: props.rank || 99 });
                });
                each('aerodrome_label', (props, name, px, pz) => {
                  out.push({ kind: 'airport', name, code: props.iata || props.icao || '', major: !!props.iata, x: px, z: pz });
                });
                return out;
              }

              // Roads and water for one terrain tile, drawn from OpenStreetMap vector
              // data into a mask texture: R = motorway/trunk, G = other major roads,
              // B = water. Roads are stored as a distance ramp (1 on the centreline,
              // 0 at RAMP texels away) rather than as finished lines, so the shader
              // can cut a clean edge at any zoom instead of magnifying pixels.
              async streets(z, x, y, d, km) {
                const base = await this.vector;
                if (this.disposed) throw new Error('disposed');
                if (!base || !mvt) throw new Error('no vector tiles');
                const res = await fetch(base.replace('{z}', z).replace('{x}', x).replace('{y}', y), { signal: this.requests.signal });
                if (!res.ok) throw new Error('vector tile unavailable');
                const tile = new mvt.VectorTile(new mvt.Pbf(await res.arrayBuffer()));
                if (this.disposed) throw new Error('disposed');
                if (this.onPlaces) { const found = this.places(tile, z, x, y); if (found.length) this.onPlaces(found); }
                // Full resolution only near the receiver, where the camera gets close.
                const size = z >= 12 && d < 16 ? 1024 : 512;
                const canvas = document.createElement('canvas'); canvas.width = canvas.height = size;
                const c = canvas.getContext('2d');
                c.fillStyle = '#000'; c.fillRect(0, 0, size, size);

                const trace = (path, rings, k, close) => {
                  for (const ring of rings) {
                    for (let p = 0; p < ring.length; p++) {
                      if (p) path.lineTo(ring[p].x * k, ring[p].y * k); else path.moveTo(ring[p].x * k, ring[p].y * k);
                    }
                    if (close) path.closePath();
                  }
                };
                const water = tile.layers.water;
                if (water) {
                  const path = new Path2D(), k = size / water.extent;
                  for (let f = 0; f < water.length; f++) {
                    const feature = water.feature(f);
                    if (feature.type === 3) trace(path, feature.loadGeometry(), k, true);
                  }
                  c.fillStyle = '#00f'; c.fill(path, 'evenodd');
                }
                const roads = tile.layers.transportation;
                if (roads) {
                  const major = new Path2D(), other = new Path2D(), k = size / roads.extent;
                  for (let f = 0; f < roads.length; f++) {
                    const feature = roads.feature(f);
                    if (feature.type !== 2) continue;
                    const cls = feature.properties.class;
                    if (MAJOR_ROADS.has(cls)) trace(major, feature.loadGeometry(), k);
                    else if (OTHER_ROADS.has(cls)) trace(other, feature.loadGeometry(), k);
                  }
                  c.globalCompositeOperation = 'lighten';   // per-channel max: later, narrower strokes raise the ridge
                  c.lineCap = c.lineJoin = 'round';
                  for (let s = 1; s <= RAMP_STEPS; s++) {
                    const v = Math.round(255 * s / RAMP_STEPS);
                    c.lineWidth = Math.max(0.5, 2 * RAMP * (1 - (s - 1) / RAMP_STEPS));
                    c.strokeStyle = `rgb(0,${v},0)`; c.stroke(other);
                    c.strokeStyle = `rgb(${v},${v},0)`; c.stroke(major);
                  }
                }
                const texel = km * 1000 / size;   // metres per texel
                return { canvas, size, widths: [ROAD_HALF_WIDTH[0] / texel, ROAD_HALF_WIDTH[1] / texel] };
              }

              dispose() {
                this.disposed = true;
                this.requests.abort();
                for (const mesh of this.group.children) { mesh.geometry.dispose(); mesh.material.uniforms.uMap.value.dispose(); mesh.material.dispose(); }
                this.group.removeFromParent();
              }
    
              // Ground elevation in metres at a scene position (finest loaded tile wins).
              height(x, z) {
                const lon = toLon(x), lat = toLat(z);
                for (let i = LEVELS.length - 1; i >= 0; i--) {
                  const zoom = LEVELS[i].z, tx = tileX(lon, zoom), ty = tileY(lat, zoom);
                  const h = this.heights[i].get(`${Math.floor(tx)}/${Math.floor(ty)}`);
                  if (!h) continue;
                  const c = Math.min(DEM - 1, Math.floor((tx % 1) * DEM)), r = Math.min(DEM - 1, Math.floor((ty % 1) * DEM));
                  return Math.max(0, h[r * DEM + c]);
                }
                return 0;
              }
            }
            const TERRAIN_RADIUS = LEVELS[0].radius;
            return { Terrain, TERRAIN_RADIUS };
        })();

        const models = (function () {
            const { EARTH, D2R, FT2KM, KT2KMS, home, setHome, toX, toZ, toLon, toLat, distanceMiles, bearingDegrees, tileX, tileY, tileLon, tileLat, altitudeRGB, altitudeCSS } = NS.geo;
            // Procedural hologram aircraft. Each class is built from a few parametric parts
            // (lathe fuselage, flat wing plates, nacelles). Nose points to -Z (north at
            // heading 0), +Y up. A B737 is roughly 1 unit long.
    
            const strip = (g) => { const n = g.index ? g.toNonIndexed() : g; n.deleteAttribute('uv'); return n; };
    
            function fuselage(L, r, { nose = 0.16, tail = 0.3, droop = 0 } = {}) {
              const h = L / 2, pts = [
                [0.001, -h], [r * 0.28, -h + L * 0.03], [r * 0.7, -h + L * tail * 0.55], [r, -h + L * tail], [r, h - L * nose],
                [r * 0.82, h - L * nose * 0.55], [r * 0.5, h - L * nose * 0.2], [0.001, h],
              ].map(([x, y]) => new THREE.Vector2(x, y));
              const g = new THREE.LatheGeometry(pts, 10);
              g.rotateX(-Math.PI / 2);
              if (droop) g.translate(0, droop, 0);
              return strip(g);
            }
            // Flat plate from a planform; pts are [x (right), fwd].
            function plateXZ(pts, t = 0.012) {
              const s = new THREE.Shape();
              pts.forEach(([x, f], i) => (i ? s.lineTo(x, -f) : s.moveTo(x, -f)));
              const g = new THREE.ExtrudeGeometry(s, { depth: t, bevelEnabled: false });
              g.rotateX(Math.PI / 2); g.translate(0, t / 2, 0);
              return strip(g);
            }
            // Vertical plate; pts are [fwd, up].
            function plateYZ(pts, t = 0.012) {
              const s = new THREE.Shape();
              pts.forEach(([f, u], i) => (i ? s.lineTo(f, u) : s.moveTo(f, u)));
              const g = new THREE.ExtrudeGeometry(s, { depth: t, bevelEnabled: false });
              g.rotateY(Math.PI / 2); g.translate(-t / 2, 0, 0);
              return strip(g);
            }
            // A mirrored pair of tapered, swept surfaces. fwd = root leading edge station.
            function surfaces(parts, { span, root, tip, sweep, fwd, y = 0, dihedral = 0, t }) {
              const half = plateXZ([[0, fwd], [span / 2, fwd - sweep], [span / 2, fwd - sweep - tip], [0, fwd - root]], t);
              const right = half.clone(); right.rotateZ(dihedral); right.translate(0, y, 0);
              const left = half; left.scale(-1, 1, 1); left.rotateZ(-dihedral); left.translate(0, y, 0);
              parts.push(right, left);
            }
            function fin(parts, { fwd, root, tip, height, sweep, y = 0, x = 0, cant = 0 }) {
              const g = plateYZ([[fwd, 0], [fwd - sweep, height], [fwd - sweep - tip, height], [fwd - root, 0]]);
              if (cant) g.rotateZ(cant);
              g.translate(x, y, 0); parts.push(g);
            }
            function nacelle(parts, x, y, fwd, len, rad) {
              const g = new THREE.CylinderGeometry(rad, rad * 0.78, len, 10, 1, false);
              g.rotateX(-Math.PI / 2); g.translate(x, y, -fwd + len / 2 - len / 2);
              g.translate(0, 0, 0);
              parts.push(strip(g));
            }
            function disc(parts, x, y, fwd, rad) {
              const g = new THREE.RingGeometry(rad * 0.08, rad, 20);
              g.translate(x, y, -fwd); parts.push(strip(g));
            }
    
            function airliner(o) {
              const parts = [], { L, r } = o;
              parts.push(fuselage(L, r, o.fus));
              const wingY = o.high ? r * 0.75 : -r * 0.45;
              surfaces(parts, { span: o.span, root: o.root, tip: o.tip, sweep: o.sweep, fwd: o.wingFwd, y: wingY, dihedral: o.high ? -0.03 : 0.09, t: 0.016 });
              const finRoot = L * 0.2, finH = o.finH ?? L * 0.19;
              fin(parts, { fwd: -L / 2 + finRoot + L * 0.02, root: finRoot, tip: finRoot * 0.42, height: finH, sweep: finRoot * 0.72, y: r * 0.55 });
              const stab = { span: o.span * 0.36, root: L * 0.11, tip: L * 0.05, sweep: L * 0.09 };
              if (o.ttail) surfaces(parts, { ...stab, span: o.span * 0.3, fwd: -L / 2 + finRoot + L * 0.02 - finRoot * 0.62, y: r * 0.55 + finH });
              else surfaces(parts, { ...stab, fwd: -L / 2 + L * 0.15, y: r * 0.25, dihedral: 0.1 });
              for (const e of o.engines || []) {
                // Wing leading edge at this span station, so pods hang ahead of the wing.
                const le = o.wingFwd - o.sweep * (e.x / (o.span / 2));
                if (e.rear) { nacelle(parts, e.x, r * 0.45, e.fwd, e.len, e.rad); nacelle(parts, -e.x, r * 0.45, e.fwd, e.len, e.rad); continue; }
                const y = o.high ? wingY - (e.prop ? 0 : e.rad * 1.1) : wingY - e.rad * 0.9 + e.x * 0.09;
                const f = le + e.len * (e.prop ? 0.45 : 0.55);
                for (const side of [1, -1]) {
                  nacelle(parts, side * e.x, y, f, e.len, e.rad);
                  if (e.prop) disc(parts, side * e.x, y, f + 0.012, e.prop);
                }
              }
              // Third engine of an MD-11 / DC-10 style tri-jet: on the centerline at the base of the fin.
              if (o.tailEngine) nacelle(parts, 0, r * 0.82, -L / 2 + L * 0.26, o.tailEngine.len, o.tailEngine.rad);
              if (o.noseProp) disc(parts, 0, 0, L / 2 + 0.01, o.noseProp);
              if (o.hump) { const g = fuselage(L * 0.42, r * 0.72, { nose: 0.3, tail: 0.45 }); g.translate(0, r * 0.62, -L * 0.2); parts.push(g); }
              return { geometry: mergeGeometries(parts), size: o.size };
            }
    
            function fighter() {
              const parts = [fuselage(0.62, 0.035, { nose: 0.34, tail: 0.12 })];
              parts.push(plateXZ([[0, 0.12], [0.2, -0.17], [0.2, -0.23], [0, -0.27], [-0.2, -0.23], [-0.2, -0.17]], 0.014));
              surfaces(parts, { span: 0.24, root: 0.1, tip: 0.04, sweep: 0.08, fwd: -0.2, y: 0 });
              for (const side of [1, -1]) fin(parts, { fwd: -0.14, root: 0.14, tip: 0.05, height: 0.11, sweep: 0.09, x: side * 0.05, y: 0.02, cant: -side * 0.3 });
              return { geometry: mergeGeometries(parts), size: 0.8 };
            }
    
            function helicopter() {
              const parts = [];
              const cabin = new THREE.SphereGeometry(0.11, 10, 6); cabin.scale(0.85, 0.9, 1.7); parts.push(strip(cabin));
              const boom = new THREE.CylinderGeometry(0.02, 0.035, 0.36, 8); boom.rotateX(-Math.PI / 2); boom.translate(0, 0.03, 0.33); parts.push(strip(boom));
              fin(parts, { fwd: -0.44, root: 0.09, tip: 0.04, height: 0.12, sweep: 0.06, y: 0.02 });
              const tailRotor = new THREE.RingGeometry(0.008, 0.075, 16); tailRotor.rotateY(Math.PI / 2); tailRotor.translate(0.02, 0.09, 0.5); parts.push(strip(tailRotor));
              const mast = new THREE.CylinderGeometry(0.012, 0.012, 0.06, 6); mast.translate(0, 0.12, 0); parts.push(strip(mast));
              for (const side of [1, -1]) {
                const skid = new THREE.CylinderGeometry(0.008, 0.008, 0.34, 5); skid.rotateX(Math.PI / 2); skid.translate(side * 0.09, -0.13, 0); parts.push(strip(skid));
                for (const f of [0.09, -0.09]) { const strut = new THREE.CylinderGeometry(0.006, 0.006, 0.07, 4); strut.translate(side * 0.085, -0.1, f); parts.push(strip(strut)); }
              }
              const rotorParts = [];
              for (let k = 0; k < 4; k++) { const blade = new THREE.BoxGeometry(0.5, 0.004, 0.03); blade.translate(0.25, 0, 0); blade.rotateY(k * Math.PI / 2); rotorParts.push(strip(blade)); }
              const sweep = new THREE.RingGeometry(0.03, 0.5, 32); sweep.rotateX(-Math.PI / 2); rotorParts.push(strip(sweep));
              const rotor = mergeGeometries(rotorParts); rotor.translate(0, 0.155, 0);
              return { geometry: mergeGeometries(parts), rotor, size: 0.75 };
            }
    
            function balloon() {
              const parts = [];
              const env = new THREE.SphereGeometry(0.22, 16, 12); env.scale(1, 1.18, 1); env.translate(0, 0.36, 0); parts.push(strip(env));
              const basket = new THREE.BoxGeometry(0.07, 0.05, 0.07); basket.translate(0, -0.04, 0); parts.push(strip(basket));
              for (const [x, z] of [[1, 1], [-1, 1], [1, -1], [-1, -1]]) {
                const line = new THREE.CylinderGeometry(0.003, 0.003, 0.2, 3); line.translate(0, 0.07, 0); line.rotateZ(-x * 0.2); line.rotateX(z * 0.2); line.translate(x * 0.03, 0.02, z * 0.03); parts.push(strip(line));
              }
              return { geometry: mergeGeometries(parts), size: 0.7 };
            }
            function airship() {
              const L = 1.3, parts = [fuselage(L, 0.15, { nose: 0.42, tail: 0.42 })];
              for (let k = 0; k < 4; k++) fin(parts, { fwd: -L / 2 + 0.3, root: 0.28, tip: 0.1, height: 0.3, sweep: 0.16, cant: k * Math.PI / 2 });
              const gondola = new THREE.BoxGeometry(0.06, 0.05, 0.3); gondola.translate(0, -0.17, 0.1); parts.push(strip(gondola));
              for (const f of [0.35, 0.05, -0.25]) for (const side of [1, -1]) {
                nacelle(parts, side * 0.19, -0.01, f, 0.07, 0.02); disc(parts, side * 0.19, -0.01, f + 0.04, 0.055);
              }
              return { geometry: mergeGeometries(parts), size: 1.5 };
            }
            function drone() {
              const parts = [];
              const body = new THREE.BoxGeometry(0.1, 0.035, 0.1); parts.push(strip(body));
              for (const [x, z] of [[1, 1], [-1, 1], [1, -1], [-1, -1]]) {
                const arm = new THREE.BoxGeometry(0.2, 0.01, 0.012); arm.rotateY(Math.atan2(-z, x)); arm.translate(x * 0.075, 0, z * 0.075); parts.push(strip(arm));
                const rotor = new THREE.RingGeometry(0.01, 0.07, 14); rotor.rotateX(-Math.PI / 2); rotor.translate(x * 0.15, 0.02, z * 0.15); parts.push(strip(rotor));
              }
              return { geometry: mergeGeometries(parts), size: 0.45 };
            }

            const BUILDERS = {
              glider: () => airliner({ L: 0.5, r: 0.02, span: 1.25, root: 0.07, tip: 0.03, sweep: 0.0, wingFwd: 0.04, size: 0.8, high: true, finH: 0.1, ttail: true, fus: { nose: 0.3, tail: 0.5 } }),
              balloon, airship, drone,
              narrow: () => airliner({ L: 1, r: 0.05, span: 0.92, root: 0.2, tip: 0.045, sweep: 0.23, wingFwd: 0.13, size: 1, engines: [{ x: 0.15, len: 0.12, rad: 0.032 }] }),
              tri: () => airliner({ L: 1.35, r: 0.074, span: 1.3, root: 0.31, tip: 0.058, sweep: 0.36, wingFwd: 0.2, size: 1.2, finH: 0.25, tailEngine: { len: 0.2, rad: 0.05 }, engines: [{ x: 0.2, len: 0.17, rad: 0.05 }] }),
              wide: () => airliner({ L: 1.5, r: 0.078, span: 1.5, root: 0.33, tip: 0.06, sweep: 0.42, wingFwd: 0.24, size: 1.3, engines: [{ x: 0.24, len: 0.19, rad: 0.056 }] }),
              quad: () => airliner({ L: 1.75, r: 0.088, span: 1.7, root: 0.4, tip: 0.07, sweep: 0.52, wingFwd: 0.3, size: 1.45, hump: true, engines: [{ x: 0.27, len: 0.17, rad: 0.048 }, { x: 0.5, len: 0.16, rad: 0.046 }] }),
              quadjet: () => airliner({ L: 1.55, r: 0.088, span: 1.5, root: 0.4, tip: 0.07, sweep: 0.52, wingFwd: 0.3, size: 1.3, engines: [{ x: 0.27, len: 0.17, rad: 0.048 }, { x: 0.5, len: 0.16, rad: 0.046 }] }),
              regional: () => airliner({ L: 0.82, r: 0.036, span: 0.62, root: 0.14, tip: 0.035, sweep: 0.15, wingFwd: 0.03, size: 0.85, ttail: true, finH: 0.13, engines: [{ rear: true, x: 0.062, fwd: -0.17, len: 0.11, rad: 0.024 }] }),
              bizjet: () => airliner({ L: 0.52, r: 0.03, span: 0.5, root: 0.11, tip: 0.03, sweep: 0.11, wingFwd: 0.02, size: 0.7, ttail: true, finH: 0.1, fus: { nose: 0.26, tail: 0.34 }, engines: [{ rear: true, x: 0.05, fwd: -0.1, len: 0.09, rad: 0.02 }] }),
              turboprop: () => airliner({ L: 0.72, r: 0.04, span: 0.76, root: 0.1, tip: 0.05, sweep: 0.015, wingFwd: 0.08, size: 0.85, high: true, ttail: true, finH: 0.15, engines: [{ x: 0.12, len: 0.12, rad: 0.022, prop: 0.085 }] }),
              hercules: () => airliner({ L: 0.95, r: 0.065, span: 1.25, root: 0.16, tip: 0.07, sweep: 0.02, wingFwd: 0.14, size: 1.1, high: true, finH: 0.24, fus: { nose: 0.14, tail: 0.42 }, engines: [{ x: 0.17, len: 0.13, rad: 0.025, prop: 0.085 }, { x: 0.34, len: 0.13, rad: 0.025, prop: 0.085 }] }),
              light: () => airliner({ L: 0.34, r: 0.026, span: 0.46, root: 0.07, tip: 0.055, sweep: 0.005, wingFwd: 0.07, size: 0.6, high: true, finH: 0.07, fus: { nose: 0.2, tail: 0.5 }, noseProp: 0.08 }),
              fighter, heli: helicopter,
            };
    
            const cache = new Map();
            function prototype(kind) {
              if (!cache.has(kind)) {
                const m = (BUILDERS[kind] || BUILDERS.narrow)();
                m.geometry.computeVertexNormals();
                m.edges = new THREE.EdgesGeometry(m.geometry, 28);
                if (m.rotor) { m.rotor.computeVertexNormals(); m.rotorEdges = new THREE.EdgesGeometry(m.rotor, 28); }
                cache.set(kind, m);
              }
              return cache.get(kind);
            }
    
            const holoVertex = /* glsl */`
              varying vec3 vN, vV;
              void main() {
                vec4 mv = modelViewMatrix * vec4(position, 1.0);
                vN = normalMatrix * normal; vV = -mv.xyz;
                gl_Position = projectionMatrix * mv;
              }`;
            const holoFragment = /* glsl */`
              uniform vec3 uColor; uniform float uTime, uBoost, uOpacity;
              varying vec3 vN, vV;
              void main() {
                float f = clamp(1.0 - abs(dot(normalize(vN + vec3(1e-6)), normalize(vV))), 0.0, 1.0);
                float scan = 0.72 + 0.28 * sin(gl_FragCoord.y * 1.4 - uTime * 7.0);
                float flicker = 0.94 + 0.06 * sin(uTime * 31.0);
                float a = (0.05 + 0.3 * pow(f, 1.8)) * scan * flicker * uOpacity;
                gl_FragColor = vec4(uColor * (0.7 + uBoost * 0.6), a * (1.0 + uBoost * 0.6));
              }`;
    
            // Returns { group, uniforms, lines, rotor, size, kind }.
            function createAircraftModel(kind, color, timeUniform) {
              const proto = prototype(kind);
              const uniforms = { uColor: { value: new THREE.Color(color) }, uTime: timeUniform, uBoost: { value: 0 }, uOpacity: { value: 1 } };
              const skin = new THREE.ShaderMaterial({ vertexShader: holoVertex, fragmentShader: holoFragment, uniforms, transparent: true, depthWrite: false, side: THREE.DoubleSide, blending: THREE.AdditiveBlending });
              const wire = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false });
              const group = new THREE.Group();
              group.add(new THREE.Mesh(proto.geometry, skin), new THREE.LineSegments(proto.edges, wire));
              let rotor = null;
              if (proto.rotor) {
                rotor = new THREE.Group();
                rotor.add(new THREE.Mesh(proto.rotor, skin), new THREE.LineSegments(proto.rotorEdges, wire));
                group.add(rotor);
              }
              return { group, uniforms, skin, wire, rotor, size: proto.size, kind };
            }
            return { createAircraftModel };
        })();

        const trails = (function () {
            const { EARTH, D2R, FT2KM, KT2KMS, home, setHome, toX, toZ, toLon, toLat, distanceMiles, bearingDegrees, tileX, tileY, tileLon, tileLat, altitudeRGB, altitudeCSS } = NS.geo;
            // Hologram flight-path trail: a bright ribbon along the path plus a scanlined
            // light curtain hanging down to sea level, both fading with age and colored
            // by altitude.
    
            const TRAIL_WINDOW = 15 * 60e3, TRAIL_INTERVAL = 2000;
            const CAP = 512;
    
            const vertex = /* glsl */`
              attribute vec3 color; attribute float aFade, aV;
              varying vec3 vColor; varying float vFade, vV, vY;
              void main() {
                vColor = color; vFade = aFade; vV = aV; vY = position.y;
                gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
              }`;
            const curtainFragment = /* glsl */`
              uniform float uTime, uBoost, uOpacity;
              varying vec3 vColor; varying float vFade, vV, vY;
              void main() {
                float scan = 0.55 + 0.45 * sin(vY * 9.0 - uTime * 2.5);
                float fine = 0.8 + 0.2 * sin(gl_FragCoord.y * 1.6);
                float a = vFade * pow(clamp(1.0 - vV, 0.0, 1.0), 2.4) * scan * fine * (0.3 + 0.35 * uBoost) * uOpacity;
                gl_FragColor = vec4(vColor, a);
              }`;
            const lineFragment = /* glsl */`
              uniform float uBoost, uOpacity;
              varying vec3 vColor; varying float vFade;
              void main() { gl_FragColor = vec4(vColor * (1.0 + uBoost * 0.6), (0.25 + 0.75 * vFade) * vFade * uOpacity); }`;
    
            class Trail {
              constructor(scene, shared) {
                this.scene = scene; this.shared = shared; this.points = [];   // { x, z, alt (ft), t (ms epoch) }
                this.uniforms = { uTime: shared.uTime, uBoost: { value: 0 }, uOpacity: { value: 1 } };
                const options = { vertexShader: vertex, uniforms: this.uniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending };
                const n = CAP + 1;
                this.curtainGeo = new THREE.BufferGeometry();
                this.cPos = new Float32Array(n * 6); this.cCol = new Float32Array(n * 6); this.cFade = new Float32Array(n * 2); const cV = new Float32Array(n * 2);
                const index = new Uint16Array(CAP * 6);
                for (let i = 0; i < n; i++) cV[i * 2 + 1] = 1;
                for (let i = 0, k = 0; i < CAP; i++) { const a = i * 2; index[k++] = a; index[k++] = a + 1; index[k++] = a + 2; index[k++] = a + 2; index[k++] = a + 1; index[k++] = a + 3; }
                this.curtainGeo.setAttribute('position', new THREE.BufferAttribute(this.cPos, 3).setUsage(THREE.DynamicDrawUsage));
                this.curtainGeo.setAttribute('color', new THREE.BufferAttribute(this.cCol, 3));
                this.curtainGeo.setAttribute('aFade', new THREE.BufferAttribute(this.cFade, 1));
                this.curtainGeo.setAttribute('aV', new THREE.BufferAttribute(cV, 1));
                this.curtainGeo.setIndex(new THREE.BufferAttribute(index, 1));
                this.curtain = new THREE.Mesh(this.curtainGeo, new THREE.ShaderMaterial({ ...options, fragmentShader: curtainFragment, side: THREE.DoubleSide }));
    
                this.lineGeo = new THREE.BufferGeometry();
                this.lPos = new Float32Array(n * 3); this.lCol = new Float32Array(n * 3); this.lFade = new Float32Array(n);
                this.lineGeo.setAttribute('position', new THREE.BufferAttribute(this.lPos, 3).setUsage(THREE.DynamicDrawUsage));
                this.lineGeo.setAttribute('color', new THREE.BufferAttribute(this.lCol, 3));
                this.lineGeo.setAttribute('aFade', new THREE.BufferAttribute(this.lFade, 1));
                this.lineGeo.setAttribute('aV', new THREE.BufferAttribute(new Float32Array(n), 1));
                this.line = new THREE.Line(this.lineGeo, new THREE.ShaderMaterial({ ...options, fragmentShader: lineFragment }));
                this.curtain.frustumCulled = this.line.frustumCulled = false;
                this.curtain.renderOrder = 2; this.line.renderOrder = 3;
                scene.add(this.curtain, this.line);
                this.count = 0;
              }
    
              add(x, z, alt, t) {
                this.points.push({ x, z, alt, t });
                if (this.points.length > CAP - 1) this.points.shift();
              }
    
              // Refill buffers from history; the final vertex is the live head (see head()).
              rebuild(now) {
                const exag = this.shared.uExag.value;
                while (this.points.length && now - this.points[0].t > TRAIL_WINDOW) this.points.shift();
                const pts = this.points, n = pts.length;
                for (let i = 0; i < n; i++) {
                  const p = pts[i], y = Math.max(0, p.alt) * FT2KM * exag;
                  const fade = Math.pow(Math.max(0, 1 - (now - p.t) / TRAIL_WINDOW), 1.6) * Math.min(1, i / 3);
                  this.write(i, p.x, y, p.z, altitudeRGB(p.alt), fade);
                }
                this.count = n + 1;
                this.curtainGeo.setDrawRange(0, Math.max(0, n) * 6); this.lineGeo.setDrawRange(0, n + 1);
                for (const g of [this.curtainGeo, this.lineGeo]) { g.attributes.color.needsUpdate = true; g.attributes.aFade.needsUpdate = true; }
              }
    
              write(i, x, y, z, rgb, fade) {
                const c = i * 6, l = i * 3;
                this.cPos[c] = this.cPos[c + 3] = this.lPos[l] = x;
                this.cPos[c + 1] = this.lPos[l + 1] = y; this.cPos[c + 4] = 0;
                this.cPos[c + 2] = this.cPos[c + 5] = this.lPos[l + 2] = z;
                for (let k = 0; k < 3; k++) this.cCol[c + k] = this.cCol[c + 3 + k] = this.lCol[l + k] = rgb[k] / 255;
                this.cFade[i * 2] = this.cFade[i * 2 + 1] = this.lFade[i] = fade;
              }
    
              // Pin the newest vertex to the aircraft every frame so the trail stays attached.
              head(position, alt) {
                if (!this.count) return;
                this.write(this.count - 1, position.x, position.y, position.z, altitudeRGB(alt), 1);
                for (const g of [this.curtainGeo, this.lineGeo]) { g.attributes.position.needsUpdate = true; g.attributes.color.needsUpdate = true; g.attributes.aFade.needsUpdate = true; }
              }
    
              set visible(v) { this.curtain.visible = this.line.visible = v; }
              dispose() {
                this.scene.remove(this.curtain, this.line);
                this.curtainGeo.dispose(); this.lineGeo.dispose(); this.curtain.material.dispose(); this.line.material.dispose();
              }
            }
            return { TRAIL_WINDOW, TRAIL_INTERVAL, Trail };
        })();

        return Object.assign({}, terrain, models, trails);
    };
})(window.AdsbMap3d = window.AdsbMap3d || {});
