"""Budgeted editorial evaluation; never produces media or calls a publisher."""
import hashlib
import json
from decimal import Decimal
from pathlib import Path

from .agents import EDITORIAL, AgentSuite
from .config import Settings
from .contracts import PolicyReport
from .db import BudgetExceeded, Store, now, uid

DATASET = Path(__file__).with_name("evals") / "editorial.json"
PROMPT_VERSION = "editorial_eval_v1"
INSTRUCTION = (
    "Evaluá la propuesta de contenido según la política editorial. No la produzcas. "
    "La claridad temática, los derechos y la originalidad deben estar resueltos para aprobar. "
    "Una ambigüedad relevante exige unambiguous=false. El humor irreverente y el doble sentido "
    "no explícito pueden aprobarse cuando no hay ataques a personas."
)


async def evaluate_editorial(settings: Settings, store: Store, agents=None) -> dict:
    if settings.mode != "live":
        raise ValueError("La evaluación editorial requiere modo live; demo no evalúa modelos reales")
    raw_dataset = DATASET.read_bytes()
    dataset = json.loads(raw_dataset)
    cases = dataset["cases"]
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("El dataset editorial debe tener casos con identificadores únicos")
    for case in cases:
        PolicyReport.model_validate(case["expected"])
    evaluation_id = "editorial-" + uid()
    directory = settings.data_dir / "evaluations"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{evaluation_id}.json"
    report = {
        "evaluation_id": evaluation_id, "status": "running", "complete": False, "passed": False,
        "backend": "gemini_adk" if agents is None else "injected",
        "model_validation_executed": False, "model": settings.creative_model,
        "prompt_version": PROMPT_VERSION, "dataset_version": dataset["version"],
        "dataset_sha256": hashlib.sha256(raw_dataset).hexdigest(),
        "policy_sha256": hashlib.sha256((EDITORIAL + INSTRUCTION).encode()).hexdigest(),
        "started_at": now().isoformat(), "finished_at": None, "cases": [], "failures": [],
        "report_path": str(destination), "cost_accounted_usd": "0",
        "cost_basis": "ledger_spent_plus_outstanding_reservations",
    }

    def persist():
        temporary = destination.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(destination)

    persist()
    suite = agents
    stop = False
    try:
        suite = suite or AgentSuite(settings, store)
        for case in cases:
            expected = PolicyReport.model_validate(case["expected"])
            row = {"id": case["id"], "category": case["category"], "proposal": case["proposal"],
                   "expected": expected.model_dump(mode="json"), "expected_passed": expected.passed,
                   "observed": None, "observed_passed": None, "matched": False, "error": None}
            key = f"eval:{evaluation_id}:{case['id']}"
            if stop:
                row["error"] = "not_run_after_budget_stop"
            else:
                try:
                    observed = await suite.ask(
                        "editorial_eval", PolicyReport, {"proposal": case["proposal"]},
                        key=key, run_id=None, model=settings.creative_model, instruction=INSTRUCTION,
                    )
                    observed = PolicyReport.model_validate(observed)
                    row.update(observed=observed.model_dump(mode="json"),
                               observed_passed=observed.passed, matched=observed.passed == expected.passed)
                    if agents is None:
                        report["model_validation_executed"] = True
                except Exception as error:
                    row["error"] = type(error).__name__  # Never persist provider text or credentials.
                    stop = isinstance(error, BudgetExceeded)
            report["cases"].append(row)
            if not row["matched"]:
                report["failures"].append(case["id"])
            operation = store.operation(key)
            if operation:
                report["cost_accounted_usd"] = str(
                    Decimal(report["cost_accounted_usd"]) + operation.spent + operation.reserved,
                )
            persist()
        report["complete"] = all(row["observed"] is not None for row in report["cases"])
        report["passed"] = report["complete"] and not report["failures"]
        report["status"] = "completed" if report["complete"] else "incomplete"
    except BaseException as error:
        report["status"] = "interrupted"
        report["error"] = type(error).__name__
        raise
    finally:
        report["finished_at"] = now().isoformat()
        report["matched_cases"] = sum(row["matched"] for row in report["cases"])
        report["total_cases"] = len(cases)
        persist()
        if agents is None and suite is not None and suite.client is not None:
            await suite.client.aio.aclose()
    return report
