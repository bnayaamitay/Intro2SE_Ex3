"""Command-line entry point: ``python -m elevator_sim <command>``.

Commands
  generate   create requests.csv (contract format) from the traffic settings
  simulate   run requests.csv through the simulator; write output.csv (contract) + metrics
  score      compute the contract metrics from any team's output.csv
  validate   check a building JSON / requests CSV against the class contract
  benchmark  compare allocation algorithms over traffic presets and seeds
  gui        open the interactive simulator (3D browser interface; --classic for the Tk window)
  esp        check the connection to the ESP32 allocator (PING + config + one request)
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace

from .config import DEFAULT_BUILDING, ConfigError, SimulationConfig
from .contract import ContractConfig, ContractError, Request, validate_request
from .dispatch import create_allocator
from .dispatch.remote import ProtocolError
from .generator import PRESETS, RequestGenerator, with_preset
from .io_formats import metrics_from_output, read_output, read_requests, write_metrics, write_output, write_requests
from .simulator import Simulation


def _load_cfg(args) -> SimulationConfig:
    cfg = SimulationConfig.load(getattr(args, "building", None), getattr(args, "settings", None))
    if getattr(args, "preset", None) or getattr(args, "duration", None) or getattr(args, "seed", None) is not None:
        cfg = with_preset(cfg, getattr(args, "preset", None), getattr(args, "duration", None),
                          getattr(args, "seed", None))
    if getattr(args, "host", None):
        cfg = cfg.with_overrides(remote=replace(cfg.remote, host=args.host, port=args.port or cfg.remote.port))
    if getattr(args, "no_parking", False):
        d = cfg.dispatcher
        cfg = cfg.with_overrides(dispatcher=replace(d, parking=replace(d.parking, enabled=False)))
    return cfg


def cmd_generate(args) -> int:
    cfg = _load_cfg(args)
    reqs = RequestGenerator(cfg).generate()
    out = args.out or cfg.output.requests_csv
    write_requests(out, reqs)
    print(f"wrote {len(reqs)} requests to {out}")
    return 0


def _remote_target(cfg: SimulationConfig, args) -> str:
    """Say what really answered: the host build of the firmware core, or a board over WiFi."""
    if (args.transport or cfg.remote.transport) == "subprocess" or cfg.remote.host in ("127.0.0.1", "localhost", "::1"):
        return "host build"
    return "esp32 board"


def cmd_simulate(args) -> int:
    cfg = _load_cfg(args)
    reqs = read_requests(args.requests, cfg.floors) if args.requests else RequestGenerator(cfg).generate()
    allocator = create_allocator(cfg, args.algorithm, args.transport)
    try:
        result = Simulation(cfg, allocator, reqs).run()
        extra = {"twin_corrections": getattr(allocator, "corrections", 0)}
        if hasattr(allocator, "latencies_ms") and allocator.latencies_ms:
            lat = allocator.latencies_ms
            st = allocator.stats()
            extra["twin_corrections"] = st["corrections"]
            target = _remote_target(cfg, args)
            if target == "host build":
                extra["algorithm"] = f"{allocator.algorithm}@host-firmware"
            extra["remote"] = {"target": target, "device": allocator.device,
                               "round_trip_ms_avg": sum(lat) / len(lat),
                               "round_trip_ms_max": max(lat), "device_compute_us_avg": st["avg_us"],
                               "device_parking_us_avg": st["park_avg_us"]}
    finally:
        allocator.close()
    out = args.out or cfg.output.output_csv
    metrics = args.metrics or cfg.output.metrics_json
    write_output(out, result)
    write_metrics(metrics, result, extra)
    print(f"[{result.algorithm}] {result.metrics.summary()}")
    if "remote" in extra:
        r = extra["remote"]
        print(f"remote: {r['target']} ({r['device']}) | round-trip avg {r['round_trip_ms_avg']:.2f} ms, "
              f"max {r['round_trip_ms_max']:.2f} ms | on-device compute {r['device_compute_us_avg']} us, "
              f"then parking {r['device_parking_us_avg']} us")
    print(f"output  -> {out}\nmetrics -> {metrics}")
    return 0 if result.completed else 2


def cmd_score(args) -> int:
    m = metrics_from_output(read_output(args.output))
    print(json.dumps(m, indent=2))
    return 0


def cmd_validate(args) -> int:
    path = args.building or DEFAULT_BUILDING
    c = ContractConfig.load(path)
    b = c.building
    print(f"{path}: OK - '{b.name}', floors {b.min_floor}..{b.max_floor}, "
          f"{len(b.elevators)} elevators, seed {c.seed}")
    if args.requests:
        reqs = read_requests(args.requests, b.floors)
        for r in reqs:
            validate_request(r, b)
        print(f"{args.requests}: OK - {len(reqs)} requests")
    return 0


def cmd_benchmark(args) -> int:
    from .benchmark import run_benchmark
    cfg = _load_cfg(args)
    run_benchmark(cfg, presets=args.presets, seeds=args.seeds, duration=args.duration or 3600,
                  out_md=args.out)
    return 0


def cmd_gui(args) -> int:
    if args.classic:
        from .gui.app import launch
        launch(_load_cfg(args), args.algorithm, args.transport)
        return 0
    from .web.server import serve
    return serve(_load_cfg(args), args.algorithm, args.transport, open_browser=not args.no_browser)


def cmd_esp(args) -> int:
    from .dispatch.remote import RemoteAllocator, make_transport
    cfg = _load_cfg(args)
    a = RemoteAllocator(cfg.settings, make_transport(cfg, args.transport))
    try:
        print("device:", a.device)
        a.configure(cfg.contract)
        lo, hi = cfg.floors[0], cfg.floors[-1]
        resp = a.on_request(Request(0.0, "PING0001", lo, hi))
        print(f"test call {lo} -> {hi}: {resp.elevator_id}, round-trip {a.latencies_ms[-1]:.2f} ms")
        print("stats:", a.stats())
    finally:
        a.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="elevator_sim", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--building", "-b", help="contract building JSON (default: config/building.json)")
    ap.add_argument("--settings", "-s", help="project settings JSON (default: config/settings.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def traffic_opts(p):
        p.add_argument("--preset", choices=sorted(PRESETS), help="override traffic phases with a preset")
        p.add_argument("--duration", type=float, help="traffic duration in seconds")
        p.add_argument("--seed", type=int, help="contract seed")

    def alloc_opts(p):
        p.add_argument("--algorithm", "-a", choices=["mci", "greedy", "nearest", "round_robin"])
        p.add_argument("--transport", "-t", choices=["none", "tcp", "subprocess"],
                       help="none = Python allocator, tcp = ESP32 over WiFi, subprocess = host C++ build")
        p.add_argument("--host", help="ESP32 IP (tcp transport)")
        p.add_argument("--port", type=int)
        p.add_argument("--no-parking", action="store_true", help="disable idle-car parking")

    g = sub.add_parser("generate", help="generate requests.csv")
    traffic_opts(g)
    g.add_argument("--out", "-o")
    g.set_defaults(fn=cmd_generate)

    s = sub.add_parser("simulate", help="run the simulator on requests.csv")
    traffic_opts(s)
    alloc_opts(s)
    s.add_argument("--requests", "-r", help="requests CSV (default: generate from the settings)")
    s.add_argument("--out", "-o", help="output CSV path")
    s.add_argument("--metrics", "-m", help="metrics JSON path")
    s.set_defaults(fn=cmd_simulate)

    sc = sub.add_parser("score", help="contract metrics of an output.csv")
    sc.add_argument("output")
    sc.set_defaults(fn=cmd_score)

    v = sub.add_parser("validate", help="validate contract files")
    v.add_argument("--requests", "-r")
    v.set_defaults(fn=cmd_validate)

    b = sub.add_parser("benchmark", help="compare algorithms")
    b.add_argument("--presets", nargs="+", default=["full_day", "up_peak", "down_peak", "lunch",
                                                    "interfloor", "heavy"])
    b.add_argument("--seeds", type=int, default=5)
    b.add_argument("--duration", type=float)
    b.add_argument("--out", default="docs/benchmark_results.md")
    b.set_defaults(fn=cmd_benchmark)

    gu = sub.add_parser("gui", help="interactive simulator")
    alloc_opts(gu)
    gu.add_argument("--classic", action="store_true", help="the Tk window (default: 3D page in the web browser)")
    gu.add_argument("--web", action="store_true", help=argparse.SUPPRESS)          # the default now
    gu.add_argument("--no-browser", action="store_true", help="only print the page's address")
    gu.set_defaults(fn=cmd_gui)

    e = sub.add_parser("esp", help="test the ESP32 connection")
    e.add_argument("--transport", "-t", choices=["tcp", "subprocess"], default="tcp")
    e.add_argument("--host")
    e.add_argument("--port", type=int)
    e.set_defaults(fn=cmd_esp)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (ConfigError, ContractError, ProtocolError, ValueError, FileNotFoundError, ConnectionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
