"""Firmware WiFi logic (host build of wifi_ctl.cpp with a fake radio/flash/clock). Host results, not hardware."""

import json
import subprocess

import pytest

from .conftest import ROOT

pytestmark = pytest.mark.native
BINARY = ROOT / "build" / "wifi_sim"


@pytest.fixture(scope="module", autouse=True)
def _built():
    subprocess.run(["make", "-C", str(ROOT), "build/wifi_sim"], check=True, capture_output=True)


class Board:
    """Drives ``wifi_sim`` one scenario step at a time."""

    def __init__(self):
        self.proc = subprocess.Popen([str(BINARY)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                     encoding="utf-8", bufsize=1)

    def _send(self, *fields):
        self.proc.stdin.write("\t".join(fields) + "\n")
        self.proc.stdin.flush()

    def net(self, ssid, password=""):
        self._send("NET", ssid, password)

    def stored(self, ssid):
        self._send("STORED", ssid)

    def join(self, ssid, password):
        """A user join that succeeds."""
        self.net(ssid, password)
        assert self.cmd(set_cmd(ssid, password)) == "OK WIFI JOINING"
        self.advance(3000)

    def drop_and_start_rejoin(self):
        self.link(False)
        self.advance(3500)
        assert self.state()[0]["state"] == "joining"

    def boot(self):
        self._send("BOOT")

    def advance(self, ms):
        self._send("ADVANCE", str(ms))

    def scan_net(self, ssid, rssi, ch=6, auth=3):
        self._send("SCAN", ssid, str(rssi), str(ch), str(auth))

    def line(self):
        return self.proc.stdout.readline().strip()

    def link(self, up):
        self._send("LINK", "1" if up else "0")

    def cmd(self, line):
        self._send("CMD", line)
        return self.proc.stdout.readline().strip()

    def state(self):
        self._send("STATE")
        wifi = self.proc.stdout.readline().strip()
        extra = dict(kv.split("=") for kv in self.proc.stdout.readline().split())
        return json.loads(wifi[5:]), extra

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(5)


@pytest.fixture
def board():
    b = Board()
    yield b
    b.close()


def set_cmd(ssid, password):
    return "WIFI SET " + json.dumps({"ssid": ssid, "pass": password})


def assert_hotspot_only(board, state="idle"):
    st, x = board.state()
    assert st["mode"] == "ap" and st["state"] == state and st["ip"] == "192.168.4.1" and st["ssid"] == ""
    assert st["saved"] is False and x["ap"] == "1" and x["apStarts"] == "1"


def test_boot_is_the_hotspot_and_erases_whatever_was_saved(board):
    board.boot()
    assert_hotspot_only(board)                                         # already clean board
    board.stored("OldHome")
    board.net("OldHome", "homepass12")
    board.boot()
    board.advance(60000)                                               # it never joins by itself
    assert_hotspot_only(board)
    assert board.state()[1]["stored"] == "-"


def test_a_joined_network_is_forgotten_at_power_off(board):
    board.boot()
    board.join("Home", "homepass12")
    st, x = board.state()
    assert st["mode"] == "sta" and st["ip"] == "192.168.1.50" and st["rssi"] == -55 and st["saved"] is False
    assert x["ap"] == "1" and x["apStarts"] == "1" and x["stored"] == "-" and x["services"] == "2"
    board.boot()
    board.advance(30000)
    assert_hotspot_only(board)


def test_failed_join_leaves_the_hotspot_up_and_can_be_retried(board):
    board.net("Home", "homepass12")
    board.boot()
    assert board.cmd(set_cmd("Home", "wrongpass12")) == "OK WIFI JOINING"
    assert board.cmd(set_cmd("Home", "homepass12")) == "ERR busy"
    assert board.state()[0]["state"] == "joining" and board.state()[1]["ap"] == "1"
    board.advance(40000)                                               # 4 attempts x ~6 s
    assert_hotspot_only(board, "failed")
    board.join("Home", "homepass12")
    assert board.state()[0]["mode"] == "sta"


@pytest.mark.parametrize("ssid, password, reply", [
    ("", "", "ERR bad-ssid"), ("x" * 33, "", "ERR bad-ssid"), ("x" * 34, "", "ERR bad-ssid"),
    ("x" * 200, "", "ERR bad-ssid"), ("ok", "x" * 200, "ERR bad-pass"),
    ("\u2615" * 20, "", "ERR bad-ssid"), ("ok", "short", "ERR bad-pass"),
    ("ok", "x" * 64, "ERR bad-pass"), ("ok", "", "OK WIFI JOINING"), ("x" * 32, "12345678", "OK WIFI JOINING"),
    ('Caf\u00e9 "Wi-Fi" \\ \u2615', "pa ss word", "OK WIFI JOINING"),
])
def test_set_validation(board, ssid, password, reply):
    board.boot()
    assert board.cmd(set_cmd(ssid, password)) == reply


def test_bad_commands(board):
    board.boot()
    assert board.cmd("WIFI SET not-json") == "ERR bad-json"
    assert board.cmd('WIFI SET {"ssid":"a","pass":"b","x":"y"}') == "ERR bad-json"
    assert board.cmd("WIFI NOPE") == "ERR bad-cmd"
    assert board.cmd("PING") == "NOT-WIFI"


def test_unicode_ssid_roundtrips_through_status(board):
    ssid = "Caf\u00e9\u2615\"x\""   # no spaces: the harness prints the saved name space-separated
    board.net(ssid, "")
    board.boot()
    board.cmd(set_cmd(ssid, ""))
    board.advance(3000)
    st, _ = board.state()
    assert st["ssid"] == ssid and st["mode"] == "sta"


def test_ap_leaves_the_network_and_clear_is_accepted_without_effect(board):
    board.boot()
    board.join("Home", "homepass12")
    assert board.cmd("WIFI CLEAR") == "OK WIFI CLEARED"
    board.advance(1000)
    assert board.state()[0]["mode"] == "sta"
    assert board.cmd("WIFI AP") == "OK WIFI AP 192.168.4.1"
    assert board.state()[0]["mode"] == "sta"                           # leaves ~200 ms after the reply
    board.advance(30000)
    assert_hotspot_only(board)


def test_link_loss_rejoins_once_then_stays_on_the_hotspot(board):
    board.boot()
    board.join("Home", "homepass12")
    board.link(False)
    board.advance(1500)
    board.link(True)                                                   # short glitch: nothing happens
    board.advance(5000)
    assert board.state()[0]["state"] == "idle" and board.state()[0]["mode"] == "sta"
    board.drop_and_start_rejoin()
    board.link(True)
    board.advance(8000)
    assert board.state()[0]["mode"] == "sta" and board.state()[0]["ip"] == "192.168.1.50"
    board.drop_and_start_rejoin()                                      # a later loss gets its own re-join
    board.advance(40000)
    assert_hotspot_only(board, "failed")
    board.link(True)
    board.advance(30000)
    assert_hotspot_only(board, "failed")


# ---- WIFI SCAN (host build; auth numbers: 0 open, 1 wpa, 2 wpa2, 3 wpa3, 4 wpa2-wpa3, 5 enterprise, 6 other)
def scan_result(board, wait=3500):
    assert board.cmd("WIFI SCAN") == "DEFERRED"
    board.advance(wait)
    reply = board.line()
    assert reply.startswith("WIFI SCAN ")
    return json.loads(reply[10:])


def test_scan_lists_sorted_deduped_without_hidden_in_ap_mode(board):
    board.boot()                                                  # hotspot only
    for ssid, rssi, auth in (("Weak", -80, 2), ("Cafe", -60, 0), ("Cafe", -40, 2), ("", -30, 2), ("Uni", -70, 5)):
        board.scan_net(ssid, rssi, 11, auth)
    nets = scan_result(board)
    assert [n["ssid"] for n in nets] == ["Cafe", "Uni", "Weak"]  # strongest first, hidden skipped
    assert nets[0] == {"ssid": "Cafe", "rssi": -40, "ch": 11, "auth": "wpa2"}   # duplicate keeps the strongest
    assert [n["auth"] for n in nets] == ["wpa2", "enterprise", "wpa2"]
    st, x = board.state()
    assert st["mode"] == "ap" and x["ap"] == "1" and x["scanning"] == "0" and x["scanEnds"] == "1"


def test_scan_is_asynchronous_and_works_in_station_mode(board):
    board.net("Home", "homepass1")
    board.boot()
    board.cmd(set_cmd("Home", "homepass1"))
    board.advance(8000)
    board.scan_net("Home", -50, 1, 3)
    assert board.cmd("WIFI SCAN") == "DEFERRED"
    board.advance(1000)                                           # not done yet: no line, and a new scan is refused
    assert board.cmd("WIFI SCAN") == "ERR busy"
    assert board.cmd(set_cmd("Other", "otherpass1")) == "ERR busy"
    assert board.cmd("WIFI AP") == "ERR busy"
    board.advance(2500)
    assert json.loads(board.line()[10:])[0]["auth"] == "wpa3"
    st, _ = board.state()
    assert st["mode"] == "sta" and st["ssid"] == "Home"           # the scan did not disturb the link
    assert board.cmd("WIFI SCAN") == "DEFERRED"                   # a new scan is possible afterwards


def test_scan_refused_while_joining_and_failures_report_scan_failed(board):
    board.net("Home", "homepass1")
    board.boot()
    board.cmd(set_cmd("Home", "homepass1"))
    assert board.cmd("WIFI SCAN") == "ERR busy"
    board.advance(8000)
    board._send("SCANFAIL", "1")
    assert board.cmd("WIFI SCAN") == "ERR scan-failed"


def test_scan_unicode_escapes_and_line_limit(board):
    board.boot()
    hebrew = "ה-iPhone של ניסים בעז"
    nasty = 'a"b\\c\x01d'
    board.scan_net(hebrew, -30)
    board.scan_net(nasty, -35)
    board.scan_net("x" * 32, -36)
    for i in range(60):                                           # more networks than the list holds
        board.scan_net(f"Net{i:02d}-" + "é" * 12, -40 - i)
    assert len(hebrew.encode()) <= 32
    board.cmd("WIFI SCAN")
    board.advance(3500)
    reply = board.line()
    assert len(reply.encode()) < 2048
    nets = json.loads(reply[10:])
    assert nets[0]["ssid"] == hebrew and nets[1]["ssid"] == nasty  # exact round trip
    assert len(nets) <= 20 and [n["rssi"] for n in nets] == sorted((n["rssi"] for n in nets), reverse=True)
    assert nets[-1]["ssid"].startswith("Net")                     # weakest overflow dropped, never half an entry


def test_scan_skips_ssids_that_are_not_valid_utf8(board):
    board.boot()
    board.scan_net("ok", -50)
    board.proc.stdin.flush()
    board.proc.stdin.buffer.write(b"SCAN\tbad\xff\t-10\t1\t2\n")        # a raw 0xFF byte is never valid UTF-8
    board.proc.stdin.buffer.flush()
    nets = scan_result(board)
    assert [n["ssid"] for n in nets] == ["ok"]


def test_scan_times_out_when_the_radio_never_finishes(board):
    board.boot()
    board._send("SCANMS", "60000")
    assert board.cmd("WIFI SCAN") == "DEFERRED"
    board.advance(8500)
    assert board.line() == "ERR scan-failed"


def test_scan_after_a_timeout_works_again(board):
    board.boot()
    board.scan_net("Cafe", -60)
    board._send("SCANMS", "60000")
    assert board.cmd("WIFI SCAN") == "DEFERRED"
    board.advance(8500)
    assert board.line() == "ERR scan-failed"
    board._send("SCANMS", "3000")
    assert [n["ssid"] for n in scan_result(board)] == ["Cafe"]


def test_scan_during_a_rejoin_cancels_it_instead_of_busy(board):
    board.boot()
    board.join("Home", "homepass1")
    board.drop_and_start_rejoin()
    board.scan_net("Cafe", -60, 6, 3)
    assert board.cmd("WIFI SCAN") == "DEFERRED"                   # user intent wins: no ERR busy
    assert_hotspot_only(board)
    board.link(True)
    board.advance(30000)                                          # the cancelled re-join never resumes
    assert board.line().startswith("WIFI SCAN [")
    assert_hotspot_only(board)


@pytest.mark.parametrize("command", ["WIFI AP", set_cmd("Other", "otherpass1")])
def test_other_management_commands_cancel_a_rejoin(board, command):
    board.boot()
    board.join("Home", "homepass1")
    board.drop_and_start_rejoin()
    assert board.cmd(command).startswith("OK WIFI")


def test_user_started_join_still_answers_busy_to_scan(board):
    board.net("Home", "homepass1")
    board.boot()
    assert board.cmd(set_cmd("Home", "homepass1")) == "OK WIFI JOINING"
    assert board.cmd("WIFI SCAN") == "ERR busy"
    assert board.cmd("WIFI CLEAR") == "OK WIFI CLEARED"
    assert board.state()[0]["state"] == "joining"                 # a user join is not cancelled
