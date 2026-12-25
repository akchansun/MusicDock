"""保守匹配与版本判定。"""

from musicdock.matching import (
    artists_overlap,
    artists_same_credit,
    conservative_match,
    duration_rank_bonus,
    is_alternate_version,
    match_score,
    rank_penalty,
)
from musicdock.models import Track


def _track(**kwargs) -> Track:
    payload = {
        "source": "netease",
        "source_id": "1",
        "title": "晴天",
        "artists": ["周杰伦"],
        "duration": 269,
    }
    payload.update(kwargs)
    return Track(**payload)


def test_alternate_version_detects_cover_and_dj_not_original_label():
    assert is_alternate_version(_track(title="晴天 翻唱"))
    assert is_alternate_version(_track(title="晴天 DJ版"))
    assert is_alternate_version(_track(title="晴天", artists=["某人 cover"]))
    # 「原唱」不应被当成翻唱降权词
    assert not is_alternate_version(_track(title="晴天 原唱"))
    assert not is_alternate_version(_track())


def test_rank_penalty_short_clip_and_cover():
    full = _track(duration=269)
    short = _track(source_id="2", duration=112)
    cover = _track(source_id="3", title="晴天 翻唱", duration=269)
    assert rank_penalty(short) > rank_penalty(full)
    assert rank_penalty(cover) > rank_penalty(full)
    assert duration_rank_bonus(full) > duration_rank_bonus(short)


def test_conservative_match_requires_title_artist_duration():
    original = _track()
    ok = _track(source="kuwo", source_id="9", duration=270)
    assert conservative_match(original, ok)

    wrong_title = _track(source="kuwo", source_id="10", title="晴天翻唱")
    assert not conservative_match(original, wrong_title)

    cover = _track(source="kuwo", source_id="11", title="晴天", artists=["路人甲"])
    assert not conservative_match(original, cover)

    short = _track(source="kuwo", source_id="12", duration=112)
    assert not conservative_match(original, short)

    dj = _track(source="kuwo", source_id="13", title="晴天 DJ Remix", duration=269)
    assert not conservative_match(original, dj)

    duet = _track(
        source="qq",
        source_id="14",
        title="机器铃 砍菜刀",
        artists=["张卫 / 洋洋"],
        duration=507,
    )
    solo = _track(
        source="netease",
        source_id="15",
        title="机器铃 砍菜刀",
        artists=["张卫"],
        duration=506,
    )
    assert artists_overlap(solo, duet)
    assert not artists_same_credit(solo, duet)
    assert not conservative_match(solo, duet)
    same_duet = _track(
        source="kugou",
        source_id="16",
        title="机器铃 砍菜刀",
        artists=["张卫、洋洋"],
        duration=507,
    )
    assert conservative_match(duet, same_duet)


def test_artists_overlap_allows_partial_and_english_variant():
    left = _track(artists=["周杰伦"])
    right = _track(source="qq", source_id="2", artists=["周杰伦 / 费玉清"])
    assert artists_overlap(left, right)
    assert not artists_overlap(left, _track(source="qq", source_id="3", artists=["林俊杰"]))


