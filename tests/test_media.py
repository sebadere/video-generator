import shutil
import wave
from array import array

import pytest
from PIL import Image
from pydantic import ValidationError

from video_factory.config import Settings
from video_factory.contracts import (
    CaptionCue,
    CaptionStyle,
    CreativeBrief,
    EditShot,
    Scene,
    Storyboard,
)
from video_factory.media import MediaError, MediaRenderer, _caption_image


def test_caption_is_literal_text_and_bounds_checked(tmp_path):
    # Braces, colons, percent signs and quotes must not become filter expressions.
    path = tmp_path / "caption.png"
    _caption_image("¿100% seguro? 'Sí': {original}.", path)
    assert path.exists()
    with pytest.raises(MediaError, match="220"):
        _caption_image("a" * 221, tmp_path / "too-long.png")


def test_mono_caption_is_uppercase_outlined_centered_and_has_no_plate(tmp_path):
    style = CaptionStyle(font_family="mono_bold", font_size=46, stroke_width=3,
                         background="none", uppercase=True, max_lines=2, bottom_y=1000)
    path = tmp_path / "caption.png"
    _caption_image("¡Qué lunes!", path, style)
    expected_path = tmp_path / "uppercase.png"
    _caption_image("¡QUÉ LUNES!", expected_path, style.model_copy(update={"uppercase": False}))
    with Image.open(path) as actual, Image.open(expected_path) as expected:
        assert actual.tobytes() == expected.tobytes()
        left, top, right, bottom = actual.getchannel("A").getbbox()
        assert 40 <= left < right <= 680 and 800 <= top < bottom <= 1040
        assert abs((left + right) / 2 - 360) <= 3
        assert actual.getpixel((45, 1005))[3] == 0
        colors = {color for _, color in actual.getcolors(maxcolors=720 * 1280)}
        assert (255, 255, 255, 255) in colors and (0, 0, 0, 255) in colors
    with pytest.raises(MediaError, match="2 lines"):
        _caption_image("palabra " * 20, tmp_path / "overflow.png", style)


def test_caption_defaults_preserve_plate_and_reject_unbounded_font_inputs(tmp_path):
    default_path, legacy_path = tmp_path / "default.png", tmp_path / "legacy.png"
    _caption_image("Texto original", legacy_path)
    _caption_image("Texto original", default_path, CaptionStyle())
    assert default_path.read_bytes() == legacy_path.read_bytes()
    with Image.open(default_path) as image:
        assert image.getpixel((45, 980)) == (12, 17, 30, 225)
    for invalid in ({"font_family": "/tmp/untrusted.ttf"}, {"font_size": 100},
                    {"stroke_width": 20}, {"max_lines": 8}, {"bottom_y": 1200}):
        with pytest.raises(ValidationError):
            CaptionStyle.model_validate(invalid)


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
@pytest.mark.parametrize("caption_style", [None, CaptionStyle(font_family="mono_bold", font_size=46,
    stroke_width=3, background="none", uppercase=True, max_lines=2, bottom_y=1000)])
