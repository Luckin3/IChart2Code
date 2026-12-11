# IChart2Code

This repository accompanies *IChart2Code: Benchmarking Multimodal Large Language Models for Interactive Chart Code Generation* (AAAI 2027).

## Overview

![Overview](docs/overview.png)

## Contents

- `benchmark/` — Tasks, data, screenshots, reference charts, and rubrics.
- `chartbench_factory/` — Benchmark construction, task loading, browser execution, and evaluation.
- `baselines/` — Implementations and prompts for TRAIL and the compared methods.
- `configs/` — Benchmark settings and example model endpoint configurations.
- `scripts/` — Command-line entry points.
- `tests/` — Test suite.
- `results/` — Experiment outputs and aggregate paper results.
- `vendor/` — Bundled ECharts assets.

## Quick start

Install the dependencies and Chromium once from the repository root.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Benchmark evaluation

**Step 1. Prepare candidates and configure the endpoints.** Save each candidate as `results/<method>/outputs/<task_id>/candidate.html`. Replace `<method>` with the method you want to evaluate.

- **GUI resolver.** Set `base_url` to your UI-TARS service and fill in `api_key` if required in `models/GUI-Resolver.config.example.json`. The resolver calls `/resolve`.
- **LLM judge.** Set `base_url` and `api_key` in `models/Rubric-Judge.config.example.json`. The paper uses **Qwen3.6-Flash** (`qwen3.6-flash`) for all three rubric dimensions.

**Step 2. Evaluate one task.** Save the JSON below to `results/<method>/evaluation/<task_id>.json`. Use the task ID from the candidate directory in Step 1. Each run produces `<task_id>.report.json`.

```json
{"task_ids": ["<task_id>"]}
```

```bash
python scripts/evaluate_benchmark.py --candidates "results/<method>/outputs" --task-manifest "results/<method>/evaluation/<task_id>.json" --gui-agent-config models/GUI-Resolver.config.example.json --gui-agent-provider local-http --evidence-dir "results/<method>/evaluation/evidence" --skip-auxiliary-metrics --out "results/<method>/evaluation/<task_id>.report.json"
```

**Step 3. Run the rubric judges.** Use each available `judge_request_path` from the report with the matching script. The scripts save results alongside the requests.

```bash
python scripts/run_data_fidelity_judge.py --config models/Rubric-Judge.config.example.json --request path/to/data_fidelity_request.json
python scripts/run_static_visual_judge.py --config models/Rubric-Judge.config.example.json --request path/to/static_visual_request.json
python scripts/run_interaction_judge.py --config models/Rubric-Judge.config.example.json --request path/to/interaction_request.json
```

### TRAIL generation

**Step 1. Configure the generation model.** Set `base_url` and `api_key` in `models/Qwen3-VL-8B-Instruct.config.example.json`.

**Step 2. Generate a candidate for one task.** Set `<task_id>` to the task you want to run. TRAIL writes the final HTML to `results/TRAIL/outputs/<task_id>/candidate.html`.

```bash
python scripts/run_trail.py --config models/Qwen3-VL-8B-Instruct.config.example.json --task-id "<task_id>" --output-dir results/TRAIL/outputs
```

## Results

### RQ1. Overall Performance

