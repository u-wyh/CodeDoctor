"""Discover paired tests and execute them with the existing Runner."""

import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from sandbox.runner import RunnerConfig, RunnerResult, RunnerStatus, run_cpp_program

from .models import SuiteResult, TestCase, TestOutcome


class TestSuiteError(ValueError):
    """Raised when a provided test directory is incomplete or ambiguous."""


Runner = Callable[[str | Path, str | Path, RunnerConfig | None], RunnerResult]


def _natural_key(value: str) -> tuple[tuple[str | int, ...], str]:
    parts = re.split(r"(\d+)", value)
    return tuple(int(part) if index % 2 else part.lower()
                 for index, part in enumerate(parts)), value


def load_test_suite(directory: str | Path) -> tuple[TestCase, ...]:
    root = Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise TestSuiteError(f"test path is not a directory: {root}")
    inputs = {path.stem: path for path in root.glob("*.in") if path.is_file()}
    outputs = {path.stem: path for path in root.glob("*.out") if path.is_file()}
    missing_outputs = sorted(set(inputs) - set(outputs))
    missing_inputs = sorted(set(outputs) - set(inputs))
    if missing_outputs or missing_inputs:
        details = []
        if missing_outputs:
            details.append("missing .out for: " + ", ".join(missing_outputs))
        if missing_inputs:
            details.append("missing .in for: " + ", ".join(missing_inputs))
        raise TestSuiteError("test pairing error: " + "; ".join(details))
    if not inputs:
        raise TestSuiteError(f"no paired *.in/*.out tests found in: {root}")
    return tuple(
        TestCase(
            test_id=test_id,
            input_path=inputs[test_id],
            expected_path=outputs[test_id],
            input_text=inputs[test_id].read_text(
                encoding="utf-8", errors="replace"
            ),
            expected_stdout=outputs[test_id].read_text(
                encoding="utf-8", errors="replace"
            ),
        )
        for test_id in sorted(inputs, key=_natural_key)
    )


def config_for_source(source: Path, config: RunnerConfig) -> RunnerConfig:
    if source.suffix.lower() == ".c":
        return replace(config, compiler="gcc", cpp_standard="c11")
    if source.suffix.lower() not in {".cc", ".cpp", ".cxx", ".c++"}:
        raise ValueError("source must be a C or C++ file")
    return config


def _outcome(test: TestCase, result: RunnerResult) -> TestOutcome:
    run = result.run
    actual = run.stdout if run is not None else ""
    if result.status is RunnerStatus.SUCCESS:
        # Expected files use universal newline reading; Windows stdout uses CRLF.
        passed = actual.replace("\r\n", "\n") == test.expected_stdout
        verdict = "PASS" if passed else "WRONG_ANSWER"
    elif result.status is RunnerStatus.TIME_LIMIT_EXCEEDED:
        passed, verdict = False, "TIME_LIMIT_EXCEEDED"
    elif result.status is RunnerStatus.RUNTIME_ERROR:
        passed, verdict = False, "RUNTIME_ERROR"
    else:
        passed, verdict = False, "INTERNAL_ERROR"
    return TestOutcome(
        test_id=test.test_id,
        passed=passed,
        verdict=verdict,
        expected_stdout=test.expected_stdout,
        actual_stdout=actual,
        stderr=run.stderr if run is not None else (result.error or ""),
        exit_code=run.exit_code if run is not None else None,
        timed_out=run.timed_out if run is not None else False,
        time_ms=run.time_ms if run is not None else 0,
    )


def evaluate_program(
    source_path: str | Path,
    tests: tuple[TestCase, ...],
    config: RunnerConfig,
    *,
    runner: Runner = run_cpp_program,
) -> SuiteResult:
    source = Path(source_path).expanduser().resolve(strict=True)
    active = config_for_source(source, config)
    outcomes = []
    compile_result = None
    for test in tests:
        result = runner(source, test.input_path, active)
        if compile_result is None:
            compile_result = result.compile
        if result.status is RunnerStatus.COMPILE_ERROR:
            compile_value = result.compile
            return SuiteResult(
                status="compile_error",
                compile_success=False,
                compile_stdout=compile_value.stdout if compile_value else "",
                compile_stderr=compile_value.stderr if compile_value else "",
                compile_exit_code=compile_value.exit_code if compile_value else None,
                tests=(),
            )
        if result.status is RunnerStatus.INTERNAL_ERROR and result.compile is None:
            return SuiteResult(
                status="internal_error",
                compile_success=False,
                compile_stdout="",
                compile_stderr="",
                compile_exit_code=None,
                tests=tuple(outcomes),
                error=result.error or "runner internal error",
            )
        outcomes.append(_outcome(test, result))
    if compile_result is None:
        raise TestSuiteError("at least one test is required")
    return SuiteResult(
        status="success" if all(item.passed for item in outcomes) else "test_failed",
        compile_success=compile_result.success,
        compile_stdout=compile_result.stdout,
        compile_stderr=compile_result.stderr,
        compile_exit_code=compile_result.exit_code,
        tests=tuple(outcomes),
    )
