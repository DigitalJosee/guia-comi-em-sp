"""Decisoes da pagina de revisao, configuracoes, Jev e as travas do servidor local."""

import http.client
import importlib
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import configuracao
import decisoes
import jev
import revisar
import textos

geo = importlib.import_module("3_geocode")


def mencao(nome, texto, sentimento="positivo", post="p1"):
    return {"restaurante": nome, "citacao": texto, "sentimento": sentimento, "post_id": post, "pratos": [],
            "post_url": "https://www.reddit.com/r/ComiEmSP/comments/x/", "post_titulo": "Post", "bairro": None,
            "cozinha": None, "faixa_preco": None, "veredito": "aceita"}


UNIDADE = {"bairro": "Centro", "endereco": "Rua A, 1 - Centro, São Paulo - SP", "lat": -23.5, "lon": -46.6,
           "place_id": "pid1", "status": "confirmado", "fonte": "google"}


class Decisoes(unittest.TestCase):
    def test_reencontra_o_comentario_se_o_trecho_mudar_um_pouco(self):
        d = {"tipo": "sentimento", "alvo": "id-antigo", "post_id": "p1", "restaurante": "Casa Um",
             "citacao": "a comida daqui é excelente mesmo", "valor": "negativo"}
        ms = [mencao("Casa Um", "Olha, a comida daqui é excelente mesmo, viu"), mencao("Casa Um", "outro comentário qualquer")]
        self.assertEqual(decisoes.marca(ms, [d]), [])
        self.assertEqual(ms[0]["_sentimento"], "negativo")
        self.assertNotIn("_sentimento", ms[1])

    def test_avisa_quando_nao_acha(self):
        d = {"tipo": "lugar", "alvo": "x", "post_id": "p9", "restaurante": "Casa", "citacao": "texto que sumiu", "destino": None}
        self.assertEqual(len(decisoes.marca([mencao("Casa", "oi")], [d])), 1)

    def test_arquivo_estragado_nao_vira_vazio(self):
        with tempfile.TemporaryDirectory() as p:
            f = Path(p) / "decisoes.json"
            self.assertEqual(decisoes.carrega(f)["decisoes"], [])
            f.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                decisoes.carrega(f)

    def test_so_informacao_fica_fora_da_nota(self):
        ms = [mencao("Casa", "bom"), mencao("Casa", "abre às 11h", "informacao")]
        r = geo.monta_restaurante("casa", ms, [], {})
        self.assertEqual((r["n_mencoes"], r["informativas"], r["score"]), (2, 1, 1.0))


class TextoInteiro(unittest.TestCase):
    POST = {"id": "p1", "titulo": "Onde comer?", "texto": "Fui no Bar do Zé.\n\nMuito bom, &amp; barato.",
            "comentarios": [{"id": "c1", "texto": "Olha,\n\no Zé é ótimo! Volto  sempre 👌 com certeza"},
                            {"id": "c2", "texto": "Bar do Zé"}, {"id": "c3", "texto": "gosto do Bar do Zé também"}]}

    def test_acha_o_comentario_e_separa_o_trecho(self):
        r = textos.procura(self.POST, "o Zé é ótimo! Volto sempre 👌")  # a extracao juntou os espacos
        self.assertEqual(r["comentario"], "c1")
        self.assertEqual("".join(r["partes"]), self.POST["comentarios"][0]["texto"])
        self.assertEqual(r["partes"][0], "Olha,\n\n")
        self.assertTrue(r["partes"][1].startswith("o Zé é ótimo! Volto  sempre"))

    def test_trecho_do_proprio_post(self):
        r = textos.procura(self.POST, "Muito bom, &amp; barato.")
        self.assertEqual((r["comentario"], r["partes"][1]), (None, "Muito bom, & barato."))

    def test_na_duvida_nao_escolhe(self):
        self.assertIsNone(textos.procura(self.POST, "Bar do Zé"))  # serve para c2 e c3
        self.assertIsNone(textos.procura(self.POST, "isto não está lá"))
        self.assertIsNone(textos.procura(None, "x"))
        self.assertIsNone(textos.procura(self.POST, None))


