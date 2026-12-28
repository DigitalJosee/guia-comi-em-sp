"""Testes da extracao com a LLM simulada: python -m unittest discover testes"""

import contextlib
import importlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

ext = importlib.import_module("2_extracao")

BOA = {"restaurante": "Z Deli", "nome_citado": "z deli do itaim", "bairro": "Itaim",
       "trecho_bairro": "z deli do itaim", "sentimento": "Positivo", "confianca": "média",
       "citacao": "muito bom", "pratos": ["pastrami", 3], "faixa_preco": "médio"}
TEXTO = "O Z Deli do Itaim é muito bom"


def resposta(mencoes, motivo="stop"):
    return mock.Mock(choices=[mock.Mock(
        message=mock.Mock(content=json.dumps({"mencoes": mencoes})), finish_reason=motivo)])


class Validacao(unittest.TestCase):
    def valida(self, **troca):
        self.d = Counter()
        return ext.valida_mencao({**BOA, **troca}, TEXTO, self.d)

    def test_normaliza(self):
        m = self.valida()
        self.assertEqual((m["sentimento"], m["confianca"], m["faixa_preco"], m["pratos"]),
                         ("positivo", "media", "medio", ["pastrami"]))
        self.assertFalse(self.d)

    def test_exige_prova_no_texto(self):
        m = self.valida(bairro="Moema", trecho_bairro="fica em Moema", citacao="inventada")
        self.assertEqual((m["bairro"], m["citacao"]), (None, None))
        self.assertIsNone(self.valida(restaurante="Outro", nome_citado="Outro"))
        self.assertIsNone(self.valida(sentimento="ótimo"))
        self.assertIsNone(ext.valida_mencao("x", TEXTO, Counter()))


class Provedor(unittest.TestCase):
    def chama(self, *efeitos):
        cliente = mock.Mock()
        cliente.chat.completions.create.side_effect = efeitos
        with mock.patch.object(ext.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            try:
                return ext.chama_modelo(cliente, "json", "x"), cliente.chat.completions.create
            except ext.PararTudo:
                return None, cliente.chat.completions.create

    def test_so_baidu_e_sem_raciocinio(self):
        _, cria = self.chama(resposta([]))
        kw = cria.call_args.kwargs
        self.assertEqual(kw["model"], "deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(kw["extra_body"], {"reasoning": {"enabled": False}, "provider": {
            "only": ["baidu"], "allow_fallbacks": False, "require_parameters": True}})

    def test_erro_passageiro_no_corpo_tenta_de_novo(self):
        ruim = mock.Mock(choices=None, error={"code": 502, "message": "upstream"})
        r, cria = self.chama(ruim, resposta([], "error"), resposta([]))
        self.assertEqual((r, cria.call_count), ([], 3))

    def test_conta_com_problema_para_na_hora(self):
        for codigo in (401, 402, 404):
            e = RuntimeError("x")
            e.status_code = codigo
            for efeito in (e, mock.Mock(choices=None, error={"code": codigo})):
                r, cria = self.chama(efeito)
                self.assertEqual((r, cria.call_count), (None, 1))


class Execucao(unittest.TestCase):
    def test_divide_resposta_cortada_sem_perder(self):
        post = {"id": "a", "titulo": "T", "comentarios": [{"score": 1, "texto": f"Casa{i} muito bom"} for i in range(4)]}

        def cria(**kw):
            texto = kw["messages"][1]["content"]
            nomes = [f"Casa{i}" for i in range(4) if f"Casa{i}" in texto]
            if len(nomes) > 1:
                return resposta([], "length")
            return resposta([{**BOA, "restaurante": n, "nome_citado": n, "bairro": None} for n in nomes])
        cliente = mock.Mock()
        cliente.chat.completions.create.side_effect = cria
        self.assertEqual([m["restaurante"] for m in ext.extrai(cliente, post, Counter())],
                         ["Casa0", "Casa1", "Casa2", "Casa3"])

    def test_thread_longa_vira_partes_com_titulo(self):
        post = {"titulo": "TT", "comentarios": [{"score": 1, "texto": "x" * 5000}] * 7}
        partes = ext.monta_partes(post)
        self.assertGreater(len(partes), 1)
        self.assertEqual(sum(len(linhas) for _, linhas in partes), 7)
        self.assertTrue(all("TT" in cab for cab, _ in partes))

    def test_do_zero_so_troca_quando_termina(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "posts.jsonl").write_text("\n".join(json.dumps(
                {"id": i, "titulo": TEXTO, "url": "u", "criado_utc": 0, "comentarios": []}) for i in "ab"), encoding="utf-8")
            (d / "mencoes.jsonl").write_text("ANTIGO", encoding="utf-8")
            (d / ".processados").write_text("a\nb\n")
            cliente = mock.Mock()
            cliente.chat.completions.create.return_value = resposta([BOA])

            def roda(*args):
                with mock.patch.multiple(ext, DIR=d, ENTRADA=d / "posts.jsonl", SAIDA=d / "mencoes.jsonl",
                                         PROCESSADOS=d / ".processados", API_KEY="teste", OpenAI=lambda **k: cliente), \
                        mock.patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(io.StringIO()):
                    ext.main()
            roda("--do-zero", "--limite", "1")
            self.assertEqual((d / "mencoes.jsonl").read_text(encoding="utf-8"), "ANTIGO")
            roda("--do-zero")
            linhas = (d / "mencoes.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual({json.loads(x)["post_id"] for x in linhas}, {"a", "b"})
            self.assertEqual(len(linhas), 2)
            self.assertEqual(next((d / "old_files").glob("mencoes*")).read_text(encoding="utf-8"), "ANTIGO")


if __name__ == "__main__":
    unittest.main()
