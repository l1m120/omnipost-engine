from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models import ConstraintViolation


HASHTAG_RE = re.compile(r"^#[A-Za-z0-9_]+$")
INLINE_HASHTAG_RE = re.compile(r"(?<!\w)#[A-Za-z0-9_]+")
CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
)


@dataclass(frozen=True)
class ConstraintProfile:
    platform: str
    display_name: str
    max_length: int
    min_length: int
    min_hashtags: int
    max_hashtags: int
    tone_description: str
    max_exclamations: int
    max_consecutive_caps_words: int
    max_emojis: int
    banned_phrases: tuple[str, ...] = field(default_factory=tuple)
    disallow_mass_mentions: bool = False


CONSTRAINT_PROFILES: dict[str, ConstraintProfile] = {
    "x": ConstraintProfile(
        platform="x",
        display_name="X (short post)",
        max_length=280,
        min_length=20,
        min_hashtags=1,
        max_hashtags=2,
        tone_description="Concise, punchy, factual; no hype phrases or shouting.",
        max_exclamations=1,
        max_consecutive_caps_words=2,
        max_emojis=2,
        banned_phrases=(
            "buy now",
            "guaranteed",
            "click here",
            "100% free",
            "act fast",
            "dm me",
            "smash that",
        ),
    ),
    "linkedin": ConstraintProfile(
        platform="linkedin",
        display_name="LinkedIn (professional post)",
        max_length=1300,
        min_length=60,
        min_hashtags=2,
        max_hashtags=5,
        tone_description="Professional, structured, thoughtful; no slang or clickbait.",
        max_exclamations=1,
        max_consecutive_caps_words=2,
        max_emojis=4,
        banned_phrases=(
            "lol",
            "omg",
            "bruh",
            "smash that",
            "click here",
            "buy now",
            "guaranteed",
            "act fast",
        ),
    ),
    "telegram": ConstraintProfile(
        platform="telegram",
        display_name="Telegram (channel update)",
        max_length=4096,
        min_length=25,
        min_hashtags=1,
        max_hashtags=4,
        tone_description="Clear, informative channel broadcast; no spam phrases.",
        max_exclamations=2,
        max_consecutive_caps_words=3,
        max_emojis=6,
        banned_phrases=(
            "buy now",
            "guaranteed",
            "act fast",
            "click here",
            "dm me",
        ),
    ),
    "discord": ConstraintProfile(
        platform="discord",
        display_name="Discord (community update)",
        max_length=2000,
        min_length=20,
        min_hashtags=0,
        max_hashtags=3,
        tone_description="Conversational and direct; no @everyone/@here or spam phrases.",
        max_exclamations=3,
        max_consecutive_caps_words=3,
        max_emojis=6,
        banned_phrases=(
            "buy now",
            "guaranteed",
            "act fast",
            "click here",
        ),
        disallow_mass_mentions=True,
    ),
}


class ConstraintValidationError(ValueError):
    """Raised when a variant violates its platform constraint profile."""

    def __init__(self, platform: str, violations: list[ConstraintViolation]) -> None:
        self.platform = platform
        self.violations = violations
        rule_names = ", ".join(v.rule for v in violations)
        super().__init__(
            f"Variant violates '{platform}' constraint profile [{rule_names}]: "
            + "; ".join(v.message for v in violations)
        )


def get_constraint_profile(platform: str) -> ConstraintProfile:
    key = platform.strip().lower()
    profile = CONSTRAINT_PROFILES.get(key)
    if profile is None:
        supported = ", ".join(sorted(CONSTRAINT_PROFILES.keys()))
        raise ValueError(
            f"Unknown platform '{platform}'. Supported platforms: {supported}."
        )
    return profile


