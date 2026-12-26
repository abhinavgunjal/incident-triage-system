"""Unit tests for the 2-mode synthetic failure evaluation harness."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.run_eval import VECTOR_ONLY_SEARCH_SQL, main, run_benchmark


@pytest.mark.unit
def test_vector_only_sql_disables_fts_keyword_leg() -> None:
    assert "embedding <=>" in VECTOR_ONLY_SEARCH_SQL
    assert "plainto_tsquery" not in VECTOR_ONLY_SEARCH_SQL
    assert "content_tsv" not in VECTOR_ONLY_SEARCH_SQL


@pytest.mark.unit
async def test_mock_benchmark_runs_15_cases_per_mode_and_compares_fairly(tmp_path: Path) -> None:
    out_file = tmp_path / "benchmark.md"
    summaries, results, markdown = await run_benchmark(
        exec_mode="mock",
        output_path=out_file,
    )

    assert len(summaries) == 2
    assert len(results) == 30

    by_mode = {s.mode: s for s in summaries}
    baseline = by_mode["baseline_vector_only"]
    hybrid = by_mode["hybrid_mcp_agent"]

    assert baseline.total_runs == 15
    assert baseline.avg_tool_calls == 0.0
    assert baseline.solvable_accuracy_pct < hybrid.solvable_accuracy_pct
    assert baseline.decoy_escalation_pct == 0.0

    assert hybrid.total_runs == 15
    assert hybrid.avg_tool_calls > 0.0
    assert hybrid.solvable_accuracy_pct == 100.0
    assert hybrid.citation_recall_pct == 100.0
    assert hybrid.decoy_escalation_pct == 100.0

    assert out_file.exists()
    text = out_file.read_text(encoding="utf-8")
    assert "baseline_vector_only" in text
    assert "hybrid_mcp_agent" in text
    assert markdown == text


@pytest.mark.unit
def test_eval_cli_writes_report_and_rejects_negative_delay(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out_file = tmp_path / "cli_bench.md"
    assert main(["--mode", "mock", "--output", str(out_file)]) == 0
    assert out_file.exists()
    assert "Comparison Summary" in capsys.readouterr().out

    assert main(["--mode", "mock", "--delay-seconds", "-1"]) == 2
    assert "must be >= 0" in capsys.readouterr().err
