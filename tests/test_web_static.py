"""The static page: offline only, consistent ids and imports, and the pure view model (when jsc exists)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from elevator_sim.cli import build_parser
from elevator_sim.web.server import FILES, STATIC

OWN = ["index.html", "app.css", "app.js", "connect.js", "panels.js", "scene.js", "viewmodel.js"]
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_every_served_file_exists_and_every_file_is_served():
    assert all((STATIC / name).is_file() for name in FILES.values())
    assert set(OWN) <= set(FILES.values())


def test_the_page_needs_no_network():
    assert not [name for name in OWN if re.search(r"https?://|@import", read(name))]


def test_imports_and_element_ids_resolve():
    ids = set(re.findall(r'id="([\w-]+)"', read("index.html")))
    for name in ("app.js", "panels.js", "connect.js"):
        source = read(name)
        assert set(re.findall(r'\$\("([\w-]+)"\)', source)) <= ids, name
        for target in re.findall(r'from "\./([^"]+)"', source):
            assert (STATIC / target).is_file()


def test_the_no_webgl_message_starts_the_classic_window():
    """Without ``--classic`` the command would only open this page again."""
    command = re.search(r'id="nogl".*?<code>python -m elevator_sim ([^<]+)</code>', read("index.html")).group(1)
    assert build_parser().parse_args(command.split()).classic


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScript engine")
def test_view_model(tmp_path):
    script = tmp_path / "check.mjs"
    script.write_text(f'''
import * as vm from "{STATIC / 'viewmodel.js'}";
const car = (id, score) => ({{ id, score, wait: 1, journey: 2 }});
const d = {{ mode: "mci", winner: "E2", cars: [car("E1", 9), car("E2", 4), car("E3", null)] }};
const {{ cards, sentence }} = vm.describeDecision(d);
const text = sentence.map((p) => (Array.isArray(p) ? p[0] : p)).join("");
const queue = new vm.HoldQueue(1.2);
queue.push("a"); const first = queue.next(10); queue.push("b"); queue.push("c");
const held = queue.next(10.5), later = queue.next(11.3);
const moved = vm.interpolateCars([{{ y: 0, door: 0 }}], [{{ y: 2, door: 1 }}], 0.5)[0].y;
print(JSON.stringify([cards.map((c) => c.winner), cards[2].value, text.includes("5.0 more"),
  first, held, later, queue.skipped, vm.fmtClock(61), moved]));
''', encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, timeout=30, check=True)
    assert out.stdout.strip() == '[[false,true,false],"not eligible",true,"a",null,"c",1,"07:01:01",1]'


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScript engine")
def test_bars_show_the_gap_to_the_winner(tmp_path):
    script = tmp_path / "gaps.mjs"
    script.write_text(f'''
import * as vm from "{STATIC / 'viewmodel.js'}";
const car = (id, score) => ({{ id, score, wait: 1, journey: 2 }});
const d = {{ mode: "mci", winner: "E2", cars: [car("E1", 60.8), car("E2", 60.3), car("E3", null)] }};
const {{ cards, scale }} = vm.describeDecision(d);
print(JSON.stringify([scale, cards.map((c) => c.gapText), cards[1].fraction, vm.barScale(12.9), vm.barScale(0)]));
''', encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, timeout=30, check=True)
    assert out.stdout.strip() == '[0.5,["+0.5","best",""],0,20,0.5]'


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScript engine")
def test_auto_scan_once_per_connection_never_after_a_join_and_honest_hint(tmp_path):
    script = tmp_path / "scan.mjs"
    script.write_text(f'''
import * as vm from "{STATIC / 'viewmodel.js'}";
const link = (more) => ({{ state: "connected", busy: false, scanned: false, scan: "", networks: [], ...more }});
const auto = new vm.AutoScan();
const see = (l) => {{ auto.observe(l); return auto.take(l); }};
const lost = link({{ state: "lost" }}), listed = link({{ scanned: true, networks: [1] }});
const takes = [link({{ busy: true }}), link(), link({{ scan: "failed" }}), link(), lost, link(), link(),
  lost, listed, listed, lost, link({{ joined: {{ ssid: "x" }} }})].map(see);
const hints = [link(), link({{ scan: "running" }}), link({{ scan: "failed" }}), link({{ scanned: true }}),
  link({{ scanned: true, networks: [1] }})].map(vm.networksHint);
print(JSON.stringify([takes, hints]));
''', encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, timeout=30, check=True)
    assert out.stdout.strip() == (
        '[[false,true,false,false,false,true,false,false,true,false,false,false],["","Scanning…",'
        '"The scan did not finish. Press Refresh to try again.","The board sees no 2.4 GHz networks.",""]]')