class Pagina(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        ms = [mencao("Bar do Zé", "muito bom esse bar"), mencao("Bar do Zé", "caro demais", "negativo", "p2"),
              mencao("Zé Burguer Teste", "hambúrguer ótimo", post="p3")]
        (d / "mencoes.jsonl").write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in ms), encoding="utf-8")
        (d / "geocode_overrides.json").write_text(json.dumps({"aliases": {"ze burguer teste": "bar do ze"}}), encoding="utf-8")
        (d / "restaurantes.json").write_text(json.dumps([{"slug": "bar do ze", "unidades": [UNIDADE]}]), encoding="utf-8")
        for alvo, attr, v in ((geo, "DIR", d), (geo, "ENTRADA", d / "mencoes.jsonl"), (geo, "SAIDA", d / "restaurantes.json"),
                              (geo, "MANIFESTO", d / "manifest.json"), (geo, "CACHE", d / "geocache.json"),
                              (geo, "OVERRIDES", d / "geocode_overrides.json"), (geo, "CONTADOR", d / "consultas_google.json"),
                              (configuracao, "DIR", d), (configuracao, "ARQUIVO", d / "configuracao.json")):
            self.assertTrue(hasattr(alvo, attr), attr)
            p = mock.patch.object(alvo, attr, v)
            p.start()
            self.addCleanup(p.stop)
        self.e = revisar.Estado()

    def test_separa_move_recusa_e_desfaz(self):
        e = self.e
        self.assertEqual([n["nome"] for n in e.casa("bar do ze")["nomes"]], ["Zé Burguer Teste"])
        e.decide({"slug": "bar do ze", "tipo": "nome", "alvo": "ze burguer teste"})
        self.assertEqual(e.casa("ze burguer teste")["n"], 1)
        e.desfaz("nome:ze burguer teste")
        self.assertEqual(e.casa("bar do ze")["n"], 3)
        fala = next(f["id"] for f in e.casa("bar do ze")["falas"] if f["texto"] == "caro demais")
        e.decide({"slug": "bar do ze", "tipo": "lugar", "alvo": fala, "destino": "Casa Nova"})
        self.assertEqual((e.casa("casa nova")["n"], e.casa("bar do ze")["n"]), (1, 2))
        e.desfaz("lugar:" + fala)
        e.decide({"slug": "bar do ze", "tipo": "endereco", "alvo": "pid1"})
        self.assertEqual(e.casa("bar do ze")["enderecos"], [])
        # o site foi gerado sem o endereco: desfazer precisa traze-lo de volta
        e.publicado["bar do ze"]["unidades"] = []
        e.desfaz("endereco:bar do ze|pid1")
        self.assertEqual([u["place_id"] for u in e.casa("bar do ze")["enderecos"]], ["pid1"])

    def test_decisao_sem_efeito_nao_e_gravada(self):
        fala = self.e.casa("bar do ze")["falas"][0]["id"]
        with self.assertRaises(revisar.Recusa):
            self.e.decide({"slug": "bar do ze", "tipo": "lugar", "alvo": fala, "destino": "Bar do Zé"})
        self.assertEqual(self.e.dados["decisoes"], [])

    def test_voltar_a_classificacao_original_apaga_a_decisao(self):
        f = next(f for f in self.e.casa("bar do ze")["falas"] if f["texto"] == "caro demais")
        for valor, n in (("misto", 1), ("negativo", 0)):
            self.e.decide({"slug": "bar do ze", "tipo": "sentimento", "alvo": f["id"], "valor": valor})
            self.assertEqual(len(self.e.dados["decisoes"]), n)

    def test_discordancia_do_jev_espera_a_sua_decisao(self):
        def fala():
            return next(f for f in self.e.casa("bar do ze")["falas"] if f["texto"] == "caro demais")

        def a_decidir():
            return next(c["falas"] for c in self.e.lista()["casas"] if c["slug"] == "bar do ze")
        ident = fala()["id"]
        itens = self.e.analise.dados["itens"]
        itens[jev.id_fala(ident)] = {"v": "negativo", "p": 0.9}
        self.assertIsNone(fala()["jev"])  # concorda: nada a mostrar
        itens[jev.id_fala(ident)] = {"v": "misto", "p": 0.6}
        self.assertEqual((fala()["jev"]["valor"], fala()["decidido"], a_decidir()), ("misto", False, 1))
        # manter a classificacao tambem e uma decisao, mas nao muda o site
        self.e.decide({"slug": "bar do ze", "tipo": "sentimento", "alvo": ident, "valor": "negativo"})
        self.assertEqual((fala()["decidido"], fala()["sentimento"], a_decidir(), self.e.novas()), (True, "negativo", 0, 0))
        self.assertIn("mantido como crítica", self.e.decididas()["aplicadas"][0]["titulo"])
        self.e.decide({"slug": "bar do ze", "tipo": "sentimento", "alvo": ident, "valor": "misto"})
        self.assertEqual((fala()["original"], fala()["sentimento"], self.e.novas()), ("negativo", "misto", 1))
        self.e.desfaz("sentimento:" + ident)
        self.assertEqual(a_decidir(), 1)

    def outra_casa(self):
        """Mais uma casa publicada, com mais comentarios e endereco proprio."""
        d = Path(self.tmp.name)
        with (d / "mencoes.jsonl").open("a", encoding="utf-8") as f:
            for i in range(4):
                f.write("\n" + json.dumps(mencao("Boteco Azul", f"petisco bom numero {i}", post=f"b{i}")))
        r = json.loads((d / "restaurantes.json").read_text(encoding="utf-8"))
        r.append({"slug": "boteco azul", "unidades": [{**UNIDADE, "place_id": "pid2", "endereco": "Rua B, 2"}]})
        (d / "restaurantes.json").write_text(json.dumps(r), encoding="utf-8")
        self.e.recarrega()

    def publica(self):
        """O que o 3_geocode.py grava: os lugares e os enderecos que a pagina mostra."""
        (Path(self.tmp.name) / "restaurantes.json").write_text(json.dumps(
            [{"slug": k, "unidades": self.e.unidades(k)} for k in self.e.grupos]), encoding="utf-8")
        self.e.recarrega()

    def pids(self, k):
        return sorted(u["place_id"] for u in self.e.casa(k)["enderecos"])

    def test_junta_dois_lugares_e_desfaz_mesmo_depois_de_publicar(self):
        self.outra_casa()
        for publicado in (False, True):
            r = self.e.responde({"slug": "bar do ze", "tipo": "casa", "destino": "Boteco Azul", "fica": "este"})
            c = self.e.casa("bar do ze")  # menos citado, mas o nome escolhido fica
            self.assertEqual((r["slug"], c["nome"], c["n"], self.pids("bar do ze")), ("bar do ze", "Bar do Zé", 7, ["pid1", "pid2"]))
            self.assertNotIn("boteco azul", self.e.grupos)
            self.assertIn("faz parte de Bar do Zé", self.e.decididas()["por_aplicar"][0]["titulo"])
            if publicado:
                self.publica()
                self.assertEqual((self.e.casa("bar do ze")["n"], self.pids("bar do ze")), (7, ["pid1", "pid2"]))
            self.e.desfaz(r["id"])
            self.assertEqual((self.e.casa("boteco azul")["n"], self.pids("boteco azul"), self.pids("bar do ze")), (4, ["pid2"], ["pid1"]))
        # juntar de novo, agora no outro sentido
        r = self.e.responde({"slug": "bar do ze", "tipo": "casa", "destino": "boteco azul", "fica": "outro"})
        self.assertEqual((r["slug"], self.e.casa("boteco azul")["nome"], self.pids("boteco azul")), ("boteco azul", "Boteco Azul", ["pid1", "pid2"]))

    def test_nome_separado_depois_de_juntar_leva_o_endereco(self):
        self.outra_casa()
        self.e.responde({"slug": "bar do ze", "tipo": "casa", "destino": "Boteco Azul", "fica": "este"})
        self.publica()
        self.e.decide({"slug": "bar do ze", "tipo": "nome", "alvo": "boteco azul"})
        self.assertEqual((self.e.casa("boteco azul")["n"], self.pids("boteco azul"), self.pids("bar do ze")), (4, ["pid2"], ["pid1"]))

    def test_endereco_errado_vale_para_o_que_veio_na_juncao(self):
        self.outra_casa()
        self.e.responde({"slug": "bar do ze", "tipo": "casa", "destino": "Boteco Azul", "fica": "este"})
        self.e.decide({"slug": "bar do ze", "tipo": "endereco", "alvo": "pid2"})
        self.assertEqual(self.pids("bar do ze"), ["pid1"])

    def test_nao_junta_com_ele_mesmo_nem_com_quem_nao_existe(self):
        for destino in ("Bar do Zé", "Zé Burguer Teste", "Lugar Que Não Existe", ""):
            with self.assertRaises(revisar.Recusa):
                self.e.responde({"slug": "bar do ze", "tipo": "casa", "destino": destino})
        self.assertEqual(self.e.dados["decisoes"], [])

    def test_classificar_sem_refazer_tudo_da_o_mesmo_resultado(self):
        def foto():
            return self.e.lista(), self.e.casa("bar do ze"), self.e.decididas()
        falas = [f["id"] for f in self.e.casa("bar do ze")["falas"]]
        passos = [lambda i=i, v=v: self.e.responde({"slug": "bar do ze", "tipo": "sentimento", "alvo": i, "valor": v})
                  for i in falas for v in ("misto", "informacao", "negativo", "positivo")]
        passos.append(lambda: self.e.responde({"slug": "bar do ze", "tipo": "sentimento", "alvo": falas[0], "valor": "misto"}))
        passos.append(lambda: self.e.desfaz("sentimento:" + falas[0]))
        for passo in passos:
            with mock.patch.object(self.e, "monta", side_effect=AssertionError("refez tudo")):
                passo()
            rapido = foto()
            self.e.monta()
            self.assertEqual(rapido, foto())
            self.assertEqual(decisoes.carrega(self.e.arquivo)["decisoes"], self.e.dados["decisoes"])

    def gera(self):
        (Path(self.tmp.name) / "manifest.json").write_text(json.dumps({"generated_at": revisar.agora()}), encoding="utf-8")

    def test_numero_conta_so_o_que_falta_aplicar(self):
        def conta():
            d = self.e.decididas()
            self.assertEqual(self.e.lista()["novas"], len(d["por_aplicar"]))
            return [x["desfeita"] for x in d["por_aplicar"]], len(d["aplicadas"])
        ident = next(f["id"] for f in self.e.casa("bar do ze")["falas"] if f["texto"] == "caro demais")
        poe = lambda v: self.e.responde({"slug": "bar do ze", "tipo": "sentimento", "alvo": ident, "valor": v})
        self.assertEqual(poe("misto")["novas"], 1)
        self.assertEqual(conta(), ([False], 0))
        self.e.desfaz("sentimento:" + ident)  # nunca chegou ao site: nao sobra nada
        self.assertEqual(conta(), ([], 0))
        poe("misto")
        self.gera()
        self.assertEqual(conta(), ([], 1))
        poe("positivo")  # muda o que ja estava no site
        self.assertEqual(conta(), ([False], 0))
        self.e.desfaz("sentimento:" + ident)  # o site ainda tem "misto"
        self.assertEqual(conta(), ([True], 0))
        self.assertEqual(revisar.Estado().novas(), 1)  # continua depois de fechar o programa
        self.gera()
        self.assertEqual(conta(), ([], 0))

    def test_conferido_volta_se_aparecer_nome_novo(self):
        self.e.confere("bar do ze", True)
        self.assertTrue(self.e.casa("bar do ze")["conferido"])
        self.e.dados["conferidos"]["bar do ze"].remove("nome:ze burguer teste")
        self.assertFalse(self.e.casa("bar do ze")["conferido"])

    def test_servidor_so_atende_a_propria_pagina(self):
        s = revisar.cria_servidor(self.e, 0)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        casa = f"127.0.0.1:{s.server_port}"

        def pede(metodo, caminho, **h):
            c = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=10)
            c.request(metodo, caminho, body="{}" if metodo == "POST" else None, headers={"Host": casa, **h})
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        self.assertEqual(pede("GET", "/api/casas"), 200)
        self.assertEqual(pede("GET", "/api/casas", Host="malicioso.com"), 403)
        self.assertEqual(pede("GET", "/api/casas", Origin="https://malicioso.com"), 403)
        self.assertEqual(pede("GET", "/../revisar.py"), 404)
        self.assertEqual(pede("POST", "/api/config"), 403)
        self.assertEqual(pede("POST", "/api/config", **{"X-Revisao": "1", "Origin": "https://malicioso.com"}), 403)
        self.assertEqual(pede("POST", "/api/config", **{"X-Revisao": "1", "Origin": "http://" + casa}), 200)

    def test_configuracao_nunca_mostra_a_chave(self):
        cofre = types.SimpleNamespace(get_password=lambda s, n: "segredo-muito-secreto")
        with mock.patch.object(configuracao, "keyring", cofre), mock.patch.dict("os.environ"):
            for n in configuracao.CHAVES:
                revisar.os.environ.pop(n, None)
            texto = json.dumps(self.e.config())
        self.assertNotIn("segredo", texto)
        self.assertIn('"salva"', texto)

    def test_jev_de_um_lugar_so(self):
        self.e.decide({"slug": "bar do ze", "tipo": "lugar", "destino": "Casa Nova",
                       "alvo": next(f["id"] for f in self.e.casa("bar do ze")["falas"] if f["texto"] == "caro demais")})
        ids = {s for _, qs in self.e.falta_jev("bar do ze") for s in qs}
        todos = {s for _, qs in self.e.falta_jev() for s in qs}
        self.assertEqual({s.split("|")[0] for s in ids}, {"nome", "endereco", "opiniao"})
        self.assertEqual(len(ids), 4)  # 1 nome, 1 endereco e 2 comentarios; o de Casa Nova fica fora
        self.assertLess(ids, todos)
        # a resposta vale para os dois botoes: o conjunto nao paga de novo
        for _, qs in self.e.falta_jev("bar do ze"):
            for s, (h, _q) in qs.items():
                self.e.analise.dados["itens"][s] = {"p": 0.1, "h": h} if not s.startswith("opiniao") else {"v": "positivo", "p": 0.9, "h": h}
        self.assertEqual(self.e.casa("bar do ze")["jev"]["faltam"], 0)
        self.assertFalse(ids & {s for _, qs in self.e.falta_jev() for s in qs})
        with self.assertRaises(revisar.Recusa):
            self.e.falta_jev("nao existe")

    def test_endereco_da_api_exige_https(self):
        with mock.patch.object(configuracao, "salva") as salva:
            for ruim in ("http://exemplo.com/v1", "javascript:alert(1)", "https://a:b@exemplo.com", ""):
                with self.assertRaises(revisar.Recusa):
                    revisar.salva_config({"LLM_BASE_URL": ruim})
            salva.assert_not_called()


