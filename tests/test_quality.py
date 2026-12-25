from musicdock.quality import (
    ext_from_mime,
    normalize_download_pref,
    normalize_ext,
    normalize_quality,
    prefer_lossless_for,
    quality_from,
    quality_label,
    quality_matches_tier,
    quality_rank,
    strict_download_tier,
    tier_miss_message,
)


def test_normalize_quality_recognizes_site_vocabulary():
    assert normalize_quality("FLAC") == "flac"
    assert normalize_quality("无损") == "flac"
    assert normalize_quality("999000") == "flac"
    assert normalize_quality("320kmp3") == "320k"
    assert normalize_quality("MP3H") == "unknown"
    assert normalize_quality("128") == "128k"
    assert normalize_quality("192000") == "192k"


def test_quality_rank_orders_lossless_above_lossy():
    assert quality_rank("flac") > quality_rank("320k") > quality_rank("192k") > quality_rank("128k")


def test_quality_label_is_human_readable():
    assert quality_label("flac") == "无损"
    assert quality_label("320k") == "320K"
    assert quality_label("bogus") == "未知"


def test_quality_from_extension_wins_over_bitrate():
    assert quality_from("flac", 128) == "flac"
    assert quality_from("mp3", 320) == "320k"
    assert quality_from("mp3", 128) == "128k"


def test_strict_download_tier_keeps_fallback_modes_loose():
    assert strict_download_tier("lossless") == ""
    assert strict_download_tier("best") == ""
    assert strict_download_tier("standard") == ""
    assert strict_download_tier("flac") == "flac"
    assert strict_download_tier("320k") == "320k"
    assert strict_download_tier("128k") == "128k"
    assert prefer_lossless_for("flac") is True
    assert prefer_lossless_for("320k") is False
    assert normalize_download_pref("nope") == "lossless"


def test_quality_matches_requested_format():
    assert quality_matches_tier("flac", lossless=True, tier="flac") is True
    assert quality_matches_tier("320k", lossless=False, tier="flac") is False
    assert quality_matches_tier("320k", lossless=False, tier="320k") is True
    assert quality_matches_tier("flac", lossless=True, tier="320k") is False
    assert quality_matches_tier("128k", lossless=False, tier="128k") is True
    assert quality_matches_tier("320k", lossless=False, tier="") is True
    assert "320K" in tier_miss_message("320k")


def test_extension_helpers():
    assert normalize_ext(".FLAC") == "flac"
    assert normalize_ext("oga") == "ogg"
    assert ext_from_mime("audio/x-flac") == "flac"
    assert ext_from_mime("audio/mpeg") == "mp3"
    assert ext_from_mime("text/html", fallback="flac") == "flac"
