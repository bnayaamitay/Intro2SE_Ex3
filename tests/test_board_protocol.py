"""WIFI* protocol helpers, the provisioner (fake channel + fake clock), serial/macOS adapters."""

import json
import subprocess

import pytest

from elevator_sim.board.channel import SerialChannel
from elevator_sim.board.discovery import BoardInfo, load_last_known, resolve_mdns, save_last_known
from elevator_sim.board.host_wifi import MacNetworksetup, NullHostWifi
from elevator_sim.board.protocol import (
    BoardError,
    cmd_wifi_set,
    parse_error,
    parse_wifi_status,
    validate_credentials,
)
from elevator_sim.board.provisioner import BoardProvisioner


def status_line(mode="sta", state="idle", ip="10.0.0.9", ssid="Home"):
    return "WIFI " + json.dumps({"mode": mode, "state": state, "ssid": ssid, "ip": ip, "rssi": -50,
                                 "saved": True, "host": "smartelevator.local"})


# ------------------------------------------------------------------ protocol
def test_set_command_escapes_quotes_spaces_and_unicode():
    line = cmd_wifi_set('My "Home" Wi-Fi ☕', "pa ss\\word1")
    assert line.startswith("WIFI SET ")
    assert json.loads(line[9:]) == {"ssid": 'My "Home" Wi-Fi ☕', "pass": "pa ss\\word1"}


@pytest.mark.parametrize("ssid, password, code", [
    ("", "", "bad-ssid"), ("x" * 33, "", "bad-ssid"), ("é" * 17, "", "bad-ssid"),    # 34 bytes
    ("ok", "1234567", "bad-pass"), ("ok", "x" * 64, "bad-pass"),
])
def test_validate_rejects_what_the_firmware_rejects(ssid, password, code):
    with pytest.raises(BoardError) as err:
        validate_credentials(ssid, password)
    assert err.value.code == code


@pytest.mark.parametrize("ssid, password", [("x" * 32, ""), ("ok", "12345678"), ("ok", "x" * 63), ("é" * 16, "")])
def test_validate_accepts_limits(ssid, password):
    validate_credentials(ssid, password)


def test_parse_status_and_errors():
    st = parse_wifi_status(status_line())
    assert st.joined and st.ip == "10.0.0.9" and st.host == "smartelevator.local"
    assert not parse_wifi_status(status_line(state="joining", ip="")).joined
    assert parse_error("ERR busy").code == "busy" and parse_error("OK") is None
    assert "another computer" in str(parse_error("ERR busy"))
    with pytest.raises(BoardError):
        parse_wifi_status("ERR bad-cmd")
    with pytest.raises(ValueError):
        parse_wifi_status("PONG x")


# ------------------------------------------------------------------ provisioner
class FakeChannel:
    def __init__(self, replies):
        self.replies, self.sent, self.closed = list(replies), [], False

    def request(self, line, timeout=3.0):
        self.sent.append(line)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def provisioner(boards, clock=None):
    clock = clock or FakeClock()
    seen = []
    return BoardProvisioner(lambda hint: seen.append(hint) or boards, clock.now, clock.sleep), seen


def test_join_never_reports_another_board_on_the_network():
    prov, _ = provisioner([BoardInfo("10.0.0.7", 5005, "PONG other", 1.0)])
    with pytest.raises(TimeoutError, match="cannot reach it"):
        prov.join_network(FakeChannel(["OK WIFI JOINING", status_line()]), "Home", "secret123")


def test_networksetup_timeout_does_not_show_the_password():
    def fake_run(args, **_kwargs):
        if args[1] == "-listallhardwareports":
            return subprocess.CompletedProcess(args, 0, "Hardware Port: Wi-Fi\nDevice: en0\n", "")
        raise subprocess.TimeoutExpired(args, 30)
    with pytest.raises(RuntimeError) as err:
        MacNetworksetup(run=fake_run).join("Home", "hunter2hunter2")
    assert "hunter2hunter2" not in str(err.value)
    assert err.value.__suppress_context__


def test_join_success_over_serial_then_discovery():
    board = BoardInfo("10.0.0.9", 5005, "PONG x", 3.0)
    prov, hints = provisioner([board])
    ch = FakeChannel(["OK WIFI JOINING", status_line(state="joining", ip=""), status_line()])
    progress = []
    assert prov.join_network(ch, "Home", "secret123", progress.append) == board
    assert ch.sent[0].startswith("WIFI SET ") and ch.sent[1:] == ["WIFI?", "WIFI?"]
    assert hints == ["10.0.0.9"] and len(progress) >= 3