def test_titles_match_across_version_suffix_and_search_keywords():
    from musicdock.matching import fallback_keywords, titles_same_song

    assert titles_same_song("月亮惹的祸（微醺r&b）", "月亮惹的祸")
    assert titles_same_song("Heart (心跳) (R&B版)", "Heart (心跳)")
    assert titles_same_song("晴天 R&B版", "晴天")
    assert titles_same_song("独家记忆 (R&B氛围版)", "独家记忆")
    assert titles_same_song("晴天【正式版】", "晴天")
    assert titles_same_song("Heart（心跳） (R&B版)", "Heart（心跳）")
    assert titles_same_song("我只在乎你(R&B)版", "我只在乎你")
    assert titles_same_song("你那么爱他R&B", "你那么爱他")
    assert titles_same_song("女人花 (复古R&B)", "女人花")
    assert titles_same_song("心有独钟 (深情R&B版)", "心有独钟")
    assert titles_same_song("别问我是谁 (R&B)", "别问我是谁")
    assert not titles_same_song("晴天", "晴天 (Live)")
    assert not titles_same_song("晴天 (R&B版)", "晴天 (Live)")
    assert titles_same_song("Heart (心跳)", "Heart")
    assert titles_same_song("Heart（心跳） (R&B版)", "Heart (R&B版)")
    assert not titles_same_song("Heart (心跳)", "Heart (Live)")
    assert not titles_same_song("晴天", "雨天")
    assert not titles_same_song("荷塘月色 (男声R&B版)", "荷塘月色")
    assert not titles_same_song("大花轿 (R&B女生版)", "大花轿")
    assert titles_same_song("荷塘月色 (男声R&B版)", "荷塘月色 (男声)")

    original = _track(title="月亮惹的祸（微醺r&b）", artists=["阿曲."], duration=260)
    same = _track(source="kugou", source_id="k1", title="月亮惹的祸", artists=["阿曲"], duration=260)
    other_singer = _track(source="kugou", source_id="k2", title="月亮惹的祸", artists=["张宇"], duration=262)
    live = _track(source="kugou", source_id="k3", title="月亮惹的祸 (Live)", artists=["阿曲"], duration=260)
    far = _track(source="kugou", source_id="k4", title="月亮惹的祸", artists=["阿曲"], duration=248)
    no_duration = _track(source="kugou", source_id="k5", title="月亮惹的祸", artists=["阿曲"], duration=0)
    cover = _track(source="kugou", source_id="k6", title="月亮惹的祸 (翻唱)", artists=["阿曲"], duration=260)
    inst = _track(source="kugou", source_id="k7", title="月亮惹的祸 (伴奏)", artists=["阿曲"], duration=260)
    assert conservative_match(original, same)
    assert not conservative_match(original, other_singer)
    assert not conservative_match(original, live)
    assert not conservative_match(original, far)
    assert not conservative_match(original, no_duration)
    assert not conservative_match(original, cover)
    assert not conservative_match(original, inst)

    punct = _track(title="晴天", artists=["周杰伦"], duration=269)
    spaced = _track(source="kuwo", source_id="p1", title="晴 天", artists=["周杰伦"], duration=270)
    assert conservative_match(punct, spaced)

    duet = _track(
        source="qq",
        source_id="d1",
        title="独家记忆 (R&B氛围版)",
        artists=["卷笔刀的卷 / 卷笔刀小卷"],
        duration=240,
    )
    same_duet = _track(
        source="kugou",
        source_id="d2",
        title="独家记忆",
        artists=["卷笔刀的卷、卷笔刀小卷"],
        duration=241,
    )
    solo = _track(
        source="kugou",
        source_id="d3",
        title="独家记忆",
        artists=["卷笔刀的卷"],
        duration=241,
    )
    assert conservative_match(duet, same_duet)
    assert not conservative_match(duet, solo)

    exact_near = _track(source="kuwo", source_id="e1", title="晴天", duration=276)
    assert conservative_match(_track(), exact_near)

    keywords = fallback_keywords(original)
    assert keywords[0].startswith("月亮惹的祸（微醺r&b）")
    assert any(item.startswith("月亮惹的祸 ") for item in keywords)
    translated = fallback_keywords(_track(title="Heart (心跳)", artists=["张学友"]))
    assert translated[0] == "Heart (心跳) 张学友"
    assert any(item.startswith("Heart ") for item in translated)
    translated_match = _track(
        source="kugou",
        source_id="h1",
        title="Heart (R&B版)",
        artists=["ProdbyMend", "金亦"],
        duration=194,
    )
    translated_original = _track(
        title="Heart（心跳） (R&B版)",
        artists=["ProdbyMend / 金亦"],
        duration=194,
    )
    assert conservative_match(translated_original, translated_match)
    mixed = fallback_keywords(_track(title="Heart（心跳） (R&B版)", artists=["ProdbyMend"]))
    assert any(item.startswith("Heart（心跳） ") for item in mixed)
    trailing = fallback_keywords(_track(title="我只在乎你(R&B)版", artists=["小灼"]))
    assert any(item.startswith("我只在乎你 ") for item in trailing)
    bare = fallback_keywords(_track(title="你那么爱他R&B", artists=["卷笔刀小卷"]))
    assert any(item.startswith("你那么爱他 ") for item in bare)


def test_match_score_prefers_closer_duration():
    original = _track(duration=269)
    near = _track(source="kuwo", source_id="a", duration=270)
    far = _track(source="kuwo", source_id="b", duration=265)
    assert match_score(original, near) > match_score(original, far)
