"""Tests for reproducible thesis validation metrics."""

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.experiments import (
    analyze_benchmark,
    analyze_matching_quality,
    analyze_weight_sensitivity,
)
from app.experiments.validation import _spearman


EXPERIMENTS = Path(__file__).resolve().parents[3] / "experiments"


def test_matching_ground_truth_reports_conservative_quality_metrics() -> None:
    details, rows, summary = analyze_matching_quality(
        EXPERIMENTS / "matching_catalog.csv",
        EXPERIMENTS / "matching_ground_truth.csv",
    )

    assert len(details) == 36
    assert rows[0]["false_positives"] == 0
    assert summary["precision"] == 1.0
    assert 0.8 < summary["recall"] < 1.0
    assert summary["f1"] > 0.9


@pytest.mark.parametrize(("step", "expected_count"), [("0.05", 21), ("0.10", 11)])
def test_weight_sensitivity_sweeps_unique_complementary_pairs(step, expected_count) -> None:
    details, winners, summary = analyze_weight_sensitivity(
        EXPERIMENTS / "ranking_sensitivity_chains.csv",
        step=Decimal(step),
    )

    assert len(details) == expected_count
    assert len({(row["price_weight"], row["distance_weight"]) for row in details}) == expected_count
    assert all(
        Decimal(row["price_weight"]) + Decimal(row["distance_weight"]) == Decimal("1")
        for row in details
    )
    assert all("saving_weight" not in row for row in details)
    assert sum(row["scenarios_won"] for row in winners) == pytest.approx(expected_count)
    assert summary["baseline_weights"] == ["0.70", "0.30"]
    assert summary["alternatives"] == 3
    assert summary["distinct_winners"] == 3
    assert 0 < summary["baseline_winner_robustness_pct"] < 100


def _scenario(tmp_path: Path, rows: str) -> Path:
    path = tmp_path / "scenario.csv"
    path.write_text(
        "alternative_key,supermarket_name,branch_name,total_cost,distance_km\n" + rows,
        encoding="utf-8",
    )
    return path


def test_sensitivity_tied_top_sets_split_credit_and_do_not_count_as_single_winner(tmp_path):
    path = _scenario(tmp_path, "a,A,Centro,100,2\nb,B,Norte,200,1\n")
    details, winners, summary = analyze_weight_sensitivity(path, step=Decimal("0.5"))

    assert summary["tied_scenarios"] == 1
    assert json.loads(details[1]["winners"]) == ["A - Centro", "B - Norte"]
    assert not details[1]["same_as_baseline"]
    assert summary["baseline_winner_robustness_pct"] == 33.333
    assert [row["scenarios_won"] for row in winners] == [1.5, 1.5]
    assert summary["spearman_valid_scenarios"] == 2
    assert summary["spearman_undefined_scenarios"] == 1
    assert summary["mean_spearman_vs_baseline"] == 0
    assert details[1]["spearman_vs_baseline"] is None
    assert [item["position"] for item in json.loads(details[1]["ranking"])] == [1, 1]


def test_sensitivity_all_tied_alternatives_keep_baseline_set_and_undefined_correlation(tmp_path):
    path = _scenario(tmp_path, "a,A,Centro,100,1\nb,B,Norte,100,1\n")
    _, winners, summary = analyze_weight_sensitivity(path, step=Decimal("0.5"))

    assert summary["baseline_winners"] == ["A - Centro", "B - Norte"]
    assert summary["baseline_winner_robustness_pct"] == 100
    assert summary["tied_scenarios"] == 3
    assert sum(row["scenarios_won"] for row in winners) == 3
    assert summary["spearman_valid_scenarios"] == 0
    assert summary["mean_spearman_vs_baseline"] is None
    assert summary["minimum_spearman_vs_baseline"] is None


def test_sensitivity_single_alternative_has_no_spearman(tmp_path):
    path = _scenario(tmp_path, "a,A,Centro,100,1\n")
    _, _, summary = analyze_weight_sensitivity(path, step=Decimal("0.5"))
    assert summary["spearman_valid_scenarios"] == 0
    assert summary["spearman_undefined_scenarios"] == 3


