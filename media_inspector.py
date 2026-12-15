"""Thread-safe multimodal creative inspector with persistent caching."""

from __future__ import annotations

import base64
import json
import mimetypes
import threading
from pathlib import Path
from typing import Any

from config import DATASET_DIR, MEDIA_CACHE_PATH, get_gemini_media_model
from llm_client import call_gemini

_CACHE_LOCK = threading.Lock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}


def _load_cache() -> dict[str, Any]:
    if not MEDIA_CACHE_PATH.is_file():
        return {}
    try:
        return json.loads(MEDIA_CACHE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cache(cache: dict[str, Any]) -> None:
    MEDIA_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MEDIA_CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(MEDIA_CACHE_PATH)


def _get_media_lock(media_path: str) -> threading.Lock:
    with _CACHE_LOCK:
        if media_path not in _INFLIGHT_LOCKS:
            _INFLIGHT_LOCKS[media_path] = threading.Lock()
        return _INFLIGHT_LOCKS[media_path]


def get_cached_media_inspection(media_path: str) -> dict[str, Any] | None:
    """Return cached media inspection if already available, without making an API call."""
    if not media_path:
        return None
    rel = media_path.lstrip("/").replace("\\", "/")
    with _CACHE_LOCK:
        cache = _load_cache()
        return cache.get(rel)


def inspect_media_asset(
    media_path: str,
    *,
    case_id: str | None = None,
    ad_id: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Inspect an image (.jpg) or video (.mp4) asset using Gemini multimodal and cache the result."""
    if not media_path:
        return {"media_path": "", "status": "no_media"}

    rel = media_path.lstrip("/").replace("\\", "/")
    full_path = DATASET_DIR / rel
    if not full_path.is_file():
        return {"media_path": rel, "status": "missing_file"}

    with _CACHE_LOCK:
        cache = _load_cache()
        if not force_refresh and rel in cache:
            return cache[rel]

    asset_lock = _get_media_lock(rel)
    with asset_lock:
        with _CACHE_LOCK:
            cache = _load_cache()
            if not force_refresh and rel in cache:
                return cache[rel]

        ext = full_path.suffix.lower()
        mime_type, _ = mimetypes.guess_type(str(full_path))
        if not mime_type:
            mime_type = "video/mp4" if ext == ".mp4" else "image/jpeg"

        raw_bytes = full_path.read_bytes()
        b64 = base64.b64encode(raw_bytes).decode("ascii")

        is_video = mime_type.startswith("video/")
        prompt = (
            "Inspect this marketing creative carefully and return a concise JSON object with exact factual details.\n"
            "Do NOT guess or invent unseen details.\n"
            + (
                "Because this is a VIDEO:\n"
                "- Return `media_type`: 'video'\n"
                "- Return `duration_approx`: string (e.g. '00:15')\n"
                "- Return `opening_shot`: exact description of 00:00–00:03 (visuals, on-screen text, products, people)\n"
                "- Return `scenes`: list of objects {timestamp: 'MM:SS–MM:SS', visual: str, on_screen_text: str, audio_or_voiceover: str, products_or_ui_shown: list[str]}\n"
                "- Return `key_visual_cues`: list of notable visual elements, products, UI screens, logos, offers, or text overlays."
                if is_video
                else
                "Because this is an IMAGE:\n"
                "- Return `media_type`: 'image'\n"
                "- Return `summary`: concise 1-2 sentence description of what is shown\n"
                "- Return `subjects_and_objects`: exact products/models/people/counts shown (e.g. number of cups, shoe colorway/model, watch vs phone, storefront signage, QR code)\n"
                "- Return `on_screen_text`: list of all verbatim text overlays, badges, offers, prices, or buttons visible in the image\n"
                "- Return `key_visual_cues`: list of notable layout, framing, or creative details."
            )
        )

        contents = [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": mime_type, "data": b64}},
                    {"text": prompt},
                ],
            }
        ]

        model = get_gemini_media_model()
        resp = call_gemini(
            model=model,
            contents=contents,
            temperature=0.0,
            response_mime_type="application/json",
            purpose=f"media_inspect:{ad_id or rel}",
            case_id=case_id,
        )
        text = ""
        cands = resp.get("candidates") or []
        if cands:
            parts = (cands[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if "text" in p).strip()

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {"raw_description": text}

        result = {
            "media_path": rel,
            "mime_type": mime_type,
            "file_size_bytes": len(raw_bytes),
            "inspection": parsed,
        }

        with _CACHE_LOCK:
            cache = _load_cache()
            cache[rel] = result
            _save_cache(cache)

        return result