def test_join_failure_reports_hotspot_fallback():
    prov, _ = provisioner([])
    ch = FakeChannel(["OK WIFI JOINING", status_line(mode="ap", state="failed", ip="192.168.4.1")])
    with pytest.raises(BoardError) as err:
        prov.join_network(ch, "Home", "wrongpass1")
    assert err.value.code == "join-failed" and "hotspot" in str(err.value)


def test_a_drop_reopens_the_hotspot_and_returns_the_station_address():
    other = BoardInfo("10.0.0.7", 5005, "PONG other", 1.0)
    hotspot = BoardInfo("192.168.4.1", 5005, "PONG x", 1.0)
    board = BoardInfo("10.0.0.9", 5005, "PONG x", 3.0)
    prov, hints = provisioner([hotspot, other, board])
    first = _tcp_channel(["OK WIFI JOINING", ConnectionResetError()])
    last = FakeChannel([status_line(state="joining", ip=""), status_line()])
    links = [FakeChannel([ConnectionRefusedError()]), FakeChannel(["ERR busy"]), last]
    assert prov.join_network(first, "Home", "secret123", reopen=lambda: links.pop(0)) == board
    assert hints == ["10.0.0.9"] and not links and last.sent == ["WIFI?", "WIFI?"]


def test_the_hotspot_address_is_never_reported_as_joined():
    prov, _ = provisioner([BoardInfo("192.168.4.1", 5005, "PONG x", 1.0)])
    with pytest.raises(TimeoutError, match="cannot reach it"):
        prov.join_network(FakeChannel(["OK WIFI JOINING", status_line()]), "Home", "secret123")
    with pytest.raises(TimeoutError, match="result is unknown"):
        prov.join_network(_tcp_channel(["OK WIFI JOINING", ConnectionError("closed")]), "Home", "secret123")
    with pytest.raises(BoardError) as err:
        prov.join_network(FakeChannel(["OK WIFI JOINING", status_line(ip="192.168.4.7")]), "Home", "secret123")
    assert err.value.code == "subnet-clash" and "direct" in str(err.value)


def test_join_times_out_after_30_virtual_seconds_and_rejects_bad_input_without_sending():
    clock = FakeClock()
    prov, _ = provisioner([], clock)
    ch = FakeChannel(["OK WIFI JOINING"] + [status_line(state="joining", ip="")] * 40)
    with pytest.raises(TimeoutError):
        prov.join_network(ch, "Home", "secret123")
    assert 29 <= clock.t <= 32
    quiet = FakeChannel([])
    with pytest.raises(BoardError):
        prov.join_network(quiet, "Home", "short")
    assert quiet.sent == []


def test_join_surfaces_busy_and_leave_command():
    prov, _ = provisioner([])
    with pytest.raises(BoardError) as err:
        prov.join_network(FakeChannel(["ERR busy"]), "Home", "")
    assert err.value.code == "busy"
    assert prov.start_hotspot(FakeChannel(["OK WIFI AP 192.168.4.1"])) == "192.168.4.1"


# ------------------------------------------------------------------ adapters
class FakePort:
    def __init__(self, lines):
        self.lines, self.written, self.closed = [ln.encode() + b"\n" for ln in lines], b"", False

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.written += data

    def flush(self):
        pass

    def readline(self):
        return self.lines.pop(0) if self.lines else b""

    def close(self):
        self.closed = True


def test_serial_channel_skips_board_log_lines_and_times_out():
    port = FakePort(["[stats] requests=0", "", "PONG SmartElevatorESP32 2.0.0"])
    ch = SerialChannel(lambda: port, boot_wait=0)
    assert ch.request("PING") == "PONG SmartElevatorESP32 2.0.0" and port.written == b"PING\n"
    ch.close()
    assert port.closed
    with pytest.raises(TimeoutError):
        SerialChannel(lambda: FakePort([]), boot_wait=0).request("PING", timeout=0.05)


def test_open_serial_sets_dtr_rts_low_before_opening(monkeypatch):
    import sys
    import types
    calls = []

    class Port:
        def __init__(self):
            object.__setattr__(self, "_d", {})

        def __setattr__(self, k, v):
            calls.append((k, v))

        def open(self):
            calls.append(("open", None))
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=Port))
    from elevator_sim.board.channel import open_serial
    open_serial("/dev/cu.usbmodem1")
    names = [c[0] for c in calls]
    assert names.index("dtr") < names.index("open") and names.index("rts") < names.index("open")
    assert ("dtr", False) in calls and ("rts", False) in calls


