import argparse
import json
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ConfigDict, ValidationError

from ..errors import SubmissionError
from ..hashing import stable_hash
from ..parser import decode_json
from ..sources import JSONLSource
from .benchmark import run_benchmark, run_scaling_benchmark
from .configuration import load_assignments, load_config
from .diagnostics import run_diagnostics
from .experiments import run_experiment
from .features import InvalidSource
from .models import Identifier, Submission
from .profiling import run_profiling
from .repositories import InMemorySubmissionRepository
from .retrieval_experiment import run_retrieval_experiment
from .service import ComparisonService
from .sources import SubmissionSource

class PairRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    left: Identifier
    right: Identifier
    split: Identifier | None = None
    derivation_relation: bool | None = None
    template_only: bool | None = None
    rationale: str | None = None

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m school_lab.similarity")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("compare", "top-k"):
        command = commands.add_parser(name)
        command.add_argument("--corpus", type=Path, required=True)
        command.add_argument("--assignments", type=Path, default=Path("data/lab2_assignments.json"))
        command.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
        command.add_argument("--output", type=Path, required=True)
        if name == "compare":
            command.add_argument("--pairs", type=Path, required=True)
        else:
            command.add_argument("--submission-id", required=True)
            command.add_argument("--k", type=int)
            command.add_argument("--strategy", choices=("full", "indexed"), default="full")
    benchmark = commands.add_parser("benchmark")
    benchmark.add_argument("--sizes", type=int, nargs="+", default=[10, 30, 100])
    benchmark.add_argument("--repeats", type=int, default=3)
    benchmark.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
    benchmark.add_argument("--output", type=Path, required=True)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--corpus", type=Path, required=True)
    evaluate.add_argument("--pairs", type=Path, required=True)
    evaluate.add_argument("--split", type=Path, default=Path("data/lab2_split.json"))
    evaluate.add_argument("--assignments", type=Path, default=Path("data/lab2_assignments.json"))
    evaluate.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
    evaluate.add_argument("--output", type=Path, required=True)
    retrieval = commands.add_parser("retrieval-experiment")
    retrieval.add_argument("--corpus", type=Path, required=True)
    retrieval.add_argument("--submission-id", nargs="+")
    retrieval.add_argument("--repeats", type=int, default=3)
    retrieval.add_argument("--assignments", type=Path, default=Path("data/lab2_assignments.json"))
    retrieval.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
    retrieval.add_argument("--output", type=Path, required=True)
    diagnostics = commands.add_parser("diagnostics")
    diagnostics.add_argument("--evaluation", type=Path, required=True)
    diagnostics.add_argument("--output", type=Path, required=True)
    profile = commands.add_parser("profile")
    profile.add_argument("--corpus", type=Path, required=True)
    profile.add_argument("--submission-id", nargs="+")
    profile.add_argument("--limit", type=int, default=20)
    profile.add_argument("--assignments", type=Path, default=Path("data/lab2_assignments.json"))
    profile.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
    profile.add_argument("--output", type=Path, required=True)
    scaling = commands.add_parser("scaling-benchmark")
    scaling.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
    scaling.add_argument("--repeats", type=int, default=3)
    scaling.add_argument("--seed", type=int, default=42)
    scaling.add_argument("--config", type=Path, default=Path("data/lab2_config.json"))
    scaling.add_argument("--output", type=Path, required=True)
    return parser