<table>
<thead>
<tr><th rowspan="2">Model</th><th rowspan="2">Method</th><th colspan="4">Primary Metrics (%)</th><th colspan="3">Automatic Metrics</th></tr>
<tr><th>Exec. &uarr;</th><th>Data &uarr;</th><th>Static &uarr;</th><th>Interact. &uarr;</th><th>OCR F1 &uarr;</th><th>Edit Sim. &uarr;</th><th>SSIM &uarr;</th></tr>
</thead>
<tbody>
<tr><th rowspan="5">Gemini 3.1 Flash-Lite</th><td>Direct</td><td align="right">96.02</td><td align="right"><ins>76.60</ins></td><td align="right">59.42</td><td align="right"><strong>78.38</strong></td><td align="right">0.5429</td><td align="right">0.5153</td><td align="right">0.6938</td></tr>
<tr><td>CoT</td><td align="right"><ins>96.29</ins></td><td align="right">75.84</td><td align="right">60.14</td><td align="right">77.27</td><td align="right">0.5504</td><td align="right">0.5225</td><td align="right"><ins>0.6974</ins></td></tr>
<tr><td>SCoT<sup>*</sup></td><td align="right">96.02</td><td align="right">75.63</td><td align="right"><ins>61.50</ins></td><td align="right">76.13</td><td align="right"><ins>0.5588</ins></td><td align="right"><ins>0.5299</ins></td><td align="right">0.6957</td></tr>
<tr><td>Self-Refine<sup>*</sup></td><td align="right">85.94</td><td align="right">66.78</td><td align="right">58.40</td><td align="right">72.93</td><td align="right">0.5170</td><td align="right">0.5010</td><td align="right">0.6193</td></tr>
<tr><td>TRAIL (Ours)</td><td align="right"><strong>96.82</strong></td><td align="right"><strong>77.38</strong></td><td align="right"><strong>61.85</strong></td><td align="right"><ins>77.88</ins></td><td align="right"><strong>0.5612</strong></td><td align="right"><strong>0.5408</strong></td><td align="right"><strong>0.6987</strong></td></tr>
</tbody>
<tbody>
<tr><th rowspan="5">GPT-5.4 mini</th><td>Direct</td><td align="right">84.62</td><td align="right">67.21</td><td align="right">58.08</td><td align="right">63.10</td><td align="right">0.5130</td><td align="right"><ins>0.4948</ins></td><td align="right">0.6081</td></tr>
<tr><td>CoT</td><td align="right">81.70</td><td align="right">63.28</td><td align="right">52.90</td><td align="right">59.51</td><td align="right">0.4810</td><td align="right">0.4617</td><td align="right">0.5907</td></tr>
<tr><td>SCoT<sup>*</sup></td><td align="right">82.23</td><td align="right">64.84</td><td align="right">54.61</td><td align="right">61.74</td><td align="right">0.4897</td><td align="right">0.4711</td><td align="right">0.5941</td></tr>
<tr><td>Self-Refine<sup>*</sup></td><td align="right"><ins>89.39</ins></td><td align="right"><ins>70.77</ins></td><td align="right"><ins>62.58</ins></td><td align="right"><ins>68.10</ins></td><td align="right"><ins>0.5150</ins></td><td align="right">0.4932</td><td align="right"><ins>0.6468</ins></td></tr>
<tr><td>TRAIL (Ours)</td><td align="right"><strong>98.94</strong></td><td align="right"><strong>77.06</strong></td><td align="right"><strong>66.45</strong></td><td align="right"><strong>74.91</strong></td><td align="right"><strong>0.5863</strong></td><td align="right"><strong>0.5690</strong></td><td align="right"><strong>0.7100</strong></td></tr>
</tbody>
<tbody>
<tr><th rowspan="5">Qwen3-VL-Plus</th><td>Direct</td><td align="right">84.62</td><td align="right">60.84</td><td align="right">47.63</td><td align="right"><ins>60.91</ins></td><td align="right">0.5043</td><td align="right">0.4643</td><td align="right">0.6148</td></tr>
<tr><td>CoT</td><td align="right">85.68</td><td align="right">59.97</td><td align="right">47.67</td><td align="right">60.83</td><td align="right">0.5006</td><td align="right">0.4697</td><td align="right">0.6218</td></tr>
<tr><td>SCoT<sup>*</sup></td><td align="right"><ins>86.74</ins></td><td align="right"><ins>63.27</ins></td><td align="right"><strong>48.25</strong></td><td align="right">58.59</td><td align="right"><ins>0.5137</ins></td><td align="right"><ins>0.4714</ins></td><td align="right"><ins>0.6312</ins></td></tr>
<tr><td>Self-Refine<sup>*</sup></td><td align="right">74.01</td><td align="right">52.55</td><td align="right">41.00</td><td align="right">47.00</td><td align="right">0.4374</td><td align="right">0.4030</td><td align="right">0.5385</td></tr>
<tr><td>TRAIL (Ours)</td><td align="right"><strong>89.39</strong></td><td align="right"><strong>63.92</strong></td><td align="right"><ins>47.68</ins></td><td align="right"><strong>62.42</strong></td><td align="right"><strong>0.5225</strong></td><td align="right"><strong>0.4896</strong></td><td align="right"><strong>0.6477</strong></td></tr>
</tbody>
<tbody>
<tr><th rowspan="8">Qwen3-VL-8B-Instruct</th><td>Direct</td><td align="right">58.36</td><td align="right">35.43</td><td align="right"><ins>24.71</ins></td><td align="right">31.29</td><td align="right">0.3099</td><td align="right">0.2829</td><td align="right">0.4276</td></tr>
<tr><td>CoT</td><td align="right">54.38</td><td align="right">35.40</td><td align="right">22.66</td><td align="right">31.50</td><td align="right">0.2705</td><td align="right">0.2437</td><td align="right">0.3967</td></tr>
<tr><td>SCoT<sup>*</sup></td><td align="right">59.68</td><td align="right"><ins>39.13</ins></td><td align="right">24.32</td><td align="right"><ins>33.46</ins></td><td align="right">0.3140</td><td align="right">0.2787</td><td align="right">0.4360</td></tr>
<tr><td>Self-Refine<sup>*</sup></td><td align="right"><ins>61.27</ins></td><td align="right">37.82</td><td align="right">24.44</td><td align="right">31.99</td><td align="right"><ins>0.3181</ins></td><td align="right"><ins>0.2836</ins></td><td align="right"><ins>0.4478</ins></td></tr>
<tr><td>TRAIL (Ours)</td><td align="right"><strong>70.03</strong></td><td align="right"><strong>41.65</strong></td><td align="right"><strong>27.66</strong></td><td align="right"><strong>36.35</strong></td><td align="right"><strong>0.3758</strong></td><td align="right"><strong>0.3335</strong></td><td align="right"><strong>0.5135</strong></td></tr>
<tr><td>w/o Exec. Diagnostics</td><td align="right">58.36</td><td align="right">37.34</td><td align="right">26.29</td><td align="right">32.07</td><td align="right">0.3311</td><td align="right">0.3085</td><td align="right">0.4280</td></tr>
<tr><td>w/o Impl. Context</td><td align="right">55.97</td><td align="right">36.49</td><td align="right">21.74</td><td align="right">30.27</td><td align="right">0.2857</td><td align="right">0.2660</td><td align="right">0.4054</td></tr>
<tr><td>w/ Unstructured Feedback</td><td align="right">49.60</td><td align="right">30.66</td><td align="right">22.15</td><td align="right">26.54</td><td align="right">0.2920</td><td align="right">0.2642</td><td align="right">0.3612</td></tr>
</tbody>
</table>