def test_macos_networksetup_uses_argv_lists_without_a_shell_and_never_logs_the_password(caplog):
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        out = "Hardware Port: Ethernet\nDevice: en5\n\nHardware Port: Wi-Fi\nDevice: en0\n"
        return subprocess.CompletedProcess(argv, 0, stdout=out if "-listallhardwareports" in argv else "", stderr="")
    wifi = MacNetworksetup(fake_run)
    wifi.join("SmartElevator-ESP32", "elevator123")
    argv, kw = calls[-1]
    assert argv == ["networksetup", "-setairportnetwork", "en0", "SmartElevator-ESP32", "elevator123"]
    assert not kw.get("shell") and "elevator123" not in caplog.text
    failing = MacNetworksetup(lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, stdout="Hardware Port: Wi-Fi\nDevice: en0\n" if "-listallhardwareports" in argv
        else "Failed to join network x.", stderr=""))
    with pytest.raises(RuntimeError, match="could not join"):
        failing.join("x", "elevator123")
    with pytest.raises(RuntimeError):
        NullHostWifi().join("x", "y")


def test_last_known_address_roundtrip_and_bad_files(tmp_path):
    path = tmp_path / "board.json"
    assert load_last_known(path) is None
    save_last_known("10.0.0.9", path)
    assert load_last_known(path) == "10.0.0.9"
    path.write_text("not json")
    assert load_last_known(path) is None


def test_resolve_mdns_returns_none_for_an_unknown_name():
    assert resolve_mdns("does-not-exist.invalid", timeout=2.0) is None


# ------------------------------------------------------------------ a join whose link drops (hotspot over TCP)
def _tcp_channel(replies):
    ch = FakeChannel(replies)
    ch.link_drops = True
    return ch


def test_tcp_hotspot_wrong_password_reports_join_failed():
    prov, _ = provisioner([])                                # nothing found on the network
    ch = _tcp_channel(["OK WIFI JOINING", ConnectionResetError("reset by peer")])
    back_on_hotspot = FakeChannel([ConnectionRefusedError(), status_line(mode="ap", state="failed", ip="")])
    with pytest.raises(BoardError) as exc:
        prov.join_network(ch, "Home", "wrongpass1", reopen=lambda: back_on_hotspot)
    assert exc.value.code == "join-failed"


def test_tcp_drop_with_unreachable_board_says_the_result_is_unknown():
    prov, _ = provisioner([])
    ch = _tcp_channel(["OK WIFI JOINING", ConnectionResetError("reset by peer")])

    def never():
        raise ConnectionRefusedError()
    with pytest.raises(TimeoutError, match="result is unknown"):
        prov.join_network(ch, "Home", "secret123", reopen=never)
    with pytest.raises(TimeoutError, match="result is unknown"):
        prov.join_network(_tcp_channel(["OK WIFI JOINING", ConnectionResetError()]), "Home", "secret123")


def test_tcp_drop_then_board_joined_but_not_found_says_unreachable():
    prov, _ = provisioner([])
    ch = _tcp_channel(["OK WIFI JOINING", ConnectionResetError()])
    joined = FakeChannel([status_line()])
    with pytest.raises(TimeoutError, match="at 10.0.0.9 but this computer cannot reach it"):
        prov.join_network(ch, "Home", "secret123", reopen=lambda: joined)


def test_usb_read_timeout_during_join_is_an_error_not_a_link_drop():
    prov, _ = provisioner([])
    ch = SerialChannel.__new__(SerialChannel)                # only the class attribute matters here
    fake = FakeChannel(["OK WIFI JOINING", TimeoutError("the board did not answer on the USB port")])
    fake.link_drops = ch.link_drops
    with pytest.raises(TimeoutError) as exc:
        prov.join_network(fake, "Home", "wrongpass1")
    assert "joined the network" not in str(exc.value)


def test_plain_channel_timeout_is_not_a_link_drop():
    prov, _ = provisioner([])
    ch = FakeChannel(["OK WIFI JOINING", TimeoutError("no answer")])
    with pytest.raises(TimeoutError, match="no answer"):
        prov.join_network(ch, "Home", "wrongpass1")


# ------------------------------------------------------------------ WIFI SCAN
def scan_line(items):
    return "WIFI SCAN " + json.dumps(items, ensure_ascii=False)


