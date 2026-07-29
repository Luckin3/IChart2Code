from __future__ import annotations

import csv
import json
import shutil
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


RESULTS_DIR = "results"
RUN_LOGS_DIR = Path("results") / "_run_logs"
PLAIN_LOGS_DIR = Path("logs")
STALE_SECONDS = 600
COMPLETED_LOG_RETENTION_SECONDS = 3600
PROGRESSLESS_LOG_RETENTION_SECONDS = 3600


@dataclass(frozen=True)
class Progress:
    done: int
    total: int
    current_task: str | None = None

    @property
    def percent(self) -> float:
        if self.total <= 0:
            return 0.0
        return self.done * 100.0 / self.total


@dataclass(frozen=True)
class JobHint:
    kind: str
    model: str
    baseline: str
    metric: str | None = None


@dataclass
class JobStatus:
    job_id: str
    kind: str
    status: str
    model: str
    baseline: str
    metric: str | None = None
    progress: Progress | None = None
    current_task: str | None = None
    pid: int | None = None
    alive: bool = False
    stale: bool = False
    log_out: str | None = None
    log_err: str | None = None
    output_dir: str | None = None
    last_update: datetime | None = None
    summary: dict[str, Any] = field(default_factory=dict)


def collect_jobs(
    repo_root: Path,
    *,
    now: datetime | None = None,
    include_stale_logs: bool = False,
) -> list[JobStatus]:
    """Collect lightweight experiment status from processes, logs, and summaries."""
    now = now or datetime.now()
    processes = collect_experiment_processes()
    jobs = collect_log_jobs(repo_root, now=now, processes=processes)
    jobs.extend(collect_process_jobs(repo_root, now=now, processes=processes))
    jobs.extend(collect_result_jobs(repo_root, now=now))
    jobs = prune_progressless_log_jobs(
        jobs,
        now=now,
        older_than_seconds=PROGRESSLESS_LOG_RETENTION_SECONDS,
    )
    jobs = prune_completed_log_jobs(
        jobs,
        now=now,
        older_than_seconds=COMPLETED_LOG_RETENTION_SECONDS,
    )
    if not include_stale_logs:
        jobs = [job for job in jobs if job.status != "stale"]
    return _dedupe_jobs(jobs)


def collect_log_jobs(
    repo_root: Path,
    *,
    now: datetime,
    processes: list[dict[str, Any]] | None = None,
) -> list[JobStatus]:
    process_index = _index_processes(processes or [])
    jobs: list[JobStatus] = []
    for out_log in _iter_watchable_logs(repo_root):
        hint = infer_job_from_log_name(out_log.name)
        if hint is None:
            continue
        text = _tail_text(out_log, max_bytes=2_000_000 if "mapcoder" in out_log.name.lower() else 256_000)
        hint = _refine_hint_from_log_text(hint, text)
        progress = parse_progress_from_text(text)
        err_log = _paired_err_log(out_log)
        mtime = datetime.fromtimestamp(out_log.stat().st_mtime)
        matched_process = _match_process(process_index, out_log.name, hint)
        if progress is None and matched_process is not None and hint.kind == "generation":
            progress = _infer_generation_progress_from_process(repo_root, matched_process)
        if progress is None and hint.kind == "generation":
            inferred = _infer_generation_progress_from_results(repo_root, hint)
            if inferred is not None:
                progress, inferred_mtime = inferred
                if inferred_mtime is not None and inferred_mtime > mtime:
                    mtime = inferred_mtime
        completed = _is_complete_progress(progress)
        if completed:
            matched_process = None
        alive = matched_process is not None
        stale = (now - mtime).total_seconds() > STALE_SECONDS and not alive
        status = "done" if completed else ("running" if alive else ("stale" if stale else "recent"))
        jobs.append(
            JobStatus(
                job_id=_log_job_id(out_log),
                kind=hint.kind,
                status=status,
                model=hint.model,
                baseline=hint.baseline,
                metric=hint.metric,
                progress=progress,
                current_task=progress.current_task if progress else None,
                pid=matched_process.get("pid") if matched_process else None,
                alive=alive,
                stale=stale,
                log_out=_relpath(out_log, repo_root),
                log_err=_relpath(err_log, repo_root) if err_log.exists() else None,
                last_update=mtime,
            )
        )
    return jobs


