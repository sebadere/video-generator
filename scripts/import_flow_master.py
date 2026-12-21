"""Verify and optionally import one reviewed Google Flow MP4 into the local editorial batch."""
import argparse
import asyncio
import json
from pathlib import Path

from video_factory.config import Settings
from video_factory.db import Store
from video_factory.flow_import import FlowReview, import_flow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", default="caba-30-20261209")
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="Registrar el intento y exportar si aprueba")
    args = parser.parse_args()
    review = FlowReview.model_validate_json(args.review.read_bytes())
    store = Store(Settings())
    try:
        result = asyncio.run(import_flow(store, args.batch_id, args.video, review, apply=args.apply))
        print(json.dumps(result, ensure_ascii=False))
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