Bold and underlined values mark the best and second-best results among the five complete methods for each model.

### RQ2. Evaluation Validity

Agreement with adjudicated human labels.

<table>
<thead>
<tr><th rowspan="2">Category</th><th colspan="3">Item-Level Agreement (Rubric-Guided)</th><th colspan="3">Task-Level Agreement (Generic)</th><th colspan="3">Task-Level Agreement (Rubric-Guided)</th></tr>
<tr><th>Precision</th><th>Recall</th><th>F1</th><th>Pearson &uarr;</th><th>CCC &uarr;</th><th>MAE &darr;</th><th>Pearson &uarr;</th><th>CCC &uarr;</th><th>MAE &darr;</th></tr>
</thead>
<tbody>
<tr><th>Data Fidelity</th><td align="right">0.7747</td><td align="right">0.9180</td><td align="right">0.8403</td><td align="right">0.7936</td><td align="right">0.7868</td><td align="right">16.84</td><td align="right">0.9461</td><td align="right">0.9452</td><td align="right">6.64</td></tr>
<tr><th>Static Visual Correctness</th><td align="right">0.9442</td><td align="right">0.9195</td><td align="right">0.9317</td><td align="right">0.8211</td><td align="right">0.8159</td><td align="right">15.35</td><td align="right">0.9589</td><td align="right">0.9578</td><td align="right">3.61</td></tr>
<tr><th>Interaction Correctness</th><td align="right">0.8332</td><td align="right">0.9027</td><td align="right">0.8665</td><td align="right">0.7407</td><td align="right">0.7011</td><td align="right">19.80</td><td align="right">0.9220</td><td align="right">0.9167</td><td align="right">9.20</td></tr>
<tr><th>Overall</th><td align="right">0.8579</td><td align="right">0.9126</td><td align="right">0.8844</td><td align="right">&mdash;</td><td align="right">&mdash;</td><td align="right">&mdash;</td><td align="right">&mdash;</td><td align="right">&mdash;</td><td align="right">&mdash;</td></tr>
</tbody>
</table>

