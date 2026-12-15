"""Modelos ativos, limpeza de texto e recusa do que está claramente fora do escopo."""

from __future__ import annotations

import re

from backend.config import DOCUMENT_TITLE, NATIVE_ENABLED, NATIVE_EMBED_MODEL, NATIVE_RERANK_MODEL

# Stack metadata (surfaced in the UI)
EMBED_MODEL = NATIVE_EMBED_MODEL if NATIVE_ENABLED else "voyage-3"
EMBED_DIM = 1024
RERANK_MODEL = NATIVE_RERANK_MODEL if NATIVE_ENABLED else "rerank-2"
VECTOR_INDEX = "vector_index"

# Strip a leading emoji from configured question/follow-up strings
_EMOJI_RE = re.compile(
    r"^[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\ufe0f\u200d←-⇿⬀-⯿]+\s*"
)


def _clean(text: str) -> str:
    return _EMOJI_RE.sub("", text).strip()


_OUT_OF_SCOPE_PATTERNS = (
    "temperatura", "previsao do tempo", "previsão do tempo", "clima hoje",
    "placar", "resultado do jogo", "receita culinaria", "receita culinária",
    "horoscopo", "horóscopo",
)


def _is_obviously_out_of_scope(text: str) -> bool:
    normalized = " ".join(text.lower().split())
    return any(pattern in normalized for pattern in _OUT_OF_SCOPE_PATTERNS)


def _scope_reply() -> str:
    return (
        f"Essa solicitação não está relacionada ao documento **{DOCUMENT_TITLE}**. "
        "Posso ajudar a localizar e comparar objetivos, prazos, orçamento, iniciativas "
        "e responsabilidades descritos nele, sempre citando as páginas consultadas."
    )
