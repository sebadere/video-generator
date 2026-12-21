"""Deterministic local media processing. No shell evaluation or remote inputs."""
import asyncio
import hashlib
import json
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from video_factory.config import Settings
from video_factory.contracts import CaptionCue, CaptionStyle, EditShot, Scene, Storyboard


class MediaError(RuntimeError):
    pass


def _font(size: int, family: str = "sans_bold") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fonts = {
        "sans_bold": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        ],
        "mono_bold": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
        ],
    }
    if family not in fonts:
        raise MediaError("Unsupported caption font family")
    for candidate in fonts[family]:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    raise MediaError("Install the configured local bold font family before rendering")


def _caption_image(text: str, path: Path | None, style: CaptionStyle | None = None) -> Image.Image:
    """Rasterize literal text; model/user text never enters an FFmpeg expression."""
    if len(text) > 220:
        raise MediaError("Scene caption exceeds 220 characters; revise the storyboard")
    style = style or CaptionStyle()
    if style.uppercase:
        text = text.upper()
    image = Image.new("RGBA", (720, 1280), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = _font(style.font_size, style.font_family)
    lines: list[str] = []
    line = ""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if draw.textlength(candidate, font=font) > 590:
            if not line or draw.textlength(word, font=font) > 590:
                raise MediaError("Caption contains an unreadable unbroken word")
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    if len(lines) > style.max_lines:
        raise MediaError(f"Caption needs more than {style.max_lines} lines; revise the storyboard")
    if lines:
        line_height = style.font_size + 10
        top = style.bottom_y - len(lines) * line_height
        if style.background == "plate":
            draw.rounded_rectangle((40, top - 22, 660, style.bottom_y + 23), radius=18,
                                   fill=(12, 17, 30, 225))
        center_x = 350 if style == CaptionStyle() else 360
        for i, value in enumerate(lines):
            draw.text((center_x, top + i * line_height), value, font=font, fill="white", anchor="mt",
                      stroke_width=style.stroke_width, stroke_fill="black")
    if path is not None:
        image.save(path)
    return image


def validate_caption_layout(storyboard: Storyboard, style: CaptionStyle | None = None) -> None:
    """Check exactly the text that will be rendered, before paying for scenes."""
    texts = ([cue.text for shot in storyboard.edit_shots for cue in shot.caption_cues]
             if storyboard.edit_shots else [scene.caption for scene in storyboard.scenes])
    for text in texts:
        _caption_image(text, None, style)


class MediaRenderer:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def _run(self, *arguments: str, timeout: float = 180) -> tuple[str, str]:
        try:
            process = await asyncio.create_subprocess_exec(
                *map(str, arguments), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            raise MediaError("FFmpeg/ffprobe is not installed or configured") from None
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            process.kill()
            await process.communicate()
            raise MediaError("Media processing exceeded its time limit") from None
        if process.returncode:
            # Local command output only: no API secrets or external URLs are passed to FFmpeg.
            raise MediaError(f"Media processing failed: {stderr.decode(errors='replace')[-1200:]}")
        return stdout.decode(errors="replace"), stderr.decode(errors="replace")

    async def inspect(self, path: Path) -> dict:
        path = Path(path).resolve()
        if not path.is_file():
            raise MediaError("Media file does not exist")
        output, _ = await self._run(
            self.settings.ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
            "-show_streams", "-show_format", "-of", "json", str(path), timeout=30,
        )
        info = json.loads(output)
        videos = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
        audios = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        video = videos[0] if videos else {}
        duration = float(info.get("format", {}).get("duration", 0))
        return {
            "duration_seconds": duration, "width": video.get("width", 0),
            "height": video.get("height", 0), "video_codec": video.get("codec_name"),
            "pixel_format": video.get("pix_fmt"), "has_audio": bool(audios),
            "audio_codec": audios[0].get("codec_name") if audios else None,
            "video_duration_seconds": float(video.get("duration", duration)),
            "audio_duration_seconds": float(audios[0].get("duration", duration)) if audios else 0.0,
            "size_bytes": path.stat().st_size,
        }

    async def demo_scene(self, scene: Scene, path: Path) -> Path:
        """A real original synthetic clip for plumbing tests, never presented as Gemini output."""
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(scene.visual_prompt.encode()).digest()
        character = Image.new("RGBA", (320, 400), (0, 0, 0, 0))
        drawing = ImageDraw.Draw(character)
        body = (120 + digest[0] % 120, 90 + digest[1] % 150, 100 + digest[2] % 150, 255)
        drawing.rounded_rectangle((22, 65, 298, 350), radius=90, fill=body)
        drawing.ellipse((55, 125, 135, 205), fill="white")
        drawing.ellipse((185, 125, 265, 205), fill="white")
        drawing.ellipse((86, 150, 115, 185), fill="#19243a")
        drawing.ellipse((205, 150, 234, 185), fill="#19243a")
        drawing.arc((115, 220, 210, 290), 0, 180, fill="#19243a", width=8)
        drawing.ellipse((115, 15, 210, 90), fill="#fff078")
        drawing.text((160, 360), "DEMO LOCAL", font=_font(19), fill="white", anchor="mt")
        character_path = path.with_suffix(".character.png")
        character.save(character_path)
        await self._run(
            self.settings.ffmpeg, "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=0x132436:s=720x1280:r=24:d={scene.duration_seconds}",
            "-loop", "1", "-i", str(character_path),
            "-f", "lavfi", "-i", f"sine=frequency={220 + scene.index * 110}:sample_rate=48000",
            "-filter_complex", "[0:v][1:v]overlay=x='200+90*sin(t*1.7)':y='380+80*sin(t*2.1)'[v];"
            "[2:a]volume=0.3[a]",
            "-map", "[v]", "-map", "[a]", "-t", str(scene.duration_seconds),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-threads", "2",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", str(path),
        )
        return path

    async def assemble(self, storyboard: Storyboard, scene_paths: list[Path], output: Path,
                       *, caption_style: CaptionStyle | None = None) -> Path:
        if len(scene_paths) != len(storyboard.scenes):
            raise MediaError("Every storyboard scene must have one generated file")
        output = Path(output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        work = output.parent / (output.stem + "_assembly")
        work.mkdir(exist_ok=True)
        shots = storyboard.edit_shots or [EditShot(
            source_scene_index=scene.index, source_start_seconds=0,
            source_end_seconds=scene.duration_seconds,
            caption_cues=[CaptionCue(text=scene.caption, start_seconds=0, end_seconds=scene.duration_seconds)]
            if scene.caption else [],
        ) for scene in storyboard.scenes]
        normalized, durations, source_info = [], [], {}
        elapsed, previous_frames = 0.0, 0
        for index, shot in enumerate(shots):
            source = scene_paths[shot.source_scene_index]
            if shot.source_scene_index not in source_info:
                source_info[shot.source_scene_index] = await self.inspect(source)
            info = source_info[shot.source_scene_index]
            if not info["has_audio"]:
                raise MediaError(f"Scene {shot.source_scene_index} has no audio track")
            available = min(info["video_duration_seconds"], info["audio_duration_seconds"])
            if not math.isfinite(available) or available + 0.001 < shot.source_end_seconds:
                raise MediaError(f"Scene {shot.source_scene_index} does not cover the requested audio/video range")
            duration = shot.output_duration_seconds
            # Cumulative quantization keeps the entire output within half a frame
            # of its plan, including timelines with many fractional short shots.
            elapsed += duration
            frames = round(elapsed * 24) - previous_frames
            previous_frames += frames
            trim = f"start={shot.source_start_seconds:.9f}:end={shot.source_end_seconds:.9f}"
            framing = "scale=806:1434,crop=720:1280," if shot.framing == "punch_in" else ""
            filters = [f"[0:v]trim={trim},setpts=(PTS-STARTPTS)/{shot.playback_rate:.9f},"
                       "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,"
                       f"{framing}setsar=1,fps=24:round=up,trim=end_frame={frames}[v0]"]
            overlays = []
            for cue_index, cue in enumerate(shot.caption_cues):
                overlay = work / f"caption-{index}-{cue_index}.png"
                _caption_image(cue.text, overlay, caption_style)
                overlays.extend(["-loop", "1", "-i", str(overlay)])
                filters.append(f"[v{cue_index}][{cue_index + 1}:v]overlay=0:0:shortest=1:"
                               f"enable='gte(t,{cue.start_seconds:.9f})*lt(t,{cue.end_seconds:.9f})'"
                               f"[v{cue_index + 1}]")
            filters.append(f"[v{len(shot.caption_cues)}]format=yuv420p[outv]")
            # Feed atempo the surrounding original audio before trimming. Applying
            # it to each short slice discards the DSP window at every cut and
            # shortens speech, accumulating synchronization drift across shots.
            audio_trim = (f"start={shot.source_start_seconds / shot.playback_rate:.9f}:"
                          f"end={shot.source_end_seconds / shot.playback_rate:.9f}")
            filters.append(f"[0:a]asetpts=PTS-STARTPTS,atempo={shot.playback_rate:.9f},"
                           f"atrim={audio_trim},asetpts=PTS-STARTPTS,"
                           "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,alimiter=limit=0.89:level=0,"
                           f"atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[outa]")
            destination = work / f"scene-{index}.mp4"
            await self._run(
                self.settings.ffmpeg, "-nostdin", "-y", "-v", "error",
                "-protocol_whitelist", "file,pipe", "-i", str(Path(source).resolve()),
                *overlays, "-filter_complex", ";".join(filters),
                "-map", "[outv]", "-map", "[outa]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads", "2",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart", str(destination),
            )
            normalized.append(destination)
            durations.append(duration)
        # Concatenate audio separately and trim AAC encoder padding from every
        # intermediate file. The AV concat filter otherwise inserts silent padding
        # to match video frame rounding, accumulating audible gaps over short cuts.
        inputs, filters = [], []
        for index, (path, duration) in enumerate(zip(normalized, durations, strict=True)):
            inputs.extend(["-i", str(path)])
            filters.append(f"[{index}:v]setpts=PTS-STARTPTS[v{index}]")
            filters.append(f"[{index}:a]atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[a{index}]")
        videos = "".join(f"[v{i}]" for i in range(len(normalized)))
        audios = "".join(f"[a{i}]" for i in range(len(normalized)))
        filters.extend([f"{videos}concat=n={len(normalized)}:v=1:a=0[outv]",
                        f"{audios}concat=n={len(normalized)}:v=0:a=1[outa]"])
        temporary = output.with_name(output.stem + ".assembling.mp4")
        await self._run(
            self.settings.ffmpeg, "-nostdin", "-y", "-v", "error",
            "-protocol_whitelist", "file,pipe", *inputs, "-filter_complex", ";".join(filters),
            "-map", "[outv]", "-map", "[outa]", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "21", "-threads", "2", "-r", "24", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", str(temporary),
        )
        temporary.replace(output)
        return output

    async def check(self, path: Path, expected_duration: float | None = None) -> dict:
        info = await self.inspect(path)
        reasons = []
        if (info["width"], info["height"]) != (720, 1280):
            reasons.append("Video must be 720 × 1280")
        if not 9.9 <= info["duration_seconds"] <= 20.2:
            reasons.append("Video duration must be 10–20 seconds")
        if expected_duration and abs(info["duration_seconds"] - expected_duration) > 0.25:
            reasons.append("Video duration differs from its storyboard")
        if info["has_audio"] and abs(info["audio_duration_seconds"] - info["video_duration_seconds"]) > 0.1:
            reasons.append("Audio and video durations differ by more than 100 ms")
        if info["video_codec"] != "h264" or info["pixel_format"] != "yuv420p":
            reasons.append("Video must use H.264 and yuv420p")
        if not info["has_audio"] or info["audio_codec"] != "aac":
            reasons.append("Video must include AAC audio")
        if info["has_audio"]:
            _, audio_log = await self._run(
                self.settings.ffmpeg, "-nostdin", "-v", "info", "-i", str(Path(path).resolve()),
                "-vn", "-af", "volumedetect", "-f", "null", "-", timeout=60,
            )
            for key in ("max_volume", "mean_volume"):
                match = re.search(rf"{key}:\s*(-?[\d.]+|-inf) dB", audio_log)
                info[key + "_db"] = float(match.group(1)) if match else None
            if info["max_volume_db"] is None:
                reasons.append("Audio peak could not be measured")
            elif info["max_volume_db"] >= -0.1:
                reasons.append("Audio has no clipping headroom")
            if info["mean_volume_db"] is None or info["mean_volume_db"] < -60:
                reasons.append("Audio is missing or effectively silent")
        return {"passed": not reasons, "reasons": reasons, **info}

    async def analyze_reference(self, path: Path, output_dir: Path) -> dict:
        """Coarse full coverage plus 6 FPS around hooks and cuts; not inference by itself."""
        info = await self.inspect(path)
        if not 0 < info["duration_seconds"] <= 180:
            raise MediaError("Reference videos must be between 0 and 180 seconds")
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        _, scene_log = await self._run(
            self.settings.ffmpeg, "-nostdin", "-v", "info", "-i", str(Path(path).resolve()),
            "-vf", "select='gt(scene,0.3)',showinfo", "-an", "-f", "null", "-", timeout=90,
        )
        cuts = sorted({float(value) for value in re.findall(r"pts_time:([\d.]+)", scene_log)})
        timestamps = {float(i) for i in range(math.ceil(info["duration_seconds"]))}
        for start in [0.0, *cuts[:20]]:
            timestamps.update(round(start + i / 6, 3) for i in range(12))
        timestamps = sorted(t for t in timestamps if t < info["duration_seconds"])
        # Hard resource bound; the returned evidence explicitly states which frames were sampled.
        timestamps = timestamps[:240]
        frames = []
        for i, at in enumerate(timestamps):
            destination = output_dir / f"frame-{i:04}.jpg"
            await self._run(
                self.settings.ffmpeg, "-nostdin", "-y", "-v", "error", "-ss", str(at),
                "-i", str(Path(path).resolve()), "-frames:v", "1", "-vf", "scale=360:-2",
                "-q:v", "4", str(destination), timeout=15,
            )
            frames.append({"timestamp_seconds": at, "path": str(destination)})
        audio = None
        if info["has_audio"]:
            audio = output_dir / "audio.wav"
            await self._run(
                self.settings.ffmpeg, "-nostdin", "-y", "-v", "error",
                "-i", str(Path(path).resolve()), "-vn", "-ac", "1", "-ar", "16000", str(audio),
            )
        result = {**info, "cuts_seconds": cuts, "frames": frames,
                  "audio_path": str(audio) if audio else None, "sampling": "1 FPS + 6 FPS hook/cuts"}
        (output_dir / "evidence.json").write_text(json.dumps(result, indent=2))
        return result
