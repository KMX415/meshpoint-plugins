# LoRa Scan plugin: user guide

LoRa Scan sweeps your region's whole LoRa band with an RTL-SDR dongle and shows where, how often and how
strongly anything transmits. It appears as the **LoRa Spectrum** tab on the Meshpoint RTL-SDR page; its
plugin id is `lora-spectrum` (version 0.4.2). It is experimental.

Everything LoRa Scan measures can also be fed to another computer for further analysis: live sweeps,
bursts, frequency history and survey reports are all available over the Meshpoint's HTTP API. See
[Feeding data to another computer](#feeding-data-to-another-computer).

## Contents

- [Overview](#overview)
- [What you need](#what-you-need)
- [A tour of the tab](#a-tour-of-the-tab)
- [Running a live scan](#running-a-live-scan)
- [Surveys](#surveys)
- [Settings and calibration](#settings-and-calibration)
- [Feeding data to another computer](#feeding-data-to-another-computer)
- [Sharing the dongle](#sharing-the-dongle)
- [Troubleshooting](#troubleshooting)
- [Reference](#reference)

## Overview

The Meshpoint's own concentrator listens on one channel and decodes packets there. LoRa Scan watches the
whole band instead, so it can show activity the concentrator never hears: other mesh presets, LoRaWAN
gateways and devices, and wideband interference.

It has three modes:

| Mode | What it does | Use it to |
| --- | --- | --- |
| Sweep | Scrolling waterfall of the band, a log of new bursts, and a history of active frequencies | See what is on the air right now |
| Survey | A sweep that also scores every channel's occupancy over minutes to days, then saves a report | Compare sites, antennas and times of day; pick a quiet channel |
| Calibrate | Measures the dongle's frequency error against known signals | Set the `ppm` correction |

What it cannot do:

- **It decodes nothing.** A sweep measures power against frequency. Protocol labels such as `meshtastic`
  or `lorawan` come from evidence (channel position, packets the concentrator decoded) and carry a
  confidence of confirmed, likely or guess.
- **It can miss short bursts on wide bands.** An RTL-SDR sees about 2.4 MHz at a time, so the 26 MHz US
  band is swept in hops. A packet that starts and ends while the dongle is on another hop is not seen.
  Narrow bands (EU 868, IN, KR) are covered far better.
- **Duty is not airtime.** A survey counts sweeps with energy present, a sampling measure that understates
  busy channels on wide bands.

LoRa Scan and SDR Server both use the same dongle, so only one of them, or one other RTL-SDR receiver,
can run at a time.

## What you need

You need an RTL-SDR dongle with an antenna for your band, the `rtl-sdr` package, and the RTL-SDR host
plugin enabled.

| Item | Detail |
| --- | --- |
| Dongle | Any RTL-SDR that covers 863-928 MHz. Tested with an RTL-SDR Blog V4 |
| Antenna | Tuned for your region's band (868 or 915 MHz). Keep it at least a metre from the Meshpoint's transmit antenna: a 27 dBm transmitter close by can overload the dongle |
| Package | `rtl-sdr`, which provides `rtl_power`. Install it with `sudo apt install rtl-sdr`. The tab shows a missing-command status until it is there |
| Host plugin | **RTL-SDR**, installed and enabled first. LoRa Scan adds a tab to its page |
| Region | Taken from the Meshpoint's configured region; you can pick another on the tab |

### Install and enable

1. In the Meshpoint dashboard, open the plugin catalog and install **RTL-SDR**, then **lora-spectrum**.
   Both are marked experimental.
2. Enable both and let Meshpoint restart.
3. On the device, run `sudo apt install rtl-sdr` if it is not installed already.
4. Plug in the dongle, open the **RTL-SDR** page and choose the **LoRa Spectrum** tab.

Starting and stopping a scan, and deleting surveys, need an administrator login. Viewing does not.

## A tour of the tab

The tab has five panels, top to bottom: controls, waterfall, survey, dongle calibration and recent bursts.

### Controls

| Control | What it does |
| --- | --- |
| Status line | `idle`, `Stopped`, `Stopped (dongle in use by …)`, or while running: the band, sweep count and noise floor in dB |
| Mode | **Sweep the whole band**, **Calibrate on the concentrator channel**, or **Survey (occupancy report)** |
| Duration, Label, Location, Antenna, Notes | Survey mode only. Duration is 1 to 10080 minutes (7 days); blank runs until you press Stop. The text fields are saved with the report |
| Region | The band to sweep. Defaults to the Meshpoint's region |
| Sweep time (s) | Seconds for one pass over the band, 0.5 to 60. Default 1 |
| Gain (dB, 0 = auto) | Tuner gain, 0 to 50. Default 0 (automatic) |
| Threshold (dB) | How far above the floor counts as activity, 3 to 30. Default 10 |
| Start / Stop | Start or stop the receiver. Admin only. Settings are fixed for a run, so stop and start again to change them |
| Clear history | Empties the waterfall, the burst log, the frequency history and the calibration estimate. Admin only. Saved surveys are kept |

An error from `rtl_power` or the server appears in red under the controls.

### Waterfall

Newest sweep at the top, the band's low edge on the left. The axis shows the low edge, the middle and the
high edge in MHz. Hover over the waterfall to read the frequency under the pointer in the panel heading.

### Survey

While a survey runs: elapsed time, time left, sweep count and the label, location and antenna. Below that,
a table of every channel slot (Slot, MHz, Duty %, Bursts, Mean peak dB, Max dB, Protocol), updated live,
occupied slots in bold. Then the channel-plan groups table, then your saved surveys with **CSV**, **JSON**
and **Delete** for each.

When no survey is running, the panel shows the last finished survey.

### Dongle calibration

The dongle's estimated frequency error in ppm, with its spread and sample count, and a table of how many
concentrator packets the dongle also saw, by signal strength (RSSI in 5 dB steps). **Reset calibration**
starts the estimate over.

### Recent bursts

The newest bursts: time, centre MHz, width in kHz, peak dB and SNR dB.

## Running a live scan

A sweep shows the band as it is now; start with the defaults and change one thing at a time.

1. Stop any other RTL-SDR receiver (pager, ADS-B, SDR Server and so on). The status line names the one
   holding the dongle.
2. Choose **Sweep the whole band**.
3. Check the **Region**. Leave sweep time at 1 s, gain at 0 (auto) and threshold at 10 dB for a first look.
4. Press **Start**. The first rows appear within a few seconds; the status line counts sweeps and shows
   the noise floor.
5. Watch the waterfall. Press **Stop** when done; the dongle is released for other receivers.

### Reading the waterfall

| What you see | Usually means |
| --- | --- |
| Short dashes, scattered in time | Packets: LoRa mesh, LoRaWAN, sensors |
| Dashes repeating at one frequency | A busy channel: a mesh preset's slot, a gateway, a chatty node |
| A solid vertical line | A steady carrier: a nearby oscillator, a birdie from the dongle itself, or a continuous transmitter |
| A band of colour across the whole width | Overload or a strong wideband source. Move the antenna away from the Meshpoint's own antenna, or lower the gain |
| A slow change across many rows | The noise floor drifting with temperature or gain |

Each waterfall row is a full pass over the band, so a packet appears only if the dongle was on its hop
while it was on the air. On the US band, a 1 s sweep covers about a dozen 2.4 MHz hops, so most short
packets are missed and the ones you see are a sample.

### The burst log

The detector keeps a slowly moving baseline for every frequency bin and flags spans that rise more than the
threshold above it. Each new span is a burst in **Recent bursts**: time, centre, width, peak level and SNR.

Width is a poor guide to LoRa bandwidth. Measured on a real Meshpoint, 250 kHz packets showed up as 75 to
115 kHz wide bursts, because the sweep usually catches only part of each packet.

### Tuning the settings

| If | Try |
| --- | --- |
| Too few bursts, faint traces | Raise gain (try 30 to 40 dB), or lower the threshold to 6 to 8 dB |
| Too many bursts from noise | Raise the threshold to 12 to 15 dB |
| Overload (whole-band colour) | Lower the gain, or move the antenna |
| You want finer frequency detail | Lower the bin size (`bin_khz`, config only, 10 to 100 kHz; default 25) |
| You want to catch more short packets | Shorten the sweep time, or pick a narrow region |

## Surveys

A survey is a sweep that scores how often each channel is busy, then saves a report you can download and
compare with others.

### Running one

1. Choose **Survey (occupancy report)**.
2. Set a **Duration** in minutes (1 to 10080), or leave it blank to run until you press Stop. An hour or
   more gives a useful picture; 24 hours shows the daily pattern.
3. Fill in **Label**, **Location** and **Antenna** so you can tell reports apart later. **Notes** takes up
   to 1000 characters.
4. Keep **Region**, **Sweep time** and **Gain** the same as earlier surveys you want to compare with.
5. Press **Start**. The survey panel counts elapsed time and time left, and the slot table fills in.

The survey ends when its duration is reached (`completed`), when you press Stop (`stopped`), or if
`rtl_power` dies (`error`). All three save what was gathered. A survey stopped before its first full sweep
saves nothing, and surveys do not resume after a Meshpoint restart.

### Channel slots

Channels are the 250 kHz Meshtastic grid, numbered from the band's low edge. On the US band that is 104
slots: slot 1 is 902.125 MHz and LongFast's default slot 20 is 906.875 MHz. Regions with fewer than four
slots (EU 868) use 100 kHz buckets instead.

### How activity is scored

A channel is active in a sweep when any bin inside it rises more than the threshold above that bin's own
floor. The floor is the bin's median over the surrounding hour, so a slow drift, and even a transmitter
that is on for the whole hour, does not count.

The survey is scored in one-hour blocks. While a block is open, the live table is an estimate scored
against the previous hour's floor; in the first hour, against a floor estimated from its first 10 to 80
sweeps. When each hour ends, it is rescored exactly in the background. A final block under 10 sweeps reuses
the previous floor. **The saved report holds only the exact scores**, so it can differ a little from the
live table.

### Reading the report

| Column | Meaning |
| --- | --- |
| Slot / MHz | The channel and its centre frequency |
| Duty % | Share of sweeps in which the channel was active |
| Bursts | New bursts the detector flagged in the channel |
| Mean peak dB / Max dB | The channel's per-sweep peak level, averaged and at its highest |
| Protocol | Best label for the energy, with a confidence. Hover for the evidence |

**Occupied** (bold) means the channel's duty reached the larger of 1% and three times the survey's median
duty. Noise alone puts a quiet channel over the threshold in an occasional sweep, so the report counts
active channels (any activity) and occupied channels separately, and records the cutoff it used.

**Duty is not airtime.** It counts sweeps, and on the US band each channel is looked at only once per pass.
Compare surveys taken with the same region, sweep time and gain, not absolute numbers between setups.

### Protocol labels

| Confidence | Means |
| --- | --- |
| confirmed | The concentrator decoded a Meshtastic or MeshCore packet that matched a burst on this channel |
| likely | The channel is the concentrator's own channel with decoded packets, a specific Meshtastic default slot or published MeshCore preset (within 10 kHz) with nothing else fitting, or `wideband` (median burst over 700 kHz) |
| guess | Only a grid position fits (any Meshtastic slot, a US915 LoRaWAN uplink), or several plans fit. The evidence says roughly what share of random frequencies would also match (about 1% to 16%) |

Labels are `meshtastic`, `meshcore`, `lorawan`, `wideband` and `unknown`. FSK, 802.15.4g and other LoRa are
not told apart from noise.

### Channel-plan groups

Below the slot table, groups from the US915 survey kit: LoRaWAN uplink sub-bands 1 to 8 (125 kHz), the
500 kHz uplink and downlink/beacon channels, Meshtastic LongFast's default slot, and the MeshCore presets.
Each shows the share of sweeps with any of its channels active, and its busiest channel. A group's name
says where energy was, not what sent it.

### Saved reports

The newest 50 surveys are kept on the device, in `lora-spectrum/surveys/` beside the Meshpoint database.
Each row in the saved list has **CSV** (one row per channel, for a spreadsheet), **JSON** (the full report,
including settings and your notes) and **Delete** (admin only).

## Settings and calibration

The tab's values apply to one run; to change the defaults, set them under `plugins.lora-spectrum` in
`config/local.yaml` and restart Meshpoint.

```yaml
plugins:
  lora-spectrum:
    region: US          # US, EU_868, ANZ, IN, KR, SG_923
    interval_s: 1.0     # seconds per pass over the band, 0.5-60
    gain_db: 0          # 0 = automatic, up to 50
    bin_khz: 25         # frequency resolution, 10-100
    threshold_db: 10    # activity threshold above the floor, 3-30
    ppm: 0              # dongle frequency error, -100 to 100
```

`bin_khz` and `ppm` are set only here, not on the tab. A value out of range is refused when you press
Start.

### Regions

| Region | Band |
| --- | --- |
| US 915 | 902-928 MHz |
| EU 868 | 863-870 MHz |
| Australia/NZ | 915-928 MHz |
| India 865 | 865-867 MHz |
| Korea 920 | 920-923 MHz |
| Singapore 923 | 917-925 MHz |

### Calibrating the dongle (ppm)

A cheap dongle's crystal can be off by tens of parts per million: at 915 MHz, 17 ppm is about 16 kHz,
enough to put a burst in the wrong slot. Calibrate mode measures the error against packets the concentrator
decodes.

1. Make sure the Meshpoint is receiving mesh traffic on its own channel. Calibrate mode is unavailable if
   the concentrator's channel is not known.
2. Choose **Calibrate on the concentrator channel** and press **Start**. The dongle parks on that one
   channel.
3. Watch **Dongle calibration**. After 20 or more matched packets it shows `Dongle reads +N ppm`, with a
   spread. **Referenced** means the estimate is corrected using the concentrator's own measurement of each
   transmitter's offset, so it is the better figure; **raw** still includes the transmitters' own errors. The
   referenced figure needs a Meshpoint core that reports each packet's frequency offset
   (`SignalMetrics.frequency_offset_hz`); with an older core only the raw figure is shown.
4. When the spread is small (a few ppm) and the value is steady, stop and put that number in `ppm` in
   `local.yaml`, keeping its sign: a dongle that reads +17 ppm high gets `ppm: 17`. Restart Meshpoint.
5. Calibrate again. The estimate should now be close to 0; what it shows is the error left over.

Use **Reset calibration** after changing the dongle, the `ppm` setting or the antenna, so old samples are
not averaged in. Dongles with a TCXO, such as the RTL-SDR Blog V3 and V4, are usually within 1 to 2 ppm and
may need no correction at all.

The detection table under the estimate shows, for each 5 dB step of RSSI, how many concentrator packets the
dongle also saw. It tells you how weak a signal the sweep can still catch.

## Feeding data to another computer

LoRa Scan can feed its data to another computer for further analysis: a laptop running Python or a
spreadsheet, a server that collects surveys from several Meshpoints, or a long-term database. The other
computer pulls the data over the Meshpoint's HTTP API, using a dashboard login. Nothing extra needs to run
on the Meshpoint.

| Data | Route | Use it for |
| --- | --- | --- |
| Live sweeps | `GET /api/lora-spectrum/waterfall?since=<seq>` | Your own waterfall, spectrograms, custom detectors |
| Bursts | `GET /api/lora-spectrum/events?limit=<n>` | Event logs, burst timing and rates |
| Frequency history | `GET /api/lora-spectrum/history` | Which frequencies are ever used, with protocol guesses |
| Survey in progress | `GET /api/lora-spectrum/survey/current` | Watching a long survey remotely |
| Saved surveys | `GET /api/lora-spectrum/surveys`, then `/surveys/<id>` (JSON) or `/surveys/<id>/csv` | Comparing sites and times, archiving |
| Status | `GET /api/lora-spectrum/status` | Is it running, which band, noise floor |

### Log in from a script

Reading needs any dashboard login; the read-only `viewer` account is enough and is the safer choice for a
script. Send an `X-Meshpoint-Client` header with the login and the reply includes a token; pass it as
`Authorization: Bearer <token>` on later requests. When the token expires, requests return 401: log in
again.

```bash
MP=http://<meshpoint address>:8080
TOKEN=$(curl -s -X POST "$MP/api/auth/login" \
  -H 'Content-Type: application/json' -H 'X-Meshpoint-Client: analysis' \
  -d '{"username": "viewer", "password": "<viewer password>"}' | jq -r .token)

# All saved surveys, newest first
curl -s -H "Authorization: Bearer $TOKEN" "$MP/api/lora-spectrum/surveys" | jq '.[] | {id, label}'

# One survey as CSV
curl -s -H "Authorization: Bearer $TOKEN" "$MP/api/lora-spectrum/surveys/<id>/csv" > survey.csv
```

### Follow the live sweeps

Each waterfall row has a sequence number `seq`, a timestamp `t` (Unix seconds) and `v`, the power in whole
dB in up to 512 columns from the band's low edge to its high edge (the reply's `band` gives `lo_hz` and
`hi_hz`). Ask for rows newer than the last `seq` you have. The Meshpoint keeps the latest 200 rows, so poll
well within 200 sweeps (at 1 s sweeps, every minute or faster).

```python
import time, requests

MP = "http://<meshpoint address>:8080"
login = requests.post(f"{MP}/api/auth/login", headers={"X-Meshpoint-Client": "analysis"},
                      json={"username": "viewer", "password": "<viewer password>"})
auth = {"Authorization": "Bearer " + login.json()["token"]}

seq = 0
while True:
    data = requests.get(f"{MP}/api/lora-spectrum/waterfall", params={"since": seq}, headers=auth).json()
    band = data["band"]
    for row in data["rows"]:
        step = (band["hi_hz"] - band["lo_hz"]) / len(row["v"])
        peak = max(range(len(row["v"])), key=row["v"].__getitem__)
        print(row["t"], "peak %.3f MHz at %d dB" % ((band["lo_hz"] + (peak + 0.5) * step) / 1e6, row["v"][peak]))
        seq = row["seq"]
    time.sleep(2)
```

Burst records from `/events` carry `t`, `freq_hz`, `width_hz`, `peak_db`, `snr_db`, `centroid_hz` and, when
a calibration estimate exists, `freq_corrected_hz`.

### Survey CSV columns

`slot`, `freq_mhz`, `duty_pct`, `active_sweeps`, `bursts`, `mean_peak_db`, `max_db`, `occupied`,
`protocol`, `confidence`. The JSON report has the same channels plus the survey's settings, timing, your
label, location, antenna and notes, the channel-plan groups and each label's evidence.

### Reaching the Meshpoint safely

The dashboard speaks plain HTTP on port 8080, so the login and data cross the network unencrypted. On your
own LAN that is usually acceptable. From anywhere else, use Tailscale (connect to the Meshpoint's
100.x.y.z address) or an SSH tunnel (`ssh -N -L 8080:127.0.0.1:8080 <user>@<meshpoint address>`, then use
`http://localhost:8080`). Never port-forward the dashboard on your router.

## Sharing the dongle

One dongle serves one receiver at a time. LoRa Scan, SDR Server and the other RTL-SDR tabs (pagers, ADS-B
and so on) take turns.

- Starting LoRa Scan while another receiver holds the dongle is refused. The status line says
  `Stopped (dongle in use by …)` and names it; stop that one first.
- LoRa Scan keeps the dongle until you press Stop, a survey reaches its duration, or Meshpoint restarts.
  It does not stop on its own when you close the tab, so a long survey keeps running unattended.
- After a stop, the next receiver may need a moment to open the dongle; LoRa Scan itself retries its start
  three times for the same reason.
- To run LoRa Scan and another receiver at the same time, use a second dongle. With several dongles
  plugged in, `rtl_power` opens the first one (device index 0).

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `rtl_power not found on PATH` | The `rtl-sdr` package is missing | `sudo apt install rtl-sdr` on the device |
| `Stopped (dongle in use by …)` | Another receiver holds the dongle | Stop it on its own tab |
| Start fails with a USB or `usb_claim_interface` error | Something outside Meshpoint has the dongle, or the kernel DVB driver claimed it | Check `pgrep -a rtl_` on the device; blacklist `dvb_usb_rtl28xxu` |
| `calibrate mode is unavailable` | The concentrator channel is not known | Check the concentrator is running and has a channel configured |
| Calibration stays at `Waiting for decoded packets` | No mesh traffic on the concentrator's channel | Wait for traffic, or generate some from a node of your own |
| Waterfall all one colour, or every bin a burst | Front-end overload, often from the Meshpoint's own transmitter | Lower the gain; move the dongle's antenna away |
| Waterfall dark, no bursts | Gain too low, threshold too high, wrong antenna or region | Try 30 to 40 dB gain, a 6 to 8 dB threshold; check the region |
| A steady line in every sweep | A carrier or a dongle birdie | Normal. It is absorbed into the floor and does not count in surveys |
| Bursts at the wrong slot or offset | Dongle frequency error | Calibrate and set `ppm` |
| Survey report differs from the live table | The live table is an estimate; the report is rescored exactly | Expected; trust the report |
| Survey missing after a restart | Surveys do not resume after a Meshpoint restart | Start a new one; finished reports are kept |
| A setting is refused at Start | Out of range | See the ranges under [Settings and calibration](#settings-and-calibration) |
| A script gets 401 | Missing or expired token | Log in again; send `Authorization: Bearer <token>` |
| A script gets 403 | A viewer login tried to start, stop, clear or delete | Those need the admin account |

To see what the plugin logged, run `sudo journalctl -u meshpoint | grep -i spectrum` on the device.

## Reference

### HTTP API

All routes are under `/api/lora-spectrum` and need a dashboard login; the ones marked admin need an
administrator.

| Route | Purpose |
| --- | --- |
| `GET /status` | Running state, settings, band, noise floor, last error |
| `GET /bands` | Supported regions and their edges |
| `GET /waterfall?since=N` | Waterfall rows newer than sequence N (512 columns, whole dB) |
| `GET /events?limit=N` | Most recent new bursts |
| `GET /history` | Frequencies seen, with counts and first and last seen |
| `POST /start` (admin) | Start. JSON body: `mode` (`sweep`, `calibrate`, `survey`), any setting, and for surveys `duration_min` (1-10080), `label`, `location`, `antenna`, `notes` |
| `POST /stop` (admin) | Stop and release the dongle |
| `POST /clear` (admin) | Clear the waterfall, bursts, history and calibration |
| `GET /survey/current` | Live tally of a running survey, or the last finished report |
| `GET /surveys` | Saved surveys, newest first |
| `GET /surveys/{id}` | One report as JSON |
| `GET /surveys/{id}/csv` | The same as CSV, one row per channel |
| `DELETE /surveys/{id}` (admin) | Delete a saved survey |

### Files on the device

| File | Holds |
| --- | --- |
| `lora-spectrum/history.json` | Frequencies where activity was seen. Saved every 30 s |
| `lora-spectrum/surveys/survey-<date>T<time>Z.json` | One finished survey each; the newest 50 are kept |

Both live beside the Meshpoint database, outside the plugin's folder, so uninstalling the plugin keeps them.

### Limits

| Item | Value |
| --- | --- |
| Waterfall rows kept | 200 |
| Recent bursts kept | 200 |
| Survey duration | 1 minute to 7 days |
| Survey floor block | 1 hour (minimum 10 sweeps) |
| Occupied cutoff | Larger of 1% duty and 3 × the survey's median duty |
| Calibration estimate | Needs 20 matched packets (10 when referenced); keeps the latest 500 |
