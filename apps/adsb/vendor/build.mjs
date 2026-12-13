// Rebuilds ../frontend/adsb_map3d_vendor.js:  npm ci && npm run build
import { build } from 'esbuild';
import fs from 'node:fs';

const licenses = [
    ['three', 'three.js 0.187.0 (MIT)', 'node_modules/three/LICENSE'],
    ['@mapbox/vector-tile', '@mapbox/vector-tile 2.0.3 (BSD-3-Clause)', 'node_modules/@mapbox/vector-tile/LICENSE.txt'],
    ['pbf', 'pbf 4.0.1 (BSD-3-Clause)', 'node_modules/pbf/LICENSE'],
].map(([, title, file]) => `/* ---- ${title} ----\n${fs.readFileSync(file, 'utf8').trim().replace(/\*\//g, '* /')}\n*/`);

await build({
    entryPoints: ['entry.mjs'],
    outfile: '../frontend/adsb_map3d_vendor.js',
    bundle: true, minify: true, format: 'iife', target: 'es2020', legalComments: 'none',
    banner: { js: `/* Bundled third-party code for the ADS-B 3D map. Built by apps/adsb/vendor (see build.mjs); the full\n   license texts follow. */\n${licenses.join('\n')}` },
});
console.log('built ../frontend/adsb_map3d_vendor.js');
