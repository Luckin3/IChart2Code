# IChart2Code

Anonymous supplementary artifact for *Beyond Static Charts: Benchmarking
Multimodal Large Language Models for Interactive Chart Code Generation*.

## Contents

- `benchmark/`: an 85-task public subset drawn from seeds 1--25, including
  task manifests, task-local data, reference screenshots, and rubrics.
- `chartbench_factory/`: generation, browser execution, interaction
  resolution, evaluation, and TRAIL implementation code.
- `scripts/`: minimal TRAIL, evaluation, judging, and verification entry points.
- `tests/`: focused tests for public inputs, evaluation, and TRAIL.
- `results/paper_results/`: non-redundant aggregate tables for RQ1--RQ3.
- `results/candidate_outputs_seed_0001_0025.zip`: 1,700 candidate HTML
  outputs for the released 85-task subset. The ZIP contains a solid-compressed
  `candidate_outputs.tar.xz`; extract both layers to recover the HTML files.

## Core scripts

- `run_trail.py`: runs the Developer--Inspector generation and refinement loop.
- `evaluate_benchmark.py`: executes candidates, collects observations, and
  prepares rubric-judging requests.
- `run_executability_metrics.py`: performs batch browser executability checks.
- `run_data_fidelity_judge.py`: judges Data Fidelity rubric items.
- `run_static_visual_judge.py`: judges Static Visual Correctness rubric items.
- `run_interaction_judge.py`: judges Interaction Correctness from browser
  interaction observations.
- `run_auxiliary_metrics.py`: computes executability-gated OCR and SSIM metrics.
- `verify_release.py`: verifies layout, hashes, counts, archives, and RQ results.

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
limited to the reference screenshot, instruction, and task-local data. The
canonical `reference.html` is a hidden reference implementation rather than a
task input or required evaluation input, so it is intentionally excluded to
prevent solution leakage. Descriptions and all API credentials are also omitted.
