# Script entry points

Run all commands from the repository root. Paths shown below are examples;
replace candidate, output, request, and configuration paths as needed.

| Script | Purpose | Network/model endpoint |
| --- | --- | --- |
| `run_trail.py` | Runs the TRAIL Developer--Inspector pipeline: initial generation, task-conditioned inspection planning, browser trajectory collection, diagnosis, and at most one repair in the released main setting. | Required |
| `run_compared_method.py` | Generates candidates with the exact Direct, CoT, SCoT, or three-stage Self-Refine templates used in the experiments. | Required |
| `run_executability_metrics.py` | Executes a directory of candidates in Playwright and writes task-level executability checks and browser diagnostics. | Not required |
| `evaluate_benchmark.py` | Applies the executability gate, collects Data/Static/Interaction observations, resolves prescribed interactions, and prepares rubric-level evaluation records. | Required only when a GUI-agent resolver is configured |
| `run_data_fidelity_judge.py` | Applies the configured MLLM judge to one prepared Data Fidelity request. | Required |
| `run_static_visual_judge.py` | Applies the configured MLLM judge to one prepared Static Visual Correctness request. | Required |
| `run_interaction_judge.py` | Applies the configured MLLM judge to one prepared Interaction Correctness request grounded in browser observations. | Required |
| `run_auxiliary_metrics.py` | Computes executability-gated OCR F1, OCR edit similarity, and container SSIM. OCR uses the released reference screenshots; container SSIM uses the separately released evaluation-only reference implementations. | Not required |
| `verify_release.py` | Performs offline checks for artifact integrity, anonymity/credentials, benchmark counts, candidate archives, naming, and the compact RQ1--RQ3 result tables. | Not required |

## Typical workflow

1. Generate candidates with `run_trail.py` or `run_compared_method.py`.
2. Run `run_executability_metrics.py` for the standalone Executability score.
3. Run `evaluate_benchmark.py` to collect task- and rubric-indexed observations.
4. Submit the generated judge requests with the three `run_*_judge.py` entry
   points.
5. Optionally compute diagnostic OCR/SSIM metrics with
   `run_auxiliary_metrics.py`.
6. Before redistribution, run `verify_release.py` and the test suite.

## Configuration

All API-facing example configurations are stored in `models/`. Copy an
appropriate `*.config.example.json` file outside version control, replace the
placeholders with your endpoint settings, and pass that file through the
corresponding `--config` or `--model-config` argument. Prompt and browser-page
templates under `configs/` are non-secret experiment assets.

The three rubric-judge scripts share
`models/Rubric-Judge.config.example.json`; their dimension-specific prompts
are loaded by the corresponding runners. Interaction resolution uses the
single `models/GUI-Resolver.config.example.json` only as the UI-TARS fallback
after deterministic DOM-aware and ECharts/ZRender-aware resolution.

## Generation examples

Validate TRAIL with any released generation-model configuration without
issuing an API request:

```text
python -B scripts/run_trail.py --config models/Qwen3-VL-8B-Instruct.config.example.json --start-seed 1 --end-seed 1 --max-tasks 1 --validate-only
```

Generate one seed with a compared method (replace `Direct` with `CoT`, `SCoT`,
or `Self-Refine` as needed):

```text
python -B scripts/run_compared_method.py --method Direct --model-config models/GPT-5.4-mini.config.example.json --seed 1 --out results/Direct/outputs
```

## GUI resolver configuration

`models/GUI-Resolver.config.example.json` describes the local UI-TARS
`/resolve` service. Select its backend explicitly when collecting interaction
observations:

```text
python -B scripts/evaluate_benchmark.py --candidates <candidate-directory> --gui-agent-config models/GUI-Resolver.config.example.json --gui-agent-provider local-http --out <report.json>
```

Use `python -B scripts/<script>.py --help` for the complete command-line
arguments of an entry point.
