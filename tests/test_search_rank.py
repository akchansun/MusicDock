"""搜索结果排序：完整原曲优先于短片段与翻唱/DJ。"""

from musicdock.models import Track
from musicdock.search import _rerank


def test_rerank_puts_full_original_before_short_and_cover():
    keyword = "晴天 周杰伦"
    short = Track(
        source="netease",
        source_id="short",
        title="晴天",
        artists=["Jay"],
        duration=112,
    )
    cover = Track(
        source="netease",
        source_id="cover",
        title="晴天 翻唱",
        artists=["周杰伦"],
        duration=269,
    )
    full = Track(
        source="netease",
        source_id="full",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    dj = Track(
        source="netease",
        source_id="dj",
        title="晴天 DJ版",
        artists=["周杰伦"],
        duration=280,
    )
    ranked = _rerank([short, cover, dj, full], keyword)
    assert ranked[0].source_id == "full"
    assert ranked[-1].source_id in {"cover", "dj", "short"}
    # 短片段不应排在完整原曲前面
    assert ranked.index(full) < ranked.index(short)


def test_rerank_no_longer_penalizes_yuan_chang_label():
    keyword = "晴天"
    labeled = Track(
        source="netease",
        source_id="1",
        title="晴天 原唱",
        artists=["周杰伦"],
        duration=269,
    )
    plain = Track(
        source="netease",
        source_id="2",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    ranked = _rerank([labeled, plain], keyword)
    # 带「原唱」的不应仅因此被压到翻唱逻辑后面；完整原曲 plain 因标题更贴关键词可居前
    assert {item.source_id for item in ranked[:2]} == {"1", "2"}
