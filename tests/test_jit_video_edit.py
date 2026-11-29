"""Just-in-Time conversational video editing tests.

Covers the four guarantees of the upgraded AutoCut pipeline:

  1. every fetched/derived asset lives in a self-cleaning TemporaryDirectory;
  2. short reaction clips play in full, long clips trim to a 2-3s high-energy
     window, and cutaways anchor to dialogue pauses / beat drops (never mid-word);
  3. royalty-free music is conditional and ducks -20dB under detected speech;
  4. Nigerian/African comedy queries and semantic placement route cleanly.

All tests are pure unit tests: no ffmpeg, no network, no provider keys.
"""
from pathlib import Path
from unittest.mock import patch

from core import video_edit as video_edit_module
from core import video_editor as jit
from core import brain


WORDS = [
    {"word": "hello", "start": 0.0, "end": 0.4},
    {"word": "there", "start": 3.8, "end": 4.2},
    {"word": "friends", "start": 6.0, "end": 6.4},
    {"word": "today", "start": 8.2, "end": 8.7},
]


def test_temporary_edit_dir_removes_every_downloaded_file():
    with jit.temporary_edit_dir("vm_jit_test_") as work:
        room = Path(work)
        for name in ("reaction.mp4", "sticker.png", "music.mp3"):
            (room / name).write_bytes(b"asset")
        assert all((room / name).exists() for name in
                   ("reaction.mp4", "sticker.png", "music.mp3"))
    assert not room.exists()


def test_jit_overrides_are_clamped_and_safe():
    cfg = jit.normalize_jit_overrides({
        "per_beat": 99,
        "max_reactions": -4,
        "duck_db": -99,
        "music": "off",
        "semantic": "yes",
    })
    assert cfg["per_beat"] == 3
    assert cfg["max_reactions"] == 0
    assert cfg["duck_db"] == -40.0
    assert cfg["music"] is False
    assert cfg["semantic"] is True
    assert jit.normalize_jit_overrides(None)["duck_db"] == -20.0


def test_short_clips_play_in_full():
    window = jit.clip_trim_window(3.4)
    assert window["full"] is True
    assert window["trimmed"] is False
    assert window["start"] == 0.0
    assert window["end"] == 3.4


def test_long_clips_trim_to_best_two_to_three_second_window():
    energy = [(i * 0.25, 1.0 if 5.0 <= i * 0.25 <= 7.0 else 0.0)
              for i in range(49)]
    window = jit.clip_trim_window(12.0, energy, target=2.5)
    assert window["full"] is False
    assert window["trimmed"] is True
    assert 2.0 <= window["duration"] <= 3.0
    assert 4.5 <= window["start"] <= 5.5
    assert window["end"] <= 12.0


def test_dialogue_pauses_anchor_at_word_ends_and_never_overlap_speech():
    pauses = jit.dialogue_pauses(WORDS)
    assert pauses
    for pause in pauses:
        assert not jit.overlaps_speech(pause["start"], pause["end"], WORDS)
        assert pause["anchor"] in (0.0, 0.4, 4.2, 6.4, 8.7)
        assert pause["end"] - pause["start"] >= 0.8
    assert pauses[0]["anchor"] == 0.4


def test_beat_drops_are_anchored_to_safe_pauses():
    analysis = {"moments": [{"at": 3.9, "kind": "reaction", "energy": "high"}]}
    beats = jit.beat_drop_windows(analysis, WORDS, limit=3)
    assert beats
    beat = beats[0]
    assert beat["kind"] == "beat_drop"
    assert "reaction" in beat["reason"]
    assert not jit.overlaps_speech(beat["start"], beat["end"], WORDS)


def test_reaction_windows_never_cut_into_active_speech():
    beats = jit.reaction_windows(
        WORDS, {"moments": [{"at": 4.0, "kind": "peak", "energy": "high"}]},
        limit=4)
    assert beats
    for beat in beats:
        assert not jit.overlaps_speech(beat["start"], beat["end"], WORDS)
        assert beat["anchor"] in (0.0, 0.4, 4.2, 6.4, 8.7)


def test_nigerian_comedy_queries_route_cleanly():
    queries = jit.reaction_queries(
        "Make a Nigerian funny reaction reel", {"reason": "punchline"}, limit=3)
    assert queries[0] == "Nigerian funny reaction meme"
    assert "Ngege funny reaction" in queries
    assert "Nollywood shocked reaction" in queries
    universal = jit.reaction_queries("hype reel", limit=3)
    assert all("Nigerian" not in q and "Nollywood" not in q for q in universal)


def test_director_queries_keep_local_flavour_when_llm_fails_or_ignores_it():
    with patch("core.brain._call_llm_cluster", side_effect=RuntimeError("offline")):
        fallback = jit.director_reaction_queries(
            "Nollywood comedy reaction", {"reason": "shock"}, limit=3)
        assert "Nigerian funny reaction meme" in fallback

    with patch("core.brain._call_llm_cluster",
               return_value=('{"queries":["generic shocked face"]}', {})):
        guided = jit.director_reaction_queries(
            "African man laughing meme", {"reason": "joke lands"}, limit=3)
        assert any(word in " ".join(guided).lower()
                   for word in ("nigerian", "ngege", "nollywood", "african"))


