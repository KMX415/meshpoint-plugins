import importlib
import importlib.util
from pathlib import Path
import sys
import time
import threading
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
survey = importlib.import_module(PKG + ".survey")
protocol = importlib.import_module(PKG + ".protocol")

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


class SurveySlotTests(unittest.TestCase):
    def test_us_grid_is_104_slots_of_250_khz_with_longfast_on_slot_20(self):
        first, width, count = protocol.survey_slots("US")
        self.assertEqual((first, width, count), (902_125_000.0, 250_000.0, 104))
        self.assertEqual(first + 19 * width, 906_875_000.0)
        self.assertIsNone(protocol.survey_slots("EU_868"))

    def test_bins_tally_into_the_slot_they_fall_in(self):
        # four 125 kHz bins from 902.0 MHz; slots of 250 kHz centred 902.125 and 902.375
        acc = survey.SurveyAccumulator(902_000_000, 125_000.0, 4, 10.0, slots=(902_125_000.0, 250_000.0, 2))
        row = [NOISE, NOISE, NOISE + 20, NOISE]
        acc.add_row(row, 1.0)
        acc.add_row(row, 2.0)
        ch = acc.channels()
        self.assertEqual([(c["slot"], c["freq_hz"], c["active_sweeps"]) for c in ch],
                         [(1, 902_125_000, 0), (2, 902_375_000, 2)])
        acc.add_burst(902_300_000)
        self.assertEqual([c["bursts"] for c in acc.channels()], [0, 1])

    def test_bins_outside_every_slot_are_ignored(self):
        acc = survey.SurveyAccumulator(902_000_000, 125_000.0, 4, 10.0, slots=(902_375_000.0, 250_000.0, 1))
        acc.add_row([NOISE + 30, NOISE, NOISE, NOISE + 30], 1.0)
        self.assertEqual(len(acc.channels()), 1)
        self.assertEqual(acc.add_burst(901_000_000), None)