def collect_process_jobs(
    repo_root: Path,
    *,
    now: datetime,
    processes: list[dict[str, Any]],
) -> list[JobStatus]:
    jobs: list[JobStatus] = []
    for process in processes:
        command_line = str(process.get("command_line") or "")
        hint = infer_job_from_process_command(command_line)
        if hint is None:
            continue
        progress = _infer_evaluation_progress_from_process(repo_root, command_line)
        current_task = progress.current_task if progress else None
        jobs.append(
            JobStatus(
                job_id=_process_job_id(process, hint),
                kind=hint.kind,
                status="running",
                model=hint.model,
                baseline=hint.baseline,
                metric=hint.metric,
                progress=progress,
                current_task=current_task,
                pid=int(process.get("pid") or 0),
                alive=True,
                last_update=now,
                output_dir=_extract_cli_path(command_line, "--out-root") or _extract_cli_path(command_line, "--out"),
            )
        )
    return jobs


def _iter_watchable_logs(repo_root: Path) -> list[Path]:
    logs: list[Path] = []
    run_log_dir = repo_root / RUN_LOGS_DIR
    if run_log_dir.is_dir():
        logs.extend(sorted(run_log_dir.glob("*.out.log")))
    plain_log_dir = repo_root / PLAIN_LOGS_DIR
    if plain_log_dir.is_dir():
        logs.extend(
            sorted(
                path
                for path in plain_log_dir.glob("*.log")
                if not path.name.endswith(".err.log") and not _is_plain_queue_log(path)
            )
        )
    return logs


def _is_plain_queue_log(path: Path) -> bool:
    lowered = path.name.lower()
    return "_queue_stdout_" in lowered or "_queue_stderr_" in lowered


def _paired_err_log(out_log: Path) -> Path:
    if out_log.name.endswith(".out.log"):
        return out_log.with_name(out_log.name.replace(".out.log", ".err.log"))
    return out_log.with_name(f"{out_log.name}.err.log")


def _log_job_id(out_log: Path) -> str:
    if out_log.name.endswith(".out.log"):
        return out_log.name.removesuffix(".out.log")
    return out_log.name.removesuffix(".log")


def _process_job_id(process: dict[str, Any], hint: JobHint) -> str:
    pid = int(process.get("pid") or 0)
    metric = hint.metric or "process"
    return f"process::{hint.kind}::{hint.model}::{hint.baseline}::{metric}::{pid}"


def _infer_generation_progress_from_process(repo_root: Path, process: dict[str, Any]) -> Progress | None:
    command_line = str(process.get("command_line") or "")
    output_root = _extract_cli_path(command_line, "--out-root") or _extract_cli_path(command_line, "--out")
    if not output_root:
        return None
    output_dir = _resolve_cli_path(repo_root, output_root)
    done = sum(1 for _ in output_dir.rglob("candidate.html")) if output_dir.is_dir() else 0
    seeds = re.findall(r"--seed\s+(seed_\d{4})", command_line)
    batches = re.findall(r"--batch\s+(\d+)\s*-\s*(\d+)", command_line)
    if seeds:
        total = _count_tasks_for_seeds(repo_root, seeds)
    elif batches:
        total = sum(_count_tasks_for_seed_range(repo_root, int(start), int(end)) for start, end in batches)
    elif "--out-root" in command_line:
        total = _count_tasks_for_seed_range(repo_root, 1, 100)
    else:
        total = 0
    if total <= 0:
        return None
    current_task = _latest_candidate_task(output_dir)
    return Progress(done=min(done, total), total=total, current_task=current_task)


def _infer_generation_progress_from_results(repo_root: Path, hint: JobHint) -> tuple[Progress, datetime | None] | None:
    output_dir = repo_root / RESULTS_DIR / hint.model / hint.baseline
    if not output_dir.is_dir():
        return None
    candidates = _candidate_paths(output_dir)
    done = len(candidates)
    if done <= 0:
        return None
    total = _count_tasks_for_seed_range(repo_root, 1, 100)
    if total <= 0:
        return None
    latest = candidates[-1]
    try:
        mtime = datetime.fromtimestamp(latest.stat().st_mtime)
    except OSError:
        mtime = None
    return Progress(done=min(done, total), total=total, current_task=latest.parent.name), mtime