async def test_real_demo_render_assembly_and_quality(tmp_path, caption_style):
    renderer = MediaRenderer(Settings(_env_file=None, mode="demo", data_dir=tmp_path))
    scene = Scene(index=0, duration_seconds=10, visual_prompt="A purple pear learning to dance",
                  audio_prompt="Original plucky melody", caption="Cuando el lunes aprende a bailar")
    brief = CreativeBrief(title="Lunes bailarín", premise="La pera baila", tone="broad",
                          family="absurd_daily", hook="Una pera", punchline="Ahora baila",
                          hypothesis="Visual motion", original_characters=["Pera violeta"])
    storyboard = Storyboard(brief=brief, character_prompt="Pear", scenes=[scene], caption="Original")
    source = await renderer.demo_scene(scene, tmp_path / "source.mp4")
    master = await renderer.assemble(storyboard, [source], tmp_path / "master.mp4", caption_style=caption_style)
    result = await renderer.check(master, expected_duration=10)
    assert result["passed"], result["reasons"]
    assert result["has_audio"] and result["width"] == 720 and result["height"] == 1280
    assert 9.9 <= result["duration_seconds"] <= 10.2


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
async def test_fast_edit_reorders_sources_preserves_pitch_and_times_captions(tmp_path):
    renderer = MediaRenderer(Settings(_env_file=None, mode="demo", data_dir=tmp_path))
    scenes, sources = [], []
    for index, (color, frequency) in enumerate([("red", 440), ("blue", 660), ("green", 880)]):
        scene = Scene(index=index, duration_seconds=5, visual_prompt=color, audio_prompt="tone")
        path = tmp_path / f"source-{index}.mp4"
        await renderer._run(
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
            f"color=c={color}:s=720x1280:r=24:d=5,drawbox=x=300:y=500:w=120:h=120:color=white:t=fill",
            "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=5",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-t", "5", str(path),
        )
        scenes.append(scene)
        sources.append(path)
    shots = []
    for scene_index, ranges in [(1, [(.35, 2.7), (2.7, 5)]),
                                (0, [(.35, 2.7), (2.7, 5)]),
                                (2, [(.35, 2.65), (2.65, 4)])]:
        for position, (start, end) in enumerate(ranges):
            shots.append(EditShot(source_scene_index=scene_index, source_start_seconds=start,
                source_end_seconds=end, playback_rate=1.25, framing="full" if position == 0 else "punch_in"))
    shots[0].caption_cues = [CaptionCue(text="¿100%? 'Sí': {literal}", start_seconds=.3, end_seconds=.8)]
    board = Storyboard(brief=CreativeBrief(title="Cortes", premise="Original", tone="broad",
        family="absurd_daily", hook="Colores", punchline="Cambio", hypothesis="Ritmo",
        original_characters=["Cubo"]), character_prompt="Cubo", scenes=scenes, caption="Original", edit_shots=shots)
    master = await renderer.assemble(board, sources, tmp_path / "edited.mp4")
    checked = await renderer.check(master, expected_duration=board.output_duration_seconds)
    assert checked["passed"], checked
    assert board.output_duration_seconds == pytest.approx(10.36)
    assert checked["video_duration_seconds"] == pytest.approx(10.36, abs=1/24)
    assert checked["audio_duration_seconds"] == pytest.approx(10.36, abs=.08)
    for name, timestamp in [("before", .1), ("caption", .5), ("after", 1.1), ("punch", 2.2), ("red", 4.1)]:
        await renderer._run("ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(timestamp),
                            "-i", str(master), "-frames:v", "1", str(tmp_path / f"{name}.png"))
    with Image.open(tmp_path / "before.png") as before, Image.open(tmp_path / "caption.png") as caption, \
            Image.open(tmp_path / "after.png") as after, Image.open(tmp_path / "punch.png") as punch, \
            Image.open(tmp_path / "red.png") as red:
        assert before.getpixel((50, 50))[2] > 200  # Source 1 is first, not source 0.
        assert red.getpixel((50, 50))[0] > 200
        assert before.getpixel((298, 550))[2] > 200
        assert min(punch.getpixel((298, 550))[:3]) > 230  # Moderate central punch-in.
        crop = (40, 850, 680, 1040)
        def white_pixels(frame):
            return sum(min(pixel[:3]) > 200 for pixel in frame.crop(crop).get_flattened_data())
        assert white_pixels(before) == white_pixels(after) == 0
        assert white_pixels(caption) > 100
    wav = tmp_path / "pitch.wav"
    await renderer._run("ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(master),
                        "-ss", "0.3", "-t", "1", "-vn", "-ac", "1", "-ar", "8000", str(wav))
    with wave.open(str(wav)) as audio:
        samples = array("h", audio.readframes(audio.getnframes()))
    positive_crossings = sum(a <= 0 < b for a, b in zip(samples, samples[1:]))
    assert 650 <= positive_crossings <= 670  # 660 Hz survives the 1.25x speed change.


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
async def test_twenty_four_fractional_shots_do_not_accumulate_drift_or_silence(tmp_path):
    renderer = MediaRenderer(Settings(_env_file=None, mode="demo", data_dir=tmp_path))
    scene = Scene(index=0, duration_seconds=15, visual_prompt="Original geometric character", audio_prompt="Tone")
    source = await renderer.demo_scene(scene, tmp_path / "source.mp4")
    shots = [EditShot(source_scene_index=0, source_start_seconds=index * .5375,
        source_end_seconds=(index + 1) * .5375, playback_rate=1.25) for index in range(24)]
    board = Storyboard(brief=CreativeBrief(title="Ritmo", premise="Cambios", tone="broad",
        family="absurd_daily", hook="Movimiento", punchline="Cambio", hypothesis="Cortes",
        original_characters=["Geometría"]), character_prompt="Geometría", scenes=[scene], caption="Original",
        edit_shots=shots)
    master = await renderer.assemble(board, [source], tmp_path / "cuts.mp4")
    result = await renderer.check(master, expected_duration=10.32)
    assert result["passed"], result
    assert result["video_duration_seconds"] == pytest.approx(10.32, abs=1/24)
    assert result["audio_duration_seconds"] == pytest.approx(10.32, abs=.03)
    _, log = await renderer._run("ffmpeg", "-nostdin", "-v", "info", "-i", str(master), "-vn",
                                 "-af", "silencedetect=noise=-50dB:d=0.025", "-f", "null", "-")
    assert "silence_start:" not in log