def normalize_hashtags(hashtags: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in hashtags:
        tag = raw.strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = f"#{tag}"
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            normalized.append(tag)
    return normalized


def render_variant_text(body: str, hashtags: list[str]) -> str:
    clean_body = body.strip()
    tags = normalize_hashtags(hashtags)
    if not tags:
        return clean_body
    # Avoid duplicating hashtags that are already verbatim in the body.
    body_lower = clean_body.lower()
    missing_tags = [
        tag for tag in tags if not re.search(rf"(?<!\w){re.escape(tag.lower())}(?!\w)", body_lower)
    ]
    if not missing_tags:
        return clean_body
    return f"{clean_body}\n\n{' '.join(missing_tags)}"


def _count_max_consecutive_caps(text: str) -> int:
    tokens = re.findall(r"[A-Za-z]+", text)
    best = 0
    current = 0
    for token in tokens:
        if len(token) >= 4 and token.isupper():
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def validate_variant(
    platform: str,
    body: str,
    hashtags: list[str],
) -> tuple[str, list[str]]:
    """Validate copy + hashtags against the platform constraint profile.

    Returns `(rendered_text, normalized_hashtags)` when valid.
    Raises `ConstraintValidationError` naming every broken rule otherwise.
    """
    profile = get_constraint_profile(platform)
    normalized_tags = normalize_hashtags(hashtags)
    clean_body = body.strip()
    rendered = render_variant_text(clean_body, normalized_tags)
    violations: list[ConstraintViolation] = []

    # 1. Length rules (checked against final rendered text)
    if len(rendered) > profile.max_length:
        violations.append(
            ConstraintViolation(
                rule="max_length",
                message=(
                    f"Rendered text is {len(rendered)} chars, exceeding "
                    f"{profile.platform} max_length of {profile.max_length}."
                ),
                actual=len(rendered),
                limit=profile.max_length,
            )
        )
    if len(clean_body) < profile.min_length:
        violations.append(
            ConstraintViolation(
                rule="min_length",
                message=(
                    f"Body is {len(clean_body)} chars, below "
                    f"{profile.platform} min_length of {profile.min_length}."
                ),
                actual=len(clean_body),
                limit=profile.min_length,
            )
        )

    # 2. Hashtag format + total unique count (prevents sneaking extra tags into body)
    invalid_tags = [tag for tag in normalized_tags if not HASHTAG_RE.match(tag)]
    if invalid_tags:
        violations.append(
            ConstraintViolation(
                rule="hashtag_format",
                message=(
                    f"Invalid hashtag format: {', '.join(invalid_tags)}. "
                    "Hashtags must match #[A-Za-z0-9_]+."
                ),
                actual=", ".join(invalid_tags),
                limit="^#[A-Za-z0-9_]+$",
            )
        )

    inline_tags = INLINE_HASHTAG_RE.findall(clean_body)
    all_unique_tags = {t.lower() for t in normalized_tags} | {
        t.lower() for t in inline_tags
    }
    tag_count = len(all_unique_tags)

    if tag_count < profile.min_hashtags:
        violations.append(
            ConstraintViolation(
                rule="hashtag_min_count",
                message=(
                    f"Found {tag_count} hashtag(s), below "
                    f"{profile.platform} hashtag_min_count of {profile.min_hashtags}."
                ),
                actual=tag_count,
                limit=profile.min_hashtags,
            )
        )
    if tag_count > profile.max_hashtags:
        violations.append(
            ConstraintViolation(
                rule="hashtag_max_count",
                message=(
                    f"Found {tag_count} hashtag(s), exceeding "
                    f"{profile.platform} hashtag_max_count of {profile.max_hashtags}."
                ),
                actual=tag_count,
                limit=profile.max_hashtags,
            )
        )

    # 3. Tone rules
    lowered = rendered.lower()
    for phrase in profile.banned_phrases:
        pattern = rf"\b{re.escape(phrase)}\b"
        if re.search(pattern, lowered):
            violations.append(
                ConstraintViolation(
                    rule="tone_banned_phrase",
                    message=(
                        f"Contains banned tone/spam phrase '{phrase}' "
                        f"disallowed on {profile.platform}."
                    ),
                    actual=phrase,
                    limit="must not appear",
                )
            )

    exclamation_count = rendered.count("!")
    if exclamation_count > profile.max_exclamations:
        violations.append(
            ConstraintViolation(
                rule="tone_excessive_exclamations",
                message=(
                    f"Found {exclamation_count} exclamation mark(s), exceeding "
                    f"{profile.platform} tone_excessive_exclamations limit of {profile.max_exclamations}."
                ),
                actual=exclamation_count,
                limit=profile.max_exclamations,
            )
        )

    consecutive_caps = _count_max_consecutive_caps(clean_body)
    if consecutive_caps > profile.max_consecutive_caps_words:
        violations.append(
            ConstraintViolation(
                rule="tone_all_caps_shouting",
                message=(
                    f"Found {consecutive_caps} consecutive ALL-CAPS words, exceeding "
                    f"{profile.platform} limit of {profile.max_consecutive_caps_words}."
                ),
                actual=consecutive_caps,
                limit=profile.max_consecutive_caps_words,
            )
        )

    emoji_count = len(EMOJI_RE.findall(rendered))
    if emoji_count > profile.max_emojis:
        violations.append(
            ConstraintViolation(
                rule="tone_emoji_spam",
                message=(
                    f"Found {emoji_count} emoji(s), exceeding "
                    f"{profile.platform} tone_emoji_spam limit of {profile.max_emojis}."
                ),
                actual=emoji_count,
                limit=profile.max_emojis,
            )
        )

    if profile.disallow_mass_mentions:
        if "@everyone" in lowered or "@here" in lowered:
            violations.append(
                ConstraintViolation(
                    rule="tone_mass_mention",
                    message=(
                        f"Mass mentions (@everyone / @here) are disallowed on {profile.platform}."
                    ),
                    actual="@everyone/@here",
                    limit="must not appear",
                )
            )

    if violations:
        raise ConstraintValidationError(profile.platform, violations)

    return rendered, normalized_tags


def serialize_profiles() -> dict[str, dict[str, object]]:
    return {
        key: {
            "platform": p.platform,
            "display_name": p.display_name,
            "max_length": p.max_length,
            "min_length": p.min_length,
            "min_hashtags": p.min_hashtags,
            "max_hashtags": p.max_hashtags,
            "tone_description": p.tone_description,
            "max_exclamations": p.max_exclamations,
            "max_consecutive_caps_words": p.max_consecutive_caps_words,
            "max_emojis": p.max_emojis,
            "banned_phrases": list(p.banned_phrases),
            "disallow_mass_mentions": p.disallow_mass_mentions,
        }
        for key, p in CONSTRAINT_PROFILES.items()
    }
