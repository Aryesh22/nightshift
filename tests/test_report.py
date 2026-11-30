import json
from pathlib import Path

from nightshift.report import SCHEMA_VERSION, Report

SAMPLE = Path(__file__).parents[1] / "samples" / "report.json"


def test_sample_report_matches_contract():
    d = json.loads(SAMPLE.read_text())
    assert d["schema_version"] == SCHEMA_VERSION
    assert Report.from_dict(d).to_dict() == d


def test_sample_covers_statuses_the_dashboard_must_render():
    statuses = {f.status for f in Report.load(SAMPLE).findings}
    assert {"human_validated", "ai_reviewed", "unresolved", "rejected"} <= statuses


def test_write_puts_report_under_run_id(tmp_path):
    report = Report.load(SAMPLE)
    path = report.write(tmp_path)
    assert path == tmp_path / report.run_id / "report.json"
    assert Report.load(path).to_dict() == report.to_dict()


def test_cost_per_validated_finding_is_undefined_without_validated_findings():
    report = Report.load(SAMPLE)
    assert report.cost_per_validated_finding == report.stats.cost_usd  # exactly one validated
    report.findings = [f for f in report.findings if f.status != "human_validated"]
    assert report.to_dict()["cost_per_validated_finding"] is None


def test_bundled_viewer_samples_are_synthetic_and_load_cleanly():
    bundled = Path(__file__).parents[1] / "src" / "nightshift" / "web" / "samples"
    paths = sorted(p for p in bundled.glob("*.json") if p.name != "index.json")
    assert len(paths) >= 2
    for path in paths:
        data = json.loads(path.read_text())
        assert data["synthetic"] is True, f"{path.name} must be labelled synthetic"
        assert "example" in (data["library"]["repo"] or ""), "samples must not name a real repository"
        assert Report.from_dict(data).to_dict() == data
    assert json.loads(SAMPLE.read_text())["synthetic"] is True
