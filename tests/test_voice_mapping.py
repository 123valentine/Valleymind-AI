"""Guard the v58a free-voice mapping across server, page and Settings UI.

The old version of this file asserted a hard-coded literal that was not read
from the app, so it could never catch a stale mapping. These checks read the
actual source files and the live core.tts tables instead.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import tts  # noqa: E402


class VoiceMappingTest(unittest.TestCase):
    def test_server_free_fallback_map_matches_persona_defaults(self):
        self.assertEqual(tts.FREE_VOICE_MAP["marcus"], "en-US-GuyNeural")
        self.assertEqual(tts.FREE_VOICE_MAP["angelina"], "en-US-AriaNeural")
        self.assertEqual(tts.FREE_VOICE_MAP["elena"], "en-US-JennyNeural")
        self.assertEqual(tts.FREE_VOICE_MAP["companion"], "en-US-JennyNeural")
        self.assertEqual(tts.PERSONA_VOICES["marcus"], "joe_piper")
        self.assertEqual(tts.PERSONA_VOICES["angelina"], "kristin_piper")
        self.assertEqual(tts.PERSONA_VOICES["elena"], "ljspeech_piper")

    def test_index_exact_id_profile_mapping_matches_server(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8", errors="replace")
        self.assertIn(
            'var map = { guy: "marcus", aria: "angelina", '
            'jenny: "elena", christopher: "companion" };',
            html,
            "index.html _savedVoiceProfile must map aria->angelina, jenny->elena",
        )

    def test_settings_catalogue_has_three_piper_and_four_edge_voices(self):
        js = (ROOT / "static" / "settings.js").read_text(encoding="utf-8", errors="replace")
        block = js.split("var VM_PERSONA_VOICES = {", 1)[1].split("};", 1)[0]
        for voice_id in (
            "guy", "aria", "jenny", "christopher",
            "joe_piper", "kristin_piper", "ljspeech_piper",
        ):
            self.assertIn(f'id: "{voice_id}"', block)
        self.assertEqual(len(re.findall(r'\bpiper:\s*"en_US-', block)), 3)

    def test_settings_persona_defaults_are_free(self):
        js = (ROOT / "static" / "settings.js").read_text(encoding="utf-8", errors="replace")
        for persona, voice_id in (
            ("marcus", "joe_piper"),
            ("angelina", "kristin_piper"),
            ("elena", "ljspeech_piper"),
            ("companion", "jenny"),
        ):
            self.assertIn(
                f'key: "{persona}", label: ', js
            )
            self.assertIn(f'defaultVoice: "{voice_id}"', js)


if __name__ == "__main__":
    unittest.main()