### RQ3. Failure Mode Analysis

Executability uses all Direct candidates. The other dimensions report the mean per-candidate share of failed rubric items over executable Direct candidates.

<table>
<thead>
<tr><th colspan="5">Overall Failure Taxonomy</th></tr>
<tr><th>Category</th><th>Candidates</th><th>Failure Rate or Mean Failed-Item Share (%)</th><th>Leading Failure Mode</th><th>Contribution (pp)</th></tr>
</thead>
<tbody>
<tr><th>Executability</th><td align="right">1,508</td><td align="right">19.1</td><td>Runtime or load error</td><td align="right">10.81</td></tr>
<tr><th>Data Fidelity</th><td align="right">1,220</td><td align="right">25.8</td><td>Missing or extraneous records</td><td align="right">13.18</td></tr>
<tr><th>Static Visual Correctness</th><td align="right">1,220</td><td align="right">41.3</td><td>Text and annotations</td><td align="right">13.53</td></tr>
<tr><th>Interaction Correctness</th><td align="right">1,220</td><td align="right">27.8</td><td>Incorrect content or feedback</td><td align="right">10.93</td></tr>
</tbody>
<tbody>
<tr><th colspan="5">Top Five Failure Modes by Model</th></tr>
<tr><th>Model</th><th>Rank</th><th>Category</th><th>Failure Mode</th><th>Contribution (pp)</th></tr>
</tbody>
<tbody>
<tr><th rowspan="5">Gemini 3.1 Flash-Lite</th><td align="right">1</td><td>Static Visual Correctness</td><td>Text and annotations</td><td align="right">13.33</td></tr>
<tr><td align="right">2</td><td>Data Fidelity</td><td>Missing or extraneous records</td><td align="right">11.94</td></tr>
<tr><td align="right">3</td><td>Interaction Correctness</td><td>Incorrect content or feedback</td><td align="right">8.05</td></tr>
<tr><td align="right">4</td><td>Static Visual Correctness</td><td>Color and styling</td><td align="right">7.50</td></tr>
<tr><td align="right">5</td><td>Data Fidelity</td><td>Incorrect data-to-visual mapping</td><td align="right">5.90</td></tr>
</tbody>
<tbody>
<tr><th rowspan="5">GPT-5.4 mini</th><td align="right">1</td><td>Executability</td><td>Runtime or load error</td><td align="right">15.38</td></tr>
<tr><td align="right">2</td><td>Data Fidelity</td><td>Missing or extraneous records</td><td align="right">11.49</td></tr>
<tr><td align="right">3</td><td>Static Visual Correctness</td><td>Text and annotations</td><td align="right">10.78</td></tr>
<tr><td align="right">4</td><td>Interaction Correctness</td><td>Incorrect content or feedback</td><td align="right">9.62</td></tr>
<tr><td align="right">5</td><td>Interaction Correctness</td><td>Missing or non-responsive interaction</td><td align="right">8.96</td></tr>
</tbody>
<tbody>
<tr><th rowspan="5">Qwen3-VL-Plus</th><td align="right">1</td><td>Data Fidelity</td><td>Missing or extraneous records</td><td align="right">13.82</td></tr>
<tr><td align="right">2</td><td>Static Visual Correctness</td><td>Text and annotations</td><td align="right">13.29</td></tr>
<tr><td align="right">3</td><td>Executability</td><td>Runtime or load error</td><td align="right">11.14</td></tr>
<tr><td align="right">4</td><td>Interaction Correctness</td><td>Incorrect content or feedback</td><td align="right">10.35</td></tr>
<tr><td align="right">5</td><td>Data Fidelity</td><td>Incorrect data-to-visual mapping</td><td align="right">10.09</td></tr>
</tbody>
<tbody>
<tr><th rowspan="5">Qwen3-VL-8B-Instruct</th><td align="right">1</td><td>Executability</td><td>Blank or incomplete rendering</td><td align="right">28.12</td></tr>
<tr><td align="right">2</td><td>Interaction Correctness</td><td>Incorrect content or feedback</td><td align="right">18.42</td></tr>
<tr><td align="right">3</td><td>Static Visual Correctness</td><td>Text and annotations</td><td align="right">18.18</td></tr>
<tr><td align="right">4</td><td>Interaction Correctness</td><td>Missing or non-responsive interaction</td><td align="right">18.03</td></tr>
<tr><td align="right">5</td><td>Data Fidelity</td><td>Missing or extraneous records</td><td align="right">16.73</td></tr>
</tbody>
</table>

