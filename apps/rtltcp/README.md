# SDR Server (rtltcp)

For a step-by-step guide to using the plugin, see [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Experimental Meshpoint receiver plugin. Runs `rtl_tcp`, the I/Q server from the rtl-sdr package, so SDR
software on another computer (SDR++, GQRX, SDR#, GNU Radio) can use this device's RTL-SDR as if it were
plugged in locally. Install and enable the `rtlsdr` host page as well; this plugin adds an **SDR Server** tab
to it. Restart after enabling.

Required command: `rtl_tcp` (Debian/Raspberry Pi OS package `rtl-sdr`). Setup does not run automatically.

## Who can connect

`rtl_tcp` has **no password and no encryption**. Anyone who can reach its port can listen through the
dongle, retune it, change its gain and sample rate, and (rtl-sdr 2.x) switch on the bias tee, which puts
DC power on the antenna connector. So the tab lets you choose where it listens:

| Setting | Listens on | Who can connect |
|---|---|---|
| This device only (default) | 127.0.0.1 | Only programs on this device. Use an SSH tunnel from your computer: `ssh -N -L 1234:127.0.0.1:1234 <user>@<this device>`, then connect to `localhost:1234`. SSH supplies the login and the encryption. |
| My Tailscale network | this device's Tailscale address (100.x.y.z) | Devices signed in to your tailnet. Tailscale encrypts the link. Needs Tailscale running here; the address is read from `tailscale0` when the server starts. |
| Anyone on the local network | 0.0.0.0 | Anyone who can reach this device. The tab asks for confirmation and shows a warning while this is selected. |

The choice is saved as `plugins.rtltcp.bind` (`localhost`, `tailscale` or `all`). It can only change
while the server is stopped. An invalid configured value falls back to `localhost`.

## Which dongles

Any RTL2832U dongle that the rtl-sdr library drives: generic RTL2838/RTL2832U sticks, NooElec NESDR,
RTL-SDR Blog V3 and V4, with R820T/R820T2, R828D, E4000, FC0012/FC0013 or FC2580 tuners. The Blog V4
needs a recent rtl-sdr library (2.x prints "RTL-SDR Blog V4 Detected"). Not other SDR families
(Airspy, HackRF, SDRplay, PlutoSDR): rtl_tcp cannot drive them. rtl_tcp opens the first dongle
(device 0); the tab shows which one was found.

## Antenna power (bias tee)

**Antenna power (bias tee)** on the tab puts DC power (about 4.5 V on RTL-SDR Blog V3/V4 dongles) on
the antenna connector, for an LNA or an active antenna. It is off by default, asks for confirmation,
is applied when the server starts (`rtl_tcp -T`), and can only change while the server is stopped.
It is saved as `plugins.rtltcp.bias_tee`.

It is offered only when the dongle is known to have a software-switchable bias tee: the plugin reads the
USB strings from sysfs and accepts RTL-SDR Blog models (manufacturer `RTLSDRBlog`, product `Blog V3` /
`Blog V4`). On other dongles `-T` and `rtl_biast` drive GPIO 0, which may be unconnected or wired to
something else, so the option is hidden and the plugin never sends either. With several RTL dongles
plugged in, it is offered only if all of them qualify, because which one rtl_tcp opens is not certain.
Older Blog V3s that report generic `Realtek` strings can be declared with
`plugins.rtltcp.bias_tee_capable: true`. If the setting is on and the dongle is swapped for one without
a switchable bias tee, the setting is ignored (the tab says so) and can still be turned off.

A connected client can also switch the bias tee on, whatever this setting says. So, on dongles that
have one, every time the server stops (Stop, idle stop, or rtl_tcp exiting), the plugin runs
`rtl_biast -b 0` before releasing
the dongle, so the next receiver does not inherit a powered antenna connector. The tab shows if that
fails or `rtl_biast` is missing (it ships in the same `rtl-sdr` package).

Only use it with equipment that expects DC on its input. A DC-shorted antenna or a passive device that
does not expect DC can be damaged, or can damage the dongle.

## Starting Tailscale from the tab

The tab shows Tailscale's state (running, stopped, logged out, or the `tailscaled` service not running)
and, when it is not running, a **Start Tailscale** button:

- **Stopped** (`tailscale down`): turns it back on with the device's existing settings.
- **Logged out**: starts a login and shows a **Log this device in** link; open it, sign in, and the
  tab shows Tailscale running once the device has joined.
- **`tailscaled` not running**: the tab shows the command to start it (`sudo systemctl start tailscaled`).
  The plugin does not start system services.

The plugin talks to tailscaled's local API and only changes "running", not any other Tailscale setting.
Meshpoint runs as the `meshpoint` user, which may read Tailscale's state but not change it until it is
made Tailscale's operator. Run this once on the device:

```
sudo tailscale set --operator=meshpoint
```

That lets the meshpoint service bring Tailscale up or down and change its settings, so only grant it
if dashboard administrators should have that control. Without it the button reports the command.

## Spectrum waterfall

The tab shows a waterfall of everything the server is receiving: the full bandwidth set by the sample
rate (1.024 MHz wide at 1.024 MS/s), labelled in MHz. When your SDR program retunes or changes the
sample rate, the labels follow and a line marks the change on the waterfall. It works with or without a
client connected.

How: `rtl_tcp` streams to only one client, so it listens privately on 127.0.0.1 and the plugin is its
client. The plugin serves your SDR program on the address chosen above, passes its commands through
(noting frequency and sample-rate changes), and samples the stream for the tab a few times a second,
only while the tab is open. The FFT runs in your browser, not on the device. The same relay also drops
a client's bias-tee command on dongles without a switchable bias tee.

## Using it

Press **Start server**. The tab shows the address to use and the connected client (one at a time).
The client controls frequency, gain, sample rate and ppm; these settings only give rtl_tcp its starting
values:

```yaml
plugins:
  rtltcp:
    enabled: true
    bind: localhost          # localhost | tailscale | all
    port: 1234
    sample_rate: 1024000     # 225001-300000 or 900001-3200000
    gain_db: 30              # omit for automatic gain
    ppm: 0
    frequency_mhz: 100
    bias_tee: false          # antenna power at start; set from the tab
    bias_tee_capable: false  # true only for a Blog V3 that reports generic Realtek strings
```

Network load is 16 bits per sample: about 16 Mbit/s at 1.024 MS/s and 38 Mbit/s at 2.4 MS/s. Over a
slow link rtl_tcp buffers and then drops samples; pick a lower rate in the client.

While the server runs it holds the shared dongle, so the other RTL-SDR receivers (and lora-spectrum)
cannot start. Stop releases it.

## Unattended serving

Without **Keep running**, the server stops after 10 minutes with no client connected and nobody
watching the tab. With it, it serves until you press Stop. The setting is saved as
`plugins.rtltcp.keep_running` and does not start the server after a reboot.

This is unreleased integration work. Tests use mocked processes; device and RF validation remains required.
