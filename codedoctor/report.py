"""Human-readable and JSON reporting for generic repair runs."""

import json

from .models import RepairRun, SuiteResult


def _bounded(value: str, limit: int = 2000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "\n...[truncated]"


def _suite(lines: list[str], result: SuiteResult) -> None:
    lines.append(f"Compile: {'PASS' if result.compile_success else 'FAIL'}")
    if not result.compile_success:
        detail = result.compile_stderr or result.error or "no compiler output"
        lines.extend(("", _bounded(detail.rstrip())))
        return
    lines.append("")
    for item in result.tests:
        lines.append(f"Test {item.test_id}: {item.verdict}")
        if not item.passed:
            lines.extend(
                (
                    "Expected:",
                    _bounded(item.expected_stdout.rstrip()),
                    "Actual:",
                    _bounded(item.actual_stdout.rstrip()),
                )
            )
            if item.stderr:
                lines.extend(("stderr:", _bounded(item.stderr.rstrip())))
    lines.extend(("", f"Result: {result.passed}/{result.total} passed"))


def render_text(result: RepairRun) -> str:
    lines = [
        "=" * 40,
        "CodeDoctor Automated Program Repair",
        "=" * 40,
        "",
        f"Source: {result.source_path}",
        f"Tests: {result.test_count}",
        "",
        "[1/5] Running baseline tests",
    ]
    _suite(lines, result.baseline)
    if result.status in {"compile_error", "internal_error", "no_repair_needed"}:
        lines.extend(("", "=" * 40, f"Result: {result.message}", "=" * 40))
        return "\n".join(lines) + "\n"

    lines.extend(("", "[2/5] Fault localization"))
    if result.localization and result.localization.locations:
        for item in result.localization.locations:
            lines.append(
                f"#{item.rank} {result.source_path}:{item.line} "
                f"score={item.score:.3f}"
            )
    elif result.localization:
        lines.append(result.localization.message)

    lines.extend(("", "[3/5] Collecting runtime evidence"))
    expected_by_id = {
        item.test_id: item.expected_stdout.rstrip() for item in result.baseline.tests
    }
    for item in result.runtime_evidence:
        lines.append(f"Failing testcase: {item['test_id']} ({item['verdict']})")
        lines.append(f"Expected: {expected_by_id.get(str(item['test_id']), '')}")
        lines.append(f"Actual:   {str(item['actual_stdout']).rstrip()}")
        if item["stderr"]:
            lines.append(f"stderr:   {_bounded(str(item['stderr']).rstrip())}")
        lines.append(
            f"exit_code={item['exit_code']} timed_out={str(item['timed_out']).lower()}"
        )

    lines.extend(("", "[4/5] Generating repair"))
    if result.patch_diff is None:
        lines.append(result.message or "Repair generation failed.")
        lines.extend(("", "=" * 40, f"Result: {result.status}", "=" * 40))
        return "\n".join(lines) + "\n"
    lines.append(f"{result.provider}: success")
    lines.extend(("", "Patch:", result.patch_diff.rstrip()))

    lines.extend(("", "[5/5] Validating patch"))
    if result.validation is not None:
        lines.append(
            f"Compile     {'PASS' if result.validation.compile_success else 'FAIL'}"
        )
        lines.append(
            f"Tests       {result.validation.passed}/{result.validation.total} "
            f"{'PASS' if result.validation.success else 'FAIL'}"
        )
        if not result.validation.success:
            for item in result.validation.tests:
                if not item.passed:
                    lines.append(f"Test {item.test_id}: {item.verdict}")
                    lines.append(f"Expected: {_bounded(item.expected_stdout.rstrip())}")
                    lines.append(f"Actual:   {_bounded(item.actual_stdout.rstrip())}")
    if result.sanitizer is not None:
        lines.append(f"Sanitizer   {result.sanitizer.status.upper()}")
        for finding in result.sanitizer.findings:
            lines.append(
                f"  {finding['test_id']}: {finding['category']} "
                f"({finding['summary']})"
            )
    lines.extend(
        (
            "",
            "=" * 40,
            f"Result: {result.message}",
        )
    )
    if result.artifacts and result.artifacts.get("patched"):
        lines.append(f"Patched source: {result.artifacts['patched']}")
    lines.append("=" * 40)
    return "\n".join(lines) + "\n"


def render_json(result: RepairRun) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