## Supplementary Experiments

### Reference Implementation Scores

We evaluated all 377 reference implementations. Data Fidelity uses the revised structured records evidence protocol.

| Tasks | Executability (%) | Data Fidelity (%) | Static Visual Correctness (%) | Interaction Correctness (%) |
| ---: | ---: | ---: | ---: | ---: |
| 377 | 100.00 | 94.45 | 93.31 | 94.94 |

### Direct Generation with Stronger Models

Each model generated candidates for all 377 tasks using Direct prompting.

| Model | Executability (%) | Data Fidelity (%) | Static Visual Correctness (%) | Interaction Correctness (%) |
| --- | ---: | ---: | ---: | ---: |
| GPT-5.4 | 92.57 | 87.93 | 68.57 | 70.13 |
| Claude Sonnet 5 | 93.37 | 83.93 | 74.61 | 62.72 |
| DeepSeek-V4.1-Flash-1017 | 94.96 | 82.72 | 74.39 | 77.23 |

### Human and Cross-Model Judge Agreement

**Human agreement.** Three annotators independently labeled 5,790 rubric items from the original RQ2 sample without seeing judge outputs. Final labels used majority vote.

| Category | Rubric items | Fleiss’ κ |
| --- | ---: | ---: |
| Data Fidelity | 1,166 | 0.679 |
| Static Visual Correctness | 2,386 | 0.798 |
| Interaction Correctness | 2,238 | 0.819 |
| Overall | 5,790 | 0.782 |

**Cross-model judge agreement.** We chose Qwen3.6-Flash for cost efficiency and robustness. We compared its overall task scores with those from Gemini-3.8-Flash and GPT-6.1-Sol on Direct outputs for all 377 tasks. The table reports Pearson's *r* with 95% seed-cluster bootstrap confidence intervals.

| Generation model (Direct) | Gemini-3.8-Flash | GPT-6.1-Sol |
| --- | ---: | ---: |
| Qwen3-VL-8B-Instruct | 0.977 [0.970, 0.983] | 0.971 [0.963, 0.978] |
| DeepSeek-V4.1-Flash-1017 | 0.933 [0.899, 0.954] | 0.885 [0.837, 0.916] |

## Future Work

- Extend IChart2Code to instruction-guided chart editing.
- Study chart reasoning tasks that require multi-step interactions.
- Use a more accurate agent-as-a-judge approach for interactive chart evaluation.

## Citation

```bibtex
@misc{zhang2026ichart2codebenchmarkingmultimodallarge,
  title={IChart2Code: Benchmarking Multimodal Large Language Models for Interactive Chart Code Generation},
  author={Xu Zhang and Hongzhang Zheng and Zhili Huang and Yaoyi Wang and Ling Xu and Sheng Huang},
  year={2026},
  eprint={2609.32413},
  archivePrefix={arXiv},
  primaryClass={cs.SE},
  url={https://arxiv.org/abs/2609.32413},
}
```
