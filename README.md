# IChart2Code

Anonymous supplementary artifact for *Beyond Static Charts: Benchmarking
Multimodal Large Language Models for Interactive Chart Code Generation*.

## Contents

- `benchmark/`: an 85-task public subset drawn from seeds 1--25, including
  task manifests, task-local data, reference screenshots, and rubrics.
- `benchmark/reference_implementations/`: 85 executable canonical HTML files
  supplied only for reviewer inspection and evaluation reproducibility. Open
  `benchmark/reference_implementations/index.html` to browse them.
- `chartbench_factory/`: generation, browser execution, interaction
  resolution, evaluation, and TRAIL implementation code.
- `configs/`: non-secret prompt and browser-page templates.
- `models/`: example API endpoint configurations for generation, judging,
  TRAIL, and interaction resolution; all credentials are placeholders.
- `scripts/`: minimal TRAIL, evaluation, judging, and verification entry points;
  see `scripts/README.md` for their roles and execution order.
- `tests/`: focused tests for public inputs, evaluation, and TRAIL.
- `results/paper_results/`: non-redundant aggregate tables for RQ1--RQ3.
- `results/candidate_outputs_seed_0001_0025.zip`: 1,700 candidate HTML
  outputs for the released 85-task subset. The ZIP contains a solid-compressed
  `candidate_outputs.tar.xz`; extract both layers to recover the HTML files.

## Core scripts

The eight public entry points and their expected inputs, outputs, and execution
order are documented in `scripts/README.md`.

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
