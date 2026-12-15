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