def test_reaction_clips_download_only_into_the_temp_workspace():
    with jit.temporary_edit_dir("vm_jit_fetch_") as work:
        def fake_download(url, dest):
            Path(dest).write_bytes(b"reaction")
            return True

        with patch.object(jit, "reaction_provider_order", return_value=["tenor"]), \
                patch.object(jit, "_provider_clips",
                             return_value=[("https://example.test/clip.mp4", "tenor")]), \
                patch.object(jit, "_download_asset", side_effect=fake_download):
            clips = jit.fetch_reaction_clips(
                ["Nigerian funny reaction meme"], work, per_query=1, max_total=1)

        assert len(clips) == 1
        assert Path(clips[0]["path"]).parent == Path(work)
        assert clips[0]["query"] == "Nigerian funny reaction meme"
        assert clips[0]["provider"] == "tenor"
        assert Path(clips[0]["path"]).read_bytes() == b"reaction"
    assert not Path(work).exists()


def test_music_is_fetched_only_when_the_clip_needs_it():
    assert jit.needs_royalty_free_music("make it viral with hype music") is True
    assert jit.needs_royalty_free_music("make it viral") is False
    assert jit.needs_royalty_free_music(
        "add music", analysis={"has_music": True}) is False
    assert jit.needs_royalty_free_music(
        "add music", media_assets=[{"type": "audio", "name": "soundtrack.mp3"}]) is False
    assert jit.needs_royalty_free_music("add music", setting=False) is False
    # Funny audio clips are SFX, not background music: they do not block music.
    assert jit.needs_royalty_free_music(
        "funny edit with music", media_assets=[{"type": "audio", "name": "laugh.mp3"}]) is True


def test_music_ducks_twenty_db_only_during_speech():
    ducked = jit.music_duck_filter([{"start": 1.2, "end": 3.4}], -20.0)
    assert "volume=-20dB" in ducked
    assert "between(t,1.200,3.400)" in ducked
    assert "enable=" in ducked
    assert jit.music_duck_filter([], -20.0) == "volume=1.0"


def test_apply_music_wires_duck_filter_and_sidechain():
    commands = []

    def capture(cmd, _timeout):
        commands.append(cmd)
        return True, ""

    with patch("core.video_assembly.ffmpeg_exe", return_value="ffmpeg"), \
            patch.object(video_edit_module, "_run_cwd", side_effect=capture):
        ok, _ = video_edit_module.apply_music(
            "video.mp4", "music.mp3", "out.mp4", volume=0.3,
            duck=True, duck_windows=[{"start": 0.5, "end": 2.5}])

    assert ok is True
    chain = commands[0][commands[0].index("-filter_complex") + 1]
    assert "volume=-20dB" in chain
    assert "between(t,0.500,2.500)" in chain
    assert "sidechaincompress" in chain
    assert "alimiter" in chain


def test_royalty_free_music_downloads_into_temp_workspace_only():
    with jit.temporary_edit_dir("vm_jit_music_") as work:
        def fake_download(url, dest):
            Path(dest).write_bytes(b"music")
            return True

        with patch.object(jit, "music_provider_order", return_value=["pixabay_music"]), \
                patch.object(jit, "_provider_music",
                             return_value=[("https://example.test/track.mp3",
                                            "Upbeat Loop", "royalty-free")]), \
                patch.object(jit, "_download_asset", side_effect=fake_download):
            track = jit.fetch_royalty_free_music("hype music", work)

        assert track is not None
        assert track["title"] == "Upbeat Loop"
        assert Path(track["path"]).parent == Path(work)
        assert Path(track["path"]).read_bytes() == b"music"
    assert not Path(work).exists()


def test_stickers_are_small_and_face_caption_safe():
    lower = jit.semantic_sticker_geometry(1080, 1920, "lower-left")
    assert 0.20 <= lower["scale"] <= 0.26
    assert "main_h-overlay_h-268" in lower["y"]

    top = jit.semantic_sticker_geometry(
        1080, 1920, "top-left", face_box={"x": 100, "y": 80, "w": 200, "h": 180})
    assert top["x"] == "337"
    assert top["y"] == "297"
    assert jit.normalize_sticker_position(top["position"]) == "tl"


def test_reaction_filter_is_full_frame_aspect_safe_and_trimmed():
    filters = jit.reaction_frame_filter(
        1080, 1920, "1:v", "r1", trim_start=1.0, trim_end=3.5)
    chain = ";".join(filters)
    assert "trim=start=1.000:end=3.500" in chain
    assert "scale=1080:1920:force_original_aspect_ratio=increase" in chain
    assert "scale=1080:1920:force_original_aspect_ratio=decrease" in chain
    assert "gblur=sigma=18" in chain
    assert "[r1]" in chain


def test_autocut_directive_matches_chat_copy_without_generated_voiceover():
    directive = brain.video_edit_autocut_directive()
    for phrase in ("dead-air", "speed ramps", "zoom-punches", "word-by-word",
                   "stingers", "dialogue pauses", "never generate"):
        assert phrase in directive
    clarification = brain.video_edit_clarification_message("make this viral")
    assert "AutoCut" in clarification
    assert "I won't add an AI voiceover unless you explicitly ask for one." in clarification
