import importlib
import unittest

from test_lora_spectrum import PKG

correlate = importlib.import_module(PKG + ".correlate")
sweep = importlib.import_module(PKG + ".sweep")

F = 906_875_000.0
BW = 250_000.0


def pkt(t, rssi=-100.0, freq=F):
    return correlate.PacketObs(t=t, freq_hz=freq, bw_hz=BW, rssi=rssi)


def burst(t, offset_hz=0.0, width=BW, freq=F):
    return correlate.BurstObs(t=t, freq_hz=freq + offset_hz, width_hz=width)


class CentroidTests(unittest.TestCase):
    def detector(self):
        return sweep.BurstDetector(n_bins=40, bin_hz=25_000.0, band_lo_hz=902_000_000.0,
                                   min_width_hz=50_000.0)

    def run_row(self, lo, hi):
        det = self.detector()
        flat = [-60.0] * 40
        det.process(flat)
        row = [-60.0] * 40
        for k in range(lo, hi + 1):
            row[k] = -40.0
        found, _ = det.process(row)
        return found[0]

    def test_centroid_matches_span_centre_for_a_flat_burst(self):
        em = self.run_row(10, 19)
        self.assertAlmostEqual(em.centroid_hz, em.center_hz, delta=1.0)

    def test_centroid_moves_toward_the_stronger_edge(self):
        det = self.detector()
        det.process([-60.0] * 40)
        row = [-60.0] * 40
        for k in range(10, 20):
            row[k] = -40.0
        row[19] = -30.0
        found, _ = det.process(row)
        self.assertGreater(found[0].centroid_hz, found[0].center_hz)


