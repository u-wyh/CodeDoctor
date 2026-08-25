"""Orchestrate generic repair using existing CodeDoctor components."""

import difflib
import hashlib
import os
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from analysis.sanitizer.analyzer import analyze_program
from repair.deepseek import DeepSeekProvider, model_parameters, resolve_api_key
from repair.extraction import extract_source
from repair.models import (
    EvidenceGroup,
    RepairContext,
    RepairTestEvidence,
    SuspiciousLocation,
    TaskExample,
)
from repair.prompting import render_prompt
from repair.provider import ModelError, RepairModel
from sandbox.runner import RunnerConfig, RunnerStatus

from .fault_localization import localize_source
from .models import LocalizationResult, RepairRun, SanitizerSummary, TestCase
from .test_suite import config_for_source, evaluate_program, load_test_suite
from .workspace import RepairWorkspace


Localizer = Callable[[str | Path, tuple[TestCase, ...], RunnerConfig], LocalizationResult]
Sanitizer = Callable[[str | Path, tuple[TestCase, ...], RunnerConfig], SanitizerSummary]


def _diff(before: str, after: str, source_name: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=source_name,
            tofile=f"patched/{source_name}",
        )
    )


def validate_with_sanitizers(
    source_path: str | Path,
    tests: tuple[TestCase, ...],
    config: RunnerConfig,
) -> SanitizerSummary:
    active = config_for_source(Path(source_path).resolve(strict=True), config)
    findings: list[dict[str, Any]] = []
    for index, test in enumerate(tests, start=1):
        result = analyze_program(source_path, test.input_path, active)
        if result.runner.status in {RunnerStatus.COMPILE_ERROR, RunnerStatus.INTERNAL_ERROR}:
            return SanitizerSummary(
                "error",
                index,
                tuple(findings),
                result.runner.error
                or (result.runner.compile.stderr if result.runner.compile else "sanitizer failed"),
            )
        for evidence in result.evidence:
            findings.append(
                {
                    "test_id": test.test_id,
                    "analyzer": evidence.analyzer,
                    "category": evidence.category,
                    "summary": evidence.summary,
                    "location": asdict(evidence.location) if evidence.location else None,
                }
            )
        if result.runner.status is not RunnerStatus.SUCCESS and not result.evidence:
            findings.append(
                {
                    "test_id": test.test_id,
                    "analyzer": "sanitizer",
                    "category": "abnormal_exit",
                    "summary": result.runner.status.value,
                    "location": None,
                }
            )
    return SanitizerSummary(
        "fail" if findings else "pass", len(tests), tuple(findings)
    )


