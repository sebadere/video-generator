"""Serve a local batch gallery with persistent feedback on the same origin."""
import argparse
import logging

import uvicorn

from video_factory.web import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)
    uvicorn.run(create_app(landing_batch_id=args.batch_id), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
