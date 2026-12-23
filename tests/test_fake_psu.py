"""End-to-end tests against a simulated PSU. No hardware needed: python tests/test_fake_psu.py

The fake PSU is a message-mode named pipe exchanging 65-byte reports, so bqpsu.py runs its
real CreateFile / overlapped ReadFile / WriteFile code. Only USB itself is not covered.
"""

import csv
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import _winapi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import bqpsu  # noqa: E402
import winhid  # noqa: E402

# index: (type, value type, exponent, raw value); values from the README example
SENSORS = {0: (12, 4, 0, 13413), 1: (12, 4, 0, 99999), 2: (1, 2, 0, 366), 3: (2, 0, 0, 57), 4: (0, 0, 0, 0),
           5: (4, 2, -1, 4714), 6: (7, 2, -1, 2240), 7: (8, 2, -2, 32), 8: (7, 2, -2, 328),
           9: (8, 2, -2, 239), 10: (7, 2, -2, 505), 11: (8, 2, -2, 5769), 12: (7, 2, -2, 1191)}


class FakePSU(threading.Thread):
    count = 0

    def __init__(self, mute=False, state=1):
        super().__init__(daemon=True)
        FakePSU.count += 1
        self.path = rf"\\.\pipe\bqpsu-test-{os.getpid()}-{FakePSU.count}"
        self.mute, self.state = mute, state
        self.commands, self.gaps, self.bad = [], [], []
        # duplex, message type + message read mode, one instance
        self.pipe = _winapi.CreateNamedPipe(self.path, 3, 0x4 | 0x2, 1, 4096, 4096, 0, 0)
        self.start()

    def reply(self, req, feature, cmd, data, seq=0, corrupt=False):
        body = bytes([len(data) + 6, seq, 7, 0, req, feature, cmd]) + data
        body = body.ljust(62, b"\0")
        crc = bqpsu.crc16(body) ^ (1 if corrupt else 0)
        _winapi.WriteFile(self.pipe, b"\0" + body + struct.pack("<H", crc))

    def answer(self, f, c, d):
        if (f, c) == (1, 1):
            return d[:4] + bytes([7, self.state, 2])
        if (f, c) == (1, 4):
            return bytes([2, 1, 2, 48, 1])
        if (f, c) == (3, 1):
            return bytes([0x23, 0, 1, 1, 0, 7, 0, 1])
        if (f, c) == (3, 2):
            return b"\x08TESTONLY"
        if (f, c) == (48, 1):
            return bytes([23, 0xFF, 0x1F, 0])
        if (f, c) == (48, 2):
            t, v, e, _ = SENSORS[d[0]]
            return struct.pack("<BBb", t, v, e)
        if (f, c) == (48, 3):
            _, v, _, raw = SENSORS[d[0]]
            return struct.pack(bqpsu.VALUE_TYPES[v][0], raw)
        if (f, c) == (49, 1):
            return b"\x02"
        if (f, c) == (49, 2):
            return bytes(3)
        return b"\0"

    def run(self):
        last = None
        try:
            _winapi.ConnectNamedPipe(self.pipe, False)
        except OSError as e:
            if e.winerror != 535:  # client was faster
                raise
        try:
            while True:
                pkt, _ = _winapi.ReadFile(self.pipe, 65)
                now = time.monotonic()
                if last is not None:
                    self.gaps.append(now - last)
                last = now
                if len(pkt) != 65 or pkt[0] or struct.unpack("<H", pkt[-2:])[0] != bqpsu.crc16(pkt[1:-2]):
                    self.bad.append(pkt)
                    continue
                req, f, c = pkt[5:8]
                self.commands.append((f, c))
                if self.mute:
                    continue
                self.reply(0, 48, 3, b"\x63")  # notification: must be skipped
                self.reply(req % 255 + 1, f, c, b"\x63" * 9)  # another client's reply
                self.reply(req, f, c, b"\x63" * 9, corrupt=True)
                self.reply(req, f, c, self.answer(f, c, pkt[8:8 + pkt[1] - 6]))
        except OSError:
            _winapi.CloseHandle(self.pipe)


