"""Limites de entrada e concorrência do chat (SlotLease, 429 ao saturar)."""

from __future__ import annotations

import os
import threading
from threading import BoundedSemaphore

MAX_QUESTION_LENGTH = 4000

# Client-supplied chat history grows unbounded across a long conversation —
# cap what we actually forward so token spend doesn't creep up turn after turn.
MAX_HISTORY_MESSAGES = 16
MAX_HISTORY_CHARS = int(os.getenv("MAX_HISTORY_CHARS", "48000"))
MAX_OUTLINE_CHARS = int(os.getenv("MAX_OUTLINE_CHARS", "12000"))
_chat_slots = BoundedSemaphore(max(1, int(os.getenv("RAG_MAX_CONCURRENCY", "4"))))


class ClientGone(Exception):
    """O cliente do SSE desconectou; a geração em andamento deve parar."""


class SlotLease:
    """Libera um slot de concorrência exatamente uma vez, por quem terminar primeiro.

    Quando o cliente cai no meio do stream o gerador do SSE fica suspenso e o `finally` dele
    nunca roda; liberar só ali vazava um slot por desconexão (4 quedas = API devolvendo 429 até
    reiniciar). O slot mede a geração em andamento, então a thread que gera também o libera.
    """

    def __init__(self, sem: BoundedSemaphore):
        self._sem = sem
        self._lock = threading.Lock()
        self._held = True

    def release(self) -> None:
        with self._lock:
            if not self._held:
                return
            self._held = False
        self._sem.release()