class Jev(unittest.TestCase):
    PEDIDO = ("estado", {"nome|a|b": ("h1", {"type": "noul"}), "fala|1": ("h2", {"type": "choice"})})

    def resposta(self, status, corpo=None):
        return types.SimpleNamespace(status_code=status, json=lambda: corpo)

    def test_le_respostas_e_tenta_de_novo_no_429(self):
        ok = self.resposta(200, {"answers": {"q0": {"type": "noul", "noul": 0.1},
                                             "q1": {"choice": "negativo", "probabilities": {"negativo": 0.9}}},
                                 "usage": {"input_tokens": 50}})
        with mock.patch("jev.requests.post", side_effect=[self.resposta(429), ok]):
            r, tokens = jev.pergunta("u", "k", "m", *self.PEDIDO, espera=lambda s: None)
        self.assertEqual(r["nome|a|b"], {"p": 0.9, "h": "h1"})
        self.assertEqual(r["fala|1"], {"v": "negativo", "p": 0.9, "h": "h2"})
        self.assertEqual(tokens, 50)

    def test_chave_recusada_para_na_hora(self):
        with mock.patch("jev.requests.post", return_value=self.resposta(401)) as p, self.assertRaises(jev.PararJev):
            jev.pergunta("u", "k", "m", *self.PEDIDO, espera=lambda s: None)
        self.assertEqual(p.call_count, 1)

    def fala(self, i, post="p1", **k):
        return {"id": f"opiniao|{i}", "casa": "Rong He", "trecho": "Rong he", "texto": "Fui no Rong he. Porção enorme.",
                "do_post": False, "post_id": post, "titulo": "Indicação de yakisoba", "post": "Quero um yakisoba bom.", **k}

    def test_vai_o_comentario_inteiro_com_o_post(self):
        (estado, qs), = jev.monta([], [self.fala(1), self.fala(2, do_post=True)], [])
        self.assertEqual((estado["post_title"], estado["post_text"]), ("Indicação de yakisoba", "Quero um yakisoba bom."))
        self.assertIn("Fui no Rong he. Porção enorme.", qs["opiniao|1"][1]["instructions"])
        self.assertIn("the post itself", qs["opiniao|2"][1]["instructions"])

    def test_um_pedido_por_post_sem_passar_do_limite(self):
        falas = [self.fala(i, "p1", texto="x" * 9000) for i in range(20)] + [self.fala(99, "p2")]
        pedidos = jev.monta([], falas, [])
        self.assertEqual(sum(len(q) for _, q in pedidos), 21)
        for estado, qs in pedidos:
            self.assertLessEqual(len(json.dumps([estado, [q for _, q in qs.values()]])), jev.LETRAS_POR_PEDIDO + 2000)
        # a divisao em lotes nao muda o que ja foi respondido e pago
        sozinho, = jev.monta([], falas[:1], [])
        self.assertEqual(sozinho[1]["opiniao|0"][0], pedidos[0][1]["opiniao|0"][0])

    def test_resposta_do_prompt_antigo_e_descartada(self):
        with tempfile.TemporaryDirectory() as p:
            f = Path(p) / "s.json"
            f.write_text(json.dumps({"itens": {"fala|1": {"v": "misto"}, "nome|a|b": {"p": 0.1}}, "tokens": 9}), encoding="utf-8")
            self.assertEqual(jev.carrega(f), {"itens": {"nome|a|b": {"p": 0.1}}, "tokens": 9})

    def test_nao_pergunta_o_que_ja_sabe(self):
        self.assertEqual(jev.falta([self.PEDIDO], {"nome|a|b": {"h": "h1"}, "fala|1": {"h": "h2"}}), [])
        self.assertEqual(list(jev.falta([self.PEDIDO], {"nome|a|b": {"h": "mudou"}, "fala|1": {"h": "h2"}})[0][1]), ["nome|a|b"])


if __name__ == "__main__":
    unittest.main()