class RepairService:
    def __init__(
        self,
        *,
        config: RunnerConfig | None = None,
        model: RepairModel | None = None,
        workspace_root: str | Path = ".codedoctor",
        localizer: Localizer = localize_source,
        sanitizer: Sanitizer = validate_with_sanitizers,
        run_sanitizer: bool = True,
        model_timeout_seconds: float = 300.0,
    ):
        self.config = config or RunnerConfig()
        self.model = model
        self.workspace = RepairWorkspace(workspace_root)
        self.localizer = localizer
        self.sanitizer = sanitizer
        self.run_sanitizer = run_sanitizer
        self.model_timeout_seconds = model_timeout_seconds

    def _provider(self) -> tuple[RepairModel | None, str]:
        if self.model is not None:
            return self.model, self.model.parameters.provider
        key, environment = resolve_api_key(os.environ)
        if key is None or environment is None:
            return None, "deepseek"
        return (
            DeepSeekProvider(
                model_parameters(self.model_timeout_seconds), key, environment
            ),
            "deepseek",
        )

    def run(self, source_path: str | Path, tests_path: str | Path) -> RepairRun:
        source = Path(source_path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError(f"source path is not a file: {source}")
        tests = load_test_suite(tests_path)
        tests_root = Path(tests_path).expanduser().resolve()
        original = source.read_text(encoding="utf-8", errors="replace")
        baseline = evaluate_program(source, tests, self.config)
        base = {
            "source_path": str(source),
            "tests_path": str(tests_root),
            "test_count": len(tests),
            "baseline": baseline,
        }
        if baseline.status == "compile_error":
            return RepairRun(
                "compile_error",
                **base,
                message="COMPILE ERROR",
            )
        if baseline.status == "internal_error":
            return RepairRun(
                "internal_error",
                **base,
                message=baseline.error or "Runner internal error.",
            )
        if baseline.success:
            return RepairRun(
                "no_repair_needed",
                **base,
                message="All provided tests pass. No repair attempt was started.",
            )

        localization = self.localizer(source, tests, self.config)
        failed = tuple(item for item in baseline.tests if not item.passed)
        runtime_details: dict[str, list[str]] = {}
        runtime_test_ids = {
            item.test_id for item in failed if item.verdict == "RUNTIME_ERROR"
        }
        if self.run_sanitizer and runtime_test_ids:
            selected = tuple(item for item in tests if item.test_id in runtime_test_ids)
            summary = self.sanitizer(source, selected, self.config)
            for finding in summary.findings:
                runtime_details.setdefault(str(finding["test_id"]), []).append(
                    f"{finding['analyzer']} {finding['category']}: {finding['summary']}"
                )
        execution_items = []
        for item in failed:
            stderr = item.stderr
            details = runtime_details.get(item.test_id, [])
            if details:
                stderr = "\n".join(
                    part
                    for part in (
                        stderr.rstrip(),
                        "Sanitizer evidence: " + "; ".join(details),
                    )
                    if part
                )
            execution_items.append(
                RepairTestEvidence(
                    test_id=item.test_id,
                    verdict=item.verdict,
                    actual_stdout=item.actual_stdout,
                    stderr=stderr,
                    exit_code=item.exit_code,
                    timed_out=item.timed_out,
                )
            )
        execution = tuple(execution_items)
        locations = tuple(
            SuspiciousLocation(
                rank=item.rank,
                line=item.line,
                source_line=item.source_line,
                line_score=item.score,
                branch_score=item.branch_score,
                tie_start_rank=item.tie_start_rank,
                tie_end_rank=item.tie_end_rank,
            )
            for item in localization.locations
        )
        context = RepairContext(
            case_id=source.name,
            language="c" if source.suffix.lower() == ".c" else "c++",
            buggy_source=original,
            task_examples=tuple(
                TaskExample(item.test_id, item.input_text, item.expected_stdout)
                for item in tests
            ),
            fl_status=localization.message,
            suspicious_locations=locations,
            execution_evidence=execution,
        )
        prompt = render_prompt(context, EvidenceGroup.SOURCE_FL_EXECUTION)
        model, provider_name = self._provider()
        evidence = tuple(asdict(item) for item in execution)
        shared = {
            **base,
            "localization": localization,
            "runtime_evidence": evidence,
            "provider": provider_name,
            "prompt_hash": prompt.prompt_hash,
        }
        if model is None:
            return RepairRun(
                "credential_unavailable",
                **shared,
                message=(
                    "DeepSeek API credential unavailable.\n"
                    "Set DEEPSEEK_API_KEY before repair."
                ),
            )
        try:
            response = model.generate(prompt)
        except ModelError as exc:
            return RepairRun(
                "model_error",
                **shared,
                message=f"{type(exc).__name__}: {exc}",
            )
        extraction = extract_source(response.text)
        response_summary = {
            "id": response.response_id,
            "finish_reason": response.finish_reason,
            "sha256": hashlib.sha256(response.text.encode()).hexdigest(),
        }
        if extraction.source is None:
            return RepairRun(
                "invalid_model_output",
                **shared,
                response=response_summary,
                message="Model output did not contain a complete C/C++ source file.",
            )

        patch_diff = _diff(original, extraction.source, source.name)
        artifacts = self.workspace.prepare(source, extraction.source)
        validation = evaluate_program(artifacts["patched"], tests, self.config)
        sanitizer = None
        if validation.success:
            sanitizer = (
                self.sanitizer(artifacts["patched"], tests, self.config)
                if self.run_sanitizer
                else SanitizerSummary("skipped", 0)
            )
        if validation.status == "internal_error":
            status = "internal_error"
            message = validation.error or "Patch validation infrastructure failed."
        elif validation.status == "compile_error":
            status = "patch_compile_failure"
            message = "PATCH REJECTED: compile failure"
        elif not validation.success:
            status = "patch_test_failure"
            message = "PATCH REJECTED: provided tests failed"
        elif sanitizer is not None and sanitizer.status == "fail":
            status = "sanitizer_failure"
            message = "PATCH REJECTED: sanitizer failure"
        elif sanitizer is not None and sanitizer.status == "error":
            status = "sanitizer_error"
            message = "PATCH REJECTED: sanitizer validation error"
        else:
            status = "validated_on_provided_tests"
            message = (
                "VALIDATED ON PROVIDED TESTS\n"
                "This does not prove semantic correctness."
            )
        result = RepairRun(
            status,
            **shared,
            response=response_summary,
            patch_diff=patch_diff,
            validation=validation,
            sanitizer=sanitizer,
            artifacts=artifacts,
            message=message,
        )
        self.workspace.write_result(result.to_dict())
        return result
