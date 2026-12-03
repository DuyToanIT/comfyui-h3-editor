import unittest

import project as store


class LyricCutTest(unittest.TestCase):
    def test_lrc_repeated_tags_and_offset_align_with_trimmed_sound(self):
        project = store.new_project("Song")
        sound = store.add_sound(project, {"file": "song.wav"}, 12, {"start": 48, "offset": 2, "frames": 120})
        project["clips"] = [{"id": "clip", "takes": [{"id": "take", "frames": 212}]}]
        project["timeline"] = [{"id": "shot", "clip": "clip", "start": 0, "in": 12, "out": 212,
                                "fade_in": 4, "fade_out": 6, "gain_points": [{"frame": 42, "gain": 0.5}]}]
        result = store.apply_op(project, {
            "op": "cut_to_lyrics", "sound": sound["id"],
            "lrc": "\ufeff[ti:Song]\n[00:03.00][00:05.000]Echo\n[00:09.50]Outside the trim\n[offset:+500]",
        }, {})
        self.assertEqual([cut["frame"] for cut in result["cuts"]], [60, 108])
        self.assertEqual(result["skipped"], 0)
        picture = store.ordered(project)
        self.assertEqual([(item["start"], item["in"], item["out"]) for item in picture],
                         [(0, 12, 72), (60, 72, 120), (108, 120, 212)])
        self.assertEqual([(item.get("fade_in"), item.get("fade_out")) for item in picture],
                         [(4, None), (None, None), (None, 6)])
        self.assertEqual([item["gain_points"] for item in picture], [[{"frame": 42, "gain": 0.5}]] * 3)
        self.assertEqual(project["sounds"], [sound])

    def test_cues_inside_picture_transitions_and_fades_are_left_in_place(self):
        project = store.new_project("Song")
        sound = store.add_sound(project, {"file": "song.wav"}, 10)
        project["clips"] = [{"id": clip, "takes": [{"id": "take", "frames": 120}]} for clip in ("clip-a", "clip-b")]
        project["timeline"] = [
            {"id": "left", "clip": "clip-a", "start": 0, "in": 0, "out": 60, "fade_in": 20},
            {"id": "right", "clip": "clip-b", "start": 48, "in": 0, "out": 100,
             "transition": {"kind": "fade", "frames": 12}},
        ]
        result = store.split_at_lyrics(project, sound["id"], "[00:00.50]Intro\n[00:02.25]Overlap\n[00:03.00]Verse")
        self.assertEqual(result["skipped"], 2)
        self.assertEqual([cut["frame"] for cut in result["cuts"]], [72])
        self.assertEqual(store.scene_end(project), 148)
        self.assertNotIn("transition", store.ordered(project)[-1])
