"""Sentence-boundary helpers for streaming LLM tokens into TTS synthesis."""
from __future__ import annotations

import re
from collections.abc import AsyncIterator

# Splits after sentence-ending punctuation (Latin and Devanagari danda) or newlines.
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?।])\s+|\n+")


def pop_sentences(buffer: str, min_chars: int = 12) -> tuple[list[str], str]:
    # Extracts complete sentences from a streaming text buffer, returning (sentences, remainder).
    # Short fragments (e.g. "Rs." or "Dr.") stay in the buffer and merge with the next sentence.
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(buffer):
        candidate = buffer[start:match.start()].strip()
        if len(candidate) >= min_chars:
            sentences.append(candidate)
            start = match.end()
    remainder = buffer[start:]
    return sentences, remainder


async def iter_sentences(token_stream: AsyncIterator[str], min_chars: int = 12) -> AsyncIterator[str]:
    # Yields complete sentences as tokens arrive, then flushes any trailing partial sentence.
    buffer = ""
    async for token in token_stream:
        buffer += token
        sentences, buffer = pop_sentences(buffer, min_chars=min_chars)
        for sentence in sentences:
            yield sentence
    if buffer.strip():
        yield buffer.strip()