def _infer_evaluation_progress_from_process(repo_root: Path, command_line: str) -> Progress | None:
    out_root_raw = _extract_cli_path(command_line, "--out-root") or _extract_cli_path(command_line, "--out")
    if not out_root_raw:
        return None
    out_root = _resolve_cli_path(repo_root, out_root_raw)
    start_seed = _extract_cli_int(command_line, "--start-seed")
    end_seed = _extract_cli_int(command_line, "--end-seed")
    if start_seed is None or end_seed is None:
        return None
    batch_dir = out_root / f"seed_{start_seed:04d}_{end_seed:04d}"
    total = _count_tasks_for_seed_range(repo_root, start_seed, end_seed)
    report_path = batch_dir / "report.json"
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            summary = report.get("summary") or {}
            done = int(summary.get("judge_completed") or summary.get("executability_passed") or 0)
            total = int(summary.get("task_count") or total)
        except (OSError, json.JSONDecodeError, ValueError):
            done = _count_judge_results(batch_dir)
    else:
        done = _count_judge_results(batch_dir)
    current_task = _latest_evidence_task(batch_dir)
    return Progress(done=min(done, total), total=total, current_task=current_task) if total > 0 else None


def _extract_cli_path(command_line: str, flag: str) -> str | None:
    match = re.search(rf"{re.escape(flag)}\s+(\"[^\"]+\"|'[^']+'|\S+)", command_line)
    if not match:
        return None
    return match.group(1).strip("\"'")


def _extract_cli_int(command_line: str, flag: str) -> int | None:
    value = _extract_cli_path(command_line, flag)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _resolve_cli_path(repo_root: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else repo_root / path


def _count_tasks_for_seeds(repo_root: Path, seeds: list[str]) -> int:
    return sum(_count_tasks_in_file(repo_root / "artifacts" / "benchmark" / "tasks" / f"{seed}.public.jsonl") for seed in set(seeds))


def _count_tasks_for_seed_range(repo_root: Path, start: int, end: int) -> int:
    seeds = [f"seed_{seed:04d}" for seed in range(start, end + 1)]
    return _count_tasks_for_seeds(repo_root, seeds)


def _count_tasks_in_file(path: Path) -> int:
    try:
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return 0


def _latest_candidate_task(output_dir: Path) -> str | None:
    candidates = _candidate_paths(output_dir)
    if not candidates:
        return None
    return candidates[-1].parent.name


def _candidate_paths(output_dir: Path) -> list[Path]:
    try:
        return sorted(output_dir.rglob("candidate.html"), key=lambda path: path.stat().st_mtime)
    except OSError:
        return []


def _count_judge_results(batch_dir: Path) -> int:
    if not batch_dir.is_dir():
        return 0
    try:
        return sum(1 for _ in batch_dir.rglob("*.interaction_judge_result*.json"))
    except OSError:
        return 0


def _latest_evidence_task(batch_dir: Path) -> str | None:
    if not batch_dir.is_dir():
        return None
    try:
        paths = sorted(
            batch_dir.rglob("*.interaction_judge_request.json"),
            key=lambda path: path.stat().st_mtime,
        )
    except OSError:
        return None
    if not paths:
        return None
    match = re.search(r"(seed_\d{4}_d\d{2})", paths[-1].name)
    return match.group(1) if match else paths[-1].parent.name


def prune_completed_log_jobs(
    jobs: list[JobStatus],
    *,
    now: datetime,
    older_than_seconds: int = COMPLETED_LOG_RETENTION_SECONDS,
) -> list[JobStatus]:
    kept: list[JobStatus] = []
    for job in jobs:
        if job.status == "done" and job.log_out and job.last_update is not None:
            age = (now - job.last_update).total_seconds()
            if age > older_than_seconds:
                continue
        kept.append(job)
    return kept


def prune_progressless_log_jobs(
    jobs: list[JobStatus],
    *,
    now: datetime,
    older_than_seconds: int = PROGRESSLESS_LOG_RETENTION_SECONDS,
) -> list[JobStatus]:
    kept: list[JobStatus] = []
    for job in jobs:
        if job.log_out and job.progress is None and job.last_update is not None:
            age = (now - job.last_update).total_seconds()
            if age > older_than_seconds:
                continue
        kept.append(job)
    return kept


def collect_result_jobs(repo_root: Path, *, now: datetime) -> list[JobStatus]:
    results_root = repo_root / RESULTS_DIR
    if not results_root.is_dir():
        return []
    jobs: list[JobStatus] = []
    for summary_path in sorted(results_root.glob("_metric_eval_*/**/summary.json")):
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        task_count = int(summary.get("task_count") or 0)
        model = str(summary.get("model") or summary_path.parent.name)
        baseline = str(summary.get("baseline") or _infer_baseline_from_summary_path(summary_path))
        metric = _infer_metric_from_summary_path(summary_path)
        summary_bits = _summary_bits(summary)
        jobs.append(
            JobStatus(
                job_id=_relpath(summary_path.parent, repo_root).replace("/", "__"),
                kind="evaluation",
                status="done",
                model=model,
                baseline=baseline,
                metric=metric,
                progress=Progress(task_count, task_count) if task_count else None,
                output_dir=_relpath(summary_path.parent, repo_root),
                last_update=datetime.fromtimestamp(summary_path.stat().st_mtime),
                summary=summary_bits,
            )
        )
    return jobs


def collect_experiment_processes() -> list[dict[str, Any]]:
    powershell = shutil.which("powershell") or shutil.which("powershell.exe") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    command = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            "Get-CimInstance Win32_Process "
            "-Filter \"Name='python.exe'\" | "
            "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
        ),
    ]
    payload = _run_process_query(command)
    if payload is None:
        time.sleep(0.5)
        payload = _run_process_query(command)
    if payload is None:
        fallback_command = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress",
        ]
        payload = _run_process_query(fallback_command)
    if payload is None:
        return []
    if isinstance(payload, dict):
        payload = [payload]
    processes: list[dict[str, Any]] = []
    for item in payload:
        command_line = str(item.get("CommandLine") or "")
        name = str(item.get("Name") or "")
        if not _looks_like_experiment_process(name, command_line):
            continue
        if name.lower().startswith("python") and "watch_jobs.py" in command_line:
            continue
        processes.append(
            {
                "pid": int(item.get("ProcessId") or 0),
                "name": name,
                "command_line": command_line,
            }
        )
    return processes


