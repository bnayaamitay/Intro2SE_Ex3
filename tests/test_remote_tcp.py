"""TCP transport against a fake ESP32: a local socket server bridging to the host C++ build."""

import socket
import subprocess
import threading
from dataclasses import replace

import pytest

from elevator_sim.dispatch import create_dispatcher
from elevator_sim.dispatch.remote import TcpTransport
from elevator_sim.generator import RequestGenerator

from .conftest import run_sim

pytestmark = pytest.mark.native


class FakeEsp32:
    """Accepts one TCP client and forwards every line to the host dispatcher process."""

    def __init__(self, binary):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        conn, _ = self.srv.accept()
        f = conn.makefile("rw", newline="\n")
        for line in f:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
            f.write(self.proc.stdout.readline())
            f.flush()
        conn.close()

    def close(self):
        self.proc.kill()
        self.srv.close()


def test_simulation_over_tcp_matches_local(native_binary, cfg):
    esp = FakeEsp32(native_binary)
    try:
        c = cfg.with_overrides(remote=replace(cfg.remote, host="127.0.0.1", port=esp.port))
        reqs = RequestGenerator(c).generate(0, 600)
        _, local = run_sim(c, reqs, "mci", "none")
        _, remote = run_sim(c, reqs, "mci", "tcp")
        assert remote.algorithm == "mci@esp32"
        assert [p.car_id for p in remote.passengers] == [p.car_id for p in local.passengers]
        assert remote.metrics.total_journey_s == pytest.approx(local.metrics.total_journey_s)
    finally:
        esp.close()


def test_unreachable_esp_raises():
    with pytest.raises(ConnectionError):
        TcpTransport("127.0.0.1", 1, timeout=0.2, retries=1)


def test_unknown_remote_algorithm(cfg, native_binary):
    with pytest.raises(ValueError):
        create_dispatcher(cfg, "telepathy", "subprocess")
