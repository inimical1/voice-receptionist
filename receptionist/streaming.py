"""Clause- and sentence-boundary helpers for streaming LLM tokens into TTS synthesis."""
from __future__ import annotations

import re
from collections.abc import AsyncIterator

# Splits after sentence-ending punctuation (Latin and Devanagari danda) or newlines.
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?।])\s+|\n+")
# Splits after clause-ending punctuation (commas, semicolons, colons, em-dashes) for faster TTFB.
_CLAUSE_BOUNDARY = re.compile(r"(?<=[.!?।,;:\u2014\u2013])\s+|\n+")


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


def pop_clauses(buffer: str, min_sentence_chars: int = 12, min_clause_chars: int = 24) -> tuple[list[str], str]:
    # Extracts speakable clauses/sentences from a streaming token buffer so TTS starts on the first clause.
    clauses: list[str] = []
    start = 0
    for match in _CLAUSE_BOUNDARY.finditer(buffer):
        candidate = buffer[start:match.start()].strip()
        if not candidate:
            continue
        ends_sentence = candidate[-1] in ".!?।" or "\n" in match.group(0)
        threshold = min_sentence_chars if ends_sentence else min_clause_chars
        if len(candidate) >= threshold:
            clauses.append(candidate)
            start = match.end()
    remainder = buffer[start:]
    return clauses, remainder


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


async def iter_clauses(
    token_stream: AsyncIterator[str],
    min_sentence_chars: int = 12,
    min_clause_chars: int = 24,
) -> AsyncIterator[str]:
    # Yields speakable clauses as tokens arrive so TTS begins speaking on the first completed clause.
    buffer = ""
    async for token in token_stream:
        buffer += token
        clauses, buffer = pop_clauses(
            buffer,
            min_sentence_chars=min_sentence_chars,
            min_clause_chars=min_clause_chars,
        )
        for clause in clauses:
            yield clause
    if buffer.strip():
        yield buffer.strip()
