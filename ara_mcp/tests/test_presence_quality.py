from ara_mcp.ara_presence.quality import compatible
from ara_mcp.ara_presence.registry import PresenceClip


def clip(**kw):
    base = dict(id="a", state="resting", path="a.mp4", duration_s=1.0,
                fps=25.0, width=708, height=1064, entry_signature="x",
                exit_signature="y", cooldown_s=1.0, weight=1.0, approved=True)
    base.update(kw)
    return PresenceClip(**base)


def test_compatible_requires_matching_format_and_boundary():
    assert compatible(clip(), clip(id="b", entry_signature="y"), 0.1)
    assert not compatible(clip(), clip(id="b", entry_signature="x"), 0.1)
    assert not compatible(clip(), clip(id="b", entry_signature="y", width=1), 0.1)


def test_incompatible_threshold_is_rejected():
    assert not compatible(clip(), clip(id="b", entry_signature="y"), -1)


def test_compatible_uses_normalized_digest_distance():
    # One bit differs in a 64-bit boundary digest: distance = 1/64.
    assert compatible(clip(exit_signature="00" * 8), clip(id="b", entry_signature="01" + "00" * 7), 1 / 64)
    assert not compatible(clip(exit_signature="00" * 8), clip(id="b", entry_signature="01" + "00" * 7), 1 / 128)


def test_threshold_above_one_is_invalid():
    assert not compatible(clip(), clip(id="b", entry_signature="y"), 1.01)
