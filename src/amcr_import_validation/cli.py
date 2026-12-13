"""Command line entry point: ``amcr-import-validation run``."""

import argparse
import logging
import sys
from pathlib import Path

from amcr_import_validation.config import load_config
from amcr_import_validation.orchestrator import run
from amcr_import_validation.webamcr import PreconditionError


def setup_logging(level: int) -> None:
    logger = logging.getLogger("amcr_import_validation")
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="amcr-import-validation",
                                     description="Agents that try to break the AMCR bulk import.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="run generate/evaluate rounds")
    p_run.add_argument("--rounds", type=int, default=5)
    p_run.add_argument("--max-minutes", type=float, default=240)
    p_run.add_argument("--config", type=Path, default=Path("config.toml"))
    p_run.add_argument("--resume", type=Path, default=None, help="existing run directory to continue")
    p_run.add_argument("-v", "--verbose", action="store_true", help="debug output (every poll, agent timings)")
    p_run.add_argument("-q", "--quiet", action="store_true", help="only warnings and errors")
    args = parser.parse_args(argv)
    setup_logging(logging.DEBUG if args.verbose else logging.WARNING if args.quiet else logging.INFO)

    try:
        cfg = load_config(args.config)
        run_dir = run(cfg, rounds=args.rounds, max_minutes=args.max_minutes, run_dir=args.resume)
    except (PreconditionError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"findings: {run_dir / 'findings.md'}")
    return 0
