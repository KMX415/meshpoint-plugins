# adsb

Optional Meshpoint receiver plugin, adapted from javastraat/meshpoint at `b18d6742de6c4cf7fb2e743c690400bea5790a9f`. Original author: Einstein PD2EMC.

This folder is catalog source, not an installed or enabled module. Install only the modules you want through Settings > Plugins. Receiver modules use the optional RTL-SDR host page; install and enable `rtlsdr` as well. Restart after enabling.

Required commands: dump1090. Install the documented native tools on the device before enabling this module. Setup does not run automatically. See [the optional plugin guide](../../docs/PLUGINS.md) for package availability, setup limitations, hardware sharing, and removal.

Enabling creates an idle listener. Press Start in the plugin page to open the receiver. A running receiver holds the shared SDR until stopped; switching pages does not interrupt it.

This is unreleased integration work. Tests use mocked processes; device and RF validation remains required before release.

## Reception scope

This adapter receives 1090 MHz ADS-B using `dump1090`. It does not document or
claim 978 MHz UAT support. Use a separate SDR and appropriate antenna. A running
process is not proof of aircraft reception; native output and displayed aircraft
remain hardware validation checks.


## Unattended listening

Start reception, then enable **Keep running** to continue listening after
leaving the tab. Administrators can change this setting without a restart;
it is saved as `plugins.adsb.keep_running`. Turning it off starts
a fresh 10-minute idle timeout. The setting defaults off and does not start
reception automatically after a reboot. Stop releases the shared dongle.

If dump1090 exits unexpectedly, the listener retries after 5 seconds,
30 seconds, then 2 minutes between attempts, up to five restart cycles.
Five minutes of stable reception resets that budget. Stop cancels a pending
retry. Repeated failures release the dongle and require a manual Start.

## Units

The **Metric units** choice you start with is saved as `plugins.adsb.metric`
and restored the next time the page loads and on the next Meshpoint start. It
is saved only by a Start that changes it, because dump1090's units are fixed
for the life of the process; the box stays locked while receiving. The default
is metric, as before.

## 3D map

**3D map** (next to **Map**) opens a full-window three.js view: aircraft as
hologram models chosen by ICAO type class, altitude-colored flight-path
trails, a sortable aircraft list, and a detail panel. Click a row or an
aircraft to select it; **Follow** keeps the camera on it. Units follow the
listener's Metric setting. The settings button at the bottom right holds the
layer toggles, altitude exaggeration, a Smooth setting (edge smoothing, with
optional supersampling for a stronger GPU), and Glow, Tilt and Bright sliders that act on
the 3D scene only. Its theme button (or `C`) cycles four
color schemes -- Night City, Ember, Ghost and Mono -- and the choice is remembered
in the browser. The view centres on the device's configured
latitude/longitude, or on the first aircraft heard when none is set. Trails
cover only what was received while the map was open.

Like the 2D map, it runs entirely in the browser and needs that browser to
have internet access; the Meshpoint itself makes no extra requests:

- three.js 0.187 from `cdn.jsdelivr.net`, fetched when the map is first opened
- terrain elevation tiles from `s3.amazonaws.com/elevation-tiles-prod` (Mapzen Terrarium)
- roads and water from OpenStreetMap vector tiles at `tiles.openfreemap.org`
  (decoded with `@mapbox/vector-tile` and `pbf` from `cdn.jsdelivr.net`), so
  streets stay sharp at any zoom
- registration and type by ICAO hex from `api.adsbdb.com`; results are cached in the
  browser's local storage

The settings panel's **Hide RX** button (or `X`) hides the receiver marker and the
range rings, which are centered on it, for screenshots and recordings. Press `G`
for a small performance readout (frame rate, GPU time when the browser allows it,
draw calls). The map redraws at up to 60 frames a second while the camera moves
and at about 30 when idle.

Aircraft carry the airline's mark (38 carriers, from Simple Icons, CC0; others
show their three-letter code) or a
service emblem: military (callsign, US military address block, or an owner such
as an air force), police, fire, rescue/air ambulance, and news helicopters. The
service roles from the owner name rely on the adsbdb lookup, so they appear a
moment after an aircraft is first seen. Gliders, balloons, airships and drones get
their own models when the aircraft database names them, and airliners show two,
three or four engines to match the type. City names and airports are labelled
from the same vector tiles; the **Places** toggle (or `P`) hides them.

It needs WebGL 2. Tested in desktop Chromium against a live dump1090 feed
through a stand-in dashboard shell; not yet tested inside a running Meshpoint.
