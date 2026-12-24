/*
 * SDR Server waterfall: draws the I/Q the server is streaming, across the whole received bandwidth.
 *
 * The backend sends short snapshots of raw unsigned 8-bit interleaved I/Q (GET /api/rtltcp/iq), each
 * tagged with the centre frequency and sample rate it was taken at; the FFT runs here. Each row averages
 * the 1024-point FFTs (Hann window) of one snapshot. When the tuning changes, the frequency axis is
 * relabelled and a marker line with the new centre is drawn across the waterfall.
 */
(function () {
    'use strict';

    const N = 1024;
    const ROW_HEIGHT = 2;
    const HEIGHT = 320;
    const RANGE_DB = 45;

    // -- FFT (iterative radix-2, in place) -------------------------------------------------
    const LOG2N = Math.log2(N);
    const REV = new Uint32Array(N);
    for (let i = 0; i < N; i++) {
        let r = 0;
        for (let b = 0; b < LOG2N; b++) r |= ((i >> b) & 1) << (LOG2N - 1 - b);
        REV[i] = r;
    }
    const COS = new Float64Array(N / 2);
    const SIN = new Float64Array(N / 2);
    for (let i = 0; i < N / 2; i++) {
        COS[i] = Math.cos(-2 * Math.PI * i / N);
        SIN[i] = Math.sin(-2 * Math.PI * i / N);
    }
    const WINDOW = new Float64Array(N);
    for (let i = 0; i < N; i++) WINDOW[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1));

    function fft(re, im) {
        for (let i = 0; i < N; i++) {
            const j = REV[i];
            if (j > i) {
                let t = re[i]; re[i] = re[j]; re[j] = t;
                t = im[i]; im[i] = im[j]; im[j] = t;
            }
        }
        for (let size = 2; size <= N; size <<= 1) {
            const half = size >> 1;
            const step = N / size;
            for (let start = 0; start < N; start += size) {
                for (let k = 0; k < half; k++) {
                    const tw = k * step;
                    const a = start + k;
                    const b = a + half;
                    const tr = re[b] * COS[tw] - im[b] * SIN[tw];
                    const ti = re[b] * SIN[tw] + im[b] * COS[tw];
                    re[b] = re[a] - tr; im[b] = im[a] - ti;
                    re[a] += tr; im[a] += ti;
                }
            }
        }
    }

    // Power spectrum in dB, DC in the middle (lowest frequency on the left).
    function spectrum(bytes) {
        const blocks = Math.floor(bytes.length / (2 * N));
        const power = new Float64Array(N);
        const re = new Float64Array(N);
        const im = new Float64Array(N);
        for (let blk = 0; blk < blocks; blk++) {
            const off = blk * 2 * N;
            for (let i = 0; i < N; i++) {
                re[i] = ((bytes[off + 2 * i] - 127.4) / 128) * WINDOW[i];
                im[i] = ((bytes[off + 2 * i + 1] - 127.4) / 128) * WINDOW[i];
            }
            fft(re, im);
            for (let i = 0; i < N; i++) power[i] += re[i] * re[i] + im[i] * im[i];
        }
        const out = new Float32Array(N);
        for (let i = 0; i < N; i++) {
            const src = (i + N / 2) % N;
            out[i] = 10 * Math.log10(power[src] / Math.max(1, blocks) + 1e-12);
        }
        return out;
    }

    // -- colours ---------------------------------------------------------------------------
    const STOPS = [[0, 0, 0, 0], [0.15, 0, 0, 90], [0.35, 0, 90, 200], [0.55, 0, 200, 160],
                   [0.75, 240, 220, 0], [0.9, 255, 120, 0], [1, 255, 255, 255]];
    const LUT = new Uint8Array(256 * 3);
    for (let i = 0; i < 256; i++) {
        const x = i / 255;
        let k = 0;
        while (k < STOPS.length - 2 && x > STOPS[k + 1][0]) k++;
        const [x0, r0, g0, b0] = STOPS[k];
        const [x1, r1, g1, b1] = STOPS[k + 1];
        const f = (x - x0) / (x1 - x0 || 1);
        LUT[3 * i] = r0 + (r1 - r0) * f;
        LUT[3 * i + 1] = g0 + (g1 - g0) * f;
        LUT[3 * i + 2] = b0 + (b1 - b0) * f;
    }

    function fmtMHz(hz, digits = 3) {
        return (hz / 1e6).toFixed(digits);
    }

    function fmtRate(sps) {
        return sps >= 1e6 ? `${(sps / 1e6).toFixed(3)} MS/s` : `${(sps / 1e3).toFixed(0)} kS/s`;
    }

    class RtlTcpWaterfall {
        constructor(container) {
            container.innerHTML = `
                <div data-wf-info style="margin-bottom:4px"></div>
                <canvas data-wf-canvas width="${N}" height="${HEIGHT}"
                        style="width:100%; height:${HEIGHT}px; display:block; background:#000; image-rendering:pixelated"></canvas>
                <div data-wf-axis style="position:relative; height:1.4em; font-size:0.8em; margin-top:2px"></div>`;
            this._canvas = container.querySelector('[data-wf-canvas]');
            this._ctx = this._canvas.getContext('2d');
            this._axis = container.querySelector('[data-wf-axis]');
            this._info = container.querySelector('[data-wf-info]');
            this._center = null;
            this._rate = null;
            this._floor = null;
            this._row = this._ctx.createImageData(N, ROW_HEIGHT);
            this._info.textContent = 'Waiting for data...';
        }

        clear(message) {
            this._ctx.fillStyle = '#000';
            this._ctx.fillRect(0, 0, N, HEIGHT);
            this._center = this._rate = this._floor = null;
            this._axis.innerHTML = '';
            this._info.textContent = message || '';
        }

        feed(rows) {
            for (const row of rows) {
                const bin = atob(row.iq);
                const bytes = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
                if (row.center_hz !== this._center || row.sample_rate !== this._rate) {
                    const first = this._center === null;
                    this._center = row.center_hz;
                    this._rate = row.sample_rate;
                    this._labelAxis();
                    if (!first) this._marker(`retuned: ${fmtMHz(this._center)} MHz, ${fmtRate(this._rate)}`);
                }
                this._draw(spectrum(bytes));
            }
        }

        _labelAxis() {
            const lo = this._center - this._rate / 2;
            const digits = this._rate < 600000 ? 4 : 3;
            const ticks = 5;
            let html = '';
            for (let t = 0; t < ticks; t++) {
                const frac = t / (ticks - 1);
                const align = t === 0 ? 'left:0' : t === ticks - 1 ? 'right:0' : `left:${frac * 100}%; transform:translateX(-50%)`;
                html += `<span style="position:absolute; ${align}">${fmtMHz(lo + frac * this._rate, digits)}</span>`;
            }
            this._axis.innerHTML = html;
            this._info.textContent = `Centre ${fmtMHz(this._center)} MHz -- ${fmtRate(this._rate)} ` +
                `(${(this._rate / 1e6).toFixed(3)} MHz wide, ${(this._rate / N / 1e3).toFixed(2)} kHz per bin)`;
        }

        _scroll(px) {
            this._ctx.drawImage(this._canvas, 0, 0, N, HEIGHT - px, 0, px, N, HEIGHT - px);
        }

        _marker(text) {
            this._scroll(14);
            this._ctx.fillStyle = '#000';
            this._ctx.fillRect(0, 0, N, 14);
            this._ctx.fillStyle = '#fff';
            this._ctx.fillRect(0, 12, N, 1);
            this._ctx.font = '11px sans-serif';
            this._ctx.fillText(text, 4, 10);
        }

        _draw(db) {
            // Floor: a low percentile of this row, smoothed, so the colours follow gain changes.
            const sorted = Array.from(db).sort((a, b) => a - b);
            const low = sorted[Math.floor(N * 0.2)];
            this._floor = this._floor === null ? low : this._floor * 0.9 + low * 0.1;
            const base = this._floor - 3;
            const data = this._row.data;
            for (let i = 0; i < N; i++) {
                let v = Math.round(((db[i] - base) / RANGE_DB) * 255);
                v = v < 0 ? 0 : v > 255 ? 255 : v;
                for (let y = 0; y < ROW_HEIGHT; y++) {
                    const o = 4 * (y * N + i);
                    data[o] = LUT[3 * v]; data[o + 1] = LUT[3 * v + 1]; data[o + 2] = LUT[3 * v + 2]; data[o + 3] = 255;
                }
            }
            this._scroll(ROW_HEIGHT);
            this._ctx.putImageData(this._row, 0, 0);
        }
    }

    window.RtlTcpWaterfall = RtlTcpWaterfall;
    window.RtlTcpWaterfall.spectrum = spectrum;   // exposed for tests
})();
