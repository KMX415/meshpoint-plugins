# rtltcp

Experimental Meshpoint receiver plugin. Runs `rtl_tcp`, the I/Q server from the rtl-sdr package, so SDR
software on another computer (SDR++, GQRX, SDR#, GNU Radio) can use this device's RTL-SDR as if it were
plugged in locally. Install and enable the `rtlsdr` host page as well; this plugin adds an **rtl_tcp** tab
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

The plugin never passes `-T`, so it does not switch on the bias tee itself. A connected client can,
because rtl_tcp accepts that command from clients.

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