def test_sensitivity_ignores_a_legacy_saving_column(tmp_path):
    path = _scenario(tmp_path, "a,A,Centro,100,2\nb,B,Norte,200,1\n")
    expected = analyze_weight_sensitivity(path, step=Decimal("0.5"))
    path.write_text(
        "alternative_key,supermarket_name,branch_name,total_cost,distance_km,saving\n"
        "a,A,Centro,100,2,0\nb,B,Norte,200,1,999999\n",
        encoding="utf-8",
    )
    assert analyze_weight_sensitivity(path, step=Decimal("0.5")) == expected


def test_sensitivity_rejects_multiple_branches_of_the_same_chain():
    with pytest.raises(ValueError, match="one representative"):
        analyze_weight_sensitivity(EXPERIMENTS / "ranking_sensitivity_scenario.csv")


@pytest.mark.parametrize("step", ["0", "-0.1", "0.3", "2", "NaN", "Infinity"])
def test_sensitivity_rejects_invalid_steps(step):
    with pytest.raises(ValueError, match="Weight step"):
        analyze_weight_sensitivity(
            EXPERIMENTS / "ranking_sensitivity_chains.csv", step=Decimal(step),
        )


def test_sensitivity_rejects_empty_scenario(tmp_path):
    with pytest.raises(ValueError, match="no alternatives"):
        analyze_weight_sensitivity(_scenario(tmp_path, ""))


def test_sensitivity_rejects_three_weight_baseline():
    with pytest.raises(ValueError, match="cost and distance"):
        analyze_weight_sensitivity(
            EXPERIMENTS / "ranking_sensitivity_chains.csv",
            baseline=(Decimal("0.6"), Decimal("0.3"), Decimal("0.1")),
        )


def test_spearman_uses_average_ranks_for_ties():
    assert _spearman({"a": 1, "b": 1, "c": 3}, {"a": 1, "b": 2, "c": 3}) == pytest.approx(
        0.8660254037844386,
    )
    assert _spearman({"a": 1, "b": 2}, {"a": 2, "b": 1}) == -1
    assert _spearman({"a": 1, "b": 1}, {"a": 1, "b": 2}) is None


def test_spearman_rejects_mismatched_alternatives():
    with pytest.raises(ValueError, match="same alternatives"):
        _spearman({"a": 1}, {"b": 1})


def test_sensitivity_cli_does_not_load_database_or_overwrite_reports(tmp_path):
    output_dir = tmp_path / "sensitivity-v2"
    backend_root = EXPERIMENTS.parent
    command = [
        sys.executable,
        "-B",
        str(backend_root / "scripts/run_experimental_validation.py"),
        "--sensitivity-only",
        "--output-dir",
        str(output_dir),
    ]
    environment = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "DATABASE_URL": "invalid_database_url_that_must_not_be_loaded",
    }
    result = subprocess.run(
        command, cwd=backend_root, env=environment, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    summary_path = output_dir / "validation_summary.json"
    original = summary_path.read_bytes()
    summary = json.loads(original)
    assert summary["mode"] == "sensitivity-only"
    assert summary["weight_sensitivity"]["scenarios"] == 21
    assert (output_dir / "weight_sensitivity.csv").is_file()
    assert (output_dir / "weight_winner_summary.csv").is_file()
    assert (output_dir / "report.md").is_file()

    repeated = subprocess.run(
        command, cwd=backend_root, env=environment, capture_output=True, text=True, timeout=20,
    )
    assert repeated.returncode != 0
    assert summary_path.read_bytes() == original


def test_benchmark_analysis_uses_paired_repetitions(tmp_path: Path) -> None:
    path = tmp_path / "benchmark.csv"
    path.write_text(
        "iteration,mode,duration_ms,failed_sources,items_scraped\n"
        "1,sequential,1000,0,10\n"
        "1,concurrent,500,0,10\n"
        "2,concurrent,600,0,10\n"
        "2,sequential,1200,0,10\n",
        encoding="utf-8",
    )

    rows, summary = analyze_benchmark(path)

    assert len(rows) == 2
    assert summary["iterations"] == 2
    assert summary["speedup"] == 2.0
    assert summary["duration_reduction_pct"] == 50.0

