"""Focused checks for cached/validated Voice preview audio.

    python -m unittest tests.test_voice_preview_backend
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import tts  # noqa: E402
import app as app_module  # noqa: E402

VALID_MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"audio-bytes"
VALID_WAV = (b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
             b"\x40\x1f\x00\x00\x80\x3e\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00")


class VoicePreviewBackendTests(unittest.TestCase):
    def test_byte_validation_rejects_empty_and_failed_edge_output(self):
        self.assertFalse(tts._is_valid_mp3(b""))
        self.assertFalse(tts._is_valid_mp3(b"<html>429 rate limited</html>"))
        self.assertTrue(tts._is_valid_mp3(VALID_MP3))
        self.assertTrue(tts._is_valid_wav(VALID_WAV))
        self.assertFalse(tts._is_valid_wav(b""))

    def test_empty_synthesis_is_reported_not_cached(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tts, "TTS_FOLDER", Path(td)), \
                 mock.patch.object(tts, "free_tts_available", return_value=True), \
                 mock.patch.object(tts, "_edge_synth_to_bytes", return_value=b""), \
                 mock.patch.object(tts, "_cache_to_r2", return_value=False):
                 result = tts.synthesize_free("preview text", voice="en-US-GuyNeural")
                 self.assertFalse(result.get("enabled"))
                 self.assertNotIn("url", result)
                 self.assertEqual(list(Path(td).iterdir()), [])

    def test_failed_rate_limited_bytes_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tts, "TTS_FOLDER", Path(td)), \
                 mock.patch.object(tts, "free_tts_available", return_value=True), \
                 mock.patch.object(tts, "_edge_synth_to_bytes",
                                   return_value=b"<html>Service unavailable</html>"), \
                 mock.patch.object(tts, "_cache_to_r2", return_value=False):
                result = tts.synthesize_free("preview text", voice="en-US-AriaNeural")
                self.assertFalse(result.get("enabled"))
                self.assertEqual(list(Path(td).iterdir()), [])

    def test_valid_synthesis_is_cached_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            with mock.patch.object(tts, "TTS_FOLDER", folder), \
                 mock.patch.object(tts, "free_tts_available", return_value=True), \
                 mock.patch.object(tts, "_edge_synth_to_bytes", return_value=VALID_MP3), \
                 mock.patch.object(tts, "_cache_to_r2", return_value=False):
                result = tts.synthesize_free("preview text", voice="en-US-JennyNeural")
                name = Path(result["url"]).name
                cached = folder / name
                self.assertTrue(cached.exists())
                self.assertEqual(cached.read_bytes(), VALID_MP3)
                # Atomic write: no .part temp file left behind.
                self.assertEqual([p.name for p in folder.iterdir() if ".part" in p.name], [])
            self.assertTrue(result.get("enabled"))
            self.assertEqual(result.get("engine"), "edge_tts_free")

    def test_tts_route_sets_cache_headers_and_supports_conditional_requests(self):
        client = app_module.app.test_client()
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "clip.mp3").write_bytes(VALID_MP3)
            with mock.patch.object(app_module, "_tts_folder", folder):
                resp = client.get("/tts/clip.mp3")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "audio/mpeg")
                self.assertEqual(resp.headers.get("Cache-Control"), "public, max-age=86400")
                self.assertEqual(resp.headers.get("Content-Length"), str(len(VALID_MP3)))
                etag = resp.headers.get("ETag")
                ranged = client.get("/tts/clip.mp3", headers={"Range": "bytes=0-3"})
                self.assertIn(ranged.status_code, (200, 206))
                if ranged.status_code == 206:
                    self.assertEqual(ranged.headers.get("Content-Range"),
                                     "bytes 0-3/%d" % len(VALID_MP3))
                ranged.close()
                resp.close()
                if etag:
                    cond = client.get("/tts/clip.mp3", headers={"If-None-Match": etag})
                    self.assertEqual(cond.status_code, 304)
                    cond.close()

    def test_prewarm_helper_covers_all_builtin_preview_voices(self):
        src = (ROOT / "scripts" / "prewarm_voice_previews.py").read_text(encoding="utf-8")
        for vid in ("guy", "aria", "jenny", "christopher",
                    "joe_piper", "kristin_piper", "ljspeech_piper"):
            self.assertIn('"' + vid + '"', src)
        self.assertIn("synthesize_persona", src)


if __name__ == "__main__":
    unittest.main()