def _write_output(path: Path, rows: Iterator[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

def _provenance(repository: InMemorySubmissionRepository, identifier: str) -> dict[str, object]:
    submission = repository.get(identifier)
    if submission is None:
        raise KeyError(f"Сдача не найдена: {identifier}")
    template = repository.assignments.get_template(
        submission.assignment_id, submission.template_id, submission.template_version,
    )
    return {
        "submission_id": identifier,
        "source_hash": stable_hash(submission.source),
        "template": template.model_dump() if template is not None else None,
    }

def _compare_pairs(
    path: Path, service: ComparisonService, repository: InMemorySubmissionRepository,
    summary: dict[str, int],
) -> Iterator[dict[str, object]]:
    with JSONLSource(path).open() as records:
        for record in records:
            pair = None
            try:
                if record.error is not None:
                    raise record.error
                pair = PairRequest.model_validate(record.raw)
                result = service.compare(pair.left, pair.right)
                summary["comparisons"] += 1
                yield {
                    "left": pair.left, "right": pair.right,
                    **asdict(result),
                    "left_provenance": _provenance(repository, pair.left),
                    "right_provenance": _provenance(repository, pair.right),
                }
            except (SubmissionError, ValidationError, KeyError, ValueError) as exc:
                summary["errors"] += 1
                yield {
                    "line_no": record.line_no,
                    "left": pair.left if pair is not None else None,
                    "right": pair.right if pair is not None else None,
                    "status": "invalid_source" if isinstance(exc, InvalidSource) else "error",
                    "score": None, "evidence": [], "message": str(exc),
                }

def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    summary = {"accepted": 0, "duplicates": 0, "errors": 0, "comparisons": 0}
    try:
        if args.command == "scaling-benchmark":
            if args.output.resolve() == args.config.resolve():
                raise ValueError("Выходной файл не должен совпадать с входным")
            result = run_scaling_benchmark(load_config(args.config), args.sizes, args.repeats, args.seed)
            _write_output(args.output, iter([result]))
            print(json.dumps({"sizes": args.sizes, "repeats": args.repeats, "seed": args.seed}))
            return 0
        if args.command == "profile":
            inputs = [args.corpus, args.assignments, args.config]
            if args.output.resolve() in {path.resolve() for path in inputs}:
                raise ValueError("Выходной файл не должен совпадать с входным")
            result = run_profiling(args.corpus, load_assignments(args.assignments), load_config(args.config), args.submission_id, args.limit)
            _write_output(args.output, iter([result]))
            print(json.dumps({"profiler": result["profiler"], "queries": len(cast(list[str], result["query_ids"])), "top_k_equivalent": result["top_k_equivalent"]}))
            return 0
        if args.command == "diagnostics":
            if args.output.resolve() == args.evaluation.resolve():
                raise ValueError("Выходной файл не должен совпадать с входным")
            result = run_diagnostics(decode_json(args.evaluation.read_text(encoding="utf-8")))
            _write_output(args.output, iter([result]))
            print(json.dumps(result["summary"]))
            return 0
        if args.command == "retrieval-experiment":
            inputs = [args.corpus, args.assignments, args.config]
            if args.output.resolve() in {path.resolve() for path in inputs}:
                raise ValueError("Выходной файл не должен совпадать с входным")
            result = run_retrieval_experiment(args.corpus, load_assignments(args.assignments), load_config(args.config), args.submission_id, args.repeats)
            _write_output(args.output, iter([result]))
            print(json.dumps({"candidate_recall": result["candidate_recall"], "speedup_full_over_indexed": result["speedup_full_over_indexed"]}))
            return 0
        if args.command == "evaluate":
            inputs = [args.corpus, args.pairs, args.split, args.assignments, args.config]
            if args.output.resolve() in {path.resolve() for path in inputs}:
                raise ValueError("Выходной файл не должен совпадать с входным")
            result = run_experiment(args.corpus, args.pairs, args.split, load_assignments(args.assignments), load_config(args.config))
            _write_output(args.output, iter([result]))
            print(json.dumps({"threshold": result["threshold"], "evaluation_metrics": result["evaluation_metrics"]}))
            return 0
        if args.command == "benchmark":
            if args.output.resolve() == args.config.resolve():
                raise ValueError("Выходной файл не должен совпадать с входным")
            config = load_config(args.config)
            result = run_benchmark(config, sizes=args.sizes, repeats=args.repeats)
            _write_output(args.output, iter([result]))
            print(json.dumps({"sizes": args.sizes, "repeats": args.repeats}))
            return 0
        inputs = [args.corpus, args.assignments, args.config]
        if args.command == "compare":
            inputs.append(args.pairs)
        if args.output.resolve() in {path.resolve() for path in inputs}:
            raise ValueError("Выходной файл не должен совпадать с входным")
        config = load_config(args.config)
        catalog = load_assignments(args.assignments)
        repository = InMemorySubmissionRepository(catalog)
        with SubmissionSource(args.corpus).open() as records:
            for record in records:
                try:
                    if record.error is not None:
                        raise record.error
                    if record.submission is None:
                        raise ValueError("Отсутствует сдача")
                    status = repository.add(record.submission)
                    summary["accepted" if status == "accepted" else "duplicates"] += 1
                except SubmissionError as exc:
                    summary["errors"] += 1
                    print(json.dumps({"line_no": record.line_no, "code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)

        def template_for(submission: Submission) -> str:
            template = catalog.get_template(submission.assignment_id, submission.template_id, submission.template_version)
            return template.source if template is not None else ""

        service = ComparisonService(
            repository, n=config.shingle_size, evidence_limit=config.evidence_limit,
            implementation_version=config.implementation_version, template_resolver=template_for,
        )
        if args.command == "top-k":
            top_k_result = service.top_k(
                args.submission_id, k=config.top_k if args.k is None else args.k,
                strategy=args.strategy,
            )
            summary["comparisons"] = top_k_result.comparisons
            summary["errors"] += sum(issue.status == "invalid_source" for issue in top_k_result.issues)
            row = asdict(top_k_result)
            row["strategy"] = args.strategy
            row["query_provenance"] = _provenance(repository, top_k_result.query_id)
            for match in row["matches"]:
                match["provenance"] = _provenance(repository, match["submission_id"])
            output = iter([row])
        else:
            output = _compare_pairs(args.pairs, service, repository, summary)
        _write_output(args.output, ({**row, "analyzer_config": config.model_dump()} for row in output))
        print(json.dumps(summary, ensure_ascii=False))
        return 1 if summary["errors"] else 0
    except (OSError, SubmissionError, ValidationError, KeyError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2