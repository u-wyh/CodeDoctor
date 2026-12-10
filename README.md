# CodeDoctor

CodeDoctor is an **LLM-based Automated Program Repair Framework** for C/C++ programs. It combines fault localization, evidence-bounded LLM repair, controlled execution feedback, and progressively stronger patch validation on the Codeflaws benchmark.

> The core experimental pipeline (Phases 4-9) is frozen. The repository preserves the formal protocols, manifests, result tables, and reproducibility hashes; lightweight checks do not call an LLM API or rerun the expensive formal experiments.

## 浏览项目

- [Quick Demo](#quick-demo)使用固定的离线候选补丁，可以观察一份源码从样例失败到通过验证的过程。
- [命令行包](codedoctor/)组织单文件修复流程，[示例](examples/repair_demo/)包含可直接复现的输入、期望输出和离线候选补丁。
- [最终研究总结](benchmark/reports/final_research_summary.md)说明评测结论与边界，[工程审计](docs/FINAL_ENGINEERING_AUDIT.md)记录复现入口和产物。

## 核心模块

- **Fault Localization**：基于 gcov line/branch evidence 的 SBFL 与冻结的 FL-v1 tie-breaking。
- **LLM Repair**：严格区分 Base、FL-v1 与 Runtime Evidence 的单次修复消融。
- **Execution Feedback**：使用同一 first patch 的 Retry/Feedback 配对比较。
- **Patch Validation**：V1 repair tests、V2 hidden validation、V3 sanitizer 与 V4 differential validation ladder。

## 环境要求

- Linux
- Python 3.10 或更高版本（核心控制与测试仅使用 Python 标准库）
- Docker daemon（运行默认 sandbox 与 sanitizer integration tests）
- `g++`，支持 C++17（仅 local backend 或直接编译示例时需要）

构建专用镜像后即可运行 Docker smoke；不需要数据库、前后端服务或 LLM credential。

## Quick Demo

通用单程序入口接收一个 C/C++ 源文件和一组 provided tests，依次执行 baseline testing、FL-v1、runtime evidence、DeepSeek repair、patch validation 和 sanitizer validation：

```bash
export DEEPSEEK_API_KEY='...'
python3 -m codedoctor repair \
  examples/repair_demo/main.cpp \
  examples/repair_demo/tests
```

测试目录按相同文件名前缀配对，缺少任意一侧都会明确报错：

```text
tests/
├── 01.in
├── 01.out
├── 02.in
└── 02.out
```

`*.in` 是 stdin，`*.out` 是 expected stdout。生成内容保存在 `.codedoctor/original.cpp`、`.codedoctor/patched.cpp` 和 `.codedoctor/repair.json`，原始源码不会被覆盖。机器调用可追加 `--json`。

没有 credential 时，CLI 会停止在 repair step，并提示设置 `DEEPSEEK_API_KEY`。以下确定性 offline smoke 使用已有 `FakeRepairModel`，只用于检查完整工程流程，不会访问网络，也不构成 LLM repair 结果：

```bash
python3 -m codedoctor repair \
  examples/repair_demo/main.cpp \
  examples/repair_demo/tests \
  --fake-response examples/repair_demo/fake_response.cpp
```

成功结果严格表述为 `VALIDATED ON PROVIDED TESTS`，并明确提示这不证明语义正确性。通用 CLI 只是 frozen research pipeline 之上的 orchestration/adapter 展示层，不属于 Phase 7-9 的正式实验结果，也不会读取或覆盖 frozen experiment artifacts。

## 最终实验结果

- [Final Research Summary](benchmark/reports/final_research_summary.md)
- [Final Experiment Registry](benchmark/metadata/final/final_experiment_registry.json)
- [Reproducibility Registry](benchmark/metadata/final/reproducibility_registry.json)
- [Final Tables](benchmark/reports/final_tables/)
- [Development Log](docs/DEVELOPMENT_LOG.md)


## 运行与复现

[工程运行与实验参考](docs/engineering-reference.md)包含 fresh clone 复现步骤、沙箱构建、测试命令、Codeflaws 数据和证据消融实验。
