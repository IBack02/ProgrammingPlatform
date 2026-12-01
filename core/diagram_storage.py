"""Exam diagrams in Cloudflare R2 (S3-compatible API).

For every saved draw.io answer two objects are written under one key prefix:
``<prefix>.drawio`` (the editable source) and ``<prefix>.svg`` (the picture a
teacher or peer reviewer looks at while grading). The bucket is private:
viewers receive a short-lived signed link from ``signed_svg_url``.
"""

from __future__ import annotations

import re
from functools import lru_cache

from django.conf import settings

MAX_DIAGRAM_SVG_BYTES = 1_000_000

_SVG_FORBIDDEN = (
    re.compile(r"<\s*script", re.I),
    re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.I),
    re.compile(r"javascript\s*:", re.I),
    re.compile(r"\son[a-z]+\s*=", re.I),
    re.compile(r"<\s*(iframe|embed|object)\b", re.I),
)


class DiagramStorageError(RuntimeError):
    pass


def r2_enabled() -> bool:
    return all(
        str(getattr(settings, name, "") or "").strip()
        for name in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_EXAM_BUCKET")
    )


def clean_svg(raw) -> str:
    """Accept only a plain SVG picture; anything that could run code is refused.

    SVGs are shown through <img> (scripts never run there), but a link opened
    directly would render the file as a document, so active content is
    rejected up front.
    """

    text = str(raw or "").lstrip("﻿").strip()
    if not text:
        return ""
    if len(text.encode("utf-8")) > MAX_DIAGRAM_SVG_BYTES:
        raise ValueError("diagram image is too large")
    head = text[:300].lower()
    if "<svg" not in head and not (head.startswith("<?xml") and "<svg" in text[:2000].lower()):
        raise ValueError("diagram image must be an SVG")
    if any(pattern.search(text) for pattern in _SVG_FORBIDDEN):
        raise ValueError("diagram image contains active content")
    return text


@lru_cache(maxsize=1)
def _client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        region_name="auto",
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        # Short timeouts: the upload runs inside a web request and must not
        # push the worker towards the gunicorn timeout (-> 502).
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=15,
                      retries={"max_attempts": 2, "mode": "standard"}),
    )


def object_prefix(answer) -> str:
    attempt = answer.attempt
    return (
        f"{settings.R2_EXAM_PREFIX}/exam-{attempt.exam_id}/attempt-{attempt.id}/"
        f"question-{answer.question_id}"
    )


def put_diagram(answer, xml: str, svg: str) -> str:
    """Upload source and picture; returns the key prefix stored on the answer."""

    if not r2_enabled():
        raise DiagramStorageError("R2 is not configured")
    prefix = object_prefix(answer)
    metadata = {
        "exam-id": str(answer.attempt.exam_id),
        "attempt-id": str(answer.attempt_id),
        "question-id": str(answer.question_id),
        "revision": str(answer.revision),
    }
    client = _client()
    try:
        client.put_object(
            Bucket=settings.R2_EXAM_BUCKET, Key=f"{prefix}.drawio", Body=xml.encode("utf-8"),
            ContentType="application/vnd.jgraph.mxfile", CacheControl="private, no-store", Metadata=metadata,
        )
        client.put_object(
            Bucket=settings.R2_EXAM_BUCKET, Key=f"{prefix}.svg", Body=svg.encode("utf-8"),
            ContentType="image/svg+xml", CacheControl="private, no-store", Metadata=metadata,
        )
    except Exception as exc:  # botocore raises many unrelated exception types
        raise DiagramStorageError(f"R2 upload failed: {type(exc).__name__}") from exc
    return prefix


def signed_svg_url(prefix: str) -> str:
    return _client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.R2_EXAM_BUCKET,
            "Key": f"{prefix}.svg",
            "ResponseContentType": "image/svg+xml",
            "ResponseContentDisposition": "inline",
        },
        ExpiresIn=max(30, int(getattr(settings, "R2_EXAM_URL_TTL", 300))),
    )