def _looks_like_experiment_process(name: str, command_line: str) -> bool:
    lowered_name = name.lower()
    if not any(token in lowered_name for token in ("python", "powershell", "node")):
        return False
    lowered = command_line.lower()
    if "get-ciminstance win32_process" in lowered:
        return False
    if "watch_jobs.py" in lowered:
        return False
    return any(
        token in lowered
        for token in (
            "interactivechartbench",
            "run_",
            "data_fidelity",
            "auxiliary",
            "executability",
            "static_visual",
            "agentic_framework",
            "mapcoder",
            "self_refine",
            "metal",
        )
    )


def _run_process_query(command: list[str]) -> Any | None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def parse_progress_from_text(text: str) -> Progress | None:
    progress: Progress | None = None
    for line in text.splitlines():
        parsed = _parse_json_progress(line) or _parse_plain_progress(line)
        if parsed is not None:
            progress = parsed
    return progress


def infer_job_from_log_name(name: str) -> JobHint | None:
    lowered = name.lower()
    if "static_visual" in lowered:
        return JobHint("evaluation", _infer_model_from_name(lowered), _infer_baseline_from_name(lowered), "static_visual")
    if "agentic_framework" in lowered or "agentic_v" in lowered:
        return JobHint("generation", _infer_model_from_name(lowered), "agentic_framework")
    if "mapcoder" in lowered:
        return JobHint("generation", "Qwen3-VL-8B-Instruct", "mapcoder")
    if "data_fidelity" in lowered:
        return JobHint("evaluation", _infer_model_from_name(lowered), _infer_baseline_from_name(lowered), "data_fidelity")
    if "auxiliary" in lowered:
        return JobHint("evaluation", _infer_model_from_name(lowered), _infer_baseline_from_name(lowered), "auxiliary")
    if "exec" in lowered or "executability" in lowered:
        return JobHint("evaluation", _infer_model_from_name(lowered), _infer_baseline_from_name(lowered), "executability")
    if "self_refine" in lowered:
        return JobHint("generation", _infer_model_from_name(lowered), "self_refine_prompt_html_fence")
    if "cot" in lowered or "scot" in lowered:
        return JobHint("generation", _infer_model_from_name(lowered), _infer_baseline_from_name(lowered))
    return None


