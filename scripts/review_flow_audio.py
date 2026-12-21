"""Transcribe a local master in Spanish, inspect its video and compare the scripted ending."""
import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import tempfile
import unicodedata
import wave
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from video_factory.config import Settings
from video_factory.media import MediaRenderer


def words(text):
    normalized = unicodedata.normalize("NFKD", text.casefold())
    return re.findall(r"[a-z0-9]+", "".join(c for c in normalized if not unicodedata.combining(c)))


def review(source: Path, destination: Path, lines: list[str], model: Path) -> dict:
    if not source.is_file() or not model.is_file():
        raise ValueError("Falta el archivo de video o el modelo de Whisper")
    destination.mkdir(parents=True, exist_ok=True)
    source = source.resolve()
    renderer = MediaRenderer(Settings(_env_file=None, mode="demo"))
    technical = asyncio.run(renderer.check(source))
    report = {"file": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
              "technical": technical, "expected_lines": lines, "speech_model": model.name}
    if technical["has_audio"]:
        with tempfile.TemporaryDirectory() as directory:
            wav = Path(directory) / "speech.wav"
            prefix = Path(directory) / "transcript"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-vn", "-ac", "1",
                            "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], check=True, timeout=60)
            with wave.open(str(wav), "rb") as samples:
                waveform = np.frombuffer(samples.readframes(samples.getnframes()), dtype="<i2") / 32768.0
            # Independent of ASR timing: a strong hard cut can be audible even
            # when Whisper reconstructs the final word from the context.
            for ms in (50, 250, 500):
                tail = waveform[-ms*16:]
                if tail.size:
                    report[f"tail_{ms}ms_dbfs"] = round(10 * np.log10(max(float(np.mean(tail**2)), 1e-12)), 2)
            subprocess.run(["whisper-cli", "-m", str(model), "-f", str(wav), "-l", "es", "-oj", "-np",
                            "-t", "4", "-of", str(prefix)], check=True, capture_output=True, timeout=180)
            raw = json.loads(prefix.with_suffix(".json").read_text())
        segments = [{"start_ms": s["offsets"]["from"], "end_ms": s["offsets"]["to"],
                     "text": s["text"].strip()} for s in raw["transcription"]]
        text = " ".join(s["text"] for s in segments)
        report.update(transcript=text, segments=segments)
        if lines:
            expected, heard = words(" ".join(lines)), words(text)
            ending = words(lines[-1])[-3:]
            report["word_alignment"] = round(SequenceMatcher(None, expected, heard, autojunk=False).ratio(), 3)
            report["last_words_match"] = bool(ending and heard[-len(ending):] == ending)
    with (destination / "report.json").open("w") as output:
        json.dump(report, output, indent=2, ensure_ascii=False)
    interval = max(technical["duration_seconds"] / 6, .1)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-an", "-vf",
                    f"fps=1/{interval:.4f},scale=144:-2,tile=6x1", "-frames:v", "1",
                    str(destination / "frames.jpg")], check=True, timeout=60)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="Directorio de evidencia para esta pieza")
    parser.add_argument("--line", action="append", default=[], help="Diálogo esperado, en orden, sin nombre")
    parser.add_argument("--model", type=Path, default=Path.home() / ".cache/whisper-models/ggml-small.bin")
    args = parser.parse_args()
    print(json.dumps(review(args.video, args.out, args.line, args.model), ensure_ascii=False))
