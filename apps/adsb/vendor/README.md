# Vendored libraries for the 3D map

`../frontend/adsb_map3d_vendor.js` is one bundled script (only the classes the map uses) so the 3D map loads no code from a CDN. MeshPoint serves only the scripts a plugin declares, and declared scripts load as classic scripts, so the libraries are bundled into a single one rather than shipped as modules.

| Library | Version | License |
|---|---|---|
| [three.js](https://github.com/mrdoob/three.js) (core plus the OrbitControls, EffectComposer, RenderPass, UnrealBloomPass, OutputPass, ShaderPass, SMAAPass, CSS2DRenderer and BufferGeometryUtils add-ons) | 0.187.0 | MIT |
| [@mapbox/vector-tile](https://github.com/mapbox/vector-tile-js) | 2.0.3 | BSD-3-Clause |
| [pbf](https://github.com/mapbox/pbf) | 4.0.1 | BSD-3-Clause |

The full license text of each is at the top of the bundle.

## Rebuild

```
cd apps/adsb/vendor
npm ci
npm run build
```

Versions are pinned in `package.json` and `package-lock.json`. Add a class to `entry.mjs` when the map starts using one that is not exported there yet.
