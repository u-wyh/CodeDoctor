"""Command-line entry point for generic single-program repair."""

import argparse
import sys
from pathlib import Path

from repair.models import ModelParameters
from repair.provider import FakeRepairModel
from sandbox.runner import RunnerConfig

from .repair_service import RepairService
from .report import render_json, render_text
from .test_suite import TestSuiteError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codedoctor")
    commands = parser.add_subparsers(dest="command", required=True)
    repair = commands.add_parser(
        "repair", help="repair one C/C++ source using paired provided tests"
    )
    repair.add_argument("source", help="path to a single C/C++ source file")
    repair.add_argument("tests", help="directory containing paired *.in/*.out files")
    repair.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    repair.add_argument("--backend", choices=("docker", "local"), default="docker")
    repair.add_argument("--timeout", type=float, default=5.0)
    repair.add_argument("--compile-timeout", type=float, default=20.0)
    repair.add_argument("--docker-image", default="codedoctor-cpp-sandbox")
    repair.add_argument("--workspace", default=".codedoctor")
    repair.add_argument("--skip-sanitizer", action="store_true")
    repair.add_argument(
        "--fake-response",
        metavar="PATH",
        help="development-only source response; bypasses the network provider",
    )
    return parser


def _exit_status(status: str) -> int:
    return 0 if status in {"validated_on_provided_tests", "no_repair_needed"} else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = RunnerConfig(
            backend=args.backend,
            run_timeout_seconds=args.timeout,
            compile_timeout_seconds=args.compile_timeout,
            docker_image=args.docker_image,
        )
        model = None
        if args.fake_response:
            response = Path(args.fake_response).read_text(
                encoding="utf-8", errors="replace"
            )
            model = FakeRepairModel(
                ModelParameters(
                    "fake", "fake://", "deterministic", 0.0, 4096, 1.0
                ),
                response,
            )
        service = RepairService(
            config=config,
            model=model,
            workspace_root=args.workspace,
            run_sanitizer=not args.skip_sanitizer,
        )
        result = service.run(args.source, args.tests)
    except (FileNotFoundError, OSError, TestSuiteError, ValueError) as exc:
        if args.json:
            import json

            print(json.dumps({"status": "input_error", "error": str(exc)}))
        else:
            print(f"CodeDoctor input error: {exc}", file=sys.stderr)
        return 2
    print(render_json(result) if args.json else render_text(result), end="")
    return _exit_status(result.status)