def infer_job_from_process_command(command_line: str) -> JobHint | None:
    lowered = command_line.lower()
    if "_tmp_run_interaction_batch.py" in lowered or "run_interaction_judge.py" in lowered:
        candidate_root = _extract_cli_path(command_line, "--candidate-root") or ""
        out_root = _extract_cli_path(command_line, "--out-root") or ""
        source = f"{candidate_root} {out_root}".lower()
        return JobHint("evaluation", _infer_model_from_path(source), _infer_baseline_from_path(source), "interaction")
    return None


def _refine_hint_from_log_text(hint: JobHint, text: str) -> JobHint:
    metadata = _parse_latest_batch_metadata(text)
    if not metadata:
        return hint
    return JobHint(
        kind=hint.kind,
        model=metadata.get("model") or hint.model,
        baseline=metadata.get("baseline") or hint.baseline,
        metric=hint.metric,
    )


def _parse_latest_batch_metadata(text: str) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for line in text.splitlines():
        if "BATCH_START" not in line and "AGENTIC_BATCH_START" not in line:
            continue
        for key in ("model", "baseline"):
            match = re.search(rf"\b{key}=([^\s]+)", line)
            if match:
                metadata[key] = match.group(1)
    return metadata


def format_jobs(jobs: list[JobStatus]) -> str:
    if not jobs:
        return "No experiment jobs found."
    headers = ["STATUS", "TYPE", "MODEL", "BASELINE/METRIC", "PROGRESS", "PID", "UPDATED", "SUMMARY"]
    rows = [headers]
    for job in sorted(jobs, key=_sort_key):
        rows.append(
            [
                _status_label(job),
                job.kind,
                job.model,
                f"{job.baseline}{('/' + job.metric) if job.metric else ''}",
                _format_progress(job.progress),
                str(job.pid or "-"),
                _format_time(job.last_update),
                _format_summary(job.summary, job.current_task),
            ]
        )
    widths = [max(len(row[index]) for row in rows) for index in range(len(headers))]
    return "\n".join(
        "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()
        for row in rows
    )


def _parse_json_progress(line: str) -> Progress | None:
    stripped = line.strip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    raw_progress = payload.get("progress")
    if not isinstance(raw_progress, str):
        return None
    match = re.search(r"(\d+)\s*/\s*(\d+)", raw_progress)
    if not match:
        return None
    return Progress(
        done=int(match.group(1)),
        total=int(match.group(2)),
        current_task=str(payload.get("task_id")) if payload.get("task_id") else None,
    )


def _parse_plain_progress(line: str) -> Progress | None:
    if "PROGRESS" not in line and "progress" not in line and "MAPCODER_TASK" not in line:
        return None
    match = re.search(r"(?<![\w])(\d+)\s*/\s*(\d+)(?![\w])", line)
    if not match:
        return None
    task_match = re.search(r"(seed_\d{4}_d\d{2}|seed_\d{4})", line)
    return Progress(
        done=int(match.group(1)),
        total=int(match.group(2)),
        current_task=task_match.group(1) if task_match else None,
    )


def _infer_model_from_name(lowered_name: str) -> str:
    if "qwen3vl8b_local" in lowered_name or "qwen3-vl-8b-local" in lowered_name:
        return "Qwen3-VL-8B-local"
    if "qwen3vl8b" in lowered_name or "qwen3-vl-8b" in lowered_name:
        return "Qwen3-VL-8B-Instruct"
    if "qwen_vl_plus" in lowered_name or "qwen-vl-plus" in lowered_name:
        return "Qwen-VL-plus"
    if "gpt54mini" in lowered_name or "gpt-5.4-mini" in lowered_name:
        return "GPT-5.4-mini"
    if "gemini" in lowered_name:
        return "Gemini-3.1-flash-lite"
    return "unknown"


