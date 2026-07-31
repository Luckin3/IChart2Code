#!/usr/bin/env python3
"""Offline integrity and paper-result checks for the release artifact."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import tarfile
import zipfile
from pathlib import Path

from openpyxl import load_workbook


ROOT = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".cfg", ".css", ".html", ".ini", ".js", ".json", ".jsonl", ".md", ".py", ".tex", ".txt", ".yaml", ".yml"}
SECRET_PATTERN = re.compile(r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{30,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AIza[A-Za-z0-9_-]{30,})")
CREDENTIAL_KEYS = {
    "api_key",
    "apikey",
    "api_token",
    "access_token",
    "bearer_token",
    "authorization",
    "password",
    "secret",
}
LEGACY_METHOD_TOKEN = "".join(("ra", "af"))
LEGACY_VERSION_TOKENS = ("".join(("v", "10")), "".join(("v", "11")))


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def close(actual: float, expected: float, tolerance: float = 1e-6) -> None:
    if not math.isclose(actual, expected, abs_tol=tolerance):
        raise AssertionError(f"Expected {expected}, found {actual}")


def read_csv(relative: str) -> list[dict[str, str]]:
    with (ROOT / relative).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def verify_manifest() -> None:
    manifest = json.loads((ROOT / "ARTIFACT_MANIFEST.json").read_text(encoding="utf-8"))
    for record in manifest["files"]:
        path = ROOT / record["path"]
        if not path.is_file():
            raise AssertionError(f"Missing file: {record['path']}")
        if path.stat().st_size != record["bytes"] or digest(path) != record["sha256"]:
            raise AssertionError(f"Integrity mismatch: {record['path']}")


def verify_anonymity_and_secrets() -> None:
    forbidden_literals = ("c:\\users\\86177", "e:\\interactivechartbench", "zhangx@stu.cqu.edu.cn")
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if path.resolve() == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        lowered = text.lower()
        if SECRET_PATTERN.search(text):
            raise AssertionError(f"Possible literal credential: {path.relative_to(ROOT)}")
        if any(value in lowered for value in forbidden_literals):
            raise AssertionError(f"Possible identifying path or address: {path.relative_to(ROOT)}")

    def inspect_json(value: object, path: Path, location: str = "$") -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = str(key).lower().replace("-", "_")
                if normalized in CREDENTIAL_KEYS:
                    allowed = item is None or item == "" or (
                        isinstance(item, str) and item.startswith("<") and item.endswith(">")
                    )
                    if not allowed:
                        raise AssertionError(
                            f"Literal credential field in {path.relative_to(ROOT)} at {location}.{key}"
                        )
                inspect_json(item, path, f"{location}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                inspect_json(item, path, f"{location}[{index}]")

    for config_root in (ROOT / "configs", ROOT / "models"):
        if not config_root.exists():
            continue
        for path in config_root.rglob("*.json"):
            inspect_json(json.loads(path.read_text(encoding="utf-8-sig")), path)


def verify_release_naming() -> None:
    baseline_directories = [
        path for path in ROOT.rglob("*") if path.is_dir() and path.name.lower() == "baselines"
    ]
    if baseline_directories:
        raise AssertionError(f"Baseline directory remains: {baseline_directories[0].relative_to(ROOT)}")
    for path in ROOT.rglob("*"):
        if ".git" in path.parts:
            continue
        if path.resolve() == Path(__file__).resolve():
            continue
        relative = path.relative_to(ROOT)
        if LEGACY_METHOD_TOKEN in path.name.lower():
            raise AssertionError(f"Legacy method path remains: {relative}")
        if any(token in path.name.lower() for token in LEGACY_VERSION_TOKENS):
            raise AssertionError(f"Legacy method-version path remains: {relative}")
        if relative.parts and relative.parts[0] in {"benchmark", "vendor"}:
            continue
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES | {".csv"}:
            content = path.read_text(encoding="utf-8", errors="ignore")
            if re.search(LEGACY_METHOD_TOKEN, content, re.I):
                raise AssertionError(f"Legacy method name remains: {relative}")
            if any(re.search(token, content, re.I) for token in LEGACY_VERSION_TOKENS):
                raise AssertionError(f"Legacy method-version name remains: {relative}")


def verify_minimal_layout() -> None:
    if (ROOT / "paper").exists():
        raise AssertionError("paper/ must not be included in the code artifact")
    if (ROOT / "experiments").exists():
        raise AssertionError("experiments/ must not be included in the compact artifact")
    if (ROOT / "src").exists():
        raise AssertionError("Use root-level chartbench_factory/ without redundant src/ nesting")
    if not (ROOT / "chartbench_factory").is_dir():
        raise AssertionError("Missing root-level chartbench_factory/ package")

    expected_prompt_templates = {
        "cot/prompt.txt",
        "direct/prompt.txt",
        "scot/prompt.txt",
        "self_refine/critique_prompt.txt",
        "self_refine/generate_prompt.txt",
        "self_refine/refine_prompt.txt",
    }
    prompt_root = ROOT / "configs/prompt_templates/compared_methods"
    actual_prompt_templates = {
        path.relative_to(prompt_root).as_posix() for path in prompt_root.rglob("*.txt")
    }
    if actual_prompt_templates != expected_prompt_templates:
        raise AssertionError(
            "Missing or unexpected compared-method prompts: "
            f"{sorted(actual_prompt_templates ^ expected_prompt_templates)}"
        )

    expected_model_configs = {
        "Gemini-3.1-Flash.config.example.json",
        "GPT-5.4-mini.config.example.json",
        "GUI-Resolver.config.example.json",
        "Qwen3-VL-8B-Instruct.config.example.json",
        "Qwen3-VL-Plus.config.example.json",
        "Rubric-Judge.config.example.json",
    }
    actual_model_configs = {path.name for path in (ROOT / "models").glob("*.json")}
    if actual_model_configs != expected_model_configs:
        raise AssertionError(
            "Missing or unexpected model configurations: "
            f"{sorted(actual_model_configs ^ expected_model_configs)}"
        )

    readmes = {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*")
        if path.is_file()
        and path.name.lower().startswith("readme")
        and not {".git", ".pytest_cache", "__pycache__"}.intersection(path.parts)
    }
    expected_readmes = {"README.md", "scripts/README.md"}
    if readmes != expected_readmes:
        raise AssertionError(f"Unexpected README files: {sorted(readmes ^ expected_readmes)}")

    expected_scripts = {
        "evaluate_benchmark.py",
        "run_auxiliary_metrics.py",
        "run_compared_method.py",
        "run_data_fidelity_judge.py",
        "run_executability_metrics.py",
        "run_interaction_judge.py",
        "run_static_visual_judge.py",
        "run_trail.py",
        "verify_release.py",
    }
    actual_scripts = {path.name for path in (ROOT / "scripts").glob("*.py")}
    if actual_scripts != expected_scripts:
        raise AssertionError(f"Unexpected scripts: {sorted(actual_scripts ^ expected_scripts)}")

    expected_tests = {
        "conftest.py",
        "evaluation/test_data_fidelity_judge.py",
        "evaluation/test_executability.py",
        "evaluation/test_interaction_evidence.py",
        "evaluation/test_interaction_judge.py",
        "evaluation/test_judge_prompt_templates.py",
        "test_public_subset.py",
        "trail/test_action_compiler.py",
        "trail/test_cli.py",
        "trail/test_planner.py",
        "trail/test_repair.py",
        "trail/test_runner.py",
    }
    test_root = ROOT / "tests"
    actual_tests = {
        path.relative_to(test_root).as_posix() for path in test_root.rglob("*.py")
    }
    if actual_tests != expected_tests:
        raise AssertionError(f"Unexpected tests: {sorted(actual_tests ^ expected_tests)}")

    expected_results = {
        "rq1/ablation.csv",
        "rq1/overall_performance.csv",
        "rq2/item_level_agreement.csv",
        "rq2/sampling_and_counts.json",
        "rq2/task_level_agreement.csv",
        "rq3/model_domain_failure_rates.csv",
        "rq3/model_failure_distributions.csv",
        "rq3/overall_failure_taxonomy.csv",
        "rq3/subcategory_contributions.csv",
    }
    result_root = ROOT / "results/paper_results"
    actual_results = {
        path.relative_to(result_root).as_posix() for path in result_root.rglob("*") if path.is_file()
    }
    if actual_results != expected_results:
        raise AssertionError(f"Unexpected paper results: {sorted(actual_results ^ expected_results)}")


def verify_candidate_archive() -> None:
    archive_path = ROOT / "results/candidate_outputs_seed_0001_0025.zip"
    with zipfile.ZipFile(archive_path) as outer:
        if outer.namelist() != ["candidate_outputs.tar.xz"]:
            raise AssertionError("Candidate ZIP must contain exactly candidate_outputs.tar.xz")
        with outer.open("candidate_outputs.tar.xz") as compressed:
            with tarfile.open(fileobj=compressed, mode="r|xz") as inner:
                members = [member.name for member in inner if member.isfile()]
    if len(members) != 1700 or len(set(members)) != 1700:
        raise AssertionError(f"Expected 1,700 unique candidate HTML files, found {len(members)}")
    if any(not name.endswith("/candidate.html") for name in members):
        raise AssertionError("Candidate archive contains a non-candidate file")
    methods = {Path(name).parts[2] for name in members}
    if methods != {"Direct", "CoT", "SCoT", "Self-Refine", "TRAIL"}:
        raise AssertionError(f"Unexpected candidate methods: {sorted(methods)}")


def verify_benchmark() -> None:
    if (ROOT / "artifacts").exists():
        raise AssertionError("The release must expose benchmark/ at the repository root")
    if (ROOT / "benchmark/descriptions").exists():
        raise AssertionError("Descriptions are not part of the released task input")
    records: list[dict] = []
    task_files = sorted((ROOT / "benchmark/tasks").glob("seed_*.public.jsonl"))
    expected_task_files = {f"seed_{number:04d}.public.jsonl" for number in range(1, 26)}
    if {path.name for path in task_files} != expected_task_files:
        raise AssertionError("Task manifests must be limited to seeds 1--25")
    for path in task_files:
        records.extend(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    task_ids = {str(record["task_id"]) for record in records}
    if len(records) != 85 or len(task_ids) != 85:
        raise AssertionError("The artifact must contain 85 unique public tasks from seeds 1--25")
    for record in records:
        if "difficulty" in record:
            raise AssertionError(f"Difficulty must not be part of public task input: {record['task_id']}")
        resources = [record["reference_screenshot"], *record.get("data_files", [])]
        for resource in resources:
            if not str(resource).replace("\\", "/").startswith("benchmark/"):
                raise AssertionError(f"Non-root benchmark path in {record['task_id']}: {resource}")
            if not (ROOT / resource).is_file():
                raise AssertionError(f"Missing task resource in {record['task_id']}: {resource}")
            if "reference_implementations" in str(resource).replace("\\", "/"):
                raise AssertionError(
                    f"Evaluation-only reference implementation exposed as task input: {record['task_id']}"
                )

    reference_root = ROOT / "benchmark/reference_implementations"
    if not (reference_root / "index.html").is_file():
        raise AssertionError("Missing reference implementation browser index")
    reference_task_dirs = {path.name for path in reference_root.iterdir() if path.is_dir()}
    if reference_task_dirs != task_ids:
        raise AssertionError(
            "Reference implementation task IDs do not match the released public subset"
        )
    missing_reference_html = [
        task_id
        for task_id in sorted(task_ids)
        if not (reference_root / task_id / "reference.html").is_file()
    ]
    if missing_reference_html:
        raise AssertionError(
            f"Missing canonical reference HTML: {missing_reference_html[:3]}"
        )
    rubric_count = len(list((ROOT / "benchmark/rubrics").glob("seed_*.rubrics.v2.json")))
    if rubric_count != 25:
        raise AssertionError(f"Expected 25 rubric bundles, found {rubric_count}")
    for path in (ROOT / "benchmark/rubrics").glob("seed_*.rubrics.v2.json"):
        rubric = json.loads(path.read_text(encoding="utf-8"))
        for task_id, rubric_task in rubric.get("tasks", {}).items():
            if "difficulty" in rubric_task:
                raise AssertionError(f"Difficulty must not be part of judge rubric: {task_id}")

    difficulty_path = ROOT / "benchmark/task_difficulty.xlsx"
    if not difficulty_path.is_file():
        raise AssertionError("Missing benchmark/task_difficulty.xlsx")
    workbook = load_workbook(difficulty_path, read_only=True, data_only=True)
    if workbook.sheetnames != ["Task Difficulty", "Definition"]:
        raise AssertionError(f"Unexpected difficulty workbook sheets: {workbook.sheetnames}")
    rows = list(workbook["Task Difficulty"].iter_rows(values_only=True))
    if len(rows) != 86:
        raise AssertionError(f"Expected 85 task-difficulty rows, found {len(rows) - 1}")
    header = {str(value): index for index, value in enumerate(rows[0])}
    required_columns = {
        "Benchmark Task ID",
        "Released Task ID",
        "Difficulty",
        "Score",
        "Interaction Specification",
        "Target Grounding",
        "Visual Specification",
        "Data Transformation",
    }
    if not required_columns.issubset(header):
        raise AssertionError("Difficulty workbook is missing required columns")
    released_ids = [str(row[header["Released Task ID"]]) for row in rows[1:]]
    if len(set(released_ids)) != 85 or set(released_ids) != task_ids:
        raise AssertionError("Difficulty workbook task IDs do not match the released task subset")
    for row in rows[1:]:
        score = int(row[header["Score"]])
        component_sum = sum(
            int(row[header[name]])
            for name in (
                "Interaction Specification",
                "Target Grounding",
                "Visual Specification",
                "Data Transformation",
            )
        )
        if score != component_sum:
            raise AssertionError(f"Difficulty components do not sum to the score for {row[1]}")
        expected_label = "easy" if score <= 39 else "medium" if score <= 64 else "hard"
        if str(row[header["Difficulty"]]).lower() != expected_label:
            raise AssertionError(f"Difficulty label does not match score for {row[1]}")


def verify_rq1() -> None:
    rows = read_csv("results/paper_results/rq1/overall_performance.csv")
    indexed = {(row["model"], row["method"]): row for row in rows}
    models = (
        "Gemini 3.1 Flash",
        "GPT-5.4 mini",
        "Qwen3-VL-Plus",
        "Qwen3-VL-8B-Instruct",
    )
    metrics = (
        "executability_percent",
        "data_percent",
        "static_percent",
        "interaction_percent",
    )
    expected_gains = (7.89, 4.98, 3.45, 4.47)
    for metric, expected in zip(metrics, expected_gains):
        gain = sum(
            float(indexed[(model, "TRAIL")][metric])
            - float(indexed[(model, "Direct")][metric])
            for model in models
        ) / len(models)
        close(gain, expected, tolerance=0.01)
    ablations = read_csv("results/paper_results/rq1/ablation.csv")
    if len(ablations) != 5:
        raise AssertionError(f"Expected five RQ1 ablation/baseline rows, found {len(ablations)}")


def verify_rq2() -> None:
    counts = json.loads(
        (ROOT / "results/paper_results/rq2/sampling_and_counts.json").read_text(encoding="utf-8")
    )
    expected = {
        "selected_tasks": 100,
        "generated_charts": 200,
        "rubric_item_evaluation_instances": 5790,
        "raw_human_judgments": 17370,
    }
    for key, value in expected.items():
        if counts[key] != value:
            raise AssertionError(f"RQ2 {key}: expected {value}, found {counts[key]}")
    overall = next(
        row
        for row in read_csv("results/paper_results/rq2/item_level_agreement.csv")
        if row["metric"] == "overall"
    )
    close(float(overall["f1"]), 0.8844126506024096)


def verify_rq3() -> None:
    rows = read_csv("results/paper_results/rq3/overall_failure_taxonomy.csv")
    rates = {row["domain"]: 100.0 * float(row["failure_rate"]) for row in rows}
    expected = {"execution": 19.10, "data": 25.81, "static": 41.34, "interaction": 27.79}
    for domain, value in expected.items():
        close(rates[domain], value, tolerance=0.01)


def main() -> int:
    verify_manifest()
    verify_anonymity_and_secrets()
    verify_release_naming()
    verify_minimal_layout()
    verify_benchmark()
    verify_candidate_archive()
    verify_rq1()
    verify_rq2()
    verify_rq3()
    print("Artifact verification passed: integrity, benchmark, RQ1, RQ2, and RQ3.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
