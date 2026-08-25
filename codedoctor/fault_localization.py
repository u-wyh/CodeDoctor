"""Generic gcov adapter feeding the existing frozen FL-v1 implementation."""

import shutil
import tempfile
from pathlib import Path

from fault_localization.gcov_parser import parse_gcov_json
from fault_localization.models import (
    CoverageMatrix,
    TestCoverage,
    TestVerdict,
)
from fault_localization.pipeline import localize
from sandbox.runner.config import RunnerConfig
from sandbox.runner.docker_executor import check_docker, run_container

from .models import FaultLocation, LocalizationResult, TestCase
from .test_suite import config_for_source


_SIGNAL_HEADER = r"""#ifndef CODEDOCTOR_GENERIC_GCOV_SIGNAL_H
#define CODEDOCTOR_GENERIC_GCOV_SIGNAL_H
#include <signal.h>
#include <stdlib.h>
#ifdef __cplusplus
extern "C" {
#endif
void __gcov_dump(void);
#ifdef __cplusplus
}
#endif
static volatile sig_atomic_t codedoctor_gcov_dumping = 0;
static void codedoctor_gcov_signal_handler(int signal_number) {
    if (!codedoctor_gcov_dumping) {
        codedoctor_gcov_dumping = 1;
        __gcov_dump();
    }
    signal(signal_number, SIG_DFL);
    raise(signal_number);
    _Exit(128 + signal_number);
}
__attribute__((constructor))
static void codedoctor_install_gcov_signal_handlers(void) {
    signal(SIGSEGV, codedoctor_gcov_signal_handler);
    signal(SIGABRT, codedoctor_gcov_signal_handler);
    signal(SIGFPE, codedoctor_gcov_signal_handler);
    signal(SIGBUS, codedoctor_gcov_signal_handler);
    signal(SIGILL, codedoctor_gcov_signal_handler);
    signal(SIGTERM, codedoctor_gcov_signal_handler);
}
#endif
"""


class GenericCoverageError(RuntimeError):
    """Raised when generic gcov evidence cannot be collected reliably."""


def _read_status(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _collect(
    source: Path, tests: tuple[TestCase, ...], config: RunnerConfig
) -> CoverageMatrix:
    if config.backend != "docker":
        raise GenericCoverageError("FL-v1 coverage collection requires Docker")
    active = config_for_source(source, config)
    docker = check_docker(active, source.parent)
    with tempfile.TemporaryDirectory(prefix="codedoctor-generic-fl-") as temporary:
        root = Path(temporary)
        compile_dir = root / "compile"
        compile_dir.mkdir()
        copied_source = compile_dir / source.name
        shutil.copy2(source, copied_source)
        header = compile_dir / "codedoctor_gcov_signal.h"
        header.write_text(_SIGNAL_HEADER, encoding="ascii")
        executable_name = source.stem
        command = (
            active.compiler,
            f"-std={active.cpp_standard}",
            "-g",
            "-O0",
            "--coverage",
            "-include",
            "/workspace/codedoctor_gcov_signal.h",
            f"/workspace/{source.name}",
            "-o",
            f"/workspace/{executable_name}",
        )
        compiled = run_container(
            docker,
            active,
            compile_dir,
            list(command),
            active.compile_timeout_seconds,
        )
        if compiled.timed_out or compiled.exit_code != 0:
            raise GenericCoverageError(
                "coverage compilation failed: "
                + ((compiled.stderr or compiled.stdout).strip() or "no details")
            )
        executable = compile_dir / executable_name
        gcno_files = tuple(compile_dir.glob("*.gcno"))
        if not executable.is_file() or not gcno_files:
            raise GenericCoverageError("coverage compilation produced no executable/gcno")

        records = []
        for index, test in enumerate(tests):
            test_dir = root / f"test-{index:04d}"
            test_dir.mkdir()
            for artifact in (copied_source, executable, header, *gcno_files):
                shutil.copy2(artifact, test_dir / artifact.name)
            shutil.copyfile(test.input_path, test_dir / "input.txt")
            script = (
                f"timeout -k 1s {active.run_timeout_seconds}s "
                f"./{executable_name} < input.txt > actual.out 2> program.err; "
                'printf "%s\\n" "$?" > program.status; '
                "gcov --json-format --branch-probabilities --branch-counts "
                f"{source.name} > gcov.out 2> gcov.err; "
                'printf "%s\\n" "$?" > gcov.status; exit 0'
            )
            run = run_container(
                docker,
                active,
                test_dir,
                ["/bin/sh", "-c", script],
                active.run_timeout_seconds + 8.0,
            )
            status = _read_status(test_dir / "program.status")
            gcov_status = _read_status(test_dir / "gcov.status")
            gcov_files = list(test_dir.glob("*.gcov.json.gz"))
            if run.timed_out or gcov_status != 0 or len(gcov_files) != 1:
                raise GenericCoverageError(
                    f"gcov failed for test {test.test_id}"
                )
            coverage = parse_gcov_json(gcov_files[0], source.name)
            actual = (test_dir / "actual.out").read_text(
                encoding="utf-8", errors="replace"
            )
            timed_out = status in {124, 137}
            passed = status == 0 and actual == test.expected_stdout
            records.append(
                TestCoverage(
                    test_id=test.test_id,
                    verdict=TestVerdict.PASS if passed else TestVerdict.FAIL,
                    covered_lines=coverage.covered_lines,
                    executable_lines=coverage.executable_lines,
                    exit_code=status,
                    timed_out=timed_out,
                    gcov_version=coverage.gcc_version,
                    branches=coverage.branches,
                )
            )
        return CoverageMatrix(
            case_id=source.name,
            source_path=str(source),
            compile_command=command,
            compile_stdout=compiled.stdout,
            compile_stderr=compiled.stderr,
            tests=tuple(records),
        )


def localize_source(
    source_path: str | Path,
    tests: tuple[TestCase, ...],
    config: RunnerConfig,
    *,
    top_k: int = 10,
) -> LocalizationResult:
    source = Path(source_path).expanduser().resolve(strict=True)
    try:
        matrix = _collect(source, tests, config)
        if matrix.passed_tests == 0 or matrix.failed_tests == 0:
            return LocalizationResult(
                "unavailable",
                "No reliable suspicious location is available from FL-v1.",
            )
        value = localize(
            matrix, source.read_text(encoding="utf-8", errors="replace")
        )
        ranking = value.get("rankings", {}).get("ochiai_branch_tiebreak", [])
        locations = tuple(
            FaultLocation(
                rank=int(item["rank"]),
                line=int(item["line"]),
                score=float(item["score"]),
                branch_score=(
                    float(item["branch_score"])
                    if item.get("branch_score") is not None
                    else None
                ),
                source_line=str(item["source_snippet"]),
                tie_start_rank=int(item["tie_start_rank"]),
                tie_end_rank=int(item["tie_end_rank"]),
            )
            for item in ranking[:top_k]
            if float(item["score"]) > 0.0
        )
        if not locations:
            return LocalizationResult(
                "unavailable",
                "No reliable suspicious location is available from FL-v1.",
            )
        return LocalizationResult("available", "FL-v1 evidence available.", locations)
    except (OSError, ValueError, GenericCoverageError) as exc:
        return LocalizationResult(
            "unavailable",
            f"No reliable suspicious location is available from FL-v1. ({exc})",
        )
