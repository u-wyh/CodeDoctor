"""End-to-end tests for generic single-program repair without network calls."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from repair.models import ModelParameters
from repair.provider import FakeRepairModel
from sandbox.runner import RunnerConfig
from sandbox.runner.models import CompileResult, RunResult, RunnerResult, RunnerStatus

from codedoctor.models import LocalizationResult, SanitizerSummary
from codedoctor.repair_service import RepairService
from codedoctor.test_suite import TestSuiteError, evaluate_program, load_test_suite


PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONFIG = RunnerConfig(backend="local", run_timeout_seconds=0.2)


def fake_model(source: str) -> FakeRepairModel:
    return FakeRepairModel(
        ModelParameters("fake", "fake://", "test", 0.0, 4096, 1.0), source
    )


def no_fl(*_args: object) -> LocalizationResult:
    return LocalizationResult(
        "unavailable", "No reliable suspicious location is available from FL-v1."
    )


def clean_sanitizer(*_args: object) -> SanitizerSummary:
    return SanitizerSummary("pass", 1)


class GenericRepairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.tests_dir = self.root / "tests"
        self.tests_dir.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def source(self, value: str) -> Path:
        path = self.root / "main.cpp"
        path.write_text(value, encoding="utf-8")
        return path

    def make_tests(self, values: dict[str, tuple[str, str]]) -> tuple:
        for test_id, (input_text, output_text) in values.items():
            (self.tests_dir / f"{test_id}.in").write_text(
                input_text, encoding="utf-8"
            )
            (self.tests_dir / f"{test_id}.out").write_text(
                output_text, encoding="utf-8"
            )
        return load_test_suite(self.tests_dir)

    def service(self, model: FakeRepairModel, workspace: Path) -> RepairService:
        return RepairService(
            config=LOCAL_CONFIG,
            model=model,
            workspace_root=workspace,
            localizer=no_fl,
            sanitizer=clean_sanitizer,
        )

    def test_natural_order_handles_numeric_suffixes_and_literal_unicode(self) -> None:
        tests = self.make_tests({
            "case2": ("", ""),
            "case²": ("", ""),
            "case02": ("", ""),
            "case10": ("", ""),
        })
        self.assertEqual(
            ["case02", "case2", "case10", "case²"],
            [test.test_id for test in tests],
        )

    def test_correct_program_starts_no_repair(self) -> None:
        source = self.source(
            "#include <iostream>\nint main(){std::cout << \"ok\\n\";}\n"
        )
        tests = self.make_tests({"01": ("", "ok\n")})
        model = fake_model(source.read_text(encoding="utf-8"))
        result = self.service(model, self.root / "artifacts").run(
            source, self.tests_dir
        )
        self.assertTrue(evaluate_program(source, tests, LOCAL_CONFIG).success)
        self.assertEqual("no_repair_needed", result.status)
        self.assertEqual(0, model.calls)

    def test_platform_line_endings_do_not_trigger_repair(self) -> None:
        source = self.source("int main() {}\n")
        tests = self.make_tests({"01": ("", "first\nsecond\n")})

        for stdout, expected_verdict in (
            ("first\r\nsecond\r\n", "PASS"),
            ("first \r\nsecond\r\n", "WRONG_ANSWER"),
        ):
            with self.subTest(stdout=stdout):
                runner_result = RunnerResult(
                    RunnerStatus.SUCCESS,
                    CompileResult(True, 0, "", "", 0),
                    RunResult(True, 0, stdout, "", 0, False),
                )
                result = evaluate_program(
                    source, tests, LOCAL_CONFIG, runner=lambda *_args: runner_result
                )
                self.assertEqual(expected_verdict, result.tests[0].verdict)
                self.assertEqual(stdout, result.tests[0].actual_stdout)

    def test_wrong_answer_program(self) -> None:
        source = self.source(
            "#include <iostream>\nint main(){int a,b;std::cin>>a>>b;"
            "std::cout<<a-b<<'\\n';}\n"
        )
        result = evaluate_program(
            source, self.make_tests({"01": ("1 2\n", "3\n")}), LOCAL_CONFIG
        )
        self.assertEqual("test_failed", result.status)
        self.assertEqual("WRONG_ANSWER", result.tests[0].verdict)

    def test_c_source_uses_c_compiler(self) -> None:
        source = self.root / "main.c"
        source.write_text(
            "#include <stdio.h>\nint main(void){puts(\"ok\");return 0;}\n",
            encoding="utf-8",
        )
        result = evaluate_program(
            source, self.make_tests({"01": ("", "ok\n")}), LOCAL_CONFIG
        )
        self.assertTrue(result.success)

    def test_compile_error(self) -> None:
        source = self.source("int main() { return 0 }\n")
        self.make_tests({"01": ("", "")})
        result = self.service(
            fake_model("int main(){return 0;}\n"), self.root / "artifacts"
        ).run(source, self.tests_dir)
        self.assertEqual("compile_error", result.status)
        self.assertIn("error", result.baseline.compile_stderr.lower())

    def test_runtime_error(self) -> None:
        source = self.source("int main(){return 7;}\n")
        result = evaluate_program(
            source, self.make_tests({"01": ("", "")}), LOCAL_CONFIG
        )
        self.assertEqual("RUNTIME_ERROR", result.tests[0].verdict)
        self.assertEqual(7, result.tests[0].exit_code)

    def test_runtime_error_adds_bounded_sanitizer_evidence(self) -> None:
        source = self.source("int main(){return 7;}\n")
        self.make_tests({"01": ("", "")})

        def sanitizer(path: str | Path, *_args: object) -> SanitizerSummary:
            if "return 7" in Path(path).read_text(encoding="utf-8"):
                return SanitizerSummary(
                    "fail",
                    1,
                    (
                        {
                            "test_id": "01",
                            "analyzer": "asan",
                            "category": "memory_error",
                            "summary": "bounded finding",
                            "location": None,
                        },
                    ),
                )
            return SanitizerSummary("pass", 1)

        result = RepairService(
            config=LOCAL_CONFIG,
            model=fake_model("int main(){return 0;}\n"),
            workspace_root=self.root / "artifacts",
            localizer=no_fl,
            sanitizer=sanitizer,
        ).run(source, self.tests_dir)
        self.assertEqual("validated_on_provided_tests", result.status)
        self.assertIn("Sanitizer evidence: asan memory_error", result.runtime_evidence[0]["stderr"])

    def test_timeout(self) -> None:
        source = self.source("int main(){while(true){} return 0;}\n")
        result = evaluate_program(
            source, self.make_tests({"01": ("", "")}), LOCAL_CONFIG
        )
        self.assertEqual("TIME_LIMIT_EXCEEDED", result.tests[0].verdict)
        self.assertTrue(result.tests[0].timed_out)

    def test_pairing_error(self) -> None:
        (self.tests_dir / "01.in").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(TestSuiteError, "missing .out for: 01"):
            load_test_suite(self.tests_dir)

    def test_fake_provider_repairs_and_validates(self) -> None:
        source = self.source(
            "#include <iostream>\nint main(){int a,b;std::cin>>a>>b;"
            "std::cout<<a-b<<'\\n';}\n"
        )
        self.make_tests({"01": ("1 2\n", "3\n"), "02": ("5 7\n", "12\n")})
        model = fake_model(
            "#include <iostream>\nint main(){int a,b;std::cin>>a>>b;"
            "std::cout<<a+b<<'\\n';}\n"
        )
        result = self.service(model, self.root / "artifacts").run(
            source, self.tests_dir
        )
        self.assertEqual("validated_on_provided_tests", result.status)
        self.assertEqual(1, model.calls)
        self.assertEqual(2, result.validation.passed)
        self.assertEqual("pass", result.sanitizer.status)

    def test_patch_compile_failure(self) -> None:
        source = self.source("int main(){return 1;}\n")
        self.make_tests({"01": ("", "")})
        result = self.service(
            fake_model("int main(){return 0}\n"), self.root / "artifacts"
        ).run(source, self.tests_dir)
        self.assertEqual("patch_compile_failure", result.status)
        self.assertFalse(result.validation.compile_success)

    def test_original_source_is_never_overwritten(self) -> None:
        original = "int main(){return 1;}\n"
        source = self.source(original)
        self.make_tests({"01": ("", "")})
        workspace = self.root / "artifacts"
        result = self.service(
            fake_model("int main(){return 0;}\n"), workspace
        ).run(source, self.tests_dir)
        self.assertEqual(original, source.read_text(encoding="utf-8"))
        self.assertNotEqual(source, Path(result.artifacts["patched"]))
        self.assertTrue((workspace / "repair.json").is_file())

    def test_missing_credential_is_explicit_and_never_calls_network(self) -> None:
        source = self.source("int main(){return 1;}\n")
        self.make_tests({"01": ("", "")})
        service = RepairService(
            config=LOCAL_CONFIG,
            workspace_root=self.root / "artifacts",
            localizer=no_fl,
            sanitizer=clean_sanitizer,
        )
        with patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "", "CODEDOCTOR_API_KEY": ""},
            clear=False,
        ):
            result = service.run(source, self.tests_dir)
        self.assertEqual("credential_unavailable", result.status)
        self.assertIn("DeepSeek API credential unavailable", result.message)

    def test_json_cli_with_fake_provider(self) -> None:
        source = self.source("int main(){return 1;}\n")
        self.make_tests({"01": ("", "")})
        response = self.root / "response.cpp"
        response.write_text("int main(){return 0;}\n", encoding="utf-8")
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "codedoctor",
                "repair",
                str(source),
                str(self.tests_dir),
                "--backend",
                "local",
                "--skip-sanitizer",
                "--fake-response",
                str(response),
                "--workspace",
                str(self.root / "cli-artifacts"),
                "--json",
            ],
            cwd=PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        value = json.loads(completed.stdout)
        self.assertEqual("validated_on_provided_tests", value["status"])
        self.assertEqual("fake", value["provider"])


if __name__ == "__main__":
    unittest.main()