class MatchTests(unittest.TestCase):
    def test_packet_with_a_nearby_burst_is_a_hit(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.add_burst(burst(100.5))
        c.settle(110.0)
        self.assertEqual(c.detection_curve(), [{"rssi_from": -100, "packets": 1, "seen": 1, "rate": 1.0}])

    def test_packet_without_a_burst_is_a_miss(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.settle(110.0)
        self.assertEqual(c.detection_curve()[0]["seen"], 0)

    def test_burst_too_far_in_time_or_frequency_does_not_match(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.add_packet(pkt(200.0))
        c.add_burst(burst(105.0))
        c.add_burst(burst(200.0, offset_hz=2_000_000.0))
        c.settle(300.0)
        self.assertEqual(c.detection_curve()[0]["seen"], 0)

    def test_one_burst_matches_only_one_packet(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.add_packet(pkt(100.2))
        c.add_burst(burst(100.1))
        c.settle(110.0)
        row = c.detection_curve()[0]
        self.assertEqual((row["packets"], row["seen"]), (2, 1))

    def test_unsettled_packets_are_not_counted(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.settle(101.0)
        self.assertEqual(c.detection_curve(), [])

    def test_curve_is_grouped_by_rssi_and_sorted(self):
        c = correlate.Correlator()
        for i, rssi in enumerate((-91.0, -112.0, -93.0, None)):
            c.add_packet(pkt(100.0 + i * 20, rssi=rssi))
        c.settle(500.0)
        self.assertEqual([r["rssi_from"] for r in c.detection_curve()], [-115, -95, None])
        self.assertEqual(c.detection_curve()[1]["packets"], 2)


class WidthPairingTests(unittest.TestCase):
    def test_a_much_wider_burst_is_not_the_packet(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.add_burst(burst(100.2, width=10 * BW))
        c.settle(110.0)
        self.assertEqual(c.detection_curve()[0]["seen"], 0)

    def test_a_much_narrower_sliver_is_not_the_packet(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        c.add_burst(burst(100.2, width=0.1 * BW))
        c.settle(110.0)
        self.assertEqual(c.detection_curve()[0]["seen"], 0)

    def test_matching_width_beats_a_slightly_closer_wide_burst(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        wide = burst(100.1, offset_hz=1_000.0, width=2.8 * BW)
        right = burst(100.3, offset_hz=15_000.0, width=BW)
        c.add_burst(wide)
        c.add_burst(right)
        c.settle(110.0)
        record = c.drain_records()[0]
        self.assertEqual((record["hit"], record["bwid"]), (True, int(BW)))


class ProfileTests(unittest.TestCase):
    def test_emission_carries_a_profile_with_margin_bins(self):
        det = sweep.BurstDetector(n_bins=40, bin_hz=25_000.0, band_lo_hz=902_000_000.0, min_width_hz=50_000.0)
        det.process([-60.0] * 40)
        row = [-60.0] * 40
        for k in range(15, 21):
            row[k] = -40.0
        em = det.process(row)[0][0]
        self.assertEqual(len(em.profile), 6 + 6 + 6)
        self.assertEqual(em.profile_lo_hz, 902_000_000.0 + 9 * 25_000.0)
        self.assertEqual(max(em.profile), 20.0)

    def test_profile_is_recorded_for_hits(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0))
        b = correlate.BurstObs(t=100.2, freq_hz=F, width_hz=BW, profile=(0.0, 20.0, 0.0),
                               profile_lo_hz=F - 25_000.0, bin_hz=25_000.0)
        c.add_burst(b)
        c.settle(110.0)
        record = c.drain_records()[0]
        self.assertEqual((record["prof"], record["plo"], record["pbin"]), ([0.0, 20.0, 0.0], int(F - 25_000), 25_000))


class ClaimOrderTests(unittest.TestCase):
    def test_strong_copy_beats_an_earlier_weak_copy_for_the_burst(self):
        c = correlate.Correlator(time_tol_s=4.0, settle_s=5.0)
        c.add_packet(pkt(100.0, rssi=-107.0))      # weak copy, 2.7 s before the burst
        c.add_packet(pkt(102.5, rssi=-60.0))       # strong copy
        c.add_burst(burst(102.7))
        c.settle(120.0)
        weak, strong = c.drain_records()
        self.assertFalse(weak["hit"])
        self.assertTrue(strong["hit"])

    def test_equal_timing_prefers_the_stronger_packet(self):
        c = correlate.Correlator(time_tol_s=4.0, settle_s=5.0)
        c.add_packet(pkt(100.0, rssi=-107.0))
        c.add_packet(pkt(100.04, rssi=-60.0))
        c.add_burst(burst(100.5))
        c.settle(120.0)
        weak, strong = c.drain_records()
        self.assertEqual((weak["hit"], strong["hit"]), (False, True))

    def test_a_lone_weak_packet_still_takes_a_burst_nobody_else_wants(self):
        c = correlate.Correlator(time_tol_s=4.0, settle_s=5.0)
        c.add_packet(pkt(100.0, rssi=-107.0))
        c.add_burst(burst(100.5))
        c.settle(120.0)
        self.assertTrue(c.drain_records()[0]["hit"])

    def test_a_rival_that_does_not_fit_the_burst_does_not_block_it(self):
        c = correlate.Correlator(time_tol_s=4.0, settle_s=5.0)
        c.add_packet(pkt(100.0, rssi=-107.0))
        c.add_packet(pkt(100.1, rssi=-60.0, freq=F + 3_000_000.0))   # another channel
        c.add_burst(burst(100.5))
        c.settle(120.0)
        first, _second = c.drain_records()
        self.assertTrue(first["hit"])


class RtlPowerCommandTests(unittest.TestCase):
    BAND = {"lo_hz": 905_475_000, "hi_hz": 907_275_000}

    def command(self, config):
        service_mod = importlib.import_module(PKG + ".service")
        service = service_mod.SpectrumService(config, "US", None)
        cmd = service._rtl_power_command(self.BAND, 10_000)
        return cmd[cmd.index("rtl_power"):]

    def test_no_ppm_flag_by_default(self):
        self.assertNotIn("-p", self.command({}))

    def test_a_positive_error_is_corrected_by_a_negative_p(self):
        cmd = self.command({"ppm": 17})
        self.assertEqual(cmd[cmd.index("-p") + 1], "-17")

    def test_configured_ppm_is_rounded_to_a_whole_number(self):
        cmd = self.command({"ppm": 16.5})
        self.assertEqual(cmd[cmd.index("-p") + 1], "-16")    # round-half-even, rtl_power takes ints

    def test_a_dongle_reading_low_gets_a_positive_p_and_the_output_arg_stays_last(self):
        cmd = self.command({"ppm": -7})
        self.assertEqual(cmd[cmd.index("-p") + 1], "7")
        self.assertEqual(cmd[-1], "-")


class PlausibilityTests(unittest.TestCase):
    def test_limit_is_in_ppm_not_hertz(self):
        limit_hz = correlate.MAX_PLAUSIBLE_PPM * F / 1e6
        self.assertTrue(correlate.plausible_offset(F, limit_hz - 1))
        self.assertTrue(correlate.plausible_offset(F, -(limit_hz - 1)))
        self.assertFalse(correlate.plausible_offset(F, limit_hz + 1))
        self.assertFalse(correlate.plausible_offset(0.0, 0.0))

    def test_a_far_off_match_is_a_hit_but_not_a_ppm_sample(self):
        c = correlate.Correlator()
        for i in range(30):
            c.add_packet(pkt(100.0 + 12 * i))
            c.add_burst(burst(100.2 + 12 * i, offset_hz=40_000.0))
        c.settle(1000.0)
        self.assertEqual(c.seen, 30)
        self.assertIsNone(c.ppm_estimate()["ppm"])
        self.assertEqual(c.ppm_estimate()["n"], 0)

    def test_noise_matches_do_not_move_the_estimate(self):
        c = correlate.Correlator()
        for i in range(30):
            off = 17_000.0 if i % 3 else -163_000.0
            c.add_packet(pkt(100.0 + 12 * i))
            c.add_burst(burst(100.2 + 12 * i, offset_hz=off))
        c.settle(1000.0)
        est = c.ppm_estimate()
        self.assertEqual(est["n"], 20)
        self.assertAlmostEqual(est["ppm"], 17_000.0 / F * 1e6, delta=0.05)

    def test_an_implausible_referenced_error_is_recorded_but_not_used(self):
        c = correlate.Correlator()
        for i in range(12):
            c.add_packet(correlate.PacketObs(t=100.0 + 12 * i, freq_hz=F, bw_hz=BW, rssi=-60.0,
                                             freq_offset_hz=0.0))
            c.add_burst(correlate.BurstObs(t=100.2 + 12 * i, freq_hz=F, width_hz=BW,
                                           mid_hz=F + 90_000.0, core_width_hz=BW, accepted=True))
        c.settle(1000.0)
        self.assertEqual(c.ppm_estimate()["referenced_n"], 0)
        self.assertTrue(all(r.get("ref") == 90_000 for r in c.drain_records()))

    def test_an_implausible_channel_sample_is_ignored(self):
        c = correlate.Correlator()
        for i in range(25):
            c.add_channel_sample(i, F, F + 60_000.0, 30.0, BW)
        self.assertIsNone(c.ppm_estimate()["ppm"])


class ReferencedEstimateTests(unittest.TestCase):
    DONGLE_ERR_HZ = 14_000.0

    def feed(self, c, node_offsets, accepted=True, n_each=5, with_offset=True):
        t = 100.0
        for node_hz in node_offsets:
            for _ in range(n_each):
                c.add_packet(correlate.PacketObs(
                    t=t, freq_hz=F, bw_hz=BW, rssi=-60.0,
                    freq_offset_hz=-node_hz if with_offset else None))
                # the dongle reads the node's true frequency plus its own error
                c.add_burst(correlate.BurstObs(
                    t=t + 0.2, freq_hz=F, width_hz=BW, mid_hz=F + node_hz + self.DONGLE_ERR_HZ,
                    core_width_hz=BW, accepted=accepted))
                t += 12.0
        c.settle(t + 60.0)

    def test_two_transmitters_with_different_crystals_give_the_same_dongle_error(self):
        c = correlate.Correlator()
        self.feed(c, [8_000.0, 11_600.0])
        est = c.ppm_estimate()
        self.assertEqual(est["source"], "referenced")
        self.assertEqual(est["referenced_n"], 10)
        self.assertAlmostEqual(est["ppm"], self.DONGLE_ERR_HZ / F * 1e6, delta=0.05)
        self.assertLess(est["spread_ppm"], 0.05)

    def test_unreferenced_samples_stay_raw_and_include_the_transmitter(self):
        c = correlate.Correlator()
        self.feed(c, [8_000.0, 11_600.0], with_offset=False)
        for i in range(20):
            c.add_channel_sample(i, F, F + 22_000.0, 30.0, BW)
        est = c.ppm_estimate()
        self.assertEqual(est["source"], "raw")
        self.assertAlmostEqual(est["ppm"], 22_000.0 / F * 1e6, delta=0.05)
        self.assertEqual(est["referenced_n"], 0)

    def test_referenced_wins_and_raw_is_still_reported(self):
        c = correlate.Correlator()
        self.feed(c, [8_000.0, 11_600.0])
        for i in range(20):
            c.add_channel_sample(i, F, F + 22_000.0, 30.0, BW)
        est = c.ppm_estimate()
        self.assertEqual(est["source"], "referenced")
        self.assertAlmostEqual(est["raw_ppm"], 22_000.0 / F * 1e6, delta=0.05)

    def test_bursts_that_failed_the_quality_filter_do_not_feed_the_reference(self):
        c = correlate.Correlator()
        self.feed(c, [8_000.0], accepted=False)
        self.assertEqual(c.ppm_estimate()["referenced_n"], 0)

    def test_the_wrong_sign_would_not_collapse_the_transmitters(self):
        # Documents why the sign matters: the hardware reports the offset receiver-relative (checked with the Heltec,
        # slope -1), and with the opposite sign the two nodes' errors would no longer cancel.
        original = correlate.FREQ_OFFSET_SIGN
        try:
            correlate.FREQ_OFFSET_SIGN = +1
            c = correlate.Correlator()
            # small node errors keep the wrong-sign result inside the plausibility limit
            self.feed(c, [3_000.0, 5_000.0])
            self.assertGreater(c.ppm_estimate()["spread_ppm"], 1.0)
        finally:
            correlate.FREQ_OFFSET_SIGN = original


class RecordTests(unittest.TestCase):
    def test_records_describe_hits_and_misses_and_drain_once(self):
        c = correlate.Correlator()
        c.add_packet(pkt(100.0, rssi=-60.0))
        c.add_packet(pkt(200.0, rssi=-110.0))
        c.add_burst(burst(100.4, offset_hz=12_000.0))
        c.settle(300.0)
        first, second = c.drain_records()
        self.assertTrue(first["hit"])
        self.assertEqual((first["df"], first["dt"], first["rssi"]), (12_000, 0.4, -60.0))
        self.assertFalse(second["hit"])
        self.assertNotIn("df", second)
        self.assertEqual(c.drain_records(), [])


class PpmTests(unittest.TestCase):
    def feed(self, c, n, ppm, spread_ppm=0.0):
        for i in range(n):
            wobble = ((i % 5) - 2) * spread_ppm
            offset = (ppm + wobble) * 1e-6 * F
            c.add_packet(pkt(100.0 + i * 10))
            c.add_burst(burst(100.2 + i * 10, offset_hz=offset))
        c.settle(100.0 + n * 10 + 60)

    def test_no_estimate_until_enough_matches(self):
        c = correlate.Correlator()
        self.feed(c, 5, 8.0)
        self.assertIsNone(c.ppm_estimate()["ppm"])
        self.assertEqual(c.ppm_estimate()["n"], 5)

    def test_recovers_a_fixed_error(self):
        c = correlate.Correlator()
        self.feed(c, 40, 8.0)
        est = c.ppm_estimate()
        self.assertAlmostEqual(est["ppm"], 8.0, delta=0.05)
        self.assertEqual(est["n"], 40)

    def test_tolerates_transmitter_spread_and_an_outlier(self):
        c = correlate.Correlator()
        self.feed(c, 40, -6.0, spread_ppm=1.0)
        c.add_packet(pkt(900.0))
        c.add_burst(burst(900.1, offset_hz=30_000.0))
        c.settle(1000.0)
        self.assertAlmostEqual(c.ppm_estimate()["ppm"], -6.0, delta=0.6)

    def test_bursts_of_the_wrong_width_do_not_feed_the_estimate(self):
        c = correlate.Correlator()
        for i in range(30):
            c.add_packet(pkt(100.0 + i * 10))
            c.add_burst(burst(100.2 + i * 10, offset_hz=8e-6 * F, width=3 * BW))
        c.settle(1000.0)
        self.assertEqual(c.ppm_estimate()["n"], 0)


if __name__ == "__main__":
    unittest.main()


class ServiceWiringTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.ns = SimpleNamespace
        service_mod = importlib.import_module(PKG + ".service")
        self.service = service_mod.SpectrumService({}, "US", None)

    def packet(self, freq_mhz=906.875, bw_khz=250.0, rssi=-100.0):
        meta = self.ns(frequency_mhz=freq_mhz, bandwidth_khz=bw_khz, rssi=rssi, snr=5.0, spreading_factor=11)
        return self.ns(signal=meta)

    def run_sweeping(self):
        self.service._proc = self.ns(returncode=None)

    def test_pipeline_callback_registers_once(self):
        calls = []
        pipeline = self.ns(on_packet=calls.append)
        self.service.attach_pipeline(pipeline)
        self.service.attach_pipeline(pipeline)
        self.assertEqual(len(calls), 1)

    def test_missing_pipeline_is_tolerated(self):
        self.service.attach_pipeline(None)
        self.service.attach_pipeline(self.ns())
        self.assertFalse(self.service._pipeline_attached)

    def test_concentrator_offset_is_carried_when_present_and_ignored_otherwise(self):
        self.run_sweeping()
        withoffset = self.packet()
        withoffset.signal.frequency_offset_hz = -2_345.0
        self.service._on_packet(withoffset)
        self.service._on_packet(self.packet())                       # older core: no such attribute
        bad = self.packet()
        bad.signal.frequency_offset_hz = "n/a"
        self.service._on_packet(bad)
        offsets = [p.freq_offset_hz for p in self.service._pending_packets]
        self.assertEqual(offsets, [-2_345.0, None, None])

    def test_packets_are_ignored_unless_sweeping(self):
        self.service._on_packet(self.packet())
        self.assertEqual(len(self.service._pending_packets), 0)
        self.run_sweeping()
        self.service._on_packet(self.packet())
        self.service._on_packet(self.ns(signal=None))
        self.service._on_packet(self.packet(freq_mhz="bad"))
        self.assertEqual(len(self.service._pending_packets), 1)

    def test_in_band_packet_and_burst_become_a_hit_but_out_of_band_is_dropped(self):
        self.run_sweeping()
        self.service._sweeps = 10
        self.service._on_packet(self.packet())
        self.service._on_packet(self.packet(freq_mhz=433.0))
        now = self.service._pending_packets[0].t
        em = sweep.Emission(center_hz=906_875_000.0, width_hz=250_000.0, peak_db=-40.0, snr_db=15.0,
                            new=True, centroid_hz=906_875_000.0)
        self.service._correlate(now + 0.5, [em])
        self.service.correlator.settle(now + 10)
        curve = self.service.calibration()["curve"]
        self.assertEqual([(r["packets"], r["seen"]) for r in curve], [(1, 1)])

    def test_warmup_sweeps_do_not_count_packets(self):
        self.run_sweeping()
        self.service._sweeps = 1
        self.service._on_packet(self.packet())
        self.service._correlate(100.0, [])
        self.service.correlator.settle(1e9)
        self.assertEqual(self.service.calibration()["packets_settled"], 0)

    def test_reset_keeps_the_settle_delay_above_the_time_window(self):
        self.service.correlator.time_tol_s = 9.0
        self.service.reset_calibration()
        self.assertEqual(self.service.correlator.time_tol_s, 9.0)
        self.assertEqual(self.service.correlator.settle_s, 10.0)

    def test_reset_calibration_clears_statistics(self):
        self.service.correlator.add_packet(pkt(1.0))
        self.service.correlator.settle(100.0)
        self.assertEqual(self.service.calibration()["packets_settled"], 1)
        self.service.reset_calibration()
        self.assertEqual(self.service.calibration()["packets_settled"], 0)


class CalibrationLogTests(unittest.TestCase):
    def setUp(self):
        service_mod = importlib.import_module(PKG + ".service")
        self.service = service_mod.SpectrumService({}, "US", None)
        self.logger_name = service_mod.logger.name

    def feed_matches(self, n, ppm):
        for i in range(n):
            self.service.correlator.add_packet(pkt(100.0 + i * 10))
            self.service.correlator.add_burst(burst(100.2 + i * 10, offset_hz=ppm * 1e-6 * F))
        self.service.correlator.settle(100.0 + n * 10 + 60)

    def test_logs_once_when_the_estimate_first_appears(self):
        self.feed_matches(25, 8.0)
        with self.assertLogs(self.logger_name, "INFO") as logs:
            self.service._log_calibration()
            self.service._cal_logged_at -= 60
            self.service._log_calibration()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("+8.00 ppm", logs.output[0])

    def test_silent_before_any_packets_and_within_the_minimum_gap(self):
        with self.assertNoLogs(self.logger_name, "INFO"):
            self.service._log_calibration()
        self.feed_matches(25, 8.0)
        self.service._cal_logged_at = importlib.import_module("time").monotonic()
        with self.assertNoLogs(self.logger_name, "INFO"):
            self.service._log_calibration()

    def test_logs_a_summary_when_packets_arrive_without_enough_matches(self):
        self.service.correlator.add_packet(pkt(1.0))
        self.service.correlator.settle(100.0)
        self.service._cal_logged_at -= 400
        with self.assertLogs(self.logger_name, "INFO") as logs:
            self.service._log_calibration()
        self.assertIn("1 packets settled, 0 seen", logs.output[0])


class MatchLogTests(unittest.TestCase):
    def test_settled_packets_are_appended_to_a_jsonl_file(self):
        import json
        import tempfile
        from pathlib import Path
        service_mod = importlib.import_module(PKG + ".service")
        with tempfile.TemporaryDirectory() as tmp:
            service = service_mod.SpectrumService({}, "US", str(Path(tmp) / "meshpoint.db"))
            service.correlator.add_packet(pkt(1.0, rssi=-55.0))
            service.correlator.add_burst(burst(1.2, offset_hz=5_000.0))
            service.correlator.settle(100.0)
            service._write_match_log()
            service._write_match_log()
            lines = (Path(tmp) / "lora-spectrum" / "matches.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["df"], 5000)

    def test_no_file_without_a_database_path(self):
        service_mod = importlib.import_module(PKG + ".service")
        service = service_mod.SpectrumService({}, "US", None)
        service.correlator.add_packet(pkt(1.0))
        service.correlator.settle(100.0)
        service._write_match_log()


class CalibrateModeTests(unittest.TestCase):
    STEP = 21_158.84
    N = 105
    CENTRE = 906_375_000.0
    LO = CENTRE - 52.5 * 21_158.84

    def setUp(self):
        from types import SimpleNamespace
        service_mod = importlib.import_module(PKG + ".service")
        self.service = service_mod.SpectrumService({}, "US", None, radio=(self.CENTRE, 250_000.0))
        self.service._mode = "calibrate"
        self.service._proc = SimpleNamespace(returncode=None)

    def line(self, powers):
        hi = self.LO + self.N * self.STEP
        return "2026-10-08, 12:00:00, %.0f, %.0f, %.2f, 1, %s" % (
            self.LO, hi, self.STEP, ", ".join("%.1f" % p for p in powers))

    def burst_line(self, first, last, level=-20.0):
        return self.line([level if first <= k <= last else -60.0 for k in range(self.N)])

    def feed_baseline(self):
        for _ in range(2):
            self.service._handle_line(self.line([-60.0] * self.N))

    def test_a_strong_centred_burst_gives_a_near_zero_offset_sample(self):
        self.feed_baseline()
        self.service._handle_line(self.burst_line(46, 58))
        self.assertEqual(self.service.correlator.channel_samples, 1)
        self.assertLess(abs(self.service.correlator._offsets[-1][1]), 2_000)

    def test_a_shifted_burst_reports_the_shift_with_sign(self):
        self.feed_baseline()
        self.service._handle_line(self.burst_line(47, 59))
        self.assertAlmostEqual(self.service.correlator._offsets[-1][1], self.STEP, delta=2_000)

    def test_weak_off_channel_and_wrong_width_bursts_are_ignored(self):
        self.feed_baseline()
        self.service._handle_line(self.burst_line(46, 58, level=-55.0))     # only 5 dB up
        self.service._handle_line(self.line([-60.0] * self.N))
        self.service._handle_line(self.burst_line(10, 22))                  # far from the channel
        self.service._handle_line(self.line([-60.0] * self.N))
        self.service._handle_line(self.burst_line(40, 41))                  # far too narrow
        self.assertEqual(self.service.correlator.channel_samples, 0)

    def test_every_burst_near_the_channel_is_noted_even_when_rejected(self):
        self.service._write_match_log = lambda: None     # keep the records in the correlator
        self.feed_baseline()
        self.service._handle_line(self.burst_line(46, 58, level=-40.0))     # 20 dB up: seen, but rejected
        notes = [r for r in self.service.correlator._records if r.get("kind") == "burst"]
        self.assertEqual(len(notes), 1)
        self.assertFalse(notes[0]["ok"])
        self.assertEqual(self.service.correlator.channel_samples, 0)

    def test_calibrate_mode_keeps_bursts_out_of_the_history(self):
        self.feed_baseline()
        self.service._handle_line(self.burst_line(46, 58))
        self.assertEqual(self.service.history_list(), [])

    def test_status_reports_the_calibration_band_while_running(self):
        self.feed_baseline()
        status = self.service.status()
        self.assertEqual(status["mode"], "calibrate")
        self.assertAlmostEqual(status["band"]["lo_hz"], self.LO, delta=1.0)

    def test_bad_mode_and_missing_channel_are_rejected(self):
        import asyncio
        with self.assertRaises(ValueError):
            asyncio.run(self.service.begin_capture(mode="bogus"))
        service_mod = importlib.import_module(PKG + ".service")
        no_radio = service_mod.SpectrumService({}, "US", None)
        with self.assertRaises(ValueError):
            asyncio.run(no_radio.begin_capture(mode="calibrate"))