def _infer_model_from_path(lowered_path: str) -> str:
    normalized = lowered_path.replace("\\", "/")
    if "qwen3-vl-8b-local" in normalized:
        return "Qwen3-VL-8B-local"
    if "qwen3-vl-8b-instruct" in normalized or "qwen3vl8b" in normalized:
        return "Qwen3-VL-8B-Instruct"
    if "qwen-vl-plus" in normalized:
        return "Qwen-VL-plus"
    if "qwen3-vl-plus" in normalized:
        return "Qwen3-VL-plus"
    if "gpt-5.4-mini" in normalized:
        return "GPT-5.4-mini"
    if "gemini" in normalized:
        return "Gemini-3.1-flash-lite"
    return _infer_model_from_name(normalized)


def _infer_baseline_from_name(lowered_name: str) -> str:
    if "self_refine_initial" in lowered_name:
        return "self_refine_initial_prompt_html_fence"
    if "cot_scot_self_refine" in lowered_name:
        return "cot_prompt_html_fence"
    if "mapcoder" in lowered_name:
        return "mapcoder"
    if "scot" in lowered_name:
        return "scot_prompt_html_fence"
    if "cot" in lowered_name:
        return "cot_prompt_html_fence"
    if "self_refine" in lowered_name:
        return "self_refine_prompt_html_fence"
    if "direct" in lowered_name:
        return "direct_prompt_html_fence"
    return "unknown"


def _infer_baseline_from_path(lowered_path: str) -> str:
    normalized = lowered_path.replace("\\", "/")
    for part in reversed([part for part in normalized.split("/") if part]):
        if part.endswith("_prompt_html_fence") or part.startswith("agentic_framework"):
            return part
        if part in {"mapcoder", "metal"}:
            return part
    return _infer_baseline_from_name(normalized)


def _infer_metric_from_summary_path(path: Path) -> str:
    text = path.as_posix().lower()
    if "_metric_eval_auxiliary" in text:
        return "auxiliary"
    if "_metric_eval_executability" in text:
        return "executability"
    if "_metric_eval_data_fidelity" in text:
        return "data_fidelity"
    if "_metric_eval_static_visual" in text:
        return "static_visual"
    return "metric"


def _infer_baseline_from_summary_path(path: Path) -> str:
    parts = path.parts
    for part in parts:
        if part.endswith("_prompt_html_fence") or part in {"mapcoder", "metal"}:
            return part
    return "unknown"


def _summary_bits(summary: dict[str, Any]) -> dict[str, Any]:
    bits: dict[str, Any] = {}
    passed = summary.get("executability_passed")
    total = summary.get("task_count")
    if isinstance(passed, int) and isinstance(total, int) and total:
        bits["exec_pass_rate"] = f"{passed / total * 100:.2f}%"
        bits["exec"] = f"{passed}/{total}"
    for key in (
        "ocr_token_f1_mean",
        "ocr_normalized_edit_similarity_mean",
        "gated_container_ssim_mean",
        "static_visual_task_score_e2e",
        "static_visual_task_score_executable_only",
        "static_visual_item_pass_rate_executable_only",
        "interaction_task_score_e2e",
        "interaction_task_score_executable_only",
        "interaction_item_pass_rate_executable_only",
        "executable_only_data_fidelity",
        "end_to_end_data_fidelity",
        "judge_error_count",
    ):
        if key in summary:
            value = summary[key]
            bits[key] = f"{value:.4f}" if isinstance(value, float) else value
    return bits