def run(*args):
    return subprocess.run([sys.executable, os.path.join(ROOT, "bqpsu.py"), *args], capture_output=True,
                          text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                          timeout=30)


class Tests(unittest.TestCase):
    def test_json(self):
        psu = FakePSU()
        p = run("--device", psu.path, "--json")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        r = json.loads(p.stdout)
        self.assertEqual((r["ac_input_power"], r["temperature"], r["v_12v1"]), (471.4, 57, 11.91))
        self.assertEqual((r["dc_output_power"], r["fan_mode"]), (700.2, "Silent (semi-passive)"))
        self.assertNotIn("v_12v2", r)
        self.assertEqual(psu.bad, [])
        self.assertEqual(psu.commands[-1], (1, 2))  # session closed
        self.assertLessEqual(set(psu.commands), bqpsu.READ_ONLY_COMMANDS)

    def test_table_and_info(self):
        p = run("--device", FakePSU().path, "--info")
        self.assertEqual(p.returncode, 0, p.stderr)
        for text in ("TESTONLY", "57 °C", "13413 (3h43m) s", "Single"):
            self.assertIn(text, p.stdout)

    def test_no_reply_times_out(self):
        p = run("--device", FakePSU(mute=True).path)
        self.assertEqual(p.returncode, 3)
        self.assertIn("timeout", p.stderr)

    def test_session_refused(self):
        p = run("--device", FakePSU(state=0).path)
        self.assertEqual(p.returncode, 3)
        self.assertIn("did not grant", p.stderr)

    def test_missing_device(self):
        p = run("--device", r"\\.\pipe\bqpsu-does-not-exist")
        self.assertEqual(p.returncode, 4)
        self.assertNotIn("Traceback", p.stderr)

    def test_second_reader_is_refused(self):
        psu = FakePSU()
        with bqpsu.PSU(psu.path):
            p = run("--device", psu.path)
        self.assertEqual(p.returncode, 3)
        self.assertIn("in use by another", p.stderr)

    def test_write_commands_are_refused(self):
        psu = FakePSU()
        with bqpsu.PSU(psu.path) as p:
            for command in ((49, 4), (3, 5), (2, 1), (52, 1)):
                with self.assertRaises(bqpsu.PSUError):
                    p.command(*command)
        self.assertLessEqual(set(psu.commands), bqpsu.READ_ONLY_COMMANDS)

    def test_interrupted_transfer_is_cleaned_up(self):
        psu = FakePSU()
        with bqpsu.PSU(psu.path) as p:
            for name in ("WaitForSingleObject", "CancelIoEx", "GetOverlappedResult"):
                with self.subTest(name), mock.patch.object(winhid, name, side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        p.dev.read(65, 0.05)
                    self.assertIsNotNone(p.dev.pending)  # memory still referenced
                self.assertEqual(p.serial(), "TESTONLY")  # next transfer recovers
                self.assertIsNone(p.dev.pending)
            with mock.patch.object(winhid, "WaitForSingleObject", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    p.dev.read(65, 0.05)
        self.assertIsNone(p.dev.pending)
        self.assertEqual(psu.commands[-1], (1, 2))  # session still closed

    def test_csv_watch_keepalive_and_ctrl_break(self):
        psu = FakePSU()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "psu.csv")
            p = subprocess.Popen([sys.executable, os.path.join(ROOT, "bqpsu.py"), "--device", psu.path,
                                  "--watch", "3", "--csv", out], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            time.sleep(4.5)
            p.send_signal(__import__("signal").CTRL_BREAK_EVENT)
            _, err = p.communicate(timeout=10)
            with open(out, newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual((p.returncode, err), (0, b""))
        self.assertEqual(len(rows), 2)
        self.assertIn((1, 3), psu.commands)
        self.assertLess(max(psu.gaps), 2)  # session timeout
        self.assertEqual(psu.commands[-1], (1, 2))


if __name__ == "__main__":
    unittest.main()