def test_scan_networks_parses_unicode_auth_and_signal_bars():
    from elevator_sim.board.protocol import cmd_wifi_scan
    hebrew = "ה-iPhone של ניסים בעז"
    ch = FakeChannel([scan_line([
        {"ssid": hebrew, "rssi": -48, "ch": 6, "auth": "wpa2"},
        {"ssid": 'Say "hi"\\', "rssi": -62, "ch": 1, "auth": "open"},
        {"ssid": "Campus", "rssi": -71, "ch": 11, "auth": "enterprise"},
        {"ssid": "Odd", "rssi": -90, "ch": 3, "auth": "wep-ish"},
    ])])
    nets = provisioner([])[0].scan_networks(ch)
    assert ch.sent == [cmd_wifi_scan()] == ["WIFI SCAN"]
    assert [n.ssid for n in nets] == [hebrew, 'Say "hi"\\', "Campus", "Odd"]
    assert [n.bars for n in nets] == [4, 3, 2, 1]
    assert nets[1].is_open and nets[2].is_enterprise and not nets[0].is_open
    assert nets[3].auth == "other" and nets[0].channel == 6


def test_scan_networks_empty_malformed_entries_and_errors():
    prov = provisioner([])[0]
    assert prov.scan_networks(FakeChannel(["WIFI SCAN []"])) == []
    nets = prov.scan_networks(FakeChannel([scan_line([{"ssid": "ok", "rssi": -50}, {"rssi": -1}, "junk",
                                                      {"ssid": "", "rssi": -2}, {"ssid": "bad", "rssi": "x"}])]))
    assert [n.ssid for n in nets] == ["ok"]
    for reply, code in (("ERR busy", "busy"), ("ERR scan-failed", "scan-failed"), ("ERR bad-cmd", "bad-cmd")):
        with pytest.raises(BoardError) as err:
            prov.scan_networks(FakeChannel([reply]))
        assert err.value.code == code
    for bad in ("WIFI {}", "WIFI SCAN {oops", "WIFI SCAN {}"):
        with pytest.raises(ValueError):
            prov.scan_networks(FakeChannel([bad]))


def test_scan_uses_a_long_timeout():
    seen = []

    class Spy(FakeChannel):
        def request(self, line, timeout=3.0):
            seen.append(timeout)
            return super().request(line, timeout)
    provisioner([])[0].scan_networks(Spy(["WIFI SCAN []"]))
    assert seen[0] >= 8


BANNER = ["ESP-ROM:esp32c6-20220919", "Build:Sep 19 2022", "rst:0x15 (USB_UART_HPSYS),boot:0x1c (SPI_FAST_FLASH_BOOT)",
          "SPIWP:0xee", "mode:DIO, clock div:2", "load:0x4086c410,len:0xd2c", "entry 0x4086c41a"]


def test_serial_channel_waits_for_the_reboot_and_never_takes_rom_lines_for_a_reply():
    port = FakePort(BANNER + ["[boot] Smart Elevator Dispatcher 2.0.0 ready", "[wifi] joining Home",
                              "[stats] requests=0", "WIFI SCAN []"])
    ch = SerialChannel(lambda: port, boot_wait=1.0)
    assert len(port.lines) == 3                               # everything up to "[boot] ... ready" was consumed
    assert ch.request("WIFI SCAN") == "WIFI SCAN []"


def test_serial_channel_ignores_banner_lines_that_arrive_after_the_request():
    port = FakePort(BANNER + ["[stats] x", "ERR busy"])
    assert SerialChannel(lambda: port, boot_wait=0).request("WIFI SCAN") == "ERR busy"


def test_serial_channel_without_a_reboot_continues_after_the_boot_wait():
    port = FakePort([])
    ch = SerialChannel(lambda: port, boot_wait=0.05)          # silent board: no "[boot]" line, no error
    port.lines.append(b"PONG SmartElevatorESP32 2.0.0\n")
    assert ch.request("PING") == "PONG SmartElevatorESP32 2.0.0"


@pytest.mark.parametrize("line,ok", [("PONG x", True), ("OK WIFI AP 1", True), ("ERR busy", True), ("WIFI {}", True),
                                     ("STATS {}", True), ("{\"a\":1}", True), ("ESP-ROM:esp32c6", False),
                                     ("rst:0x1", False), ("[boot] ready", False), ("", False)])
def test_is_protocol_reply(line, ok):
    from elevator_sim.board.channel import is_protocol_reply
    assert is_protocol_reply(line) is ok
