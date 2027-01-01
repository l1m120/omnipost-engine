from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import Settings
from app.constraints import get_constraint_profile, normalize_hashtags, validate_variant


STOPWORDS = {
    "about", "after", "again", "against", "because", "before", "being", "below",
    "between", "build", "building", "could", "every", "first", "found", "from",
    "have", "into", "just", "like", "make", "more", "most", "need", "never",
    "only", "other", "over", "same", "should", "since", "some", "such", "than",
    "that", "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "under", "very", "want", "what", "when", "where", "which", "while",
    "with", "would", "your", "posts", "post", "blog", "article", "using", "used",
}


class GenerationError(RuntimeError):
    """Raised when an optional AI provider fails or is misconfigured."""


def _clean_plain_text(markdown_or_text: str) -> str:
    text = re.sub(r"```.*?```", " ", markdown_or_text, flags=re.DOTALL)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^[#>*\-+]+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_~]", "", text)
    # Neutralize accidental exclamation spam from source text
    text = text.replace("!", ".")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.?])\s+", text)
    sentences: list[str] = []
    for part in parts:
        cleaned = part.strip()
        if len(cleaned) >= 18:
            sentences.append(cleaned)
    return sentences


def _extract_hashtags(title: str, content: str, count: int) -> list[str]:
    if count <= 0:
        return []
    combined = f"{title} {content[:600]}"
    words = re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", combined)
    seen: set[str] = set()
    tags: list[str] = []
    for word in words:
        lower = word.lower()
        if lower in STOPWORDS or lower in seen:
            continue
        seen.add(lower)
        tags.append(f"#{word.capitalize()}")
        if len(tags) >= count:
            break
    fallbacks = ["#Backend", "#Engineering", "#Software", "#Tech"]
    for fb in fallbacks:
        if len(tags) >= count:
            break
        if fb.lower() not in seen:
            seen.add(fb.lower())
            tags.append(fb)
    return tags[:count]


