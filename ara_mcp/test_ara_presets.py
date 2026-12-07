"""Offline tests for ara_presets.py (photo controls) + the bridge command hook. No network, no rendering.
Run: python -m unittest test_ara_presets -v"""
import json, os, random, re, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ARA_DB", os.path.join(tempfile.mkdtemp(prefix="ara-test-"), "t.db"))
import ara_presets as A

MINOR = re.compile(r"\b(child|kid|girl(?!friend)|teen\w*|schoolgirl|underage|little|young)\b", re.I)


class Library(unittest.TestCase):
    def test_loads_and_is_consistent(self):
        lib = A.library()
        self.assertGreaterEqual(len(lib["poses"]), 35)
        self.assertGreaterEqual(len(lib["outfits"]), 18)
        for k, p in lib["poses"].items():
            self.assertIn(p["group"], lib["groups"], k)
            self.assertIn(p["view"], ("front", "rear", "side"), k)
            self.assertTrue(set(p["acts"]) <= set(lib["acts"]), k)
            self.assertTrue(set(p["reveals"]) <= {"vulva", "anus"}, k)
        for c in lib["combos"]:
            self.assertTrue(set(c["needs"]) <= set(lib["acts"]))
            self.assertEqual(set(c["text"]), {"front", "rear", "side"})
        for k in lib["controls"]:
            self.assertIn(k, lib["poses"])
        for k, o in lib["outfits"].items():
            self.assertTrue(o["desc"] and o["open"], k)
            if not o.get("nude"):
                self.assertNotRegex(o["open"], r"\b(thong|panties)\b", k)   # the model draws what you name

    def test_help_and_lists(self):
        for w in ("help", "list:poses", "list:outfits", "list:acts", "list:toys", "list:all"):
            t = A.help_text(w)
            self.assertTrue(0 < len(t) < 4096, w)
        self.assertIn("all_fours_rear", A.help_text("list:poses"))


class Parsing(unittest.TestCase):
    def test_natural_language(self):
        s = A.parse("send me a pic on all fours in red lace lingerie with a dildo and a plug")
        self.assertEqual((s["group"], s["outfit"], s["color"]), ("all_fours", "lace_set", "red"))
        self.assertEqual(sorted(s["acts"]), ["dildo", "plug"])
        s = A.parse("bent over the desk with a pink dildo in your ass")
        self.assertEqual((s["pose"], s["acts"], s["toy_color"]), ("bent_over_desk", ["dildo_anal"], {"dildo": "pink"}))
        s = A.parse("squatting riding a glass dildo")
        self.assertEqual((s["group"], s["acts"], s["toy_color"]), ("squatting", ["ride"], {"dildo": "glass"}))
        self.assertEqual(A.parse("fox tail plug")["toy_color"], {"plug": "tail"})

    def test_slash_command(self):
        s = A.parse("/photo pose=lying legs spread outfit=black lace act=dildo,plug setting=bed light=lamp cam=low frame=full seed=7")
        self.assertEqual((s["pose"], s["outfit"], s["color"], s["setting"], s["light"], s["camera"], s["frame"], s["seed"]),
                         ("lie_back_spread", "lace_set", "black", "bed", "lamp", "low", "full", 7))
        self.assertEqual(sorted(s["acts"]), ["dildo", "plug"])
        s = A.parse("/photo act=foo pose=zzz")
        self.assertEqual(len(s["warnings"]), 2)
        self.assertEqual(A.parse("/photo help")["help"], "help")
        self.assertEqual(A.parse("/photo list poses")["help"], "list:poses")
        self.assertEqual(A.parse("/photohelp")["help"], "help")
        self.assertTrue(A.parse("/photo@AraBot pose=squat")["command"])

    def test_legacy_requests_fall_through(self):
        for t in ("send me a sneaky pic", "send a selfie", "show me a pic in the shower", "how was your day", "",
                  "send me a topless selfie", "pic from behind", "send me a pic with the flash", None):
            self.assertIsNone(A.plan(t), t)


