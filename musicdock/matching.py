"""曲目匹配与版本判定：搜索排序与跨音源下载兜底共用。

只做公开曲目之间的保守匹配，不涉及登录、Cookie 或会员绕过。
"""

from __future__ import annotations

import re

from .models import Track
from .textutils import normalize_for_match

_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:/|／|、|,|，|&|＆|;|；|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b)\s*",
    re.IGNORECASE,
)

# 明确是翻唱/伴奏/DJ/片段等，正式版应排在它们前面。
# 「原唱」表示原唱版本，不能当作降权词。
_ALTERNATE_VERSION_RE = re.compile(
    r"("
    r"伴奏|翻唱|翻自|消音|伴唱|纯音乐|片段|铃声|试听|"
    r"cover|karaoke|ktv|instrumental|backing\s*track|"
    r"dj(?:版|\b|\s)|remix|mashup|sped\s*up|slowed|nightcore|"
    r"live\s*ver|live版|演唱会|现场版"
    r")",
    re.IGNORECASE,
)

# 搜索排序用的额外噪音词（含在标题里就降权）
_RANK_PENALTY_RE = re.compile(
    r"("
    r"伴奏|翻唱|翻自|消音|伴唱|纯音乐|片段|铃声|"
    r"cover|karaoke|ktv|instrumental|"
    r"dj(?:版|\b|\s)|remix|mashup|sped\s*up|slowed|nightcore"
    r")",
    re.IGNORECASE,
)

_DURATION_MATCH_TOLERANCE = 8
_LOOSE_TITLE_DURATION_TOLERANCE = 5
_SHORT_CLIP_SECONDS = 90
_BRACKET_RE = re.compile(r"[\(（\[【]([^\)）\]】]{1,40})[\)）\]】]")
_HARD_VERSION_RES = (
    ("live", re.compile(r"live|现场|演唱会", re.IGNORECASE)),
    ("cover", re.compile(r"翻唱|翻自|cover", re.IGNORECASE)),
    ("dj", re.compile(r"(?:^|[^a-z])dj(?:版|$|[^a-z])|remix|mashup", re.IGNORECASE)),
    ("inst", re.compile(r"伴奏|纯音乐|instrumental|karaoke|ktv", re.IGNORECASE)),
    ("gender", re.compile(r"男版|女版|男生版|女生版|男声|女声", re.IGNORECASE)),
)
_SOFT_VERSION_RE = re.compile(r"r\s*&\s*b|rnb|氛围|微醺|深情|复古|版", re.IGNORECASE)
_TRAILING_STYLE_RE = re.compile(
    r"(?:"
    r"[\s\-_]*"
    r"(?:"
    r"r\s*&\s*b|rnb|氛围|微醺|深情|复古|"
    r"男声|女声|男生版|女生版|男版|女版|"
    r"正式|完整|版"
    r")"
    r")+$",
    re.IGNORECASE,
)


def is_alternate_version(track: Track) -> bool:
    """标题或艺人字段是否明显像翻唱/伴奏/DJ/片段。"""
    haystack = f"{track.title} {track.artist_text}"
    return bool(_ALTERNATE_VERSION_RE.search(haystack))


def rank_penalty(track: Track) -> int:
    """搜索排序降权：越大越靠后。"""
    haystack = f"{track.title} {track.artist_text}"
    penalty = 0
    if _RANK_PENALTY_RE.search(haystack):
        penalty += 2
    if is_alternate_version(track):
        penalty = max(penalty, 2)
    # 过短片段（常见 1～2 分钟试听/剪辑）相对完整曲降权
    if track.duration and 0 < track.duration < _SHORT_CLIP_SECONDS:
        penalty += 2
    elif track.duration and track.duration < 150:
        penalty += 1
    return penalty


def duration_rank_bonus(track: Track) -> int:
    """完整时长加分：完整曲优先于短片段。"""
    duration = int(track.duration or 0)
    if duration >= 180:
        return 2
    if duration >= _SHORT_CLIP_SECONDS:
        return 1
    if duration <= 0:
        return 0
    return -1


def artists_overlap(left: Track, right: Track) -> bool:
    """艺人是否有实质性重合（归一化后子串互含即可）。"""
    left_parts = [normalize_for_match(a) for a in left.artists if normalize_for_match(a)]
    right_parts = [normalize_for_match(a) for a in right.artists if normalize_for_match(a)]
    if not left_parts or not right_parts:
        return False
    for a in left_parts:
        for b in right_parts:
            if a == b or a in b or b in a:
                return True
    left_blob = normalize_for_match(left.artist_text)
    right_blob = normalize_for_match(right.artist_text)
    if left_blob and right_blob and (left_blob in right_blob or right_blob in left_blob):
        return True
    return False


def artist_credit_set(track: Track) -> set[str]:
    """把「张卫 / 洋洋」「张卫、洋洋」拆成同一组署名，用来判断是不是同一版演唱。"""
    names: set[str] = set()
    for raw in track.artists:
        for part in _ARTIST_SPLIT_RE.split(raw or ""):
            name = normalize_for_match(part)
            if name:
                names.add(name)
    return names


def _version_classes(text: str) -> set[str]:
    found: set[str] = set()
    for name, pattern in _HARD_VERSION_RES:
        if pattern.search(text or ""):
            found.add(name)
    if _SOFT_VERSION_RE.search(text or ""):
        found.add("style")
    return found


def _is_version_label(text: str) -> bool:
    return bool(_version_classes(text))