class SurveyFloorAndGroupTests(unittest.TestCase):
    def grid(self, **kw):
        return survey.SurveyAccumulator(902_000_000, 100_000.0, 8, 10.0, **kw)

    def test_a_steady_carrier_is_the_floor_not_activity(self):
        acc = self.grid()
        for k in range(20):
            row = [NOISE] * 8
            row[1] = NOISE + 30                      # present in every sweep
            row[5] = NOISE + 30 if k in (3, 4, 5) else NOISE
            acc.add_row(row, 10.0 * k)
        by = {c["freq_hz"]: c["active_sweeps"] for c in acc.channels()}
        self.assertEqual(by[902_150_000], 0)
        self.assertEqual(by[902_550_000], 3)

    def test_floor_blocks_roll_over_and_combine(self):
        acc = self.grid()
        for k in range(24):
            row = [NOISE] * 8
            row[2] = NOISE + 30 if k % 12 == 5 else NOISE
            acc.add_row(row, k * 600.0)              # 4 hours of 10-minute spacing -> 4 blocks
        acc.settle()
        self.assertEqual(acc._done["n"], 18)         # three closed blocks of 6 sweeps
        ch = acc.channels()
        self.assertEqual(ch[2]["active_sweeps"], 2)
        self.assertAlmostEqual(ch[2]["duty"], 2 / 24, places=4)

    def test_open_block_is_rescored_as_it_grows(self):
        acc = self.grid()
        for k in range(12):
            acc.add_row([NOISE] * 8, k)
        self.assertEqual(acc.channels()[0]["active_sweeps"], 0)
        row = [NOISE] * 8
        row[0] = NOISE + 30
        acc.add_row(row, 12.0)
        self.assertEqual(acc.channels()[0]["active_sweeps"], 1)

    def test_closed_blocks_are_scored_off_the_calling_thread(self):
        acc = self.grid()
        seen = []
        real = acc._score_block

        def spy(seq, rows):
            seen.append(threading.get_ident())
            real(seq, rows)

        acc._score_block = spy
        for k in range(30):
            acc.add_row([NOISE] * 8, k * 150.0)       # 24 sweeps per hour -> one closed block
        acc.settle()
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], threading.get_ident())
        acc.finish()
        self.assertEqual(len(seen), 2)

    def test_live_tally_stands_in_until_the_exact_score_lands(self):
        acc = self.grid()
        gate = threading.Event()
        real = acc._score_block

        def slow(seq, rows):
            gate.wait(5)
            real(seq, rows)

        acc._score_block = slow
        for k in range(30):
            row = [NOISE] * 8
            row[3] = NOISE + 30 if k == 15 else NOISE
            acc.add_row(row, k * 150.0)
        self.assertEqual(acc._done["n"], 0)                       # still being scored
        self.assertEqual(acc.channels()[3]["active_sweeps"], 1)   # the live tally covers it
        gate.set()
        acc.settle()
        self.assertEqual(acc._done["n"], 24)
        self.assertEqual(acc.channels()[3]["active_sweeps"], 1)

    def test_a_failed_block_keeps_its_live_tally(self):
        acc = self.grid()

        def boom(seq, rows):
            raise RuntimeError("boom")

        acc._score_block = boom
        for k in range(30):
            row = [NOISE] * 8
            row[3] = NOISE + 30 if k == 15 else NOISE
            acc.add_row(row, k * 150.0)
        with self.assertLogs(survey.logger.name, "ERROR"):
            ch = acc.channels(exact=True)
        self.assertEqual(ch[3]["active_sweeps"], 1)

    def test_finish_is_idempotent_and_exact_matches_live_here(self):
        acc = self.grid()
        for k in range(20):
            row = [NOISE] * 8
            row[6] = NOISE + 30 if k in (4, 11) else NOISE
            acc.add_row(row, float(k))
        live = [c["active_sweeps"] for c in acc.channels()]
        exact = [c["active_sweeps"] for c in acc.channels(exact=True)]
        acc.finish()
        self.assertEqual(live, exact)
        self.assertEqual(exact[6], 2)

    def test_groups_count_any_channel_and_name_the_busiest(self):
        groups = [("pair", [(902_050_000.0, 100_000.0), (902_450_000.0, 100_000.0)]),
                  ("off band", [(950_000_000.0, 125_000.0)])]
        acc = self.grid(groups=groups)
        for k in range(20):
            row = [NOISE] * 8
            if k in (2, 3):
                row[4] = NOISE + 30
            if k == 9:
                row[0] = NOISE + 30
            acc.add_row(row, float(k))
        out = acc.groups()
        self.assertEqual([g["name"] for g in out], ["pair"])      # the off-band group has no bins
        self.assertEqual(out[0]["occupancy_pct"], 15.0)
        self.assertEqual((out[0]["busiest_mhz"], out[0]["busiest_pct"]), (902.45, 10.0))

    def test_report_carries_groups_and_floor(self):
        acc = self.grid(groups=[("g", [(902_050_000.0, 100_000.0)])])
        for k in range(3):
            acc.add_row([NOISE] * 8, float(k))
        report = survey.build_report(
            acc, survey_id="survey-20260101T000000Z", meta=survey.build_meta(), region="US",
            band={"name": "x", "lo_hz": 902_000_000, "hi_hz": 902_800_000}, settings={}, started_at=0.0,
            ended_at=3.0, requested_s=None, reason="stopped")
        self.assertEqual((report["floor"], [g["name"] for g in report["groups"]]), ("hourly", ["g"]))

    def test_us_plan_groups(self):
        names = [n for n, _ in protocol.plan_groups("US")]
        self.assertEqual(len(names), 12)
        self.assertIn("Meshtastic LongFast default slot (906.875 MHz)", names)
        self.assertIn("MeshCore US/Canada narrow preset (910.525 MHz)", names)
        self.assertEqual(protocol.plan_groups("US")[0][1][0], (902_300_000.0, 125_000.0))
        self.assertFalse(any(n.startswith("LoRaWAN") for n, _ in protocol.plan_groups("ANZ")))


