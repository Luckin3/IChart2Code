# IChart2Code

Anonymous supplementary artifact for *Beyond Static Charts: Benchmarking
Multimodal Large Language Models for Interactive Chart Code Generation*.

## Contents

- `benchmark/`: an 85-task public subset drawn from seeds 1--25, including
  task manifests, task-local data, reference screenshots, and rubrics.
- `benchmark/task_difficulty.xlsx`: task-level difficulty metadata kept
  separate from model-facing task inputs and judge rubrics.
- `benchmark/reference_implementations/`: 85 executable canonical HTML files
  supplied only for reviewer inspection and evaluation reproducibility. Open
  `benchmark/reference_implementations/index.html` to browse them.
- `chartbench_factory/`: generation, browser execution, interaction
  resolution, evaluation, and TRAIL implementation code.
- `configs/`: non-secret prompt templates for Direct, CoT, SCoT,
  Self-Refine, and TRAIL, together with the standardized reference-page
  template. API endpoint configurations are kept separately under `models/`.
- `models/`: example API endpoint configurations for the four generation
  models, the shared rubric judge, and the UI-TARS fallback resolver; all
  credentials are placeholders. TRAIL accepts any released generation-model
  configuration rather than requiring a method-specific model file.
- `scripts/`: generation, evaluation, judging, and verification entry points;
  see `scripts/README.md` for their roles and execution order.
- `tests/`: focused tests for public inputs, evaluation, and TRAIL.
- `results/paper_results/`: non-redundant aggregate tables for RQ1--RQ3.
- `results/candidate_outputs_seed_0001_0025.zip`: 1,700 candidate HTML
  outputs for the released 85-task subset. The ZIP contains a solid-compressed
  `candidate_outputs.tar.xz`; extract both layers to recover the HTML files.

## Released subset and full benchmark

The paper evaluates the complete benchmark of 377 tasks. This anonymous
supplementary artifact releases a fixed, contiguous subset of 85 tasks from
seeds 1--25; it does not contain the complete benchmark dataset. Packaging all
task-local data, reference screenshots, executable reference implementations,
and candidate outputs for 377 tasks would make the anonymous review artifact
impractically large. The full release also requires a final redistribution and
licensing audit of all source-derived assets, which is handled separately from
the anonymous submission package.

The released subset is sufficient to inspect complete task records, execute
the evaluation and interaction-resolution pipeline, browse canonical charts,
and validate the artifact interfaces. It is not presented as a replacement for
the full 377-task benchmark or as the source from which the paper's aggregate
scores were computed. Compact aggregate results for the full benchmark are
provided under `results/paper_results/`.

## Configuration assets

- `configs/prompt_templates/compared_methods/`: the exact Direct, CoT, SCoT,
  and three-stage Self-Refine templates used in the experiments.
- `configs/prompt_templates/trail_generation/`: the initial-generation
  template used by TRAIL; it matches the Direct generation contract.
- `configs/reference/reference_page_template.html`: the standardized page
  wrapper used when constructing and rendering reference charts.
- `models/Rubric-Judge.config.example.json`: the shared Qwen3.6-Flash endpoint
  configuration used by the Data, Static, and Interaction judge runners;
  each runner supplies its own dimension-specific prompt.
- `models/GUI-Resolver.config.example.json`: the single UI-TARS fallback
  resolver configuration used after deterministic DOM-aware and
  ECharts/ZRender-aware resolution. All credentials remain placeholders.

## Core scripts

The public entry points include runnable generation for TRAIL and all four
compared methods, evaluation and judge runners, and offline artifact
verification. Their expected inputs, outputs, and execution order are
documented in `scripts/README.md`.

## Tests

The focused test suite covers the released public subset, evaluation and judge
interfaces, interaction observations, and the TRAIL planner, action compiler,
runner, and repair stages. Run it from the repository root:

```text
python -B -m pytest -q tests
```

## Verify the artifact

From the repository root, run:

```text
python -B scripts/verify_release.py
```

This offline check verifies file integrity, benchmark counts, and the compact
RQ1--RQ3 results reported with the artifact. Generation and MLLM-based judging
require separately configured model endpoints.

## Access boundary

The released benchmark directory is a compact seed 1--25 subset; the paper
results were computed on the full 377-task benchmark. Public task inputs are
limited to the reference screenshot, instruction, and task-local data listed in
the `*.public.jsonl` manifests. Canonical HTML files are released separately
under `benchmark/reference_implementations/` for reviewer inspection and
evaluation reproducibility; they are not task inputs and must never be exposed
to evaluated models. Descriptions and all API credentials are omitted.