def split_title(title: str) -> tuple[str, set[str]]:
    """拆出歌名主体和版本标记。括号里的译名保留，版本说明去掉。"""
    raw = title or ""
    markers: set[str] = set()

    def keep_or_drop(match: re.Match[str]) -> str:
        inner = match.group(1)
        if _is_version_label(inner):
            markers.update(_version_classes(inner))
            return " "
        return match.group(0)

    stripped = _BRACKET_RE.sub(keep_or_drop, raw)
    stripped, extra = _strip_trailing_style(stripped)
    markers.update(extra)
    core = normalize_for_match(stripped)
    if not core:
        core = normalize_for_match(raw)
        markers.clear()
    return core, markers


def _strip_trailing_style(title: str) -> tuple[str, set[str]]:
    text = (title or "").strip()
    markers: set[str] = set()
    while True:
        trailing = _TRAILING_STYLE_RE.search(text)
        if not trailing or trailing.start() <= 0:
            break
        markers.update(_version_classes(trailing.group(0)))
        text = text[: trailing.start()].strip(" -_")
    return text, markers


def readable_core_title(title: str) -> str:
    """去掉版本括号和末尾风格词，保留译名括号，供跨音源再搜一次。"""
    raw = title or ""

    def keep_or_drop(match: re.Match[str]) -> str:
        return " " if _is_version_label(match.group(1)) else match.group(0)

    stripped = _BRACKET_RE.sub(keep_or_drop, raw)
    stripped, _markers = _strip_trailing_style(stripped)
    return re.sub(r"\s+", " ", stripped).strip() or raw


def _core_without_brackets(title: str) -> str:
    readable = readable_core_title(title)
    return normalize_for_match(_BRACKET_RE.sub(" ", readable))


def titles_same_song(left: str, right: str) -> bool:
    """歌名是否指向同一首。允许一边带版本括号、另一边省略。"""
    if normalize_for_match(left) == normalize_for_match(right):
        return True
    left_core, left_marks = split_title(left)
    right_core, right_marks = split_title(right)
    left_hard = left_marks - {"style"}
    right_hard = right_marks - {"style"}
    if left_hard != right_hard:
        return False
    if left_core and left_core == right_core:
        return True
    # 一边保留译名括号、另一边省略时，去掉剩余括号再比一次
    left_plain = _core_without_brackets(left)
    right_plain = _core_without_brackets(right)
    return bool(left_plain) and left_plain == right_plain


def fallback_keywords(track: Track) -> list[str]:
    """跨音源搜索用的关键词。版本括号去掉后再搜一次，避免别的平台省略了后缀。"""
    artist = track.artists[0] if track.artists else ""
    full = f"{track.title} {artist}".strip()
    keywords = [full] if full else []
    core, markers = split_title(track.title)
    readable = readable_core_title(track.title)
    extras = []
    if markers and core:
        extras.append(readable)
    plain = re.sub(r"\s+", " ", _BRACKET_RE.sub(" ", readable)).strip()
    if plain and plain != readable:
        extras.append(plain)
    for extra in extras:
        loose = f"{extra} {artist}".strip()
        if loose and loose not in keywords:
            keywords.append(loose)
    return keywords


def artists_same_credit(left: Track, right: Track) -> bool:
    """跨音源换歌时，演唱者必须是同一组人。独唱不能换成合唱或对唱。"""
    left_names = artist_credit_set(left)
    right_names = artist_credit_set(right)
    return bool(left_names) and left_names == right_names


def conservative_match(original: Track, candidate: Track) -> bool:
    """跨音源兜底用的保守匹配。

    - 歌名完全一致，或只差版本括号且现场/翻唱/DJ/伴奏标记相同
    - 候选若是翻唱/伴奏/DJ 等，而原曲不是，则拒绝
    - 歌名完全一致时，时长相差不得超过 8 秒；只靠去掉版本括号对上时，不得超过 5 秒
    - 原曲偏长时，拒绝明显偏短的候选
    - 演唱者必须是同一组人，不能把独唱换成别人合唱的版本
    """
    if original.uid == candidate.uid:
        return False
    if not titles_same_song(original.title, candidate.title):
        return False
    if is_alternate_version(candidate) and not is_alternate_version(original):
        return False
    if not artists_same_credit(original, candidate):
        return False

    exact_title = normalize_for_match(original.title) == normalize_for_match(candidate.title)
    tolerance = _DURATION_MATCH_TOLERANCE if exact_title else _LOOSE_TITLE_DURATION_TOLERANCE
    od = int(original.duration or 0)
    cd = int(candidate.duration or 0)
    if not exact_title and (not od or not cd):
        return False
    if od and cd:
        if abs(od - cd) > tolerance:
            return False
        if od >= _SHORT_CLIP_SECONDS and cd < od * 0.7:
            return False
    elif od >= _SHORT_CLIP_SECONDS and cd and cd < _SHORT_CLIP_SECONDS:
        return False
    return True


def match_score(original: Track, candidate: Track) -> tuple[int, int, int, int]:
    """在已通过 conservative_match 的候选里排序：时长更近、非改版、无损优先。"""
    od = int(original.duration or 0)
    cd = int(candidate.duration or 0)
    duration_closeness = 0
    if od and cd:
        duration_closeness = -abs(od - cd)
    alternate = 0 if not is_alternate_version(candidate) else -1
    lossless = 1 if candidate.lossless else 0
    same_artist_exact = 0
    if normalize_for_match(original.artist_text) == normalize_for_match(candidate.artist_text):
        same_artist_exact = 1
    return (duration_closeness, alternate, same_artist_exact, lossless)
