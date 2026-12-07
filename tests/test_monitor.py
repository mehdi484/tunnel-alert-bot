import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tunnel_alert as ta  # noqa: E402

BASE = """
[telegram]
token = 123:abc
chat_id = 111, -100222
[general]
server_name = test-box
language = en
interval = 10
fail_threshold = 3
recover_threshold = 2
remind_every = {remind}
state_file = {state}
[check:wg]
label = Main tunnel
type = wireguard
silent = {silent}
[check:backup]
type = ping
host = 10.0.0.1
silent = {silent}
[check:paths]
label = All paths
type = any
checks = wg, backup
"""


def settings(remind=0, silent="false"):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "config.ini")
    with open(path, "w", encoding="utf-8") as f:
        f.write(BASE.format(remind=remind, silent=silent, state=os.path.join(d, "state.json")))
    return ta.Settings(path)


def round_(m, now, wg, backup):
    results = {"wg": (wg, "wg detail"), "backup": (backup, "ping detail")}
    results["paths"] = (wg or backup, "group")
    return m.evaluate(results, now)


class MonitorTest(unittest.TestCase):
    def test_down_after_threshold_then_up_with_duration(self):
        m = ta.Monitor(settings())
        self.assertEqual(round_(m, 0, True, True), [])
        self.assertEqual(round_(m, 10, True, True), [])
        self.assertEqual(round_(m, 20, False, True), [])
        self.assertEqual(round_(m, 30, False, True), [])
        msgs = round_(m, 40, False, True)
        self.assertEqual(len(msgs), 1)
        self.assertIn("Main tunnel is DOWN", msgs[0])
        self.assertEqual(round_(m, 50, False, True), [])  # no repeat
        self.assertEqual(round_(m, 140, True, True), [])  # first ok, not yet recovered
        msgs = round_(m, 150, True, True)
        self.assertEqual(len(msgs), 1)
        self.assertIn("back UP", msgs[0])
        self.assertIn("2 min", msgs[0])  # 20 -> 140

    def test_silent_members_and_group(self):
        m = ta.Monitor(settings(silent="true"))
        for t in (0, 10):
            round_(m, t, True, True)
        for t in (20, 30, 40):
            self.assertEqual(round_(m, t, False, True), [])  # backup still up: no alert
        out = []
        for t in (50, 60, 70):
            out += round_(m, t, False, False)
        self.assertEqual(len(out), 1)
        self.assertIn("All paths is DOWN", out[0])

    def test_reminder(self):
        m = ta.Monitor(settings(remind=60))
        out = []
        for t in range(0, 200, 10):
            out += round_(m, t, False, True)
        self.assertTrue(any("still down" in x for x in out))

    def test_mute(self):
        m = ta.Monitor(settings())
        reply = m.handle_message({"text": "/mute 5", "chat": {"id": 111}}, now=0)
        self.assertIn("5 minutes", reply)
        out = []
        for t in (0, 10, 20):
            out += round_(m, t, False, True)
        self.assertEqual(out, [])

    def test_state_survives_restart(self):
        s = settings()
        m = ta.Monitor(s)
        for t in (0, 10, 20):
            round_(m, t, False, True)
        m.save_state()
        m2 = ta.Monitor(s)
        self.assertEqual(m2.states["wg"].status, "down")
        self.assertEqual(round_(m2, 100, True, True), [])
        self.assertIn("back UP", round_(m2, 110, True, True)[0])

    def test_commands_only_for_allowed_chats(self):
        m = ta.Monitor(settings())
        self.assertIsNone(m.handle_message({"text": "/status", "chat": {"id": 999}}))
        self.assertIn("999", m.handle_message({"text": "/id", "chat": {"id": 999}}))
        self.assertIn("Status of test-box", m.handle_message({"text": "/status@bot", "chat": {"id": -100222}}))


class HelpersTest(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(ta.fmt_duration(42), "42 s")
        self.assertEqual(ta.fmt_duration(3725), "1 h 2 min")
        self.assertEqual(ta.fmt_duration(90061, "fa"), "1 روز و 1 ساعت")

    def test_status_matches(self):
        self.assertTrue(ta.status_matches(301, "200-399"))
        self.assertFalse(ta.status_matches(500, "200-399"))
        self.assertTrue(ta.status_matches(204, "200, 204"))

    def test_config_errors(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "c.ini")
        with open(path, "w") as f:
            f.write(textwrap.dedent("""
                [telegram]
                token =
                [check:x]
                type = ping
                [check:g]
                type = any
                checks = nope
            """))
        with self.assertRaises(ta.ConfigError) as e:
            ta.Settings(path)
        msg = str(e.exception)
        self.assertIn("token is empty", msg)
        self.assertIn("'host' is required", msg)
        self.assertIn("'nope' is not", msg)

    def test_example_config_is_valid(self):
        example = os.path.join(os.path.dirname(__file__), "..", "config.example.ini")
        s = ta.Settings(example)
        self.assertGreater(len(s.checks), 5)


if __name__ == "__main__":
    unittest.main()