def _truncate_cleanly(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    cut = text[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    if not cut:
        cut = text[: max_chars - 1]
    return f"{cut}…"


def _generate_with_template(
    post: dict[str, Any],
    platform: str,
) -> tuple[str, list[str]]:
    profile = get_constraint_profile(platform)
    title = _clean_plain_text(str(post["title"]))
    plain_content = _clean_plain_text(str(post["content"]))
    source_url = post.get("source_url")
    sentences = _split_sentences(plain_content)

    # Filter out sentence that just repeats the exact title
    distinct_sentences = [
        s for s in sentences if s.lower().rstrip(".") != title.lower().rstrip(".")
    ]
    lead = distinct_sentences[0] if distinct_sentences else plain_content
    extra = distinct_sentences[1:3] if len(distinct_sentences) > 1 else []
    extra_more = distinct_sentences[1:5] if len(distinct_sentences) > 1 else []

    if platform == "x":
        tag_count = min(2, profile.max_hashtags)
        hashtags = _extract_hashtags(title, plain_content, max(profile.min_hashtags, tag_count))
        tag_suffix_len = len(" " .join(hashtags)) + 2
        budget = profile.max_length - tag_suffix_len
        base = f"{title}: {lead}"
        if source_url and len(base) + len(source_url) + 1 <= budget:
            body = f"{base} {source_url}"
        else:
            body = _truncate_cleanly(base, budget)

    elif platform == "linkedin":
        tag_count = min(3, profile.max_hashtags)
        hashtags = _extract_hashtags(title, plain_content, max(profile.min_hashtags, tag_count))
        bullets = "\n".join(f"- {s}" for s in extra_more)
        parts = [title, lead]
        if bullets:
            parts.append(f"Key takeaways:\n{bullets}")
        parts.append("How are you approaching this in your own systems?")
        if source_url:
            parts.append(f"Source: {source_url}")
        tag_suffix_len = len(" ".join(hashtags)) + 2
        body = _truncate_cleanly("\n\n".join(parts), profile.max_length - tag_suffix_len)

    elif platform == "telegram":
        tag_count = min(2, profile.max_hashtags)
        hashtags = _extract_hashtags(title, plain_content, max(profile.min_hashtags, tag_count))
        parts = [title, lead]
        if extra:
            parts.append("\n".join(extra))
        if source_url:
            parts.append(f"Read more: {source_url}")
        tag_suffix_len = len(" ".join(hashtags)) + 2
        body = _truncate_cleanly("\n\n".join(parts), profile.max_length - tag_suffix_len)

    elif platform == "discord":
        tag_count = min(2, profile.max_hashtags)
        hashtags = _extract_hashtags(title, plain_content, max(profile.min_hashtags, tag_count))
        parts = [f"New post: {title}", lead]
        if extra:
            parts.append(extra[0])
        if source_url:
            parts.append(str(source_url))
        tag_suffix_len = (len(" ".join(hashtags)) + 2) if hashtags else 0
        body = _truncate_cleanly("\n\n".join(parts), profile.max_length - tag_suffix_len)

    else:
        hashtags = _extract_hashtags(title, plain_content, profile.min_hashtags)
        tag_suffix_len = (len(" ".join(hashtags)) + 2) if hashtags else 0
        body = _truncate_cleanly(f"{title}\n\n{lead}", profile.max_length - tag_suffix_len)

    return body, hashtags


def _build_ai_prompt(post: dict[str, Any], platform: str) -> str:
    profile = get_constraint_profile(platform)
    return (
        "You are a social media editor. Create ONE variant strictly from the stored blog post below.\n"
        f"Target platform: {platform}\n"
        f"Max length (including hashtags): {profile.max_length} characters\n"
        f"Hashtag count: between {profile.min_hashtags} and {profile.max_hashtags}\n"
        f"Tone: {profile.tone_description}\n"
        f"Banned phrases: {', '.join(profile.banned_phrases) or 'none'}\n"
        "Respond strictly as JSON with keys: {\"body\": string, \"hashtags\": string[]}.\n\n"
        f"TITLE: {post['title']}\n"
        f"SOURCE_URL: {post.get('source_url') or 'none'}\n"
        f"CONTENT:\n{post['content'][:6000]}"
    )


def _parse_ai_json(raw_text: str) -> tuple[str, list[str]]:
    text = raw_text.strip()
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise GenerationError("AI provider did not return valid JSON object.")
    data = json.loads(match.group(0))
    body = str(data.get("body", "")).strip()
    hashtags = [str(h) for h in data.get("hashtags", [])]
    return body, hashtags


def _generate_with_gemini(post: dict[str, Any], platform: str, settings: Settings) -> tuple[str, list[str]]:
    if not settings.gemini_api_key:
        raise GenerationError("GEMINI_API_KEY is not configured.")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": _build_ai_prompt(post, platform)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                url,
                headers={"x-goog-api-key": settings.gemini_api_key},
                json=payload,
            )
            try:
                body_json = resp.json()
            except ValueError:
                body_json = None
            if resp.status_code >= 400:
                err_msg = (
                    (body_json.get("error") or {}).get("message")
                    if isinstance(body_json, dict)
                    else f"HTTP {resp.status_code}"
                )
                raise GenerationError(
                    f"Gemini API error (HTTP {resp.status_code}): {err_msg}"
                )
            if not isinstance(body_json, dict):
                raise GenerationError("Gemini returned invalid JSON response.")
        raw_text = body_json["candidates"][0]["content"]["parts"][0]["text"]
    except GenerationError:
        raise
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        raise GenerationError(f"Gemini generation failed: {type(exc).__name__}: {exc}") from exc
    return _parse_ai_json(raw_text)


def _generate_with_ollama(post: dict[str, Any], platform: str, settings: Settings) -> tuple[str, list[str]]:
    url = f"{settings.ollama_base_url}/api/generate"
    payload = {
        "model": settings.ollama_model,
        "prompt": _build_ai_prompt(post, platform),
        "format": "json",
        "stream": False,
    }
    try:
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            raw_text = resp.json()["response"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise GenerationError(f"Ollama generation failed: {exc}") from exc
    return _parse_ai_json(raw_text)


def generate_variant_for_platform(
    post: dict[str, Any],
    platform: str,
    settings: Settings,
    provider_override: str | None = None,
) -> dict[str, Any]:
    """Generate and validate a single variant strictly from a stored post row."""
    provider = (provider_override or settings.generator_provider or "template").strip().lower()
    if provider == "template":
        body, hashtags = _generate_with_template(post, platform)
    elif provider == "gemini":
        body, hashtags = _generate_with_gemini(post, platform, settings)
    elif provider == "ollama":
        body, hashtags = _generate_with_ollama(post, platform, settings)
    else:
        raise GenerationError(
            f"Unknown generator provider '{provider}'. Use 'template', 'gemini', or 'ollama'."
        )

    rendered_text, normalized_tags = validate_variant(platform, body, hashtags)
    return {
        "platform": platform.strip().lower(),
        "body": body.strip(),
        "hashtags": normalize_hashtags(normalized_tags),
        "rendered_text": rendered_text,
        "generator_provider": provider,
    }
