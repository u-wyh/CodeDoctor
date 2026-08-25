"""Models used by the generic single-program repair adapter."""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TestCase:
    test_id: str
    input_path: Path
    expected_path: Path
    input_text: str
    expected_stdout: str


@dataclass(frozen=True)
class TestOutcome:
    test_id: str
    passed: bool
    verdict: str
    expected_stdout: str
    actual_stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool
    time_ms: int


@dataclass(frozen=True)
class SuiteResult:
    status: str
    compile_success: bool
    compile_stdout: str
    compile_stderr: str
    compile_exit_code: int | None
    tests: tuple[TestOutcome, ...]
    error: str | None = None

    @property
    def total(self) -> int:
        return len(self.tests)

    @property
    def passed(self) -> int:
        return sum(item.passed for item in self.tests)

    @property
    def success(self) -> bool:
        return self.compile_success and self.total > 0 and self.passed == self.total

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "total": self.total,
            "passed": self.passed,
            "failed": self.total - self.passed,
            "success": self.success,
        }


@dataclass(frozen=True)
class FaultLocation:
    rank: int
    line: int
    score: float
    branch_score: float | None
    source_line: str
    tie_start_rank: int
    tie_end_rank: int


@dataclass(frozen=True)
class LocalizationResult:
    status: str
    message: str
    locations: tuple[FaultLocation, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SanitizerSummary:
    status: str
    tests_run: int
    findings: tuple[dict[str, Any], ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RepairRun:
    status: str
    source_path: str
    tests_path: str
    test_count: int
    baseline: SuiteResult
    localization: LocalizationResult | None = None
    runtime_evidence: tuple[dict[str, Any], ...] = ()
    provider: str | None = None
    prompt_hash: str | None = None
    response: dict[str, Any] | None = None
    patch_diff: str | None = None
    validation: SuiteResult | None = None
    sanitizer: SanitizerSummary | None = None
    artifacts: dict[str, str] | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "source_path": self.source_path,
            "tests_path": self.tests_path,
            "test_count": self.test_count,
            "baseline": self.baseline.to_dict(),
            "localization": (
                self.localization.to_dict() if self.localization is not None else None
            ),
            "runtime_evidence": list(self.runtime_evidence),
            "provider": self.provider,
            "prompt_hash": self.prompt_hash,
            "response": self.response,
            "patch_diff": self.patch_diff,
            "validation": (
                self.validation.to_dict() if self.validation is not None else None
            ),
            "sanitizer": (
                self.sanitizer.to_dict() if self.sanitizer is not None else None
            ),
            "artifacts": self.artifacts or {},
            "message": self.message,
        }
