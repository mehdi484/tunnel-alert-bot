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


ACCEL = """ ifname |   username    | calling-sid |    ip     | type | comp | state  |  uptime
--------+---------------+-------------+-----------+------+------+--------+----------
 sstp0  | mikrotik-iran | 127.0.0.1   | 10.67.0.3 | sstp |      | active | 12:10:06
 l2tp1  | office        | 5.6.7.8     | 10.67.0.9 | l2tp |      | start  | 00:00:02
"""


class FakeRun:
    def __init__(self, outputs):
        self.outputs, self.calls = outputs, []

    def __call__(self, cmd, timeout):
        self.calls.append(cmd)
        for key, val in self.outputs.items():
            if key in " ".join(cmd):
                return val
        return 1, ""


class ConnectionChecksTest(unittest.TestCase):
    def setUp(self):
        self._run, self._which = ta._run, ta.shutil.which

    def tearDown(self):
        ta._run, ta.shutil.which = self._run, self._which

    def fake(self, outputs, which=("accel-cmd", "swanctl", "snmpwalk", "iw")):
        ta._run = FakeRun(outputs)
        ta.shutil.which = lambda name: "/usr/bin/" + name if name in which else None

    def test_ppp_accel(self):
        self.fake({"accel-cmd": (0, ACCEL)})
        ok, detail = ta.check_ppp({"username": "mikrotik-iran"})
        self.assertTrue(ok)
        self.assertEqual(detail, "sstp mikrotik-iran 10.67.0.3 active, up 12:10:06")
        self.assertFalse(ta.check_ppp({"username": "office"})[0])  # not active yet
        self.assertTrue(ta.check_ppp({"peer_ip": "10.67.0.3"})[0])
        ok, detail = ta.check_ppp({"username": "nobody"})
        self.assertFalse(ok)
        self.assertIn("no accel-ppp session", detail)

    def test_ppp_pppd_peer(self):
        self.fake({"addr show": (0, "5: ppp0    inet 10.0.0.1 peer 10.0.0.2/32 scope global ppp0")}, which=())
        self.assertTrue(ta.check_ppp({"peer_ip": "10.0.0.2"})[0])
        self.assertFalse(ta.check_ppp({"peer_ip": "10.0.0.20"})[0])

    def test_openvpn_status_versions(self):
        v1 = ("OpenVPN CLIENT LIST\nUpdated,2026-12-08 10:00:00\n"
              "Common Name,Real Address,Bytes Received,Bytes Sent,Connected Since\n"
              "router1,1.2.3.4:5555,100,200,2026-12-08 09:00:00\nROUTING TABLE\n")
        v2 = "HEADER,CLIENT_LIST,...\nCLIENT_LIST,router2,1.2.3.5:1194,10.8.0.6,,1,2,2026-12-08 09:30:00,1\n"
        v3 = "CLIENT_LIST\trouter3\t1.2.3.6:1194\t10.8.0.7\t\t1\t2\t2026-12-08 09:45:00\t1\n"
        self.assertIn("router1", ta.openvpn_clients(v1))
        self.assertEqual(ta.openvpn_clients(v2)["router2"][0], "1.2.3.5:1194")
        self.assertEqual(ta.openvpn_clients(v3)["router3"][1], "2026-12-08 09:45:00")
        d = tempfile.mkdtemp()
        path = os.path.join(d, "status.log")
        with open(path, "w") as f:
            f.write(v2)
        self.assertTrue(ta.check_openvpn({"common_name": "router2", "status_file": path})[0])
        self.assertFalse(ta.check_openvpn({"common_name": "router9", "status_file": path})[0])
        os.utime(path, (0, 0))
        ok, detail = ta.check_openvpn({"common_name": "router2", "status_file": path})
        self.assertFalse(ok)
        self.assertIn("not updated", detail)

    def test_ipsec(self):
        self.fake({"swanctl": (0, "site-b: #3, ESTABLISHED, IKEv2\n  child: INSTALLED")})
        self.assertTrue(ta.check_ipsec({"name": "site-b"})[0])
        self.fake({"swanctl": (0, "")})
        self.assertFalse(ta.check_ipsec({"name": "site-b"})[0])

    def test_wifi(self):
        self.fake({"link": (0, "Connected to aa:bb (on wlan0)\n\tSSID: Routic\n\tsignal: -61 dBm\n")})
        self.assertEqual(ta.check_wifi({"interface": "wlan0"}), (True, "wlan0: Routic, -61 dBm"))
        self.assertFalse(ta.check_wifi({"interface": "wlan0", "min_signal": "-55"})[0])
        self.fake({"link": (0, "Not connected.")})
        self.assertFalse(ta.check_wifi({"interface": "wlan0"})[0])
        self.fake({"station dump": (0, "Station aa (on wlan0)\nStation bb (on wlan0)\n")})
        self.assertEqual(ta.check_wifi({"interface": "wlan0", "mode": "ap"}), (True, "wlan0: 2 client(s)"))

    def test_radio_mikrotik(self):
        self.fake({
            "14988.1.1.1.1.1.4": (0, ".1.3.6.1.4.1.14988.1.1.1.1.1.4.5 -63"),
            "14988.1.1.1.2.1.3": (0, ""),
        })
        self.assertEqual(ta.check_radio({"host": "10.0.0.5"}), (True, "10.0.0.5: 1 link(s), signal -63 dBm"))
        self.assertFalse(ta.check_radio({"host": "10.0.0.5", "min_signal": "-60"})[0])
        self.fake({"14988": (0, ".1.3.6.1.4.1.14988.1.1.1.1.1.4.5 0")})
        self.assertEqual(ta.check_radio({"host": "10.0.0.5"}), (False, "10.0.0.5: radio has no wireless link"))

    def test_radio_ubiquiti_and_timeout(self):
        self.fake({
            "41112.1.4.5.1.5": (0, ".1.3.6.1.4.1.41112.1.4.5.1.5.1 -58"),
            "41112.1.4.5.1.15": (0, ".1.3.6.1.4.1.41112.1.4.5.1.15.1 1"),
        })
        self.assertTrue(ta.check_radio({"host": "r", "vendor": "ubiquiti"})[0])
        self.fake({"snmpwalk": (1, "Timeout: No Response from 10.0.0.5:161")})
        ok, detail = ta.run_check("radio", {"host": "10.0.0.5"})
        self.assertFalse(ok)
        self.assertIn("no SNMP answer", detail)

    def test_snmp_interface(self):
        self.fake({
            "31.1.1.1.1": (0, '.1.3.6.1.2.1.31.1.1.1.1.1 "ether1"\n.1.3.6.1.2.1.31.1.1.1.1.14 "sstp-out1"'),
            "2.2.1.8.14": (0, ".1.3.6.1.2.1.2.2.1.8.14 7"),
            "2.2.1.8.1": (0, ".1.3.6.1.2.1.2.2.1.8.1 1"),
        })
        self.assertEqual(ta.check_snmp_interface({"host": "rt", "interface": "ether1"}), (True, "rt ether1: up"))
        self.assertEqual(ta.check_snmp_interface({"host": "rt", "interface": "sstp-out1"}),
                         (False, "rt sstp-out1: lowerLayerDown"))
        self.assertFalse(ta.check_snmp_interface({"host": "rt", "interface": "lte1"})[0])



