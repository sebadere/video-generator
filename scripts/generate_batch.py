"""Run only an explicitly requested batch; no automatic publishing."""
import argparse
import asyncio
import json
import logging
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session

from video_factory.batch import (
    batch_lock,
    batch_report,
    clear_provider_hold,
    execute_batch,
    load_manifest,
    prepare_batch,
)
from video_factory.config import Settings
from video_factory.contracts import StyleProfile
from video_factory.db import Control, Store
from video_factory.style import style_for_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--manifest", type=Path, default=Path("examples/caba-30-batch-20.json"))
    parser.add_argument("--style", type=Path, help="Perfil de creación. Al reanudar se conserva el del lote.")
    parser.add_argument("--max-cost", type=Decimal, default=Decimal("80"))
    parser.add_argument("--concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--resume-blocked", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true")
    mode.add_argument("--report-only", action="store_true")
    mode.add_argument("--clear-provider-hold", action="store_true",
                      help="Quitar solo el bloqueo de cuota después de verificar cupo; no genera ni reintenta")
    args = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)
    items = load_manifest(args.manifest)
    settings = Settings()
    if settings.mode != "live":
        raise SystemExit("Esta orden produce videos reales; configurar FACTORY_MODE=live")
    store = Store(settings)
    try:
        with Session(store.engine) as session:
            record = session.get(Control, 1).schedule.get("editorial_batches", {}).get(
                f"{settings.mode}:{args.batch_id}")
        if args.report_only or args.clear_provider_hold:
            if not record:
                raise ValueError("El lote no existe")
            if args.clear_provider_hold:
                clear_provider_hold(store, args.batch_id, record["run_ids"])
            report = batch_report(store, args.batch_id, record["run_ids"])
        else:
            with batch_lock(store, args.batch_id):
                if record and args.style is None:
                    profile = style_for_run(settings, store.get_run(record["run_ids"][0]).data)
                else:
                    path = args.style or Path("config/styles/retro-caba-30.json")
                    profile = StyleProfile.model_validate_json(path.read_text())
                ids = prepare_batch(store, args.batch_id, items, profile, args.manifest, max_cost=args.max_cost)
                report = batch_report(store, args.batch_id, ids)
                if not args.prepare_only:
                    report = asyncio.run(execute_batch(store, args.batch_id, ids,
                        concurrency=args.concurrency, limit=args.limit, resume_blocked=args.resume_blocked))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    except Exception as error:
        # Known validation failures are local, but never print arbitrary exception messages.
        print(json.dumps({"event": "batch_stopped", "error_type": type(error).__name__}))
        raise SystemExit(1) from None
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
