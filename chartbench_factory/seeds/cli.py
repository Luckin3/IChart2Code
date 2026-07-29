from __future__ import annotations

import argparse
import json
import webbrowser
from dataclasses import asdict
from pathlib import Path

from .draft_writer import DraftWriter
from .canonical_batch_manifest import (
    build_canonical_batch_manifest,
    canonical_batch_status,
)
from .canonical_audit import build_canonical_audit_report
from .canonical_review_gallery import build_seed_review_gallery
from .canonical_review_session import build_seed_review_session
from .canonical_review_session import create_review_session_server
from .derived_candidate_workflow import (
    candidate_status,
    prepare_candidate,
    promote_candidate,
    render_candidate,
)
from .description_export import export_benchmark_descriptions
from .derived_draft_builder import DerivedDraftBuilder
from .ingestion import IngestionService
from .llm_client import LLMRunner
from .prompt_builder import PromptBuilder
from .reference_builder import ReferenceBuilder
from .source_registry import SourceRegistry
from .task_builder import TaskBuilder


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ChartBench seed pipeline CLI")
    parser.add_argument("--repo-root", default=Path.cwd())
    subparsers = parser.add_subparsers(dest="group", required=True)

    registry = subparsers.add_parser("registry")
    registry_sub = registry.add_subparsers(dest="action", required=True)
    registry_list = registry_sub.add_parser("list")
    registry_list.add_argument("--registry-path", required=True)
    registry_list.add_argument("--family")
    registry_list.add_argument("--status")
    registry_next = registry_sub.add_parser("next")
    registry_next.add_argument("--registry-path", required=True)
    registry_next.add_argument("--family")
    registry_mark = registry_sub.add_parser("mark-ingested")
    registry_mark.add_argument("--registry-path", required=True)
    registry_mark.add_argument("candidate_id")
    registry_mark.add_argument("seed_id")

    ingest = subparsers.add_parser("ingest")
    ingest_sub = ingest.add_subparsers(dest="action", required=True)
    ingest_init = ingest_sub.add_parser("init")
    ingest_init.add_argument("--seed-id", required=True)
    ingest_init.add_argument("--candidate")
    ingest_note = ingest_sub.add_parser("note")
    ingest_note.add_argument("--seed-id", required=True)
    ingest_note.add_argument("--note", required=True)
    ingest_status = ingest_sub.add_parser("status")
    ingest_status.add_argument("--seed-id", required=True)

    prompt = subparsers.add_parser("prompt")
    prompt_sub = prompt.add_subparsers(dest="action", required=True)
    prompt_latent = prompt_sub.add_parser("latent-spec")
    prompt_latent.add_argument("--seed-id", required=True)
    prompt_reference = prompt_sub.add_parser("reference-config")
    prompt_reference.add_argument("--seed-id", required=True)

    draft = subparsers.add_parser("draft")
    draft_sub = draft.add_subparsers(dest="action", required=True)
    draft_import = draft_sub.add_parser("import-latent")
    draft_import.add_argument("--seed-id", required=True)
    draft_import.add_argument("--response-path", required=True)

    derived = subparsers.add_parser("derived")
    derived_sub = derived.add_subparsers(dest="action", required=True)
    derived_draft = derived_sub.add_parser("draft")
    derived_draft.add_argument("--seed-id", required=True)
    derived_draft.add_argument("--min-drafts", type=int, default=4)
    derived_draft.add_argument("--max-drafts", type=int, default=6)
    derived_prepare = derived_sub.add_parser("candidate-prepare")
    derived_prepare.add_argument("--derived-task-id", required=True)
    derived_render = derived_sub.add_parser("candidate-render")
    derived_render.add_argument("--derived-task-id", required=True)
    derived_promote = derived_sub.add_parser("candidate-promote")
    derived_promote.add_argument("--derived-task-id", required=True)
    derived_promote.add_argument("--reviewer", required=True)
    derived_promote.add_argument("--notes", default="")
    derived_status = derived_sub.add_parser("candidate-status")
    derived_status.add_argument("--derived-task-id", required=True)
    derived_sub.add_parser("canonical-batch-build")
    derived_batch_status = derived_sub.add_parser("canonical-batch-status")
    derived_batch_status.add_argument("--status")
    derived_batch_status.add_argument("--limit", type=int)
    derived_canonical_audit = derived_sub.add_parser("canonical-audit")
    derived_canonical_audit.add_argument("--output")
    derived_description_export = derived_sub.add_parser("description-export")
    derived_description_export.add_argument("--output")
    derived_description_export.add_argument("--schema-output")
    derived_review_gallery = derived_sub.add_parser("review-gallery")
    derived_review_gallery.add_argument("--seed-id", required=True)
    derived_review_gallery.add_argument("--open", action="store_true")
    derived_review_session = derived_sub.add_parser("review-session")
    derived_review_session.add_argument("--seed-id", required=True)
    derived_review_session.add_argument("--serve", action="store_true")
    derived_review_session.add_argument("--host", default="127.0.0.1")
    derived_review_session.add_argument("--port", type=int, default=8766)
    derived_review_session.add_argument("--open", action="store_true")

    llm = subparsers.add_parser("llm")
    llm_sub = llm.add_subparsers(dest="action", required=True)
    llm_latent = llm_sub.add_parser("run-latent")
    llm_latent.add_argument("--seed-id", required=True)
    llm_latent.add_argument("--config-path", required=True)
    llm_latent.add_argument("--mock-response-path")
    llm_reference = llm_sub.add_parser("run-reference")
    llm_reference.add_argument("--seed-id", required=True)
    llm_reference.add_argument("--config-path", required=True)
    llm_reference.add_argument("--mock-response-path")

    reference = subparsers.add_parser("reference")
    reference_sub = reference.add_subparsers(dest="action", required=True)
    reference_build = reference_sub.add_parser("build")
    reference_build.add_argument("--seed-id", required=True)
    reference_build.add_argument("--config-path", required=True)

    task = subparsers.add_parser("task")
    task_sub = task.add_subparsers(dest="action", required=True)
    task_export = task_sub.add_parser("export")
    task_export.add_argument("--seed-id", required=True)
    task_export.add_argument("--task-id")
    task_export_approved = task_sub.add_parser("export-approved")
    task_export_approved.add_argument("--limit", type=int)

    report = subparsers.add_parser("report")
    report_sub = report.add_subparsers(dest="action", required=True)
    report_sub.add_parser("status")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root)

    if args.group == "registry":
        registry = SourceRegistry(args.registry_path)
        if args.action == "list":
            candidates = registry.list_candidates(status=args.status, chart_family=args.family)
            print(json.dumps([candidate.to_dict() for candidate in candidates], ensure_ascii=False, indent=2))
            return 0
        if args.action == "next":
            candidate = registry.next_candidate(chart_family=args.family)
            print(json.dumps(candidate.to_dict() if candidate else {}, ensure_ascii=False, indent=2))
            return 0
        if args.action == "mark-ingested":
            candidate = registry.mark_ingested(args.candidate_id, args.seed_id)
            print(json.dumps(candidate.to_dict(), ensure_ascii=False, indent=2))
            return 0

    if args.group == "ingest":
        service = IngestionService(repo_root=repo_root)
        if args.action == "init":
            candidate = {"candidate_id": args.candidate} if args.candidate else None
            result = service.initialize_seed(args.seed_id, candidate=candidate)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "note":
            result = service.add_note(args.seed_id, args.note)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "status":
            result = service.get_status(args.seed_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

    if args.group == "prompt":
        builder = PromptBuilder(repo_root=repo_root)
        if args.action == "latent-spec":
            try:
                print(builder.build_latent_spec_prompt(args.seed_id))
            except ValueError as exc:
                parser.exit(2, f"{exc}\n")
            return 0
        if args.action == "reference-config":
            print(builder.build_reference_config_prompt(args.seed_id))
            return 0

    if args.group == "draft":
        writer = DraftWriter(repo_root=repo_root)
        if args.action == "import-latent":
            result = writer.import_latent_spec_response(args.seed_id, args.response_path)
            print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return 0

    if args.group == "derived":
        if args.action == "draft":
            builder = DerivedDraftBuilder(repo_root=repo_root)
            result = builder.generate_for_seed(
                args.seed_id,
                min_drafts=args.min_drafts,
                max_drafts=args.max_drafts,
            )
            print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return 0
        if args.action == "candidate-prepare":
            result = prepare_candidate(repo_root=repo_root, derived_task_id=args.derived_task_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "candidate-render":
            result = render_candidate(repo_root=repo_root, derived_task_id=args.derived_task_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "candidate-promote":
            result = promote_candidate(
                repo_root=repo_root,
                derived_task_id=args.derived_task_id,
                reviewer=args.reviewer,
                notes=args.notes,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "candidate-status":
            result = candidate_status(repo_root=repo_root, derived_task_id=args.derived_task_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "canonical-batch-build":
            result = build_canonical_batch_manifest(repo_root=repo_root)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "canonical-batch-status":
            result = canonical_batch_status(
                repo_root=repo_root,
                status=args.status,
                limit=args.limit,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "canonical-audit":
            result = build_canonical_audit_report(
                repo_root=repo_root,
                output_path=args.output,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "description-export":
            result = export_benchmark_descriptions(
                repo_root=repo_root,
                output_path=args.output,
                schema_path=args.schema_output,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "review-gallery":
            result = build_seed_review_gallery(
                repo_root=repo_root,
                seed_id=args.seed_id,
                open_in_browser=args.open,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "review-session":
            result = build_seed_review_session(
                repo_root=repo_root,
                seed_id=args.seed_id,
            )
            if args.serve:
                server = create_review_session_server(
                    repo_root=repo_root,
                    seed_id=args.seed_id,
                    host=args.host,
                    port=args.port,
                )
                host, port = server.server_address
                result["url"] = f"http://{host}:{port}/review/{args.seed_id}"
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if args.open:
                    webbrowser.open(result["url"])
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    server.server_close()
                return 0
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

    if args.group == "llm":
        try:
            runner = _build_llm_runner(
                repo_root=repo_root,
                config_path=args.config_path,
                mock_response_path=getattr(args, "mock_response_path", None),
            )
            if args.action == "run-latent":
                result = runner.run_latent_spec(args.seed_id)
                print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
                return 0
            if args.action == "run-reference":
                result = runner.run_reference_config(args.seed_id)
                print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
                return 0
        except ValueError as exc:
            parser.exit(2, f"{exc}\n")

    if args.group == "reference":
        builder = ReferenceBuilder(repo_root=repo_root)
        if args.action == "build":
            reference_config = json.loads(Path(args.config_path).read_text(encoding="utf-8"))
            result = builder.build(args.seed_id, reference_config)
            print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return 0

    if args.group == "task":
        builder = TaskBuilder(repo_root=repo_root)
        if args.action == "export":
            result = builder.export_rebuild_task(args.seed_id, task_id=args.task_id)
            print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return 0
        if args.action == "export-approved":
            results = builder.export_approved(limit=args.limit)
            print(json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2))
            return 0

    if args.group == "report":
        builder = TaskBuilder(repo_root=repo_root)
        if args.action == "status":
            print(json.dumps(builder.status_report(), ensure_ascii=False, indent=2))
            return 0

    parser.error("Unhandled command.")
    return 1


def _build_llm_runner(
    *,
    repo_root: Path,
    config_path: str,
    mock_response_path: str | None,
) -> LLMRunner:
    if not mock_response_path:
        return LLMRunner(repo_root=repo_root, config_path=config_path)

    from .llm_client import OpenAICompatibleLLMClient, load_llm_config

    class _MockClient(OpenAICompatibleLLMClient):
        def __init__(self, config, response_document):
            super().__init__(config)
            self.response_document = response_document

        def _post_json(self, url: str, payload: dict) -> dict:
            return self.response_document

    response_document = {
        "choices": [
            {
                "message": {
                    "content": Path(mock_response_path).read_text(encoding="utf-8")
                }
            }
        ]
    }
    client = _MockClient(load_llm_config(config_path), response_document)
    return LLMRunner(repo_root=repo_root, config_path=config_path, client=client)


if __name__ == "__main__":
    raise SystemExit(main())