class DeviceAndScheduleTest(unittest.TestCase):
    def setUp(self):
        self._run = ta._run

    def tearDown(self):
        ta._run = self._run

    def test_device_on_several_addresses(self):
        replies = {"10.66.0.2": "3 packets transmitted, 0 received, 100% packet loss",
                   "10.67.0.3": "3 packets transmitted, 3 received, 0% packet loss\nrtt min/avg/max/mdev = 1.0/41.5/50.0/1.0 ms",
                   "router.example.com": "3 packets transmitted, 0 received"}
        ta._run = lambda cmd, timeout: (0, replies[cmd[-1]])
        ok, detail = ta.check_ping({"host": "10.66.0.2, 10.67.0.3, router.example.com"})
        self.assertTrue(ok)
        self.assertEqual(detail, "10.67.0.3: 3/3 replies, 42 ms; no answer from 10.66.0.2, router.example.com")
        ok, detail = ta.check_ping({"host": "10.66.0.2, router.example.com"})
        self.assertEqual((ok, detail), (False, "no answer from 10.66.0.2, router.example.com"))

    def test_per_check_interval_and_group_follows_fastest(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "c.ini")
        with open(path, "w") as f:
            f.write(textwrap.dedent("""
                [telegram]
                token = 1:x
                chat_id = 1
                [general]
                interval = 30
                [check:router]
                type = ping
                host = 10.0.0.1, 10.0.0.2
                interval = 5
                [check:site]
                type = tcp
                host = 1.2.3.4
                port = 443
                [check:both]
                type = any
                checks = router, site
            """))
        s = ta.Settings(path)
        self.assertEqual([c.interval for c in s.checks], [5, 30, 5])
        s.state_file = os.path.join(d, "state.json")
        m = ta.Monitor(s)
        ta._run = lambda cmd, timeout: (0, "2 packets transmitted, 0 received")
        router = s.checks[0]
        res = m.run_checks([router, s.checks[2]])
        self.assertEqual(set(res), {"router"})  # group waits until every member has a result
        m.latest["site"] = (True, "open")
        res = m.run_checks([router, s.checks[2]])
        self.assertEqual(res["both"][0], True)
        self.assertEqual(m.evaluate({"router": res["router"]}, 0), [])  # other checks untouched
        self.assertIsNone(m.states["site"].ok)


if __name__ == "__main__":
    unittest.main()
