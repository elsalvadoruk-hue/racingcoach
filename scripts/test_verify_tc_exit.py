"""Synthetic native IBTs only; no user files, SDK, application or stores."""
import contextlib
import copy
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_tc_exit as tool


def context():
    return {"WeekendInfo": {"TrackID": 239},
            "DriverInfo": {"DriverCarIdx": 0, "DriverCarVersion": tool.CAR_VERSION,
                           "Drivers": [{"CarIdx": 0, "CarPath": tool.CAR, "CarIsPaceCar": 0,
                                        "UserName": "PRIVATE_DRIVER_SENTINEL"}]},
            "SessionInfo": {"Sessions": [{"SessionNum": 0, "SessionType": "Offline Testing"}]}}


def rows(hz=60, wheels=True):
    result = []
    # Observe entry to and exit from one full lap. Outlap and last partial
    # lap must never qualify, even if they contain a whole selected segment.
    for i in range(hz * 10 + 3):
        distance = .999 if i == 0 else ((i-1) % (hz*10)) / (hz*10)
        lap = 0 if i == 0 else 1 + (i-1)//(hz*10)
        r = {"SessionTime": 100 + i/hz, "LapDistPct": distance, "Lap": lap,
             "SessionNum": 0, "Speed": 25., "RPM": 25*254.32529*1.10,
             "Gear": 1, "Clutch": 1., "ThrottleRaw": 1., "Throttle": 1., "Brake": 0.,
             "SteeringWheelAngle": .1, "YawRate": .2, "VertAccel": 9.81,
             "IsOnTrack": 1, "OnPitRoad": 0, "IsReplayPlaying": 0, "PlayerTrackSurface": 3,
             "PlayerCarMyIncidentCount": 0, "TrackWetness": 1, "PlayerTireCompound": 0,
             "dcTractionControl": 3., "CarLeftRight": 1}
        if wheels:
            r.update(LFspeed=25., RFspeed=25., LRspeed=27.5, RRspeed=27.5)
        result.append(r)
    return result


def write_ibt(path, data=None, meta=None, hz=60, omit=()):
    import yaml
    data = rows(hz) if data is None else data
    names = sorted(set(data[0]).difference(omit))
    fields, pos = {}, 0
    headers = bytearray()
    for name in names:
        typ = 1 if name in tool.BOOLEANS else 2 if name in tool.INTEGERS else 5 if name == "SessionTime" else 4
        fmt = struct.Struct("<" + tool.FORMATS[typ])
        v = bytearray(144)
        struct.pack_into("<3i", v, 0, typ, pos, 1)
        v[16:16+len(name)] = name.encode("ascii")
        unit = tool.UNITS.get(name, "")
        v[112:112+len(unit)] = unit.encode("ascii")
        headers.extend(v)
        fields[name] = fmt, pos
        pos += fmt.size
    session = yaml.safe_dump(context() if meta is None else meta).encode("utf8")
    voff, soff = 144, 144 + len(headers)
    offset = soff + len(session)
    header = bytearray(144)
    struct.pack_into("<10i", header, 0, 2, 1, hz, 0, len(session), soff, len(names), voff, 1, pos)
    struct.pack_into("<i", header, 52, offset)
    struct.pack_into("<i", header, 140, len(data))
    with path.open("wb") as f:
        f.write(header)
        f.write(headers)
        f.write(session)
        for row in data:
            buf = bytearray(pos)
            for name, (fmt, p) in fields.items():
                fmt.pack_into(buf, p, row[name])
            f.write(buf)
    return fields


class OfflineVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "PRIVATE_FILENAME_SENTINEL.ibt"

    def verify(self, data=None, **kwargs):
        write_ibt(self.path, data, **kwargs)
        return tool.verify(self.path, 239, [(.168, .395)])

    def test_real_metrics_native_60_to_30_and_exact_endpoints(self):
        result = self.verify()
        self.assertEqual(len(result["passes"]), 1)
        p = result["passes"][0]
        self.assertEqual(p["lap"], 1)
        self.assertEqual(p["simulated_live_hz"], 30)
        self.assertEqual(p["reference_hz"], 60)
        self.assertAlmostEqual(p["elapsed_s"], 2.27, places=6)
        self.assertAlmostEqual(p["entry_kph"], 90)
        self.assertAlmostEqual(p["exit_kph"], 90)
        self.assertAlmostEqual(p["proxy_pct"], 10, places=4)
        self.assertAlmostEqual(p["measured_pct"], 10, places=4)
        self.assertGreater(result["windows_8pct"]["both_above"], 20)
        self.assertEqual(result["windows_8pct"]["proxy_only"], 0)
        self.assertLess(result["windows_8pct"]["mae_pp"], .001)

    def test_native_30_has_no_invented_60_reference(self):
        r = self.verify(rows(30), hz=30)
        self.assertEqual(r["passes"][0]["reference_hz"], 30)
        self.assertGreater(r["windows_8pct"]["paired"], 0)

    def test_missing_wheels_keeps_proxy_but_no_measured_credit(self):
        r = self.verify(rows(wheels=False))
        self.assertAlmostEqual(r["passes"][0]["proxy_pct"], 10, places=4)
        self.assertIsNone(r["passes"][0]["measured_pct"])
        self.assertEqual(r["windows_8pct"]["paired"], 0)

    def test_60hz_reference_preserves_spikes_missed_by_decimation(self):
        data = rows()
        for row in data:
            row.update(RPM=25*254.32529*1.07, LRspeed=25., RRspeed=25.)
        for i in (171, 173, 175, 177):
            data[i].update(LRspeed=39., RRspeed=39.)
        r = self.verify(data)
        self.assertAlmostEqual(r["passes"][0]["measured_pct"], 0.)
        self.assertGreater(r["passes"][0]["reference_measured_pct"], 8.)
        self.assertLess(r["passes"][0]["proxy_pct"], 8.)
        self.assertGreater(r["windows_8pct"]["measured_only"], 0)

    def test_high_gear_lift_and_opposite_steering_are_facts_without_proxy(self):
        data = rows()
        for i, row in enumerate(data):
            row["Gear"] = 3
            if 160 <= i <= 190:
                row.update(ThrottleRaw=.7, Throttle=.7, SteeringWheelAngle=-.2)
        p = self.verify(data)["passes"][0]
        self.assertIsNone(p["proxy_pct"])
        self.assertIsNotNone(p["measured_pct"])
        self.assertAlmostEqual(p["lift_pct"], 30., places=4)
        self.assertTrue(p["correction"])

    def test_boundaries_are_clipped_after_decimation_with_two_guards(self):
        write_ibt(self.path)
        api = tool.metrics_api()
        captured = []

        class Capture:
            @staticmethod
            def measure(points):
                captured.append(points)
                return api.measure(points)

            windows = staticmethod(api.windows)

        tool.verify(self.path, 239, [(.1691, .3943)], Capture)
        points = captured[0]
        self.assertEqual(points[0]["distance_pct"], .1691)
        self.assertEqual(points[-1]["distance_pct"], .3943)
        self.assertTrue(all(abs(b["session_time"]-a["session_time"]-1/30) < 1e-8
                            for a, b in zip(points[1:-2], points[2:-1])))

    def test_missing_replay_and_lateral_channels_are_explicit_unknown(self):
        r = self.verify(omit=("IsReplayPlaying", "CarLeftRight"))
        self.assertEqual(r["context_unknown"], ["CarLeftRight", "IsReplayPlaying"])
        self.assertFalse(r["coaching_eligible"])
        self.assertFalse(r["solo_driving_verified"])
        self.assertEqual(len(r["passes"]), 1)

    def test_float32_controls_only_clamp_one_ulp(self):
        data = rows()
        for row in data:
            row.update(Throttle=1 + 2**-23, Brake=-4.7e-9)
        self.assertEqual(len(self.verify(data)["passes"]), 1)
        data[170]["Throttle"] = 1 + 2**-21
        self.assertEqual(self.verify(data)["passes"], [])

    def test_unsafe_context_never_joins_across_bad_sample(self):
        changes = {"TrackWetness": 2, "PlayerTireCompound": 1, "OnPitRoad": 1,
                   "IsOnTrack": 0, "IsReplayPlaying": 1, "PlayerTrackSurface": 0,
                   "CarLeftRight": 2, "ThrottleRaw": float("nan"), "Speed": 151,
                   "dcTractionControl": 1}
        for key, value in changes.items():
            with self.subTest(channel=key):
                data = rows()
                data[170][key] = value
                self.assertEqual(self.verify(data)["passes"], [])

    def test_incident_anywhere_on_lap_and_tc_change(self):
        for key, at, value in (("PlayerCarMyIncidentCount", 400, 1),
                               ("dcTractionControl", 170, 4)):
            with self.subTest(channel=key):
                data = rows()
                for row in data[at:]:
                    row[key] = value
                self.assertEqual(self.verify(data)["passes"], [])

    def test_gap_reverse_duplicate_and_position_jump_veto(self):
        for key, delta in (("SessionTime", .2), ("SessionTime", -1/60),
                            ("LapDistPct", -.01), ("LapDistPct", .03)):
            with self.subTest(channel=key, delta=delta):
                data = rows()
                data[170][key] += delta
                self.assertEqual(self.verify(data)["passes"], [])

    def test_partial_lap_and_partial_pass_are_not_reconstructed(self):
        data = rows()
        self.assertEqual(self.verify(data[70:])["passes"], [])
        self.assertEqual(self.verify(data[:-5])["passes"], [])
        # A reset inside the selected range splits continuity, even when the
        # second fragment reaches its exit and the lap later completes.
        data[175]["Lap"] = 2
        self.assertEqual(self.verify(data)["passes"], [])

    def test_driver_version_source_and_conflict_veto(self):
        for level in ("own", "driver"):
            meta = context()
            if level == "own":
                meta["DriverInfo"]["Drivers"][0]["CarVersion"] = "wrong"
            else:
                meta["DriverInfo"]["DriverCarVersion"] = "wrong"
            write_ibt(self.path, meta=meta)
            with self.subTest(level=level), self.assertRaisesRegex(tool.InvalidIBT, "car_version"):
                tool.verify(self.path, 239, [(.168, .395)])

    def test_vehicle_track_practice_and_traffic_gates(self):
        for case in ("vehicle", "track", "session", "traffic"):
            meta = context()
            if case == "vehicle":
                meta["DriverInfo"]["Drivers"][0]["CarPath"] = "other"
            elif case == "track":
                meta["WeekendInfo"]["TrackID"] = 240
            elif case == "session":
                meta["SessionInfo"]["Sessions"][0]["SessionType"] = "Race"
            else:
                other = copy.deepcopy(meta["DriverInfo"]["Drivers"][0])
                other["CarIdx"] = 1
                meta["DriverInfo"]["Drivers"].append(other)
            write_ibt(self.path, meta=meta)
            with self.subTest(case=case), self.assertRaises(tool.InvalidIBT):
                tool.verify(self.path, 239, [(.168, .395)])

    def test_header_offsets_counts_array_types_and_units(self):
        for case in ("table", "offset", "count", "array", "type", "unit", "overlap", "tail"):
            write_ibt(self.path)
            buf = bytearray(self.path.read_bytes())
            if case == "table":
                struct.pack_into("<i", buf, 28, len(buf)-1)
            elif case == "offset":
                struct.pack_into("<i", buf, 52, 144)
            elif case == "count":
                struct.pack_into("<i", buf, 140, 1000000)
            elif case == "array":
                struct.pack_into("<i", buf, 144+8, 2)
            elif case == "type":
                struct.pack_into("<i", buf, 144, 7)
            elif case == "unit":
                # First scalar is Brake; find Speed's header for unit checking.
                count = struct.unpack_from("<i", buf, 24)[0]
                for i in range(count):
                    at = 144+i*144
                    if buf[at+16:at+21] == b"Speed":
                        buf[at+112:at+115] = b"bad"
            elif case == "overlap":
                struct.pack_into("<i", buf, 144+144+4, 0)
            else:
                buf.pop()
            self.path.write_bytes(buf)
            with self.subTest(case=case), self.assertRaises(tool.InvalidIBT):
                tool.verify(self.path, 239, [(.168, .395)])

    def test_required_channel_missing_is_not_defaulted(self):
        write_ibt(self.path, omit=("TrackWetness",))
        with self.assertRaisesRegex(tool.InvalidIBT, "required_channel"):
            tool.verify(self.path, 239, [(.168, .395)])

    def test_yaml_alias_duplicate_and_depth_budgets(self):
        for raw in (b"a: &x [1]\nb: *x", b"a: 1\na: 2", b"a: " + b"["*25 + b"1" + b"]"*25):
            with self.subTest(raw=raw[:20]), self.assertRaises(tool.InvalidIBT):
                tool.metadata(raw)

    def test_interpolation_is_exact_and_never_extrapolates(self):
        pts = [{"distance_pct": .1, "session_time": 1., "speed_mps": 20.},
               {"distance_pct": .2, "session_time": 3., "speed_mps": 30.}]
        out = tool.clip(pts, .125, .175)
        self.assertAlmostEqual(out[0]["session_time"], 1.5)
        self.assertAlmostEqual(out[-1]["speed_mps"], 27.5)
        with self.assertRaises(tool.InvalidIBT):
            tool.clip(pts, .09, .15)

    def test_8pct_is_strict_and_missing_data_never_counted(self):
        r = tool.aggregate([(8, 8), (9, 9), (9, 8), (8, 9), (None, 20), (float("nan"), 9)])
        self.assertEqual([r[k] for k in ("paired", "both_above", "proxy_only", "measured_only", "neither")],
                         [4, 1, 1, 1, 1])
        self.assertAlmostEqual(r["mae_pp"], .5)

    def test_no_default_writes_json_identity_redaction_and_no_app_import(self):
        write_ibt(self.path)
        before = self.path.read_bytes()
        root = Path(__file__).resolve().parents[1]
        script = root / "scripts" / "verify_tc_exit.py"
        code = ("import runpy,sys; "
                "sys.argv=[sys.argv[1],sys.argv[2],'--monza','--json']; "
                "r=runpy.run_path(sys.argv[0]); result=r['main'](); "
                "assert 'backend_api' not in sys.modules and 'sqlite3' not in sys.modules; "
                "raise SystemExit(result)")
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code, str(script), str(self.path)],
                              cwd=self.temp.name, capture_output=True, text=True, encoding="utf8", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report["files"][0]["passes"]), 3)
        self.assertEqual(report["aggregate_8pct"]["paired"], report["files"][0]["windows_8pct"]["paired"])
        self.assertNotIn("PRIVATE_", proc.stdout)
        self.assertNotIn(str(self.path.parent), proc.stdout)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cli_invalid_paths_and_options_are_sanitized(self):
        for argv in (["//server/private.ibt", "--monza", "--json"],
                     ["PRIVATE_MISSING.ibt", "--monza", "--json"],
                     ["PRIVATE_MISSING.ibt", "--track-id", "239", "--segment", "nan:19", "--json"],
                     ["PRIVATE_MISSING.ibt", "--monza", "--track-id", "240", "--json"]):
            with self.subTest(argv=argv), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tool.main(argv), 2)
                json.loads(out.getvalue())
                self.assertNotIn("PRIVATE_", out.getvalue())
                self.assertNotIn("server", out.getvalue())


if __name__ == "__main__":
    unittest.main()
