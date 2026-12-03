import unittest

import voice_lab


class VoiceLabGraphTest(unittest.TestCase):
    def test_design_speech_queues_an_audio_asset_without_a_reference(self):
        graph = voice_lab.graph(
            {"mode": "design", "text": "Hello there.", "instruct": "male, low pitch"},
            "h3take_projects/demo/assets/voice_demo", seed=7,
        )
        inputs = graph["2"]["inputs"]
        self.assertEqual(inputs["text"], "Hello there.")
        self.assertEqual(inputs["instruct"], "male, low pitch")
        self.assertEqual(inputs["seed"], 7)
        self.assertNotIn("ref_audio", inputs)
        self.assertEqual(graph["4"], {
            "class_type": "SaveAudio",
            "inputs": {"audio": ["2", 0], "filename_prefix": "h3take_projects/demo/assets/voice_demo"},
        })

    def test_clone_uses_supplied_reference_and_transcript(self):
        request = {"mode": "clone", "text": "Tạm biệt.", "transcript": "Xin chào!"}
        graph = voice_lab.graph(request, "voice_demo", seed=12, reference="demo/voice.wav")
        self.assertEqual(graph["3"]["inputs"]["file"], "demo/voice.wav")
        self.assertEqual(graph["2"]["inputs"]["ref_text"], "Xin chào!")
        self.assertEqual(graph["2"]["inputs"]["ref_audio"], ["3", 0])
        for changes in ({"transcript": " "}, {"text": " "}, {"mode": "other"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                voice_lab.graph(dict(request, **changes), "voice_demo", seed=12, reference="demo/voice.wav")
        with self.assertRaises(ValueError):
            voice_lab.graph(request, "voice_demo", seed=12)