def _index_processes(processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return processes


def _match_process(processes: list[dict[str, Any]], log_name: str, hint: JobHint) -> dict[str, Any] | None:
    log_stem = log_name.removesuffix(".out.log").lower()
    log_stem = log_stem.removesuffix(".log")
    log_stem_aliases = {log_stem, log_stem.replace("_rerun", "")}
    baseline_tokens = [token for token in hint.baseline.lower().split("_") if token and token not in {"prompt", "html", "fence"}]
    baseline_normalized = _normalize(hint.baseline)
    fallback: dict[str, Any] | None = None
    for process in processes:
        command_line = str(process.get("command_line") or "").lower()
        normalized_command = _normalize(command_line)
        if not _process_kind_matches_hint(command_line, hint):
            continue
        if hint.kind == "generation" and hint.baseline == "agentic_framework":
            process_baseline = _extract_cli_value(command_line, "--baseline")
            if process_baseline and _normalize(process_baseline) != baseline_normalized:
                continue
        if any(alias in command_line for alias in log_stem_aliases):
            if "run_data_fidelity_full.py" not in command_line and fallback is None:
                fallback = process
                continue
            return process
        if "run_data_fidelity_full.py" in command_line and hint.metric == "data_fidelity":
            if baseline_normalized in normalized_command and _model_token(hint.model) in normalized_command:
                return process
        if hint.metric and hint.metric in command_line and all(token in command_line for token in baseline_tokens) and _model_token(hint.model) in normalized_command:
            return process
        if all(token in command_line for token in baseline_tokens) and _model_token(hint.model) in normalized_command:
            return process
    return fallback


def _process_kind_matches_hint(command_line: str, hint: JobHint) -> bool:
    lowered = command_line.lower()
    is_evaluation_process = any(
        token in lowered
        for token in (
            "_metric_eval_",
            "run_data_fidelity",
            "run_auxiliary",
            "run_executability",
            "run_static_visual",
            "_tmp_run_static_visual",
            "run_interaction",
        )
    )
    if hint.kind == "generation":
        return not is_evaluation_process
    if hint.metric == "static_visual":
        return "static_visual" in lowered
    if hint.metric:
        return hint.metric in lowered
    return is_evaluation_process


def _extract_cli_value(command_line: str, flag: str) -> str | None:
    return _extract_cli_path(command_line, flag)


def _model_token(model: str) -> str:
    return _normalize(model)


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _tail_text(path: Path, *, max_bytes: int) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            data = handle.read()
            return _decode_log_bytes(data)
    except OSError:
        return ""


def _decode_log_bytes(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    sample = data[:2000]
    if sample.count(b"\x00") > max(10, len(sample) // 8):
        for encoding in ("utf-16-le", "utf-16-be"):
            text = data.decode(encoding, errors="replace")
            if "MAPCODER_TASK" in text or "PROGRESS" in text:
                return text
    return data.decode("utf-8", errors="replace")


def _dedupe_jobs(jobs: list[JobStatus]) -> list[JobStatus]:
    deduped: dict[str, JobStatus] = {}
    for job in jobs:
        existing = deduped.get(job.job_id)
        if existing is None or _job_rank(job) > _job_rank(existing):
            deduped[job.job_id] = job
    return list(deduped.values())


def _job_rank(job: JobStatus) -> int:
    if job.status == "running":
        return 3
    if job.status == "done":
        return 2
    if job.status == "recent":
        return 1
    return 0


def _is_complete_progress(progress: Progress | None) -> bool:
    return progress is not None and progress.total > 0 and progress.done >= progress.total


def _sort_key(job: JobStatus) -> tuple[int, str]:
    order = {"running": 0, "recent": 1, "stale": 2, "done": 3}
    return (order.get(job.status, 9), job.job_id)


def _status_label(job: JobStatus) -> str:
    if job.status == "running":
        return "RUNNING"
    if job.status == "done":
        return "DONE"
    if job.stale:
        return "STALE"
    return "ACTIVE"


def _format_progress(progress: Progress | None) -> str:
    if progress is None:
        return "-"
    return f"{progress.done}/{progress.total} ({progress.percent:.1f}%)"


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "-"
    return value.strftime("%m-%d %H:%M")


def _format_summary(summary: dict[str, Any], current_task: str | None) -> str:
    parts: list[str] = []
    if current_task:
        parts.append(f"current={current_task}")
    for key in (
        "exec",
        "exec_pass_rate",
        "ocr_token_f1_mean",
        "ocr_normalized_edit_similarity_mean",
        "gated_container_ssim_mean",
        "static_visual_task_score_e2e",
        "static_visual_task_score_executable_only",
        "static_visual_item_pass_rate_executable_only",
        "interaction_task_score_e2e",
        "interaction_task_score_executable_only",
        "interaction_item_pass_rate_executable_only",
        "executable_only_data_fidelity",
        "end_to_end_data_fidelity",
        "judge_error_count",
    ):
        if key in summary:
            parts.append(f"{key}={summary[key]}")
    return " ".join(parts) if parts else "-"


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
