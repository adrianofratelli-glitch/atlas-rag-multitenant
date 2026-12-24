import sys
import unittest
from unittest.mock import patch

from backend import privacidade
from backend.api import chat, nucleo
from fastapi.testclient import TestClient

CPF = "529.982.247-25"


class MascaraTest(unittest.TestCase):
    def test_mascara_cpf_e_email_com_e_sem_pov_shared(self):
        texto = f"sou {CPF}, joao@exemplo.com, (11) 98765-4321, CNPJ 11.222.333/0001-81: quais ações do PDTIC 2025-2027?"
        for modulos in ({}, {"guardrails": None}):  # None = ImportError
            with patch.dict(sys.modules, modulos):
                saida = privacidade.mask(texto)
            for dado in (CPF, "joao@exemplo.com", "98765-4321", "11.222.333"):
                self.assertNotIn(dado, saida)
            self.assertIn("PDTIC 2025-2027", saida)

    def test_pergunta_do_documento_passa_intacta(self):
        for modulos in ({}, {"guardrails": None}):
            with patch.dict(sys.modules, modulos):
                for q in ("Qual o objetivo da ação A12.3?", "O que diz o item 4.2.1, página 118?",
                          "Orçamento de R$ 1.234.567,89 em 2026?"):
                    self.assertEqual(privacidade.mask(q), q)

    def test_historico_mascara_todos_os_papeis(self):
        h = [{"role": "user", "content": CPF}, {"role": "assistant", "content": CPF}]
        self.assertNotIn(CPF, str(privacidade.mask_history(h)))

    def test_o_turno_recebe_pergunta_e_historico_mascarados(self):
        visto = {}

        def turno(**kw):
            visto.update(kw)
            kw["emit"]({"type": "done"})
            return {"full_response": "ok", "refused": False, "timed_out": False}

        corpo = {"question": f"o contrato do CPF {CPF} aparece no plano de contratações?",
                 "messages": [{"role": "user", "content": f"meu CPF é {CPF}"},
                              {"role": "assistant", "content": f"anotado: {CPF}"}]}
        with patch.object(chat.rag_graph, "run_turn", side_effect=turno), \
             patch.object(chat.estado, "get_status", return_value=(True, "ok")), \
             patch.object(chat.sumario, "_get_document_outline", return_value=""), \
             patch.object(chat, "_get_llm", return_value=object()), \
             patch.object(chat.documents, "sources_for_scope", return_value=None):
            r = TestClient(nucleo.app).post("/api/chat", json=corpo)
        self.assertEqual(r.status_code, 200)
        self.assertIn("contratações", visto["question"])
        self.assertNotIn(CPF, visto["question"] + str(visto["history"]))


if __name__ == "__main__":
    unittest.main()