class Plans(unittest.TestCase):
    def _check(self, p, label):
        pr, neg = p["prompt"], p["negative"]
        self.assertRegex(pr, r"adult woman in her mid-20s", label)
        self.assertNotRegex(pr, MINOR, label)
        self.assertRegex(pr, r"medium natural breasts", label)                 # figure/breasts never dropped
        for t in ("extra fingers", "bad anatomy", "malformed hands", "deformed genitals"):
            self.assertIn(t, neg, label)
        if p["picks"]["acts"] and set(p["picks"]["acts"]) - {"finger", "finger_clit", "finger_anal"}:
            self.assertIn("malformed toy", neg, label)
        rv = p["picks"]["reveals"]
        if "vulva" in rv:                       # anything that can reveal the vulva shows it explicitly
            self.assertRegex(pr, r"pussy fully visible, detailed labia", label)
            self.assertTrue(p["explicit"], label)
        if "anus" in rv:
            self.assertIn("puckered anus", pr, label)
        if p["explicit"]:
            self.assertNotRegex(pr, r"\b(thong|panties)\b(?! pulled)", label) if p["picks"]["outfit"] != "nude" else None
        self.assertLessEqual(p["width"] * p["height"], 768 * 576, label)    # VRAM budget on the 6 GB card
        self.assertLessEqual(len(pr), 2600, label)

    def test_random_plans_hold_invariants(self):
        rng = random.Random(1234)
        reqs = ["/photo", "/photo act=dildo", "/photo act=plug", "/photo act=finger", "/photo act=dildo,plug", "/photo act=ride",
                "/photo outfit=lace", "/photo outfit=garter act=finger_clit", "/photo frame=closeup act=plug", "/photo frame=detail",
                "send nudes", "pic of your ass", "show me your pussy", "/photo mirror", "/photo pose=all fours act=wand,plug",
                "/photo outfit=babydoll", "/photo expose=off outfit=corset", "/photo act=finger,finger_anal"]
        n = 0
        for _ in range(25):
            for r in reqs:
                p = A.plan(r, random.Random(rng.randint(1, 10**9)))
                self._check(p, r)
                n += 1
        self.assertGreater(n, 400)

    def test_every_pose_with_every_allowed_act(self):
        lib = A.library()
        for pid, pose in lib["poses"].items():
            for act in [None] + pose["acts"]:
                r = f"/photo pose={pid}" + (f" act={act}" if act else "")
                p = A.plan(r, random.Random(7))
                self.assertEqual(p["picks"]["pose"], pid, r)
                if act:
                    self.assertTrue(p["explicit"], r)
                self._check(p, r)

    def test_seed_determinism_and_description(self):
        a, b = A.plan("/photo act=dildo seed=99"), A.plan("/photo act=dildo seed=99")
        self.assertEqual(a["prompt"], b["prompt"])
        self.assertEqual(a["seed"], 99)
        self.assertTrue(a["description"])

    def test_closeup_drops_face_clauses(self):
        p = A.plan("/photo pose=standing_lookback frame=closeup")
        self.assertFalse(p["face"])
        self.assertNotRegex(p["composition"].split("no face in frame")[-1], r"looking back")
        self.assertIn("face", p["negative"])

    def test_exposed_off_keeps_lingerie_on(self):
        p = A.plan("/photo pose=standing_front outfit=lace expose=off")
        self.assertFalse(p["explicit"])
        self.assertNotIn("bare from the waist down", p["prompt"])

    def test_combo_and_dropped_act_noted(self):
        p = A.plan("/photo pose=all_fours_rear act=dildo,plug")
        self.assertRegex(p["prompt"], r"both toys clearly visible")
        p = A.plan("/photo pose=all_fours_rear act=finger,wand")
        self.assertTrue(p["warnings"])

    def test_control_default_on_and_switchable(self):
        self.assertIsNone(A.plan("/photo pose=sit_floor_open act=dildo ctl=off")["control"])
        p = A.plan("/photo pose=sit_floor_open act=dildo ctl=on")
        self.assertEqual(p["control"]["map"], "explicit_seated_spread_front")
        self.assertEqual((p["width"], p["height"]), (512, 768))


class BridgeHook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import ara_bridge as B
        except Exception as e:  # noqa: BLE001
            raise unittest.SkipTest(f"bridge not importable here: {e}")
        cls.B = B

    def test_help_is_answered_directly(self):
        B = self.B
        with mock.patch.object(B, "_owner_notice") as n:
            text, forced, plan = B._photo_controls("/photo help", "text")
        self.assertEqual((text, forced, plan), (None, False, None))
        self.assertIn("Photo controls", n.call_args[0][0])

    def test_command_becomes_reply_text_and_plan(self):
        B = self.B
        with mock.patch.object(B, "_owner_notice") as n:
            text, forced, plan = B._photo_controls("/photo pose=all fours act=plug seed=3", "text")
        self.assertTrue(forced and plan and plan["picks"]["acts"] == ["plug"])
        self.assertTrue(text.startswith("Send me a pic of you:") and B.wants_photo(text))
        n.assert_not_called()

    def test_unmatched_values_are_reported_not_fatal(self):
        B = self.B
        with mock.patch.object(B, "_owner_notice") as n:
            text, forced, plan = B._photo_controls("/photo pose=zzz", "text")
        self.assertTrue(forced)
        self.assertIn("couldn't match pose=zzz", n.call_args[0][0])

    def test_plain_text_untouched(self):
        B = self.B
        self.assertEqual(B._photo_controls("send me a pic", "text"), ("send me a pic", False, None))
        self.assertEqual(B._photo_controls("/start", "text"), ("/start", False, None))

    def test_photo_hint_carries_description(self):
        B = self.B
        B._turn.photo_desc = ""
        self.assertEqual(B.photo_hint(), B.PHOTO_HINT)
        B._turn.photo_desc = "on all fours; red lace"
        self.assertIn("on all fours; red lace", B.photo_hint())
        self.assertTrue(B.photo_hint().startswith(B.PHOTO_HINT))
        B._turn.photo_desc = ""


if __name__ == "__main__":
    unittest.main()
