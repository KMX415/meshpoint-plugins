# lora-spectrum

Experimental RTL-SDR plugin that sweeps the LoRa allocation for the unit's configured
region, draws a waterfall, logs bursts of activity, and keeps a history of the
frequencies where energy was seen. It hooks a **LoRa Spectrum** tab into the RTL-SDR
host page.

**Status: experimental.** Tests so far use a simulated `rtl_power`; it has not been
validated on RF hardware.

## What it does and does not do

- Sweeps the region's band (US 902-928 MHz, EU_868 863-870, ANZ, IN, KR, SG_923, the same
  table the concentrator uses) with `rtl_power`.
- Flags spans of power above a slow per-bin baseline as bursts, and records each new
  burst's centre frequency, width, peak level and SNR.
- It **does not identify protocols yet.** Every entry is `unknown`: a burst is only
  energy, not proof it is LoRa, Meshtastic or MeshCore.
- An RTL-SDR sees about 2.4 MHz at a time, so wide bands are swept in hops. A burst
  shorter than the time spent away from its hop can be missed. Narrow bands (IN, KR,
  EU_868) are covered far better than US 915.
- Keep the dongle's antenna away from the Meshpoint's own transmit antenna; a nearby
  27 dBm transmitter can overload the RTL-SDR front end.

## Requirements

- An RTL-SDR dongle and the `rtl-sdr` package (`rtl_power`). Setup does not run
  automatically; the plugin page shows a missing-command status until it is installed.
- The **RTL-SDR** host plugin installed and enabled first.
- Only one RTL-SDR plugin can hold the dongle at a time. Stop the other receiver first.

## Settings

Defaults can be set under `plugins.lora-spectrum` in `config/local.yaml`
(`region`, `interval_s`, `gain_db`, `bin_khz`, `threshold_db`, `ppm`), or changed per run on
the tab:

| Setting | Meaning | Range |
| --- | --- | --- |
| `region` | Band to sweep | one of the supported regions |
| `interval_s` | Seconds for one pass over the band | 0.5-60 |
| `gain_db` | Tuner gain, 0 = automatic | 0-50 |
| `bin_khz` | Frequency resolution | 10-100 |
| `threshold_db` | Excess over baseline that counts as activity | 3-30 |
| `ppm` | The dongle's error as the calibration estimate reports it (positive = the dongle reads frequencies high); 0 = none. The plugin passes it to `rtl_power` as `-p -ppm`, so a dongle reading +17 ppm high gets `ppm: 17`. The calibration estimate then shows what is left over | -100 to 100 |

## HTTP API

All routes are under `/api/lora-spectrum` and use the dashboard's authentication.
`start`, `stop` and `clear` need an administrator.

| Route | Purpose |
| --- | --- |
| `GET /status` | Running state, settings, band, noise floor, last error |
| `GET /bands` | Supported regions and their edges |
| `GET /waterfall?since=N` | Waterfall rows newer than sequence N (max-pooled to 512 columns, integer dB) |
| `GET /events?limit=N` | Most recent new bursts |
| `GET /history` | Frequencies seen, with counts and first/last seen |
| `POST /start` | Begin sweeping (optional settings in the JSON body) |
| `POST /stop` | Stop and release the dongle |
| `POST /clear` | Clear waterfall, events and history |

History is saved to `lora-spectrum/history.json` next to the Meshpoint database, outside
the plugin's code directory, so uninstalling the plugin does not delete it.
