"""Timeline validation keeps source generation separate from the finished edit."""
import json

import pytest
from pydantic import ValidationError

from video_factory.contracts import CaptionCue, EditShot, Storyboard


def shot(index=0, start=0, end=5, rate=1, **kwargs):
    return {"source_scene_index": index, "source_start_seconds": start,
            "source_end_seconds": end, "playback_rate": rate, **kwargs}


def storyboard_data(durations=(5, 5, 5), edits=None):
    data = {
        "brief": {"title": "La heladera renunció", "premise": "Un electrodoméstico se va",
                  "tone": "broad", "family": "absurd_daily", "hook": "Sale con una valija",
                  "punchline": "Ahora consume cero", "hypothesis": "El remate literal se entiende",
                  "original_characters": ["Nora", "Milo"]},
        "character_prompt": "Dos personajes adultos originales",
        "scenes": [{"index": index, "duration_seconds": duration,
                    "visual_prompt": f"Escena original {index}", "audio_prompt": "Audio original",
                    "caption": f"Frase {index}"} for index, duration in enumerate(durations)],
        "caption": "Humor original generado con IA",
    }
    if edits is not None:
        data["edit_shots"] = edits
    return data


def test_legacy_storyboard_json_still_uses_full_source_timeline():
    payload = storyboard_data()
    assert "edit_shots" not in payload
    board = Storyboard.model_validate_json(json.dumps(payload))
    assert board.edit_shots == []
    assert board.output_duration_seconds == 15
    assert [scene.caption for scene in board.scenes] == [scene["caption"] for scene in payload["scenes"]]
    assert Storyboard.model_validate_json(board.model_dump_json()) == board


@pytest.mark.parametrize("durations", [(3, 3), (15, 15)])
def test_empty_edit_list_preserves_legacy_duration_limits(durations):
    for edits in (None, []):
        with pytest.raises(ValidationError):
            Storyboard.model_validate(storyboard_data(durations, edits))


def test_edit_duration_does_not_replace_generated_source_duration():
    # All 75 source seconds still need generation/budgeting; only 10 are exported.
    board = Storyboard.model_validate(storyboard_data(
        (15, 15, 15, 15, 15), [shot(index, 3, 5) for index in range(5)],
    ))
    assert sum(scene.duration_seconds for scene in board.scenes) == 75
    assert board.output_duration_seconds == 10
    assert len(board.scenes) == 5


def test_nonoverlapping_source_ranges_can_be_reordered_without_changing_edit_order():
    edits = [shot(0, 6, 9, framing="punch_in"), shot(1, 0, 4), shot(0, 0, 3)]
    board = Storyboard.model_validate(storyboard_data((12, 12), edits))
    assert board.output_duration_seconds == 10
    assert [(item.source_scene_index, item.source_start_seconds) for item in board.edit_shots] == [
        (0, 6), (1, 0), (0, 0),
    ]
    assert [item.framing for item in board.edit_shots] == ["punch_in", "full", "full"]


def test_adjacent_cuts_and_speed_changes_use_edited_duration():
    board = Storyboard.model_validate(storyboard_data(
        (15,), [shot(0, 0, 7.5, rate=1.25), shot(0, 7.5, 15, rate=1.25)],
    ))
    assert [item.output_duration_seconds for item in board.edit_shots] == [6, 6]
    assert board.output_duration_seconds == 12


@pytest.mark.parametrize("edits", [
    [shot(0, 5, 10), shot(1, 0, 5), shot(0, 4, 6)],
    [shot(0, 0, 5), shot(1, 0, 5), shot(0, 0, 5)],
    [shot(0, 0, 10), shot(0, 2, 3)],
])
def test_overlapping_or_replayed_source_ranges_are_rejected_even_out_of_order(edits):
    with pytest.raises(ValidationError):
        Storyboard.model_validate(storyboard_data((10, 10), edits))


@pytest.mark.parametrize("edits", [
    [shot(2, 0, 5), shot(0, 0, 5)],  # Source index does not exist.
    [shot(0, 0, 5.01), shot(1, 0, 5)],  # A cut extends beyond its source.
])
def test_cuts_must_reference_available_media_and_stay_inside_it(edits):
    with pytest.raises(ValidationError):
        Storyboard.model_validate(storyboard_data((5, 5), edits))


@pytest.mark.parametrize("edits", [
    [shot(0, 0, 9.99)],
    [shot(0, 0, 10.01), shot(1, 0, 10.01)],
])
def test_valid_source_cuts_still_must_make_a_ten_to_twenty_second_export(edits):
    with pytest.raises(ValidationError):
        Storyboard.model_validate(storyboard_data((15, 15), edits))


