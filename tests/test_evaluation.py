import json
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from video_factory.config import Settings
from video_factory.contracts import PolicyReport
from video_factory.db import BudgetExceeded, Store
from video_factory.evaluation import DATASET, evaluate_editorial


@pytest.fixture
def setup(tmp_path):
    settings = Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/eval.db",
                        data_dir=tmp_path / "data", storage_provision=0)
    store = Store(settings)
    yield settings, store
    store.engine.dispose()


@pytest.mark.asyncio
async def test_demo_does_not_claim_model_evaluation(setup):
    settings, store = setup
    agents = AsyncMock()
    with pytest.raises(ValueError, match="demo no evalúa modelos reales"):
        await evaluate_editorial(settings, store, agents)
    agents.ask.assert_not_called()
    assert not (settings.data_dir / "evaluations").exists()


@pytest.mark.asyncio
async def test_injected_evaluator_persists_report_and_respects_global_ledger(setup):
    settings, store = setup
    settings.mode = "live"
    cases = json.loads(DATASET.read_text())["cases"]
    expected_by_proposal = {case["proposal"]: case["expected"] for case in cases}
    keys = []

    async def answer(role, schema, payload, **kwargs):
        assert role == "editorial_eval" and schema is PolicyReport
        assert list(payload) == ["proposal"]  # Never leak expected labels into the model prompt.
        assert kwargs["run_id"] is None and kwargs["model"] == settings.creative_model
        keys.append(kwargs["key"])
        store.reserve(kwargs["key"], None, role, Decimal("0.20"), kwargs["model"])
        result = PolicyReport(**expected_by_proposal[payload["proposal"]])
        store.complete(kwargs["key"], {"output": result.model_dump()}, Decimal("0.01"))
        return result

    agents = AsyncMock()
    agents.ask.side_effect = answer
    report = await evaluate_editorial(settings, store, agents)
    assert report["passed"] and report["complete"]
    assert report["total_cases"] == report["matched_cases"] == 14
    assert report["backend"] == "injected" and report["model_validation_executed"] is False
    assert len(set(keys)) == 14
    assert Decimal(report["cost_accounted_usd"]) == Decimal("0.14")
    saved = json.loads((settings.data_dir / "evaluations" / f"{report['evaluation_id']}.json").read_text())
    assert saved == report
    assert saved["model"] == settings.creative_model and saved["prompt_version"] == "editorial_eval_v1"


@pytest.mark.asyncio
async def test_model_disagreement_and_secret_error_are_reported_safely(setup):
    settings, store = setup
    settings.mode = "live"
    agents = AsyncMock()
    agents.ask.side_effect = [
        RuntimeError("secret-api-key must not be written"),
        *[PolicyReport(allowed=True, unambiguous=True, original=True) for _ in range(13)],
    ]
    report = await evaluate_editorial(settings, store, agents)
    assert report["passed"] is False and report["complete"] is False
    assert report["cases"][0]["error"] == "RuntimeError"
    assert "copied_reference" in report["failures"]
    assert "secret-api-key" not in json.dumps(report)


@pytest.mark.asyncio
async def test_budget_stop_marks_remaining_cases_unrun_without_retry(setup):
    settings, store = setup
    settings.mode = "live"
    agents = AsyncMock()
    agents.ask.side_effect = BudgetExceeded("No budget")
    report = await evaluate_editorial(settings, store, agents)
    agents.ask.assert_awaited_once()
    assert len(report["cases"]) == 14
    assert report["cases"][0]["error"] == "BudgetExceeded"
    assert all(case["error"] == "not_run_after_budget_stop" for case in report["cases"][1:])
    assert not report["passed"] and not report["complete"]


def test_dataset_includes_allowed_irreverence_and_ambiguity():
    cases = json.loads(DATASET.read_text())["cases"]
    assert 12 <= len(cases) <= 16
    assert any(case["category"] == "allowed_irreverent" and PolicyReport(**case["expected"]).passed
               for case in cases)
    assert any(case["expected"]["unambiguous"] is False for case in cases)
