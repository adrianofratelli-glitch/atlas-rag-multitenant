"""Máscara de PII no texto que chega pela API, antes de sair do processo.

Pergunta e histórico seguem para o LLM, para o embedding e para o rerank. A máscara entra uma vez, na borda da API,
e vale para todos (inclusive a conversa salva). O corpus não passa por aqui: é documento do tenant.
"""
import re

# Mínimo para o clone sem a pov-shared. Ordem importa: CNPJ e CPF antes de telefone.
FALLBACK = (
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<EMAIL>"),
    (re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b"), "<CNPJ>"),
    (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"), "<CPF>"),
    (re.compile(r"(?<!\d)(?:\+?55\s?)?\(?\d{2}\)?\s?9\d{4}[-\s]?\d{4}(?!\d)"), "<TELEFONE>"),
)


def mask(text: str) -> str:
    try:
        from guardrails import mask_pii
    except ImportError:
        for pattern, label in FALLBACK:
            text = pattern.sub(label, text)
        return text
    return mask_pii(text).text


def mask_history(messages: list[dict]) -> list[dict]:
    """Todos os turnos: o papel vem do corpo da requisição, então `assistant` não prova origem."""
    return [{**m, "content": mask(m["content"])} for m in messages]
