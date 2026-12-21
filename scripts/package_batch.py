"""Package a completed, approved batch without generating or publishing anything."""
import argparse
import csv
import hashlib
import json
import zipfile
from pathlib import Path

from sqlalchemy.orm import Session

from video_factory.batch import batch_report
from video_factory.config import Settings
from video_factory.db import Control, Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--partial", action="store_true",
                        help="Export only approved videos and label the archive as incomplete")
    args = parser.parse_args()
    settings = Settings()
    store = Store(settings)
    try:
        with Session(store.engine) as session:
            record = session.get(Control, 1).schedule["editorial_batches"][
                f"{settings.mode}:{args.batch_id}"]
        report = batch_report(store, args.batch_id, record["run_ids"])
        complete = report["approved_exports"] == report["total"] == 20
        if not complete and not args.partial:
            raise SystemExit("El paquete final requiere los 20 archivos aprobados")
        approved = [piece for piece in report["pieces"] if piece["export_path"]]
        if not approved:
            raise SystemExit("No hay videos aprobados para exportar")
        directory = settings.data_dir / "exports" / args.batch_id
        catalogue = []
        for piece in approved:
            run = store.get_run(piece["run_id"])
            path = Path(piece["export_path"])
            catalogue.append({
                "number": piece["position"], "original_id": run.id,
                "title": run.title, "category": piece["category"], "file": path.name,
                "caption": run.data["storyboard"]["caption"],
                "duration_seconds": run.data["technical"]["duration_seconds"],
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "quality": run.data["quality"], "models": run.data.get("models", {}),
                "spent_or_upper_bound_usd": piece["spent_usd"],
                "flow_credits": piece["flow_credits"],
                "reserved_usd": piece["reserved_usd"], "published": False,
            })
        (directory / "catalogue.json").write_text(json.dumps(catalogue, ensure_ascii=False, indent=2))
        with (directory / "captions.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["number", "title", "category", "file", "caption"],
                                    extrasaction="ignore")
            writer.writeheader()
            writer.writerows(catalogue)
        suffix = "" if complete else f"-parcial-{len(approved):02d}-de-{report['total']}"
        destination = directory.parent / f"{args.batch_id}{suffix}.zip"
        temporary = destination.with_suffix(".zip.tmp")
        note = (f"{len(approved)} de {report['total']} videos aprobados.\n"
                "Este paquete contiene solamente los MP4 aprobados y no publicados.\n"
                "report.json conserva el estado de las 20 piezas; catalogue.json y captions.csv "
                "describen los archivos incluidos.\n")
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("LEEME.txt", note)
            for path in [*(Path(p["export_path"]) for p in approved),
                         *(directory / name for name in ("index.html", "report.json", "catalogue.json", "captions.csv"))]:
                archive.write(path, arcname=path.name)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise RuntimeError("Archive verification failed")
        temporary.replace(destination)
        print(json.dumps({"approved_videos": len(catalogue), "complete": complete,
                          "zip": str(destination.resolve()),
                          "size_bytes": destination.stat().st_size,
                          "flow_credits": report["flow_credits"],
                          "spent_usd": report["spent_usd"], "reserved_usd": report["reserved_usd"]}))
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