class SurveyTests(unittest.TestCase):
    def acc(self, n_bins=8, bin_hz=50_000.0, threshold=10.0):
        # 8 bins of 50 kHz from 902.0 MHz, 100 kHz buckets -> 4 buckets
        return survey.SurveyAccumulator(902_000_000, bin_hz, n_bins, threshold)

    def test_duty_counts_sweeps_with_energy_over_the_floor(self):
        acc = self.acc()
        quiet = [NOISE] * 8
        busy = [NOISE] * 8
        busy[2] = busy[3] = NOISE + 20        # bucket 1
        for k, row in enumerate([quiet, busy, busy, quiet]):
            acc.add_row(row, 100.0 + k)
        ch = acc.channels()
        self.assertEqual(len(ch), 4)
        self.assertEqual(ch[1]["active_sweeps"], 2)
        self.assertEqual(ch[1]["duty"], 0.5)
        self.assertEqual(ch[1]["freq_hz"], 902_150_000)
        self.assertEqual(ch[1]["max_db"], NOISE + 20)
        self.assertEqual(ch[0]["active_sweeps"], 0)
        self.assertEqual((acc.first_at, acc.last_at), (100.0, 103.0))

    def test_below_threshold_is_not_active(self):
        acc = self.acc(threshold=10.0)
        row = [NOISE] * 8
        row[0] = NOISE + 9
        acc.add_row(row, 1.0)
        self.assertEqual(acc.channels()[0]["active_sweeps"], 0)

    def test_bursts_land_in_their_bucket_and_out_of_band_is_ignored(self):
        acc = self.acc()
        acc.add_row([NOISE] * 8, 1.0)
        acc.add_burst(902_310_000)
        acc.add_burst(902_320_000)
        acc.add_burst(950_000_000)
        acc.add_burst(901_000_000)
        self.assertEqual([c["bursts"] for c in acc.channels()], [0, 0, 0, 2])

    def test_wrong_row_length_is_rejected(self):
        with self.assertRaises(ValueError):
            self.acc().add_row([NOISE] * 7, 1.0)

    def test_no_sweeps_means_no_channels(self):
        acc = self.acc()
        self.assertEqual(acc.channels(), [])
        self.assertIsNone(acc.noise_floor()["median_db"])

    def test_meta_is_trimmed_capped_and_stripped_of_control_characters(self):
        meta = survey.build_meta(label="  roof\x00 mast ", notes="x" * 5000, location=None, antenna=7)
        self.assertEqual(meta.label, "roof mast")
        self.assertEqual(len(meta.notes), 1000)
        self.assertEqual((meta.location, meta.antenna), ("", ""))

    def test_duration_validation(self):
        self.assertIsNone(survey.validate_duration(None))
        self.assertEqual(survey.validate_duration(30), 30.0)
        for bad in (0, 0.5, survey.MAX_SURVEY_MINUTES + 1, True, "5", float("nan")):
            with self.assertRaises(ValueError):
                survey.validate_duration(bad)

    def test_id_format_guards_against_path_tricks(self):
        self.assertTrue(survey.is_valid_id(survey.make_id(1_700_000_000)))
        for bad in ("../x", "survey-1", "survey-20261010T000000Z/../a", "", None, "survey-20261010T000000Z.json"):
            self.assertFalse(survey.is_valid_id(bad))

    def test_one_stray_sweep_does_not_make_a_channel_occupied(self):
        acc = survey.SurveyAccumulator(902_000_000, 50_000.0, 8, 10.0)
        for k in range(200):
            row = [NOISE] * 8
            if k == 7:
                row[0] = NOISE + 20           # a single noisy sweep in bucket 0
            if k % 2 == 0:
                row[4] = NOISE + 20           # bucket 2 is busy half the time
            acc.add_row(row, float(k))
        ch = acc.channels()
        self.assertEqual([c["occupied"] for c in ch], [False, False, True, False])
        self.assertEqual(ch[0]["active_sweeps"], 1)
        report = survey.build_report(
            acc, survey_id=survey.make_id(1_700_000_000), meta=survey.build_meta(), region="US",
            band={"name": "US 915", "lo_hz": 902_000_000, "hi_hz": 902_400_000}, settings={}, started_at=0.0,
            ended_at=10.0, requested_s=None, reason="stopped")
        self.assertEqual((report["active_buckets"], report["occupied_buckets"]), (2, 1))
        self.assertGreaterEqual(report["occupied_cutoff"], survey.MIN_OCCUPIED_DUTY)

    def test_cutoff_rises_with_the_surveys_own_noise_level(self):
        self.assertEqual(survey.occupied_cutoff([]), survey.MIN_OCCUPIED_DUTY)
        self.assertEqual(survey.occupied_cutoff([0.0, 0.001, 0.002]), survey.MIN_OCCUPIED_DUTY)
        self.assertAlmostEqual(survey.occupied_cutoff([0.05, 0.05, 0.05]), 0.15)

    def report(self, ts=1_700_000_000, sweeps=3):
        acc = self.acc()
        for k in range(sweeps):
            row = [NOISE] * 8
            row[4] = NOISE + 25
            acc.add_row(row, ts + k)
        acc.add_burst(902_210_000)
        return survey.build_report(
            acc, survey_id=survey.make_id(ts), meta=survey.build_meta(label="site A"), region="US",
            band={"name": "US 915", "lo_hz": 902_000_000, "hi_hz": 902_400_000}, settings={"region": "US"},
            started_at=ts, ended_at=ts + 90, requested_s=120.0, reason="stopped")

    def test_report_contents_and_csv(self):
        report = self.report()
        self.assertEqual((report["sweeps"], report["duration_s"], report["occupied_buckets"]), (3, 90.0, 1))
        self.assertEqual(report["stopped_reason"], "stopped")
        lines = survey.report_csv(report).splitlines()
        self.assertEqual(lines[0], "slot,freq_mhz,duty_pct,active_sweeps,bursts,mean_peak_db,max_db,occupied,protocol,confidence")
        self.assertEqual(lines[3].split(",")[:5], ["", "902.2500", "100.00", "3", "1"])

    def test_store_round_trip_list_delete_and_cap(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = survey.SurveyStore(Path(tmp) / "surveys", max_saved=2)
            for k in range(3):
                store.save(self.report(ts=1_700_000_000 + k * 100))
            listed = store.list()
            self.assertEqual(len(listed), 2)
            self.assertGreater(listed[0]["started_at"], listed[1]["started_at"])
            newest = listed[0]["id"]
            self.assertEqual(store.load(newest)["meta"]["label"], "site A")
            self.assertIsNone(store.load("../etc/passwd"))
            self.assertTrue(store.delete(newest))
            self.assertFalse(store.delete(newest))
            (Path(tmp) / "surveys" / (newest + ".json")).write_text("{not json")
            self.assertIsNone(store.load(newest))


class ProtocolTests(unittest.TestCase):
    def test_default_slots_match_the_firmware(self):
        # LongFast on US is the well-known 906.875 MHz (slot 20 of 104); verified against the firmware hash.
        slots = {name: (centre, slot) for name, centre, _bw, slot in protocol.meshtastic_default_slots("US")}
        self.assertEqual(slots["LongFast"], (906_875_000.0, 20))
        self.assertEqual(protocol.djb2("LongFast") % 104, 19)

    def test_default_slot_is_likely_meshtastic_and_names_the_slot(self):
        r = protocol.classify("US", 906_878_000)
        self.assertEqual((r["label"], r["confidence"]), ("meshtastic", "likely"))
        self.assertIn("LongFast", r["evidence"][0])

    def test_grid_only_match_is_a_guess_and_states_the_chance(self):
        r = protocol.classify("US", 904_066_000)          # on the Meshtastic 125 kHz grid only, not a default slot
        self.assertEqual(r["confidence"], "guess")
        self.assertTrue(any("random frequencies" in e for e in r["evidence"]))

    def test_lorawan_uplink_grid_in_us(self):
        r = protocol.classify("US", 903_900_000)          # US915 channel 8; 25 kHz from any Meshtastic slot
        self.assertEqual((r["label"], r["confidence"]), ("lorawan", "guess"))
        self.assertIn("channel 8", r["evidence"][0])
        self.assertNotEqual(protocol.classify("EU_868", 868_100_000)["label"], "lorawan")

    def test_meshcore_preset_and_unknown(self):
        r = protocol.classify("US", 910_525_000)
        self.assertEqual((r["label"], r["confidence"]), ("meshcore", "likely"))
        self.assertEqual(protocol.classify("US", 905_000_000)["label"], "unknown")

    def test_confirmed_decode_beats_everything_and_majority_wins(self):
        r = protocol.classify("US", 910_525_000, confirmed={"meshtastic": 7, "meshcore": 2}, widths_hz=[900_000] * 5)
        self.assertEqual((r["label"], r["confidence"]), ("meshtastic", "confirmed"))
        self.assertIn("also decoded", r["evidence"][1])

    def test_wideband_needs_several_wide_samples(self):
        self.assertEqual(protocol.classify("US", 906_875_000, widths_hz=[900_000] * 3)["label"], "wideband")
        self.assertEqual(protocol.classify("US", 906_875_000, widths_hz=[900_000] * 2)["label"], "meshtastic")

    def test_known_channel_labels_neighbouring_entries(self):
        known = (906_375_000.0, 250_000.0, "meshtastic", 40)
        near = protocol.classify("US", 906_250_000, known=known)
        self.assertEqual((near["label"], near["confidence"]), ("meshtastic", "likely"))
        self.assertNotEqual(protocol.classify("US", 907_000_000, known=known)["evidence"][0][:6], "inside")
        # a wideband interferer on top of the channel is still wideband
        self.assertEqual(protocol.classify("US", 906_375_000, widths_hz=[1_200_000] * 4, known=known)["label"],
                         "wideband")

    def test_legacy_entries_are_capped_at_guess(self):
        self.assertEqual(protocol.classify("US", 906_875_000, legacy=True)["confidence"], "guess")

    def test_every_supported_region_has_a_grid_or_is_handled(self):
        for region in bands.REGION_BANDS:
            protocol.classify(region, bands.REGION_BANDS[region]["lo_hz"] + 100_000)


class HistoryProtocolTests(unittest.TestCase):
    def test_mean_frequency_widths_and_confirmations(self):
        hist = history.ChannelHistory()
        for k, f in enumerate((906_870_000, 906_880_000)):
            hist.record("US", 906_875_000, 200_000, -40.0, 10.0 + k, f)
        hist.note_confirmed("US", 906_890_000, "meshtastic", 20.0)    # lands in the neighbouring bucket
        entries = hist.as_list()
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual((e["freq_sum"] / e["freq_n"], e["widths"], e["confirmed"]), (906_875_000.0, [200000, 200000], {"meshtastic": 1}))

    def test_confirmation_without_a_burst_creates_an_entry_and_widths_are_capped(self):
        hist = history.ChannelHistory()
        hist.note_confirmed("US", 910_000_000, "meshcore", 5.0)
        self.assertEqual(hist.as_list()[0]["confirmed"], {"meshcore": 1})
        for k in range(40):
            hist.record("US", 912_000_000, 100_000 + k, -50.0, float(k), 912_000_000)
        widths = [e for e in hist.as_list() if e["freq_hz"] == 912_000_000][0]["widths"]
        self.assertEqual(len(widths), history.MAX_WIDTHS)
        self.assertEqual(widths[-1], 100_039)

    def test_round_trip_keeps_protocol_fields_and_old_files_still_load(self):
        hist = history.ChannelHistory()
        hist.record("US", 906_875_000, 200_000, -40.0, 1.0, 906_875_000)
        hist.note_confirmed("US", 906_875_000, "meshtastic", 2.0)
        other = history.ChannelHistory()
        other.loads(hist.dumps())
        self.assertEqual(other.as_list(), hist.as_list())
        old = ('{"version":1,"entries":[{"region":"US","freq_hz":906875000,"count":3,"first_seen":1.0,'
               '"last_seen":2.0,"max_peak_db":-40.0,"max_width_hz":200000.0,"protocol":"unknown"}]}')
        legacy = history.ChannelHistory()
        legacy.loads(old)
        e = legacy.as_list()[0]
        self.assertEqual((e["freq_n"], e["widths"], e["confirmed"]), (0, [], {}))


class SurveyProtocolTests(unittest.TestCase):
    def test_channels_carry_a_protocol_guess_with_evidence(self):
        acc = survey.SurveyAccumulator(902_000_000, 50_000.0, 8, 10.0)    # 902.0-902.4 MHz, 100 kHz buckets
        acc.add_row([NOISE] * 8, 1.0)
        acc.add_burst(902_150_000, 902_152_000, 120_000)
        acc.note_confirmed(902_350_000, "meshcore")

        def classify(ev):
            return protocol.classify("US", ev["freq_hz"], widths_hz=ev["widths_hz"], confirmed=ev["confirmed"])
        ch = acc.channels(classify)
        self.assertEqual(ch[1]["protocol"], "unknown")
        self.assertEqual(ch[1]["confidence"], "guess")
        self.assertTrue(ch[1]["why"])
        self.assertEqual((ch[3]["protocol"], ch[3]["confidence"]), ("meshcore", "confirmed"))
        self.assertNotIn("protocol", acc.channels()[0])
        self.assertIn("occupied,protocol,confidence", survey.report_csv({"channels": [dict(ch[3], duty=0.5)]}))


class SurveyServiceTests(unittest.IsolatedAsyncioTestCase):
    """Drive SpectrumService survey mode with rtl_power faked out and the SDR registry stubbed."""

    @classmethod
    def setUpClass(cls):
        import types
        from unittest import mock
        registry = types.SimpleNamespace(
            claim=lambda owner: None, release=lambda owner: None, current_owner=lambda: None)
        src = types.ModuleType("src")
        audio = types.ModuleType("src.audio")
        audio.sdr_registry = registry
        src.audio = audio
        cls._patch = mock.patch.dict(sys.modules, {"src": src, "src.audio": audio})
        cls._patch.start()
        sys.modules.pop(PKG + ".service", None)
        cls.service_mod = importlib.import_module(PKG + ".service")

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop(PKG + ".service", None)
        cls._patch.stop()

    def make(self, tmp, region="KR", radio=None):
        from unittest import mock
        svc = self.service_mod.SpectrumService({"region": region}, region, Path(tmp) / "meshpoint.db", radio=radio)

        async def fake_start(band, bin_hz):
            svc._proc = mock.Mock(returncode=None, pid=1)
            svc._proc.wait = mock.AsyncMock()
        svc._start_retrying = fake_start
        patcher = mock.patch.object(self.service_mod.shutil, "which", return_value="/usr/bin/rtl_power")
        patcher.start()
        self.addCleanup(patcher.stop)
        killer = mock.patch.object(self.service_mod.os, "killpg")
        killer.start()
        self.addCleanup(killer.stop)
        return svc

    def feed(self, svc, sweeps, burst_at=None):
        lo, hi = 920_000_000, 923_000_000
        n = svc._assembler.n_bins
        for k in range(sweeps):
            powers = [NOISE] * n
            if burst_at is not None and k >= 2:
                for i in range(burst_at, burst_at + 4):
                    powers[i] = NOISE + 25
            svc._handle_line(line(lo, hi, (hi - lo) / n, powers))

    async def test_manual_stop_saves_a_report_with_metadata(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            await svc.begin_capture(mode="survey", label="Roof", antenna="5 dBi", ppm=3)
            self.assertEqual(svc.status()["mode"], "survey")
            self.feed(svc, 6, burst_at=40)
            live = svc.survey_status()
            self.assertEqual((live["running"], live["sweeps"], live["meta"]["label"]), (True, 5, "Roof"))    # a row completes when the next sweep starts
            await svc.end_capture()
            listed = svc.surveys()
            self.assertEqual(len(listed), 1)
            report = svc.get_survey(listed[0]["id"])
            self.assertEqual(report["stopped_reason"], "stopped")
            self.assertEqual((report["sweeps"], report["meta"]["antenna"], report["settings"]["ppm"]), (5, "5 dBi", 3))
            self.assertGreater(report["occupied_buckets"], 0)
            self.assertIn("freq_mhz", svc.survey_csv(report["id"]))
            self.assertFalse(svc.survey_status()["running"])
            self.assertTrue(svc.delete_survey(report["id"]))
            self.assertEqual(svc.surveys(), [])

    async def test_duration_ends_the_survey_by_itself(self):
        import asyncio
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            await svc.begin_capture(mode="survey", duration_min=1)
            self.assertIsNotNone(svc._survey_timer)
            svc._survey_timer.cancel()                    # swap the 60 s timer for a short one
            svc._survey_timer = asyncio.create_task(svc._survey_countdown(0.05))
            self.feed(svc, 4)
            await asyncio.sleep(0.3)
            self.assertFalse(svc.running)
            self.assertIsNone(svc._survey_timer)
            self.assertEqual(svc.get_survey(svc.surveys()[0]["id"])["stopped_reason"], "completed")

    async def test_a_decoded_packet_labels_its_channel_in_history_and_survey(self):
        import tempfile
        import types
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp, region="US", radio=(906_375_000.0, 250_000.0))
            await svc.begin_capture(mode="survey", label="rak")
            n = svc._assembler.n_bins
            lo, hi, step = 902_000_000, 928_000_000, 25_000.0
            quiet = [NOISE] * n
            burst = list(quiet)
            first = int((906_250_000 - lo) // step)
            for i in range(first, first + 10):
                burst[i] = NOISE + 30
            svc.correlator.settle_s = 1e6          # settle by hand below; rows reach the service one line late
            for _ in range(6):
                svc._handle_line(line(lo, hi, step, quiet))
            meta = types.SimpleNamespace(frequency_mhz=906.375, bandwidth_khz=250.0, rssi=-80.0, snr=8.0,
                                         spreading_factor=9, frequency_offset_hz=None)
            svc._on_packet(types.SimpleNamespace(signal=meta, protocol=types.SimpleNamespace(value="meshtastic")))
            for _ in range(3):
                svc._handle_line(line(lo, hi, step, burst))
            svc.correlator.settle_s = 0.0
            svc._correlate(time.time(), [])
            confirmed = [e for e in svc.history_list() if e["confirmed"]]
            self.assertEqual(len(confirmed), 1)
            self.assertEqual((confirmed[0]["protocol"], confirmed[0]["confidence"]), ("meshtastic", "confirmed"))
            self.assertNotIn("freq_sum", confirmed[0])
            # neighbouring entries from the same transmission are labelled from the concentrator's channel
            others = [e for e in svc.history_list() if not e["confirmed"] and abs(e["freq_hz"] - 906_375_000) <= 125_000]
            self.assertTrue(all(e["protocol"] == "meshtastic" for e in others))
            live = svc.survey_status()
            labelled = [c for c in live["channels"] if c.get("confidence") == "confirmed"]
            self.assertEqual([c["protocol"] for c in labelled], ["meshtastic"])
            await svc.end_capture()
            report = svc.get_survey(svc.surveys()[0]["id"])
            self.assertEqual(sum(1 for c in report["channels"] if c["protocol"] == "meshtastic"
                                 and c["confidence"] == "confirmed"), 1)
            self.assertIn("meshtastic,confirmed", svc.survey_csv(report["id"]))

    async def test_stop_before_any_sweep_saves_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            await svc.begin_capture(mode="survey")
            await svc.end_capture()
            self.assertEqual(svc.surveys(), [])

    async def test_bad_duration_is_rejected_and_other_modes_make_no_survey(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            with self.assertRaises(ValueError):
                await svc.begin_capture(mode="survey", duration_min=0)
            self.assertFalse(svc.running)
            await svc.begin_capture(mode="sweep", duration_min=5)
            self.feed(svc, 3)
            await svc.end_capture()
            self.assertEqual(svc.surveys(), [])


@unittest.skipUnless(sys.platform.startswith("linux"), "uses process groups")
class CancelledStartTests(unittest.IsolatedAsyncioTestCase):
    """A start cancelled part-way ends the process and frees the dongle. Runs a fake rtl_power."""

    @classmethod
    def setUpClass(cls):
        sys.modules.pop(PKG + ".service", None)          # bind the real SDR registry, not another test's stub
        cls.service_mod = importlib.import_module(PKG + ".service")
        cls.registry = cls.service_mod.sdr_registry

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop(PKG + ".service", None)

    def setUp(self):
        import os
        import tempfile
        from unittest import mock
        self.registry._owner = None
        self.addCleanup(setattr, self.registry, "_owner", None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exe = Path(tmp.name) / "rtl_power"
        patcher = mock.patch.dict(os.environ, {"PATH": tmp.name + os.pathsep + os.environ.get("PATH", "")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.svc = self.service_mod.SpectrumService({"region": "KR"}, "KR")

    def fake_rtl_power(self, script):
        self.exe.write_text("#!/bin/sh\n" + script)
        self.exe.chmod(0o755)

    async def until(self, check):
        import asyncio
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out")

    async def assert_all_released(self, start, proc):
        import asyncio
        with self.assertRaises(asyncio.CancelledError):
            await start
        if proc is not None:
            self.assertIsNotNone(proc.returncode, "rtl_power is still running")
        self.assertFalse(self.svc.running)
        self.assertEqual(self.svc._tasks, [])
        self.assertEqual(asyncio.all_tasks() - {asyncio.current_task()}, set())
        self.assertFalse(self.svc.survey_status()["running"])
        self.registry.claim("rtl433")                    # another receiver can have the dongle now
        self.assertEqual(self.registry.current_owner(), "rtl433")

    async def last_error_after(self, *lines):
        import asyncio
        import types
        self.svc._last_error = ""
        reader = asyncio.StreamReader()
        reader.feed_data("".join(line + "\n" for line in lines).encode())
        reader.feed_eof()
        await self.svc._read_stderr(types.SimpleNamespace(stderr=reader))
        return self.svc.status()["last_error"]

    async def test_applied_ppm_correction_is_not_an_error(self):
        self.assertEqual(await self.last_error_after("Tuner error set to -17 ppm."), "")
        self.assertEqual(await self.last_error_after("Tuner error set to 5 ppm."), "")

    async def test_real_failures_are_still_reported(self):
        for line in ("WARNING: Failed to set ppm error.", "usb_claim_interface error -6"):
            self.assertEqual(await self.last_error_after(line, "Tuner error set to -17 ppm."), line)

    async def test_cancel_during_the_readiness_wait(self):
        import asyncio
        self.fake_rtl_power("exec sleep 60\n")
        start = asyncio.create_task(self.svc.begin_capture(mode="survey", duration_min=5))
        await self.until(lambda: self.svc._proc is not None)
        proc = self.svc._proc
        self.assertEqual(self.registry.current_owner(), "lora-spectrum")
        start.cancel()
        await self.assert_all_released(start, proc)

    async def test_a_second_cancel_does_not_cut_the_cleanup_short(self):
        import asyncio
        from unittest import mock
        self.fake_rtl_power("trap '' TERM\necho invalid ready >&2\nwhile :; do sleep 0.05; done\n")
        with mock.patch.object(self.service_mod, "_TERM_GRACE_SECS", 0.3):
            start = asyncio.create_task(self.svc.begin_capture())
            await self.until(lambda: self.svc._last_error)          # the trap is set
            proc = self.svc._proc
            start.cancel()
            await asyncio.sleep(0.1)
            self.assertIsNone(proc.returncode)                      # still waiting for it to exit
            start.cancel()
            await self.assert_all_released(start, proc)

    async def test_cancel_during_the_pause_between_attempts(self):
        import asyncio
        from unittest import mock
        self.fake_rtl_power("echo usb_open error >&2\nexit 1\n")
        with mock.patch.object(self.service_mod, "_START_CHECK_SECS", 0.3), \
                mock.patch.object(self.service_mod, "_DEVICE_SETTLE_SECS", 30):
            start = asyncio.create_task(self.svc.begin_capture())
            await self.until(lambda: self.svc._proc is not None)
            await self.until(lambda: self.svc._proc is None)
            start.cancel()
            await self.assert_all_released(start, None)

    async def test_a_start_after_a_cancelled_one_works(self):
        import asyncio
        self.fake_rtl_power("exec sleep 60\n")
        start = asyncio.create_task(self.svc.begin_capture())
        await self.until(lambda: self.svc._proc is not None)
        start.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await start
        await self.svc.begin_capture()
        self.assertTrue(self.svc.running)
        await self.svc.end_capture()
        self.assertIsNone(self.registry.current_owner())


if __name__ == "__main__":
    unittest.main()
