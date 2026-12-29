"""Testes do match e do geocode. Nao fazem rede: python -m unittest discover testes"""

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

import revisao
from bairros import do_endereco, interpreta
from casamento import ACEITA, decide_unidades, semelhanca_nome, unidade_da_mencao

geo = importlib.import_module("3_geocode")


def cand(nome, endereco="R. X, 1 - Centro, São Paulo", **extra):
    return {"nome": nome, "endereco": endereco, "lat": -23.55, "lon": -46.64,
            "tipos": ["restaurant"], "fechado": False, "place_id": nome + endereco,
            "primary_type": None, **extra}


class Correcoes(unittest.TestCase):
    def grupos(self):
        def m(casa, citacao, post="abc1"):
            return {"restaurante": casa, "citacao": citacao, "sentimento": "negativo",
                    "post_url": f"https://www.reddit.com/r/ComiEmSP/comments/{post}/titulo/"}
        return {"z deli": [m("Z Deli", "O sanduíche é bom demais, voltarei!"), m("Z Deli", "Caro."),
                           m("Zdeli", "Melhor que o do vizinho, sem dúvida")],
                "osnir": [m("Osnir", "Melhor que o do vizinho, sem dúvida"), m("Osnir", "Caro.", "abc2")]}

    def corrige(self, **linha):
        g = self.grupos()
        n, avisos = revisao.corrige_sentimentos(g, [{"sentimento": "Positivo", **linha}], {"osnir": "Osnir Burger"})
        return n, len(avisos), [(k, i) for k, v in g.items() for i, m in enumerate(v)
                                if m["sentimento"] == "positivo"]

    def test_acha_o_comentario(self):
        certo = (1, 0, [("z deli", 0)])
        self.assertEqual(self.corrige(citacao="o sanduiche e bom demais voltarei"), certo)
        self.assertEqual(self.corrige(citacao="sanduíche é bom demais"), certo)
        self.assertEqual(self.corrige(citacao="Melhor que o do vizinho, sem dúvida", restaurante="Osnir Burger"),
                         (1, 0, [("osnir", 0)]))
        self.assertEqual(self.corrige(citacao="Caro.", link="https://reddit.com/r/ComiEmSP/comments/abc2/x/"),
                         (1, 0, [("osnir", 1)]))

    def test_na_duvida_avisa_e_nao_mexe(self):
        for linha in [{"citacao": "Melhor que o do vizinho, sem dúvida"}, {"citacao": "Caro."},
                      {"citacao": "bom"}, {"citacao": ""}, {"citacao": "não existe em lugar nenhum"},
                      {"citacao": "Caro.", "restaurante": "Outro"}, {"citacao": "Caro.", "link": "reddit.com"},
                      {"citacao": "O sanduíche é bom demais, voltarei!", "sentimento": "otimo"}]:
            self.assertEqual(self.corrige(**linha), (0, 1, []), linha)

    def test_planilha_nova_nasce_vazia_e_nao_apaga(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "correcoes.csv"
            revisao.cria_correcoes(p)
            self.assertEqual(revisao.le(p), [])
            with p.open("a", encoding="utf-8") as f:
                f.write("misto;Osnir;Caro.;\n")
            revisao.cria_correcoes(p)
            self.assertEqual(revisao.le(p)[0]["restaurante"], "Osnir")


class Nomes(unittest.TestCase):
    def test_mesma_casa(self):
        for a, b in [("Z Deli", "Zdeli"), ("Z Deli", "Z Deli Sandwich Shop"),
                     ("Osnir", "Osnir Hamburger"), ("Mug", "Mug São Paulo"), ("Syria", "Restaurante Syria"),
                     ("Ikkousha", "Ikkousha Tonkotsu Ramen"), ("Estadão", "Estadão Bar & Lanches"),
                     ("Outback", "Outback Steakhouse"), ("Família Mancini", "Famiglia Mancini"),
                     ("Carlos Bakery", "Carlo's Bakery"), ("Los Dos", "LosDos Cantina"), ("Cantina Los Dos", "LosDos Cantina"),
                     ("Paul's Boutique", "Pauls Boutique"),
                     ("Aska", "Restaurante Lamen ASKA"), ("89°C Coffee Station", "89ºC Coffee Station"),
                     ("Modern Mamma Osteria", "MOMA ITAIM - Modern Mamma Osteria"),
                     ("Fuego Celeste", "Parrillada Fuego Celeste - Unidade Moema"),
                     ("Divina Increnca", "Pizza Artesanal Divina Increnca"), ("Braciera", "La Braciera Pizzaria")]:
            self.assertGreaterEqual(semelhanca_nome(a, b), ACEITA, (a, b))

    def test_casas_diferentes(self):
        for a, b in [("Bella Paulista", "Café Mota"), ("Brim", "Brimo"),
                     ("Bar do João", "Padaria do João"), ("Pizza da Mooca", "Padaria Mooca"),
                     ("Dona Lina", "Dona Linda"), ("The Pitchers", "The Coffee"),
                     ("Sushi Vaz", "Restaurante Sushi Bar"), ("São Carlos Lanches", "Carlos Pizza"), ("Aero Lanches", "Euro Lanches"),
                     ("Vila Palazzo", "Via Palazzo"), ("Santana", "Santana Doces do Zé"),
                     ("Paris", "Paris 6"), ("Los Dos", "Los 3 Amigos"), ("Bar", "Café"), ("Copacabana", "R. Copacabana"),
                     ("Bráz", "Bráz Elettrica"), ("Flor", "Padaria Flor da Represa"),
                     ("Notorious Fish", "DELIVERY Notorious Fish (restaurante não é aqui!)"),
                     ("Sal Gastronomia", "Flor de Sal Gastronomia"), ("Restaurante Peruano", "Rinconcito Peruano"),
                     ("Raw Burger", "Rap Burguer")]:
            self.assertLess(semelhanca_nome(a, b), ACEITA, (a, b))

    def test_endereco_nao_cria_semelhanca(self):
        for a, b, e in [("Pizza da Mooca", "Grill da Mooca", "R. Y - Mooca"),
                        ("Santana Bar", "Santana Carnes", "R. Y - Santana"),
                        ("Dama", "Bela Dama", "R. Bela Cintra, 1"),
                        ("Maria João", "Maria dos Pães", "R. João Z - Centro")]:
            self.assertLess(semelhanca_nome(a, b, e), ACEITA, (a, b))

    def test_bairro_explica_sobra(self):
        self.assertGreaterEqual(
            semelhanca_nome("Sukiya", "Sukiya Liberdade", "R. Y - Liberdade"), ACEITA)
        self.assertGreaterEqual(
            semelhanca_nome("Cho Sun Galbi", "Churrascaria Cho Sun Gal Bi Liberdade", "R. Y - Liberdade"), ACEITA)


class Bairros(unittest.TestCase):
    def test_padroniza(self):
        for texto, nome in [("Itaim", "Itaim Bibi"), ("Bexiga", "Bixiga"), ("Av. Paulista", "Paulista"),
                            ("Santa Cecilia", "Santa Cecília"), ("Vila Buarque/Santa Cecília", "Vila Buarque"),
                            ("região da Rua Augusta", "Augusta"), ("Alameda Santos", "Alameda Santos"),
                            ("Ferrazópolis, São Bernardo do Campo", "São Bernardo do Campo")]:
            self.assertEqual(interpreta(texto).nome, nome, texto)

    def test_vago_ou_duplo_nao_vira_bairro(self):
        for texto in ("Zona Norte", "Moema e Perdizes", "São Paulo", "", None, "Xyz"):
            self.assertIsNone(interpreta(texto), texto)

    def test_bairro_do_endereco(self):
        self.assertEqual(do_endereco("R. A, 1 - Lj 2 - Mooca, São Paulo - SP, 0-0, Brasil"), "Mooca")
        self.assertEqual(do_endereco("R. A, 1 - Centro, Santo André - SP, 0-0"), "Santo André")
        self.assertIsNone(do_endereco(None))


LIBERDADE, MOOCA = (-23.5580, -46.6350), (-23.5600, -46.5990)


def em(ponto, nome="Sukiya", **extra):
    return cand(nome, lat=ponto[0], lon=ponto[1], place_id=f"{nome}{ponto}", **extra)


class Unidades(unittest.TestCase):
    def decide(self, bairros, cs, **kw):
        return decide_unidades("Sukiya", [interpreta(b) for b in bairros], cs, lambda c: True, **kw)

    def test_citada_e_confirmada_e_a_outra_provavel(self):
        us, rev = self.decide(["Liberdade"], [em(MOOCA), em(LIBERDADE)])
        self.assertEqual([(u["lat"], u["status"]) for u in us],
                         [(LIBERDADE[0], "confirmado"), (MOOCA[0], "provavel")])
        self.assertEqual(rev, [])
        self.assertEqual(unidade_da_mencao(interpreta("Mooca"), us), 1)
        self.assertIsNone(unidade_da_mencao(None, us))
        self.assertEqual(unidade_da_mencao(None, us[:1]), 0)

    def test_bairro_divergente_vai_para_revisao_e_decisao_vale(self):
        us, rev = self.decide(["Pinheiros"], [em(MOOCA)])
        self.assertEqual((us, rev[0]["motivo"]), ([], "bairro diferente do citado"))
        pid = rev[0]["place_id"]
        self.assertEqual(self.decide(["Pinheiros"], [em(MOOCA)], aprovados={pid})[0][0]["status"], "confirmado")
        self.assertEqual(self.decide(["Pinheiros"], [em(MOOCA)], recusados={pid}), ([], []))

    def test_bairro_pouco_citado_nao_contradiz(self):
        us, _ = self.decide(["Pinheiros"], [em(MOOCA)], bairro_firme=False)
        self.assertEqual(us[0]["status"], "provavel")

    def test_descarta_rua_fechado_e_nome_de_outra_casa(self):
        self.assertEqual(self.decide([], [em(MOOCA, tipos=["route"])]), ([], []))
        self.assertEqual(self.decide([], [em(MOOCA, fechado=True)])[1][0]["motivo"], "fechado definitivamente")
        self.assertEqual(self.decide([], [em(MOOCA, nome="Café Mota")]), ([], []))

    def test_rede_enorme(self):
        muitas = [em((-23.50 - i / 100, -46.80)) for i in range(12)]
        us, rev = self.decide([], muitas)
        self.assertEqual((us, rev), ([], [{"enderecos_iguais": 12}]))
        us, rev = self.decide([], muitas, aprovados={muitas[3]["place_id"]})
        self.assertEqual(([u["place_id"] for u in us], rev), ([muitas[3]["place_id"]], []))
        us, _ = self.decide(["Mooca"], muitas + [em(MOOCA), em((MOOCA[0] + .012, MOOCA[1]))])
        self.assertEqual(len(us), 1)


class Nomes2(unittest.TestCase):
    def test_sugere_mas_nao_junta(self):
        pares = {(a, b) for a, b, _ in revisao.nomes_parecidos(
            {"holy burger": 9, "holly burger": 1, "osnir": 9, "osnir hamburger": 5, "aska": 3})}
        self.assertEqual(pares, {("holy burger", "holly burger"), ("osnir", "osnir hamburger")})

    def test_planilha_guarda_decisao_e_le_excel(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.csv"
            linha = {"manter": "=Açaí", "juntar": "B", "slug_manter": "acai", "slug_juntar": "b"}
            revisao.escreve(p, revisao.CAMPOS_NOMES, [linha], revisao.id_nomes)
            texto = p.read_text(encoding="utf-8-sig")
            self.assertIn("'=Açaí", texto)
            p.write_bytes(texto.replace("\n;", "\nNão;", 1).encode("cp1252"))
            self.assertEqual(revisao.escreve(p, revisao.CAMPOS_NOMES, [linha], revisao.id_nomes), 0)
            self.assertEqual([revisao.decisao(x) for x in revisao.le(p)], ["n"])


class Pipeline(unittest.TestCase):
    """Roda main() inteiro numa pasta temporaria, com o Google simulado."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = d = Path(self.tmp.name)
        men = ([("Halim", "Paraíso")] * 5 + [("Bella Paulista", None)] * 4 + [("Raro", None)]
               + [("Holy Burger", None)] * 3 + [("Holly Burger", None)] + [("Shin Zushi", None), ("Shinzushi", None)])
        (d / "mencoes.jsonl").write_text("\n".join(json.dumps(
            {"restaurante": n, "bairro": b, "sentimento": "positivo", "confianca": "alta"})
            for n, b in men), encoding="utf-8")
        for nome, valor in dict(
            DIR=d, PUBLIC_DIR=d, ENTRADA=d / "mencoes.jsonl", SAIDA=d / "restaurantes.json",
            CACHE=d / "geocache.json", CONTADOR=d / "consultas_google.json", OVERRIDES=d / "o.json", MANIFESTO=d / "m.json",
            GOOGLE_API_KEY="teste", INTERVALO_GOOGLE=0, consultas_feitas=0).items():
            p = mock.patch.object(geo, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def roda(self, *args, status=200):
        def post(url, headers, json, timeout):
            nome = "Halim" if "Halim" in json["textQuery"] else "Café Mota"
            return mock.Mock(status_code=status, text="erro", json=lambda: {"places": [{
                "id": nome, "displayName": {"text": nome}, "types": ["restaurant"],
                "formattedAddress": "R. X, 1 - Paraíso, São Paulo - SP",
                "location": {"latitude": -23.575, "longitude": -46.645}}]})
        geo.consultas_feitas = 0
        with mock.patch.object(geo.requests, "post", side_effect=post) as p, \
                mock.patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(io.StringIO()):
            geo.main()
        saida = json.loads((self.d / "restaurantes.json").read_text(encoding="utf-8"))
        return p.call_count, {r["nome"]: r for r in saida}

    def test_fluxo_completo(self):
        n, r = self.roda()
        self.assertEqual(n, 3)  # Halim, Bella Paulista e Holy Burger; o resto fica abaixo de 3
        u = r["Halim"]["unidades"][0]
        self.assertEqual((u["bairro"], u["status"], u["n_mencoes"]), ("Paraíso", "confirmado", 5))
        self.assertEqual(r["Halim"]["lat"], -23.575)
        self.assertEqual(r["Bella Paulista"]["unidades"], [])
        self.assertEqual(r["Shin Zushi"]["n_mencoes"], 2)
        self.assertEqual(self.roda()[0], 0)  # tudo do cache

        p = self.d / geo.REVISAO_NOMES
        p.write_text(p.read_text(encoding="utf-8-sig").replace("\n;Holy", "\ns;Holy"), encoding="utf-8")
        r = self.roda()[1]
        self.assertEqual(r["Holy Burger"]["n_mencoes"], 4)
        self.assertNotIn("Holly Burger", r)

    def test_nome_em_duas_linhas_e_endereco_do_nome_juntado(self):
        """Halim engole os dois nomes, e o endereco aprovado para um deles vem junto."""
        self.roda()
        cab = ";".join(revisao.CAMPOS_NOMES)
        (self.d / geo.REVISAO_NOMES).write_text(
            f"{cab}\ns;;;;;;;;halim;holly burger\ns;;;;;;;;holy burger;holly burger\n", encoding="utf-8")
        cab = ";".join(revisao.CAMPOS_LUGARES)
        (self.d / geo.REVISAO_LUGARES).write_text(
            f"{cab}\ns;;;;;;;;holy burger;Café Mota\n", encoding="utf-8")
        r = self.roda()[1]
        self.assertEqual(r["Halim"]["n_mencoes"], 9)
        self.assertNotIn("Holy Burger", r)
        self.assertEqual({u["place_id"] for u in r["Halim"]["unidades"]}, {"Halim", "Café Mota"})

    def test_rede_sem_bairro_avisa_no_site_e_nao_na_planilha(self):
        def muitos(*_):
            return [], [{"enderecos_iguais": 12}]
        with mock.patch.object(geo, "decide_unidades", side_effect=muitos):
            r = self.roda()[1]
        self.assertEqual(r["Halim"]["enderecos_iguais"], 12)
        self.assertEqual(revisao.le(self.d / geo.REVISAO_LUGARES), [])
        self.assertNotIn("enderecos_iguais", r["Raro"])
        self.assertEqual(self.roda("--offline")[1]["Halim"]["enderecos_iguais"], 12)

    def test_limite_e_chave_recusada_param_na_hora(self):
        self.assertEqual(self.roda("--limite", "1")[0], 1)
        (self.d / "geocache.json").unlink()
        self.assertEqual(self.roda(status=403)[0], 1)

    def usadas(self):
        return json.loads((self.d / "consultas_google.json").read_text(encoding="utf-8"))

    def test_trava_mensal_soma_execucoes_e_mantem_o_cache(self):
        mes = geo.mes_google()
        self.assertEqual(self.roda("--limite", "1")[0], 1)
        n, r = self.roda("--limite-mes", "2", "--do-zero")  # Halim ja esta guardado
        self.assertEqual((n, self.usadas()), (1, {mes: 2}))
        self.assertEqual(r["Halim"]["lat"], -23.575)
        n, r = self.roda("--limite-mes", "2", "--do-zero")
        self.assertEqual((n, r["Halim"]["lat"]), (0, -23.575))
        with mock.patch.object(geo, "mes_google", return_value="2099-01"):
            self.assertEqual(self.roda("--limite-mes", "2")[0], 1)  # mes novo libera

    def test_cache_vale_depois_da_trava(self):
        self.roda()
        cache = json.loads((self.d / "geocache.json").read_text(encoding="utf-8"))
        primeira = next(k for k in cache if "Halim" in k)
        cache = {k: v for k, v in cache.items() if k != primeira}
        cache[next(k for k in cache if "Bella" in k)]["lugares"] = [{
            "nome": "Bella Paulista", "endereco": "R. Y, 2 - Consolação, São Paulo - SP", "lat": -23.556,
            "lon": -46.661, "tipos": ["restaurant"], "fechado": False, "place_id": "b", "primary_type": None}]
        (self.d / "geocache.json").write_text(json.dumps(cache), encoding="utf-8")
        n, r = self.roda("--limite-mes", "0", "--do-zero")
        self.assertEqual((n, r["Halim"]["unidades"]), (0, []))
        self.assertEqual(r["Bella Paulista"]["lat"], -23.556)

    def test_contador_ilegivel_nao_consulta(self):
        (self.d / "consultas_google.json").write_text("x", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.roda()

    def test_falha_preserva_e_do_zero_descarta(self):
        self.roda()
        (self.d / "geocache.json").unlink()
        self.assertEqual(self.roda(status=403)[1]["Halim"]["lat"], -23.575)
        self.assertIsNone(self.roda("--do-zero", status=403)[1]["Halim"]["lat"])


class Empate(unittest.TestCase):
    def test_deterministico(self):
        self.assertEqual(geo.escolhe_mais_frequente(["b", "a", "a", "b"]), "b")
        self.assertEqual(Counter(["b", "a"]).most_common(1)[0][0], "b")


if __name__ == "__main__":
    unittest.main()
