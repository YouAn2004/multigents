"""Benchmark corpus loader and automated evaluation harness for MultiGents."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from multigents.eval.benchmark import BenchmarkSummary, CaseEvalResult, run_benchmark
    from multigents.eval.corpus import BenchmarkCase, load_corpus, materialise_case_repo

__all__ = [
    "BenchmarkCase",
    "BenchmarkSummary",
    "CaseEvalResult",
    "load_corpus",
    "materialise_case_repo",
    "run_benchmark",
]


def __getattr__(name: str) -> Any:
    """Lazily expose eval helpers without pre-loading benchmark module during -m execution."""
    if name in ("BenchmarkCase", "load_corpus", "materialise_case_repo"):
        from multigents.eval import corpus

        return getattr(corpus, name)
    if name in ("BenchmarkSummary", "CaseEvalResult", "run_benchmark"):
        from multigents.eval import benchmark

        return getattr(benchmark, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
