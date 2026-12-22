# lora-spectrum

For a step-by-step guide to using the plugin, see [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Experimental RTL-SDR plugin that sweeps the LoRa allocation for the unit's configured
region, draws a waterfall, logs bursts of activity, and keeps a history of the
frequencies where energy was seen. It hooks a **LoRa Spectrum** tab into the RTL-SDR
host page.

**Status: experimental.** It has been run on a Raspberry Pi 4 Meshpoint with an RTL-SDR Blog V4
(sweeps, hour-long surveys and calibration against the concentrator), but its detection rates and
protocol labels have not been checked against a reference receiver.

## What it does and does not do

- Sweeps the region's band (US 902-928 MHz, EU_868 863-870, ANZ, IN, KR, SG_923, the same
  table the concentrator uses) with `rtl_power`.
- Flags spans of power above a slow per-bin baseline as bursts, and records each new
  burst's centre frequency, width, peak level and SNR.
- It **cannot decode anything.** A sweep is power against frequency. The protocol column is
  evidence-based (see *Protocol labels*), and most entries are a guess.
- An RTL-SDR sees about 2.4 MHz at a time, so wide bands are swept in hops. A burst
  shorter than the time spent away from its hop can be missed. Narrow bands (IN, KR,
  EU_868) are covered far better than US 915.
- Keep the dongle's antenna away from the Meshpoint's own transmit antenna; a nearby
  27 dBm transmitter can overload the RTL-SDR front end.

## Protocol labels

The survey table, the survey report and the CSV carry a protocol, a confidence and the evidence
behind it (hover the protocol on the tab). Labels: `meshtastic`, `meshcore`, `lorawan`, `wideband`
and `unknown`. Confidence is:

- **confirmed**: the concentrator decoded a packet (its own Meshtastic or MeshCore decode) that
  this plugin matched to a burst on that channel.
- **likely**: the channel is inside the concentrator's own channel, where it has decoded packets, or its frequency is
  a specific Meshtastic default slot (a default-named channel hashes its preset name to a slot) or a
  published MeshCore preset, within 10 kHz, with nothing else fitting. The same goes for
  `wideband`, which means the median burst width exceeds 700 kHz, wider than any LoRa channel.
- **guess**: only a grid position fits (any Meshtastic slot at 125/250/500 kHz, or a US915 LoRaWAN
  uplink channel), or several plans fit. The evidence states roughly how many random frequencies would
  also match, from about 1% to 16% depending on the grid.

What this does **not** do: it does not tell FSK, 802.15.4g or "other LoRa" from noise, and it does
not use burst width to pick a LoRa bandwidth. Measured on a real Meshpoint, 250 kHz packets matched to
sweep bursts had a median measured width of about 75-115 kHz, so width is not a reliable
bandwidth cue. Those need IQ capture or a decode and are not assigned yet. Entries saved before this version
only know their 25 kHz bucket and are capped at `guess`.

Channel plans come from the Meshtastic firmware (`RadioInterface.cpp`, `MeshRadio.h`), The Things Network's
US915 frequency plans (uplink channels 0-71) and MeshCore's FAQ and `radio_presets.md` (US 910.525 MHz;
AU 916.575 and NZ 917.375 MHz, all 62.5 kHz). MeshCore presets are suggestions, not requirements.

## Survey mode

Choose **Survey (occupancy report)** on the tab to run a sweep that also tallies, per
channel slot, how much of the time energy was present. Slots are the 250 kHz Meshtastic grid
numbered from the band's lower edge (US: 104 slots, slot 1 at 902.125 MHz, LongFast's default
slot 20 at 906.875 MHz); a channel is active in a sweep when any bin inside its width is over the
threshold. Regions with fewer than four slots (EU 868) fall back to 100 kHz buckets. Surveys saved
before this change keep their 100 kHz buckets.

"Over the threshold" is measured against each bin's own floor, its median over the surrounding hour
of the survey, so a steady carrier or a slow drift in the floor does not count as activity (and a
transmitter that is on for the whole hour is absorbed into the floor too). A block is scored exactly,
in a background thread, when its hour ends; a final block under 10 sweeps reuses the previous floor. The
live view is an approximation: each sweep is scored once as it arrives, against the last finished hour's
floor (during the first hour, a floor estimated from its first 10 to 80 sweeps). The saved report holds
only the exact scores.

The report also has `groups`, the channel plans from the US915 survey kit: LoRaWAN US915 uplink
sub-bands 1-8 (125 kHz), the 500 kHz uplink and downlink/beacon channels, Meshtastic's LongFast
default slot and the published MeshCore presets. Each group gives the share of sweeps with any of its
channels active and its busiest channel. This is energy only; a group's name says where the energy was,
not what sent it. Optionally set a duration (1 minute
to 7 days); with no duration it runs until you press Stop. Label, location, antenna and notes
are stored with the report so surveys from different sites can be compared.

For each channel the report records:

- **Duty**: the share of sweeps in which the channel's peak power was at least `threshold_db`
  above that sweep's median (the noise floor). A steady carrier counts as occupied.
- **Bursts**: new bursts the detector flagged in the channel.
- **Mean peak / max dB**: the channel's per-sweep peak power, averaged and maximised.
- **Occupied**: a channel counts as occupied when its duty reaches the larger of 1% and three times
  the survey's median duty. Noise alone pushes a quiet channel over the threshold in an occasional sweep
  (a first survey had a median duty of 0.5%, so almost every channel was "active" once), so the report keeps
  `active_buckets` (any activity) apart from `occupied_buckets`, and records the `occupied_cutoff` used.
- **Protocol / confidence**: see *Protocol labels*. A channel with energy but no located burst is `unknown`.

Duty is a count of sweep snapshots, **not airtime**. A short burst between visits to a
hop is missed, so on wide bands (US 915) duty understates how busy a channel is. Compare
surveys taken with the same region, sweep time and gain.

A finished survey is saved as JSON in `lora-spectrum/surveys/` next to the history file (the
newest 50 are kept) and can be downloaded as JSON or CSV from the tab. A survey that is stopped
or whose `rtl_power` dies keeps what it gathered, marked `stopped` or `error`; one that reaches its
duration is marked `completed`. A survey stopped before its first full sweep saves nothing. Surveys
do not resume after a Meshpoint restart.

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
| `GET /history` | Frequencies seen, with counts and first/last seen (still recorded; the tab no longer shows it) |
| `POST /start` | Begin sweeping (optional settings in the JSON body). `mode` is `sweep`, `calibrate` or `survey`; survey also takes `duration_min` (1-10080), `label`, `location`, `antenna`, `notes` |
| `GET /survey/current` | Live tally while a survey runs, or the last finished report |
| `GET /surveys` | Saved surveys, newest first |
| `GET /surveys/{id}` | One saved report (JSON) |
| `GET /surveys/{id}/csv` | The same as CSV, one row per channel |
| `DELETE /surveys/{id}` | Delete a saved survey (administrator) |
| `POST /stop` | Stop and release the dongle |
| `POST /clear` | Clear waterfall, events and history |

History is saved to `lora-spectrum/history.json` next to the Meshpoint database, outside
the plugin's code directory, so uninstalling the plugin does not delete it.