def test_maximum_edit_count_is_bounded_without_limiting_the_source_count():
    board = Storyboard.model_validate(storyboard_data(
        (15,), [shot(0, index / 2, (index + 1) / 2) for index in range(24)],
    ))
    assert len(board.edit_shots) == 24 and board.output_duration_seconds == 12
    with pytest.raises(ValidationError):
        Storyboard.model_validate(storyboard_data(
            (15,), [shot(0, index / 2, (index + 1) / 2) for index in range(25)],
        ))


@pytest.mark.parametrize("field", ["source_start_seconds", "source_end_seconds", "playback_rate"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_edit_time_and_speed_cannot_contain_nonfinite_values(field, value):
    with pytest.raises(ValidationError):
        EditShot.model_validate({**shot(), field: value})


@pytest.mark.parametrize("invalid", [
    {"source_scene_index": -1}, {"source_start_seconds": -0.1},
    {"source_end_seconds": 0},
    {"source_start_seconds": 4, "source_end_seconds": 3},
    {"playback_rate": 0.99}, {"playback_rate": 1.351},
    {"source_end_seconds": 0.499, "playback_rate": 1.25},
    {"framing": "arbitrary_filter"},
])
def test_edit_bounds_reject_invalid_ranges_speed_and_subminimum_shots(invalid):
    with pytest.raises(ValidationError):
        EditShot.model_validate({**shot(), **invalid})


def test_minimum_shot_duration_is_measured_after_playback_speed():
    value = EditShot.model_validate(shot(end=0.5, rate=1.25))
    assert value.output_duration_seconds == pytest.approx(0.4)
    assert EditShot.model_validate(shot(end=1.35, rate=1.35)).output_duration_seconds == 1


@pytest.mark.parametrize("field", ["start_seconds", "end_seconds"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_caption_cues_require_finite_times(field, value):
    with pytest.raises(ValidationError):
        CaptionCue.model_validate({"text": "Texto", "start_seconds": 0,
                                   "end_seconds": 1, field: value})


@pytest.mark.parametrize("invalid", [
    {"start_seconds": -0.1}, {"end_seconds": 0},
    {"start_seconds": 1.1, "end_seconds": 1}, {"text": "x" * 221},
])
def test_caption_cues_have_positive_ordered_intervals_and_bounded_text(invalid):
    with pytest.raises(ValidationError):
        CaptionCue.model_validate({"text": "Texto", "start_seconds": 0,
                                   "end_seconds": 1, **invalid})


def test_caption_times_are_relative_to_the_edited_shot_and_can_touch_boundaries():
    value = EditShot.model_validate(shot(start=2, end=7, rate=1.25, caption_cues=[
        {"text": "A", "start_seconds": 0, "end_seconds": 2},
        {"text": "B", "start_seconds": 2, "end_seconds": 4},
    ]))
    assert value.output_duration_seconds == 4
    assert value.caption_cues[0].start_seconds == 0
    assert value.caption_cues[-1].end_seconds == value.output_duration_seconds


@pytest.mark.parametrize("cues", [
    [{"text": "Muy tarde", "start_seconds": 3.9, "end_seconds": 4.01}],
    [{"text": "A", "start_seconds": 0, "end_seconds": 2},
     {"text": "B", "start_seconds": 1.9, "end_seconds": 3}],
    [{"text": "B", "start_seconds": 2, "end_seconds": 4},
     {"text": "A", "start_seconds": 0, "end_seconds": 2.1}],
])
def test_captions_cannot_overrun_or_overlap_after_speed_changes(cues):
    with pytest.raises(ValidationError):
        EditShot.model_validate(shot(start=2, end=7, rate=1.25, caption_cues=cues))


def test_caption_count_is_bounded_independently_of_shot_length():
    cues = [{"text": str(index), "start_seconds": index / 2,
             "end_seconds": (index + 1) / 2} for index in range(7)]
    assert len(EditShot.model_validate(shot(caption_cues=cues[:6])).caption_cues) == 6
    with pytest.raises(ValidationError):
        EditShot.model_validate(shot(caption_cues=cues))


@pytest.mark.parametrize("indexes", [[1, 2], [0, 2], [0, 0]])
def test_editing_does_not_relax_contiguous_source_scene_indexes(indexes):
    payload = storyboard_data((10, 10), [shot(0), shot(1)])
    for scene, index in zip(payload["scenes"], indexes, strict=True):
        scene["index"] = index
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


@pytest.mark.parametrize("durations,edits", [
    ((2, 10), [shot(1, 0, 10)]),
    ((16,), [shot(0, 0, 10)]),
    ((5.5, 10), [shot(1, 0, 10)]),
    ((3, 3, 3, 3, 3, 3), [shot(index, 0, 3) for index in range(4)]),
])
def test_editing_does_not_relax_source_generation_limits(durations, edits):
    with pytest.raises(ValidationError):
        Storyboard.model_validate(storyboard_data(durations, edits))
