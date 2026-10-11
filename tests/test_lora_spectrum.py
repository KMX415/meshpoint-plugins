import importlib
import importlib.util
from pathlib import Path
import sys
import unittest

BACKEND = Path(__file__).resolve().parents[1] / "apps/lora-spectrum/backend"


def load_backend():
    """Load the plugin backend as a package the way Meshpoint's loader does."""
    name = "lora_spectrum_under_test"
    if name in sys.modules:
        return name
    spec = importlib.util.spec_from_file_location(
        name, BACKEND / "__init__.py", submodule_search_locations=[str(BACKEND)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return name


PKG = load_backend()
bands = importlib.import_module(PKG + ".bands")
history = importlib.import_module(PKG + ".history")
settings = importlib.import_module(PKG + ".settings")
sweep = importlib.import_module(PKG + ".sweep")

NOISE = -60.0


def line(lo, hi, step, powers):
    return "2026-10-02, 08:30:00, %d, %d, %.2f, 20, %s" % (lo, hi, step, ", ".join("%.2f" % p for p in powers))


class ParseTests(unittest.TestCase):
    def test_parses_a_hop(self):
        hop = sweep.parse_rtl_power_line(line(902_000_000, 902_100_000, 25_000, [-50, -51, -52, -53]))
        self.assertEqual((hop.lo_hz, hop.hi_hz, hop.step_hz), (902_000_000, 902_100_000, 25_000))
        self.assertEqual(hop.powers, (-50.0, -51.0, -52.0, -53.0))

    def test_rejects_garbage(self):
        for text in ("", "rtl_power starting", "a, b, x, y, z, 1, -5", "d, t, 5, 4, 1, 1, -5", "d, t, 1, 5, 0, 1, -5"):
            self.assertIsNone(sweep.parse_rtl_power_line(text))

    def test_nan_power_becomes_floor(self):
        hop = sweep.parse_rtl_power_line("d, t, 1000, 3000, 1000, 2, nan, -40")
        self.assertEqual(hop.powers, (sweep.FLOOR_DB, -40.0))


class AssemblerTests(unittest.TestCase):
    def make(self):
        return sweep.SweepAssembler(902_000_000, 902_400_000, 100_000)  # 4 bins

    def hop(self, lo, powers):
        return sweep.Hop(lo, lo + 100_000 * len(powers), 100_000, tuple(powers))

    def test_two_hops_make_one_row(self):
        asm = self.make()
        self.assertIsNone(asm.add(self.hop(902_000_000, [-50, -51])))
        self.assertIsNone(asm.add(self.hop(902_200_000, [-52, -53])))
        row = asm.add(self.hop(902_000_000, [-1, -1]))  # next sweep starts
        self.assertEqual(row, [-50, -51, -52, -53])

    def test_overlapping_hops_keep_the_max(self):
        asm = self.make()
        asm.add(self.hop(902_000_000, [-50, -51, -52]))
        asm.add(self.hop(902_200_000, [-40, -53]))
        row = asm.add(self.hop(902_000_000, [-1]))
        self.assertEqual(row, [-50, -51, -40, -53])

    def test_partial_sweep_is_dropped(self):
        asm = self.make()
        asm.add(self.hop(902_000_000, [-50]))
        self.assertIsNone(asm.add(self.hop(902_000_000, [-50])))

    def test_single_hop_band_yields_a_row_each_time(self):
        asm = self.make()
        hop = self.hop(902_000_000, [-50, -51, -52, -53])
        self.assertIsNone(asm.add(hop))
        self.assertEqual(asm.add(hop), [-50, -51, -52, -53])


class DetectorTests(unittest.TestCase):
    N = 40
    BIN = 25_000.0
    LO = 902_000_000.0

    def detector(self, **kw):
        return sweep.BurstDetector(self.N, self.BIN, self.LO, **kw)

    def quiet(self):
        return [NOISE] * self.N

    def burst(self, first, last, level=-35.0):
        row = self.quiet()
        for i in range(first, last + 1):
            row[i] = level
        return row

    def test_first_sweep_only_calibrates(self):
        det = self.detector()
        emissions, floor = det.process(self.burst(10, 20))
        self.assertEqual(emissions, [])
        self.assertEqual(floor, NOISE)

    def test_burst_is_reported_with_center_and_width(self):
        det = self.detector()
        det.process(self.quiet())
        emissions, _ = det.process(self.burst(10, 19))  # 10 bins = 250 kHz
        self.assertEqual(len(emissions), 1)
        em = emissions[0]
        self.assertAlmostEqual(em.center_hz, self.LO + 15 * self.BIN)
        self.assertEqual(em.width_hz, 10 * self.BIN)
        self.assertTrue(em.new)
        self.assertAlmostEqual(em.snr_db, 25.0)

    def test_continuing_burst_is_not_new(self):
        det = self.detector()
        det.process(self.quiet())
        det.process(self.burst(10, 19))
        emissions, _ = det.process(self.burst(11, 20))
        self.assertEqual(len(emissions), 1)
        self.assertFalse(emissions[0].new)

    def test_narrow_spike_is_ignored(self):
        det = self.detector()
        det.process(self.quiet())
        emissions, _ = det.process(self.burst(5, 5))  # 25 kHz < 50 kHz minimum
        self.assertEqual(emissions, [])

    def test_one_bin_gap_does_not_split_a_burst(self):
        det = self.detector()
        det.process(self.quiet())
        row = self.burst(10, 19)
        row[14] = NOISE
        emissions, _ = det.process(row)
        self.assertEqual(len(emissions), 1)

    def test_bursts_do_not_raise_the_baseline(self):
        det = self.detector()
        det.process(self.quiet())
        for _ in range(10):
            emissions, _ = det.process(self.burst(10, 19))
            self.assertEqual(len(emissions), 1)

    def test_steady_carrier_is_absorbed_after_persist_limit(self):
        det = self.detector(persist_sweeps=5)
        det.process(self.quiet())
        counts = [len(det.process(self.burst(10, 19))[0]) for _ in range(12)]
        self.assertEqual(counts[0], 1)
        self.assertEqual(counts[-1], 0)

    def test_wrong_row_length_is_rejected(self):
        with self.assertRaises(ValueError):
            self.detector().process([NOISE] * (self.N - 1))


class DownsampleTests(unittest.TestCase):
    def test_short_rows_pass_through_as_ints(self):
        self.assertEqual(sweep.downsample_max([-50.4, -49.6], 8), [-50, -50])

    def test_max_pooling_keeps_narrow_peaks(self):
        row = [-60.0] * 100
        row[37] = -20.0
        out = sweep.downsample_max(row, 10)
        self.assertEqual(len(out), 10)
        self.assertEqual(out[3], -20)
        self.assertEqual(max(out), -20)


class HistoryTests(unittest.TestCase):
    def test_same_bucket_accumulates(self):
        h = history.ChannelHistory()
        h.record("US", 906_875_000, 250_000, -40, 100.0)
        h.record("US", 906_880_000, 125_000, -35, 200.0)
        (entry,) = h.as_list()
        self.assertEqual(entry["count"], 2)
        self.assertEqual(entry["first_seen"], 100.0)
        self.assertEqual(entry["last_seen"], 200.0)
        self.assertEqual(entry["max_peak_db"], -35)
        self.assertEqual(entry["max_width_hz"], 250_000)
        self.assertEqual(entry["protocol"], "unknown")

    def test_regions_are_kept_apart(self):
        h = history.ChannelHistory()
        h.record("US", 915_000_000, 125_000, -40, 1.0)
        h.record("ANZ", 915_000_000, 125_000, -40, 2.0)
        self.assertEqual(len(h.as_list()), 2)

    def test_round_trip(self):
        h = history.ChannelHistory()
        h.record("US", 906_875_000, 250_000, -40, 100.0)
        other = history.ChannelHistory()
        other.loads(h.dumps())
        self.assertEqual(other.as_list(), h.as_list())

    def test_malformed_input_is_ignored(self):
        h = history.ChannelHistory()
        for text in ("", "not json", "[]", '{"version": 2, "entries": []}', '{"version": 1, "entries": [{"x": 1}, 5]}'):
            h.loads(text)
            self.assertEqual(h.as_list(), [])

    def test_oldest_entry_is_evicted_at_the_cap(self):
        h = history.ChannelHistory(max_entries=2)
        h.record("US", 903_000_000, 125_000, -40, 1.0)
        h.record("US", 904_000_000, 125_000, -40, 2.0)
        h.record("US", 905_000_000, 125_000, -40, 3.0)
        self.assertEqual(sorted(e["freq_hz"] for e in h.as_list()), [904_000_000, 905_000_000])


class SettingsTests(unittest.TestCase):
    def test_defaults_are_valid(self):
        self.assertEqual(settings.build_settings(settings.SpectrumSettings(), {}).region, "US")

    def test_overrides_apply_and_none_is_skipped(self):
        out = settings.build_settings(settings.SpectrumSettings(), {"region": "EU_868", "gain_db": None, "threshold_db": 8})
        self.assertEqual((out.region, out.gain_db, out.threshold_db), ("EU_868", 0.0, 8.0))

    def test_rejects_bad_values(self):
        base = settings.SpectrumSettings()
        for bad in ({"region": "MOON"}, {"interval_s": 0.1}, {"gain_db": 99}, {"bin_khz": True}, {"threshold_db": float("nan")}):
            with self.assertRaises(ValueError):
                settings.build_settings(base, bad)

    def test_ppm_defaults_to_none_and_is_rounded_to_a_whole_number(self):
        base = settings.SpectrumSettings()
        self.assertEqual(settings.build_settings(base, {}).ppm, 0)
        out = settings.build_settings(base, {"ppm": 16.6})
        self.assertEqual(out.ppm, 17)
        self.assertIsInstance(out.ppm, int)
        self.assertEqual(settings.build_settings(base, {"ppm": -5}).ppm, -5)

    def test_ppm_out_of_range_is_rejected(self):
        for bad in (101, -101, True, "x", float("nan")):
            with self.assertRaises(ValueError):
                settings.build_settings(settings.SpectrumSettings(), {"ppm": bad})

    def test_region_table_matches_core_keys(self):
        self.assertEqual(set(bands.REGION_BANDS), {"US", "EU_868", "ANZ", "IN", "KR", "SG_923"})
        for key, band in bands.REGION_BANDS.items():
            self.assertLess(band["lo_hz"], band["hi_hz"], key)
            # The RTL-SDR tuner covers 24-1766 MHz.
            self.assertTrue(24_000_000 <= band["lo_hz"] and band["hi_hz"] <= 1_766_000_000, key)


if __name__ == "__main__":
    unittest.main()
