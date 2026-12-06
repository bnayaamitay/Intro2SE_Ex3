"""Command-line entry point: ``python -m elevator_sim <command>``.

Commands
  generate   create a time-based request list (CSV) from the simulation JSON
  simulate   run a request list through the simulator; write allocation CSV + metrics JSON
  benchmark  compare allocation algorithms over traffic presets and seeds
  gui        open the interactive simulator (kiosk panel on the right)
  esp        check the connection to the ESP32 dispatcher (PING + one test request)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, SimulationConfig, default_config
from .dispatch import create_dispatcher
from .generator import PRESETS, RequestGenerator, with_preset
from .io_formats import read_requests, write_allocation, write_metrics, write_requests
from .simulator import Simulation


def _load_cfg(args) -> SimulationConfig:
    cfg = SimulationConfig.load(args.config) if args.config else default_config()
    if getattr(args, "preset", None) or getattr(args, "duration", None) or getattr(args, "seed", None) is not None:
        cfg = with_preset(cfg, getattr(args, "preset", None), getattr(args, "duration", None),
                          getattr(args, "seed", None))
    if getattr(args, "host", None):
        from dataclasses import replace
        cfg = cfg.with_overrides(remote=replace(cfg.remote, host=args.host,
                                                port=args.port or cfg.remote.port))
    return cfg


def cmd_generate(args) -> int:
    cfg = _load_cfg(args)
    reqs = RequestGenerator(cfg).generate()
    write_requests(args.out, reqs)
    print(f"wrote {len(reqs)} requests to {args.out}")
    return 0


def cmd_simulate(args) -> int:
    cfg = _load_cfg(args)
    reqs = read_requests(args.requests, cfg.num_floors) if args.requests else RequestGenerator(cfg).generate()
    dispatcher = create_dispatcher(cfg, args.algorithm, args.transport,
                                   False if args.no_parking else None)
    try:
        result = Simulation(cfg, dispatcher, reqs).run()
    finally:
        dispatcher.close()
    out = args.out or cfg.output.allocation_csv
    metrics = args.metrics or cfg.output.metrics_json
    write_allocation(out, result)
    extra = {}
    if hasattr(dispatcher, "latencies_ms") and dispatcher.latencies_ms:
        lat = dispatcher.latencies_ms
        extra = {"remote": {"device": dispatcher.device, "round_trip_ms_avg": sum(lat) / len(lat),
                            "round_trip_ms_max": max(lat),
                            "device_compute_us_avg": sum(dispatcher.device_micros) / len(lat)}}
    write_metrics(metrics, result, extra)
    print(f"[{result.algorithm}] {result.metrics.summary()}")
    if extra:
        r = extra["remote"]
        print(f"remote: {r['device']} | round-trip avg {r['round_trip_ms_avg']:.2f} ms, "
              f"max {r['round_trip_ms_max']:.2f} ms | on-device compute {r['device_compute_us_avg']:.0f} us")
    print(f"allocation -> {out}\nmetrics    -> {metrics}")
    return 0 if result.completed else 2


def cmd_benchmark(args) -> int:
    from .benchmark import run_benchmark
    cfg = _load_cfg(args)
    run_benchmark(cfg, presets=args.presets, seeds=args.seeds, duration=args.duration or 3600,
                  out_md=args.out)
    return 0


def cmd_gui(args) -> int:
    from .gui.app import launch
    launch(_load_cfg(args))
    return 0


def cmd_esp(args) -> int:
    from .dispatch.remote import RemoteDispatcher, make_transport
    cfg = _load_cfg(args)
    d = RemoteDispatcher(cfg, make_transport(cfg, args.transport))
    print("device:", d.device)
    sim = Simulation(cfg, d)
    p = sim.call_now(0, cfg.num_floors - 1)
    print(f"test call 0 -> {cfg.num_floors - 1}: car {p.car_id}, predicted wait {p.predicted_wait:.1f}s, "
          f"round-trip {d.latencies_ms[-1]:.2f} ms, on-device {d.device_micros[-1]} us")
    d.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="elevator_sim", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", "-c", help="simulation JSON (default: config/simulation.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def traffic_opts(p):
        p.add_argument("--preset", choices=sorted(PRESETS), help="override traffic phases with a preset")
        p.add_argument("--duration", type=float, help="traffic duration in seconds")
        p.add_argument("--seed", type=int, help="random seed")

    g = sub.add_parser("generate", help="generate a request list CSV")
    traffic_opts(g)
    g.add_argument("--out", "-o", default="data/requests.csv")
    g.set_defaults(fn=cmd_generate)

    s = sub.add_parser("simulate", help="run the simulator on a request list")
    traffic_opts(s)
    s.add_argument("--requests", "-r", help="request CSV (default: generate from the JSON)")
    s.add_argument("--algorithm", "-a", choices=["mci", "greedy", "nearest", "round_robin"])
    s.add_argument("--transport", "-t", choices=["none", "tcp", "subprocess"],
                   help="none = Python dispatcher, tcp = ESP32 over WiFi, subprocess = host C++ build")
    s.add_argument("--host", help="ESP32 IP (tcp transport)")
    s.add_argument("--port", type=int)
    s.add_argument("--no-parking", action="store_true")
    s.add_argument("--out", "-o", help="allocation CSV path")
    s.add_argument("--metrics", "-m", help="metrics JSON path")
    s.set_defaults(fn=cmd_simulate)

    b = sub.add_parser("benchmark", help="compare algorithms")
    b.add_argument("--presets", nargs="+", default=["full_day", "up_peak", "down_peak", "lunch",
                                                    "interfloor", "heavy"])
    b.add_argument("--seeds", type=int, default=5)
    b.add_argument("--duration", type=float)
    b.add_argument("--out", default="docs/benchmark_results.md")
    b.set_defaults(fn=cmd_benchmark)

    gu = sub.add_parser("gui", help="interactive simulator")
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
    except (ConfigError, ValueError, FileNotFoundError, ConnectionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
