#!/usr/bin/env python3
"""
Pagina de revisao: corrige classificacoes, move comentarios, separa nomes e recusa
enderecos. Roda so neste computador e nao faz parte do site publicado.

    python revisar.py            # abre http://127.0.0.1:8010
    python revisar.py --porta 8020 --nao-abrir

As decisoes vao para decisoes.json, na pasta privada, e valem em toda atualizacao.
"""

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timezone
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

import configuracao
import decisoes
import jev
import revisao
import textos
from casamento import ACEITA, semelhanca_nome
from decisoes import chave

geo = importlib.import_module("3_geocode")
RAIZ = Path(__file__).resolve().parent
PAGINA = RAIZ / "pagina_revisao"
ARQUIVOS = {
    "/": ("index.html", "text/html"),
    "/revisar.js": ("revisar.js", "text/javascript"),
    "/revisar.css": ("revisar.css", "text/css"),
}
SUSPEITA = 0.5       # chance de ser outro lugar a partir da qual o Jev levanta a mao


class Recusa(Exception):
    """Pedido que nao da para atender; a mensagem aparece na pagina."""


def agora():
    return datetime.now(timezone.utc).isoformat()


class Estado:
    def __init__(self):
        self.trava = threading.RLock()
        self.arquivo = geo.DIR / decisoes.ARQUIVO
        self.dados = decisoes.carrega(self.arquivo)
        self.analise = jev.Analise(geo.DIR / "sugestoes_jev.json")
        self.posts, self.posts_de, self.inteiros = {}, None, {}
        self.ocupado = threading.Lock()  # uma geracao por vez
        self.recarrega()

    # ─── dados ────────────────────────────────────────────
    def recarrega(self):
        """Le do disco o que os scripts produzem."""
        with self.trava:
            self.cruas, _ = geo.le_mencoes()
            arq = geo.DIR / "posts.jsonl"
            de = arq.stat().st_mtime_ns if arq.exists() else None
            if de != self.posts_de:
                self.posts, self.posts_de, self.inteiros = textos.carrega(arq), de, {}
            self.publicado = geo.carrega_restaurantes_anteriores()
            self.google = {c["place_id"]: c for v in geo.carrega_cache().values() if isinstance(v, dict)
                           for c in v.get("lugares", []) if c.get("place_id")}
            self.monta()

    def monta(self):
        """Refaz as juncoes com as decisoes atuais, pela mesma funcao do 3_geocode.py."""
        with self.trava:
            self.overrides = geo.carrega_overrides()
            revisados = geo.carrega_revisados()
            self.a = geo.agrupa(self.overrides, revisados, self.dados, [dict(m) for m in self.cruas])
            self.grupos = self.a["grupos"]
            self.anteriores = geo.herda_anteriores(self.grupos, dict(self.publicado))
            decididos = {(self.a["acha"](d["slug"]), d["place_id"])
                         for d in self.dados["decisoes"] if d["tipo"] == "endereco"}
            self.pendentes = defaultdict(list)
            for x in revisao.le(geo.DIR / geo.REVISAO_LUGARES):
                k, pid = self.a["acha"](x["slug"].lstrip("'")), x["place_id"].lstrip("'")
                if not revisao.decisao(x) and (k, pid) not in decididos and pid in self.google:
                    self.pendentes[k].append({**x, "place_id": pid})
            self.por_id = defaultdict(list)
            for ms in self.grupos.values():
                for m in ms:
                    self.por_id[m["_id"]].append(m)

    def nome(self, k):
        return geo.aplica_override_nome(
            k, geo.escolhe_mais_frequente([m["restaurante"] for m in self.grupos[k]]),
            self.overrides["places"].get(k, {}))

    def unidades(self, k):
        us = geo.unidades_anteriores(self.anteriores.get(k))
        return geo.ajusta_unidades(us, self.a["enderecos"][k]) if k in self.a["enderecos"] else us

    def variantes(self, k, nome=None):
        """Nomes juntados a casa: [{chave, nome, n}], fora o principal."""
        nome = nome or self.nome(k)
        por = defaultdict(Counter)
        for m in self.grupos[k]:
            por[chave(m["restaurante"])][m["restaurante"]] += 1
        return sorted(({"chave": c, "nome": n.most_common(1)[0][0], "n": sum(n.values())}
                       for c, n in por.items() if c not in (k, chave(nome))),
                      key=lambda x: (-x["n"], x["chave"]))

    def marca(self, k, nomes, unidades):
        return sorted({"nome:" + n["chave"] for n in nomes} | {"endereco:" + str(u.get("place_id")) for u in unidades})

    def sugestao(self, sid):
        with self.analise.trava:
            return self.analise.dados["itens"].get(sid)

    def discordancia(self, m):
        """O que o Jev respondeu, se for diferente da classificacao que veio da extracao."""
        s = self.sugestao(jev.id_fala(m["_id"]))
        return {"valor": s["v"], "p": s["p"]} if s and s["v"] != m["_base"] else None

    # ─── o que a pagina mostra ────────────────────────────
    def a_decidir(self, k):
        return sum("_sentimento" not in m and self.discordancia(m) is not None for m in self.grupos[k])

    def lista(self):
        with self.trava:
            r = []
            for k, ms in self.grupos.items():
                nome = self.nome(k)
                nomes, us = self.variantes(k, nome), self.unidades(k)
                ps = [s["p"] for s in [self.sugestao(jev.id_nome(nome, n["chave"])) for n in nomes]
                      + [self.sugestao(jev.id_endereco(nome, u["place_id"])) for u in us] if s]
                # sem o Jev, comeca pelo que menos se parece com o nome principal
                palpite = max([1 - semelhanca_nome(nome, n["nome"]) for n in nomes
                               if semelhanca_nome(nome, n["nome"]) < ACEITA] or [0])
                marca = self.marca(k, nomes, us)
                r.append({
                    "slug": k, "nome": nome, "n": len(ms), "nomes": len(nomes), "enderecos": len(us),
                    "suspeitas": sum(p >= SUSPEITA for p in ps), "falas": self.a_decidir(k),
                    "pendentes": len(self.pendentes.get(k, [])),
                    "conferido": k in self.dados["conferidos"] and set(marca) <= set(self.dados["conferidos"][k]),
                    "peso": [sum(p >= SUSPEITA for p in ps), max(ps or [0]), len(self.pendentes.get(k, [])), palpite, len(ms)],
                })
            r.sort(key=lambda x: ([-p for p in x["peso"]], x["slug"]))
            for x in r:
                del x["peso"]
            return {"casas": r, "novas": self.novas()}

    @staticmethod
    def gerado():
        """Quando os dados do site foram gerados pela ultima vez."""
        try:
            return json.loads(geo.MANIFESTO.read_text(encoding="utf-8"))["generated_at"]
        except (OSError, ValueError, KeyError):
            return ""

    @staticmethod
    def muda_o_site(d):
        return d["tipo"] != "sentimento" or d["valor"] != d.get("de")

    def por_aplicar(self):
        """(decisoes, desfeitas) que ainda nao chegaram aos dados do site.
        Desfazer o que ja esta no site tambem e uma mudanca por aplicar."""
        g, atuais = self.gerado(), {(d["tipo"], d["alvo"]) for d in self.dados["decisoes"]}
        return ([d for d in self.dados["decisoes"] if d["em"] > g and self.muda_o_site(d)],
                [d for d in self.dados["desfeitas"] if d["desfeita_em"] > g and (d["tipo"], d["alvo"]) not in atuais])

    def novas(self):
        return sum(map(len, self.por_aplicar()))

    def _poe(self, lista):
        """Troca a lista de decisoes e guarda as que o site ja usa e sairam dela."""
        g = self.gerado()
        desfeitas = [d for d in self.dados["desfeitas"] if d["desfeita_em"] > g]
        ficam, guardadas = {id(d) for d in lista}, {(d["tipo"], d["alvo"]) for d in desfeitas}
        desfeitas += [{**d, "desfeita_em": agora()} for d in self.dados["decisoes"]
                      if id(d) not in ficam and d["em"] <= g and self.muda_o_site(d) and (d["tipo"], d["alvo"]) not in guardadas]
        self.dados.update(decisoes=lista, desfeitas=desfeitas)

    def inteiro(self, m):
        """O comentario completo de onde saiu o trecho, com o trecho separado."""
        if m["_id"] not in self.inteiros:
            self.inteiros[m["_id"]] = textos.procura(self.posts.get(str(m.get("post_id"))), m.get("citacao"))
        return self.inteiros[m["_id"]]

    def posts_de_falas(self, ms):
        """{id: {titulo, texto}} dos posts citados, uma vez cada."""
        r = {}
        for i in {str(m.get("post_id")) for m in ms}:
            p = self.posts.get(i)
            if p:
                r[i] = {"titulo": unescape(p.get("titulo") or ""), "texto": unescape(p.get("texto") or "")}
        return r

    def casa(self, k):
        with self.trava:
            if k not in self.grupos:
                raise Recusa("Esse lugar não existe mais. A lista foi atualizada.")
            ms, nome = self.grupos[k], self.nome(k)
            us = self.unidades(k)
            r = geo.monta_restaurante(k, ms, us, self.overrides["places"].get(k, {}))
            nomes = self.variantes(k, nome)
            for n in nomes:
                s = self.sugestao(jev.id_nome(nome, n["chave"]))
                n["jev"] = s and s["p"]
            enderecos = []
            for u in r["unidades"]:
                s = self.sugestao(jev.id_endereco(nome, u["place_id"]))
                enderecos.append({
                    "place_id": u["place_id"], "nome": (self.google.get(u["place_id"]) or {}).get("nome"),
                    "endereco": u["endereco"], "status": u["status"], "n": u["n_mencoes"], "jev": s and s["p"]})
            falas = [{
                "id": m["_id"], "texto": m.get("citacao"), "inteiro": self.inteiro(m), "post_id": str(m.get("post_id")), "sentimento": m.get("sentimento"),
                "nome": m.get("_de") or m["restaurante"], "chave": chave(m["restaurante"]), "bairro": m.get("bairro"),
                "post": m.get("post_titulo"), "url": m.get("post_url"),
                "movido": "_destino" in m, "decidido": "_sentimento" in m, "original": m["_base"],
                "jev": self.discordancia(m),
            } for m in ms]
            falas.sort(key=lambda f: (-f["jev"]["p"] if f["jev"] else 0, f["texto"] is None))
            marca = self.marca(k, nomes, us)
            return {
                "slug": k, "nome": nome, "n": len(ms), "positivas": r["positivas"], "mistas": r["mistas"],
                "negativas": r["negativas"], "informativas": r.get("informativas", 0),
                "principal": len(ms) - sum(n["n"] for n in nomes), "nomes": nomes, "enderecos": enderecos,
                "pendentes": [{"place_id": x["place_id"], "nome": x["nome_no_mapa"].lstrip("'"),
                               "endereco": x["endereco"].lstrip("'"), "motivo": x["motivo"]}
                              for x in self.pendentes.get(k, [])],
                "falas": falas, "posts": self.posts_de_falas(ms),
                "jev": {"faltam": len(self.falta_jev(k)), "rodando": self.analise.rodando},
                "conferido": k in self.dados["conferidos"] and set(marca) <= set(self.dados["conferidos"][k]),
            }

    def decididas(self):
        with self.trava:
            nomes = {"positivo": "elogio", "misto": "dividido", "negativo": "crítica", "informacao": "só informação"}

            def descreve(d):
                cit = f"“{d['citacao']}”" if d.get("citacao") else "Comentário sem trecho"
                tipo, titulo, detalhe = {
                    "sentimento": lambda: ("Classificação", f"{d['casa']}: " + (
                        f"mantido como {nomes[d['valor']]}" if d.get("de") == d["valor"]
                        else f"de {nomes.get(d.get('de'), d.get('de'))} para {nomes[d['valor']]}"), cit),
                    "lugar": lambda: (("Comentário movido", f"De {d['casa']} para {d['destino']}", cit) if d.get("destino")
                                      else ("Comentário removido", f"Saiu de {d['casa']}", cit)),
                    "nome": lambda: ("Nome separado", f"{d['nome']} saiu de {d['casa']}",
                                     "Virou um lugar próprio" if chave(d["destino"]) == d["alvo"] else f"Foi para {d['destino']}"),
                    "casa": lambda: ("Lugares juntados", f"{d['casa']} agora faz parte de {d['destino']}",
                                     {0: "Não trouxe endereço novo", 1: "Trouxe 1 endereço"}.get(
                                         len(d["unidades"]), f"Trouxe {len(d['unidades'])} endereços")),
                    "endereco": lambda: (("Endereço aceito" if d.get("aceito") else "Endereço errado"),
                                         f"{d.get('nome') or d['casa']}: {d['casa']}", d["unidade"].get("endereco") or ""),
                }[d["tipo"]]()
                return {"id": d["tipo"] + ":" + d["alvo"], "tipo": tipo, "titulo": titulo, "detalhe": detalhe,
                        "em": d.get("desfeita_em") or d["em"], "desfeita": "desfeita_em" in d}
            novas, desfeitas = self.por_aplicar()
            faltam = {id(d) for d in novas}
            return {"por_aplicar": sorted(map(descreve, novas + desfeitas), key=lambda x: x["em"], reverse=True),
                    "aplicadas": [descreve(d) for d in reversed(self.dados["decisoes"]) if id(d) not in faltam], "avisos": self.a["avisos"] + self.a["avisos_correcoes"]}

    # ─── decisoes ─────────────────────────────────────────
    def grava(self):
        geo.DIR.mkdir(parents=True, exist_ok=True)
        geo.escreve_json_atomico(self.arquivo, self.dados)

    def _troca(self, nova=None, sai=None, confere=None):
        """Aplica, confere e so entao grava. Se nao deu o efeito pedido, volta atras."""
        fora = sai or (nova["tipo"], nova["alvo"])
        self._aplica([d for d in self.dados["decisoes"] if (d["tipo"], d["alvo"]) != fora] + ([nova] if nova else []), confere)

    def _aplica(self, lista, confere=None):
        antes = dict(self.dados)
        self._poe(lista)
        try:
            self.monta()
            if confere:
                confere()
            self.grava()
        except Exception:
            self.dados.update(antes)
            self.monta()
            raise

    def _classifica(self, alvo, nova=None):
        """Troca so a classificacao: nao muda quem esta em cada lugar, entao nao refaz as juncoes."""
        ms = self.por_id.get(alvo)
        if not ms:  # o trecho mudou desde a decisao; so a conta completa acha o comentario
            return self._troca(nova, sai=("sentimento", alvo))
        antes = dict(self.dados)
        self._poe([d for d in self.dados["decisoes"] if (d["tipo"], d["alvo"]) != ("sentimento", alvo)] + ([nova] if nova else []))
        try:
            self.grava()
        except Exception:
            self.dados.update(antes)
            raise
        for m in ms:
            if nova:
                m["_sentimento"] = nova["valor"]
            else:
                m.pop("_sentimento", None)
            m["sentimento"] = m.get("_sentimento", m["_base"])

    def responde(self, p):
        """Decide e devolve so o que a pagina precisa para se atualizar."""
        with self.trava:
            r = self.decide(p) or {}
            if p["tipo"] == "sentimento":
                r["falas"] = self.a_decidir(p["slug"])
            return {"ok": True, "novas": self.novas(), **r}

    def _junta(self, k, destino, fica_este):
        """Um lugar inteiro passa a fazer parte de outro, com comentarios e enderecos."""
        c = chave(destino)
        outro = next((x for x in self.grupos if chave(self.nome(x)) == c), None) or self.a["acha"](destino)
        if outro not in self.grupos:
            raise Recusa(f"Não achei “{destino}”. Escolha um lugar da lista.")
        if outro == k:
            raise Recusa(f"“{destino}” já faz parte deste lugar.")
        a, b = (outro, k) if fica_este else (k, outro)
        tem = {u.get("place_id") for u in self.unidades(b)}
        campos = ("bairro", "endereco", "lat", "lon", "place_id", "primary_type", "fonte", "status")
        us = [{x: u.get(x) for x in campos} for u in self.unidades(a) if u.get("place_id") and u["place_id"] not in tem]
        nova = {"tipo": "casa", "alvo": a, "casa": self.nome(a), "em": agora(),
                "destino": self.nome(b), "para": b, "unidades": us}
        # um endereco que chega com o outro lugar deixa de estar recusado aqui
        saem = {("casa", a)} | {("endereco", f"{b}|{u['place_id']}") for u in us}

        def juntou():
            if a in self.grupos or self.a["acha"](a) != b:
                raise Recusa("Não consegui juntar esses lugares.")
        self._aplica([d for d in self.dados["decisoes"] if (d["tipo"], d["alvo"]) not in saem] + [nova], juntou)
        return {"slug": b, "id": "casa:" + a, "saiu": nova["casa"], "ficou": nova["destino"]}

    def _separa_casa(self, d):
        """Desfaz a juncao. Se o site ja foi gerado, cada endereco volta para o seu lugar."""
        resto = [x for x in self.dados["decisoes"] if x is not d]
        antes = self.dados["decisoes"]
        self._aplica(resto)
        a, b = self.a["acha"](d["alvo"]), self.a["acha"](d["para"])
        volta = []
        if a != b and a in self.grupos:
            decididos = {(x["tipo"], x["alvo"]) for x in resto}
            de_a, de_b = ({u.get("place_id") for u in self.unidades(x)} if x in self.grupos else set() for x in (a, b))
            for u in d["unidades"]:
                pid = u["place_id"]
                for k, nome, aceito, falta in ((a, d["casa"], True, pid not in de_a), (b, d["destino"], False, pid in de_b)):
                    if falta and ("endereco", f"{b}|{pid}") not in decididos and ("endereco", f"{k}|{pid}") not in decididos:
                        volta.append({"tipo": "endereco", "alvo": f"{k}|{pid}", "casa": nome, "em": agora(), "slug": k,
                                      "place_id": pid, "unidade": u, "nome": (self.google.get(pid) or {}).get("nome"),
                                      "aceito": aceito})
        if volta:
            try:
                self._aplica(resto + volta)
            except Exception:
                self._aplica(antes)
                raise

    def decide(self, p):
        with self.trava:
            k, tipo, alvo = p.get("slug"), p.get("tipo"), str(p.get("alvo") or "")
            if k not in self.grupos:
                raise Recusa("Esse lugar mudou. Recarregue a página.")
            nome = self.nome(k)
            base = {"tipo": tipo, "alvo": alvo, "casa": nome, "em": agora()}
            destino = " ".join(str(p.get("destino") or "").split())[:120]
            if destino and not chave(destino):
                raise Recusa("Escreva o nome do lugar.")

            if tipo == "casa":
                if not destino:
                    raise Recusa("Escreva o nome do lugar.")
                return self._junta(k, destino, p.get("fica") == "este")

            if tipo in ("sentimento", "lugar"):
                m = next((m for m in self.grupos[k] if m["_id"] == alvo), None)
                if not m:
                    raise Recusa("Não achei esse comentário. Recarregue a página.")
                base.update({"restaurante": m.get("_de") or m["restaurante"], "citacao": m.get("citacao"),
                             "post_id": m.get("post_id")})
                if tipo == "sentimento":
                    if p.get("valor") not in decisoes.SENTIMENTOS:
                        raise Recusa("Classificação desconhecida.")
                    # voltou ao que era: so ha o que guardar se foi para desempatar com o Jev
                    if p["valor"] == m["_base"] and not self.discordancia(m):
                        return self._classifica(alvo)
                    return self._classifica(alvo, {**base, "valor": p["valor"], "de": m["_base"]})
                if p.get("remover"):
                    return self._troca({**base, "destino": None})
                if not destino:
                    raise Recusa("Escreva o nome do lugar.")

                def saiu():
                    if any(x["_id"] == alvo for x in self.grupos.get(k, [])):
                        raise Recusa(f"“{destino}” já faz parte deste lugar. Para tirar o nome inteiro, use Separar este nome.")
                return self._troca({**base, "destino": destino}, confere=saiu)

            if tipo == "nome":
                v = next((v for v in self.variantes(k, nome) if v["chave"] == alvo), None)
                if not v:
                    raise Recusa("Esse é o nome principal do lugar; separe os outros nomes.")

                def separou():
                    if any(chave(m["restaurante"]) == alvo for m in self.grupos.get(k, [])) or \
                            (destino and self.a["acha"](destino) == k):
                        raise Recusa(f"“{destino or v['nome']}” já faz parte deste lugar. Escolha outro destino.")
                return self._troca({**base, "nome": v["nome"], "destino": destino or v["nome"]}, confere=separou)

            if tipo == "endereco":
                pid = alvo
                u = next((u for u in self.unidades(k) if u.get("place_id") == pid), None)
                g = self.google.get(pid) or {}
                if p.get("aceito"):
                    if not any(x["place_id"] == pid for x in self.pendentes.get(k, [])) or not g:
                        raise Recusa("Esse endereço não está mais na lista.")
                    u = self._unidade(g)
                elif not u:
                    if not g:
                        raise Recusa("Esse endereço não está mais na lista.")
                    u = self._unidade(g)
                return self._troca({**base, "alvo": f"{k}|{pid}", "slug": k, "place_id": pid, "unidade": u,
                                    "nome": g.get("nome"), "aceito": bool(p.get("aceito"))})
            raise Recusa("Pedido desconhecido.")

    @staticmethod
    def _unidade(g):
        return {"bairro": geo.do_endereco(g.get("endereco")), "endereco": g.get("endereco"),
                "lat": g["lat"], "lon": g["lon"], "place_id": g["place_id"],
                "primary_type": g.get("primary_type"), "fonte": "google", "status": "confirmado"}

    def desfaz(self, ident):
        with self.trava:
            tipo, _, alvo = str(ident).partition(":")
            d = next((d for d in self.dados["decisoes"] if (d["tipo"], d["alvo"]) == (tipo, alvo)), None)
            if not d:
                raise Recusa("Essa decisão já foi desfeita.")
            if tipo == "sentimento":
                return self._classifica(alvo)
            if tipo == "casa":
                return self._separa_casa(d)
            if tipo == "endereco":
                # Depois de gerar, o endereco ja saiu (ou entrou) no JSON do site:
                # apagar a decisao nao bastaria, entao ela passa a dizer o contrario.
                k = self.a["acha"](d["slug"])
                tem = any(u.get("place_id") == d["place_id"] for u in geo.unidades_anteriores(self.anteriores.get(k)))
                if tem == bool(d.get("aceito")):
                    return self._troca({**d, "aceito": not d.get("aceito"), "em": agora()})
            self._troca(sai=(tipo, alvo))

    def confere(self, k, sim):
        with self.trava:
            if k not in self.grupos:
                raise Recusa("Esse lugar mudou. Recarregue a página.")
            if sim:
                self.dados["conferidos"][k] = self.marca(k, self.variantes(k), self.unidades(k))
            else:
                self.dados["conferidos"].pop(k, None)
            self.grava()

    # ─── gerar e buscar ───────────────────────────────────
    def roda(self, *args):
        """Chama o 3_geocode.py e resume o que mudou no site."""
        if not self.ocupado.acquire(blocking=False):
            raise Recusa("Já estou gerando os dados. Espere terminar.")
        try:
            antes = geo.carrega_restaurantes_anteriores()
            usadas, inicio = self.consultas(), agora()
            r = subprocess.run([sys.executable, str(RAIZ / "3_geocode.py"), *args], cwd=RAIZ,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"}, stdin=subprocess.DEVNULL)
            if r.returncode:
                fim = (r.stderr.strip() or r.stdout.strip()).splitlines()
                raise Recusa("Os dados não foram gerados: " + (fim[-1] if fim else "erro desconhecido"))
            with self.trava:
                # o que voce decidiu enquanto os dados eram gerados pode ter ficado de fora
                tarde = [(d, c) for lista, c in (("decisoes", "em"), ("desfeitas", "desfeita_em"))
                         for d in self.dados[lista] if d[c] > inicio]
                for d, c in tarde:
                    d[c] = agora()
                if tarde:
                    self.grava()
            self.recarrega()
            depois = self.publicado
            novos = [k for k in depois if k not in antes]
            return {
                "mudaram": sum(antes[k] != depois[k] for k in depois if k in antes),
                "novos": len(novos), "sairam": sum(k not in depois for k in antes),
                "consultas": self.consultas() - usadas,
                "avisos": re.findall(r"^(?:Consultas encerradas|ATENCAO|ATENÇÃO).*$", r.stdout, re.M),
            }
        finally:
            self.ocupado.release()

    def sem_endereco(self):
        """Lugares criados na revisao que ainda nao tem ponto no mapa."""
        with self.trava:
            slugs = {self.a["acha"](d["destino"]) for d in self.dados["decisoes"]
                     if d["tipo"] in ("nome", "lugar") and d.get("destino")}
            return [{"slug": k, "nome": self.nome(k), "pendentes": len(self.pendentes.get(k, []))}
                    for k in sorted(slugs) if k in self.grupos and not self.unidades(k)]

    @staticmethod
    def consultas():
        try:
            return geo.le_contador().get(geo.mes_google(), 0)
        except geo.PararConsultas as e:
            raise Recusa(str(e)) from None

    def busca(self, slugs):
        with self.trava:
            slugs = [k for k in dict.fromkeys(slugs) if k in self.grupos][:20]
        if not slugs:
            raise Recusa("Esse lugar mudou. Recarregue a página.")
        if not configuracao.chave_api("GOOGLE_PLACES_API_KEY"):
            raise Recusa("Falta a chave do Google. Salve em Configurações.")
        return self.roda(*[a for k in slugs for a in ("--so", k)], "--limite", str(3 * len(slugs)))

    # ─── configuracoes e Jev ──────────────────────────────
    def fala_jev(self, i, m, nome):
        """O comentario inteiro e o post, como vao para o Jev. Sem o posts.jsonl, vai so o trecho."""
        x, p = self.inteiro(m), self.posts.get(str(m.get("post_id"))) or {}
        return {"id": jev.id_fala(i), "casa": nome, "trecho": m["citacao"],
                "texto": "".join(x["partes"]) if x else m["citacao"], "do_post": bool(x and not x["comentario"]),
                "post_id": m.get("post_id"), "titulo": unescape(p.get("titulo") or m.get("post_titulo") or ""),
                "post": unescape(p.get("texto") or "")}

    def pedidos_jev(self, slug=None):
        """O que ha para perguntar: de um lugar so ou, sem slug, de todos.
        No conjunto entram tambem as suas recusas antigas, que servem de prova."""
        with self.trava:
            fala = lambda m: m["citacao"] + (f" ({m['bairro']})" if m.get("bairro") else "")
            casas, falas = [], []
            for k in [slug] if slug else sorted(self.grupos, key=lambda k: (-len(self.grupos[k]), k)):
                ms, nome = self.grupos[k], self.nome(k)
                com = [m for m in ms if m.get("citacao")]
                nomes = [{"id": jev.id_nome(nome, n["chave"]), "nome": n["nome"],
                          "falas": [fala(m) for m in com if chave(m["restaurante"]) == n["chave"]]}
                         for n in self.variantes(k, nome)]
                casas.append({
                    "nome": nome, "nomes": nomes,
                    "falas": [fala(m) for m in com if chave(m["restaurante"]) in (k, chave(nome))],
                    "enderecos": [{"id": jev.id_endereco(nome, u["place_id"]), "endereco": u["endereco"],
                                   "nome": (self.google.get(u["place_id"]) or {}).get("nome")} for u in self.unidades(k)]})
                # comentario repetido no mesmo post tem o mesmo id: pergunta uma vez
                unicas = {m["_id"]: m for m in com if "_sentimento" not in m}
                falas += [self.fala_jev(i, m, nome) for i, m in unicas.items()]
            if slug:
                return jev.monta(casas, falas, [])
            recusas = []

            def ficha(slug, nome):
                k = self.a["acha"](slug)
                return {"nome": nome, "nomes": [], "enderecos": [],
                        "falas": [fala(m) for m in self.grupos.get(k, []) if m.get("citacao")]}
            for x in revisao.le(geo.DIR / geo.REVISAO_NOMES):
                if revisao.decisao(x) == "n":
                    c, outro = ficha(x["slug_manter"], x["manter"]), ficha(x["slug_juntar"], x["juntar"])
                    c["nomes"] = [{"id": f"prova|{x['slug_manter']}|{x['slug_juntar']}", "nome": x["juntar"], "falas": outro["falas"]}]
                    recusas.append(c)
            for x in revisao.le(geo.DIR / geo.REVISAO_LUGARES):
                # "fechado" foi recusado por outro motivo: nao prova que e outro lugar
                if revisao.decisao(x) == "n" and "fechado" not in x["motivo"]:
                    c = ficha(x["slug"], x["casa"])
                    c["enderecos"] = [{"id": f"prova|{x['slug']}|{x['place_id']}", "nome": x["nome_no_mapa"], "endereco": x["endereco"]}]
                    recusas.append(c)
            return jev.monta(casas, falas, recusas)

    def config(self):
        def origem(n):
            return "ambiente" if os.environ.get(n) else "salva" if configuracao.chave_api(n) else ""
        with self.analise.trava:
            itens = dict(self.analise.dados["itens"])
        prova = [v["p"] for s, v in itens.items() if s.startswith("prova|")]
        juntos = [v["p"] for s, v in itens.items() if s.startswith(("nome|", "endereco|"))]
        faltam = jev.falta(self.pedidos_jev(), itens)
        return {
            "valores": {n: configuracao.valor(n) for n in configuracao.PADRAO},
            "do_ambiente": [n for n in configuracao.PADRAO if n in os.environ],
            "chaves": {n: origem(n) for n in configuracao.CHAVES},
            "usadas": self.consultas(), "openrouter": self.openrouter(),
            "jev": {**self.progresso(), "estimativa": round(jev.estima(faltam), 2), "faltam": len(faltam),
                    "prova": {"total": len(prova), "achou": sum(p >= SUSPEITA for p in prova)},
                    "juntos": {"total": len(juntos), "suspeitos": sum(p >= SUSPEITA for p in juntos)},
                    "gasto": round(self.analise.dados["tokens"] * jev.PRECO_TOKEN, 2)},
        }

    @staticmethod
    def openrouter():
        return urlparse(configuracao.valor("LLM_BASE_URL")).hostname == "openrouter.ai"

    def progresso(self):
        a = self.analise
        return {"rodando": a.rodando, "feitos": a.feitos, "total": a.total, "erros": a.erros, "mensagem": a.mensagem}

    def falta_jev(self, slug=None):
        with self.trava, self.analise.trava:
            if slug and slug not in self.grupos:
                raise Recusa("Esse lugar mudou. Recarregue a página.")
            return jev.falta(self.pedidos_jev(slug), self.analise.dados["itens"])

    def inicia_jev(self, slug=None):
        segredo = configuracao.chave_api("LLM_API_KEY")
        if not self.openrouter():
            raise Recusa("As sugestões do Jev usam o OpenRouter. O endereço da API salvo é de outro serviço.")
        if not segredo:
            raise Recusa("Falta a chave da LLM. Salve em Configurações.")
        faltam = self.falta_jev(slug)
        if not faltam:
            raise Recusa("Não há nada novo para analisar.")
        try:
            self.analise.inicia(configuracao.valor("LLM_BASE_URL").rstrip("/") + "/decisions", segredo,
                                configuracao.valor("JEV_MODEL"), faltam)
        except RuntimeError as e:
            raise Recusa(str(e)) from None


def salva_config(p):
    novos = {n: str(v).strip() for n, v in p.items() if n in configuracao.PADRAO}
    if "LLM_BASE_URL" in novos:
        u = urlparse(novos["LLM_BASE_URL"])
        if not u.hostname or u.username or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"))):
            raise Recusa("O endereço da API precisa começar com https://")
    if any(not novos[n] for n in ("LLM_MODEL", "JEV_MODEL") if n in novos):
        raise Recusa("O modelo não pode ficar vazio.")
    if "GOOGLE_LIMITE_MES" in novos:
        n = novos["GOOGLE_LIMITE_MES"].replace(".", "")
        if not n.isdigit() or int(n) > 100000:
            raise Recusa("O limite do Google precisa ser um número.")
        novos["GOOGLE_LIMITE_MES"] = n
    configuracao.salva(novos)


def testa_llm():
    """Confere a chave sem gastar: consulta os dados dela, nao um modelo."""
    base, segredo = configuracao.valor("LLM_BASE_URL").rstrip("/"), configuracao.chave_api("LLM_API_KEY")
    if not segredo:
        raise Recusa("Falta a chave da LLM.")
    url = base + ("/key" if Estado.openrouter() else "/models")
    try:
        r = requests.get(url, headers={"Authorization": f"Bearer {segredo}"}, timeout=20, allow_redirects=False)
    except requests.RequestException as e:
        raise Recusa(f"Não consegui conectar ({type(e).__name__}).") from None
    if r.status_code in (401, 403):
        raise Recusa("A chave foi recusada.")
    if r.status_code != 200:
        raise Recusa(f"O serviço respondeu com erro {r.status_code}.")
    return {"mensagem": "Funcionando"}


def cria_servidor(estado, porta):
    def feito(_=None):
        return {"ok": True}

    def chave_nova(p):
        nome, segredo = p.get("nome"), str(p.get("segredo") or "").strip()
        if nome not in configuracao.CHAVES or not 8 <= len(segredo) <= 400 or not segredo.isascii() or " " in segredo:
            raise Recusa("Essa chave não parece válida.")
        try:
            configuracao.salva_chave(nome, segredo)
        except Exception as e:  # a mensagem do cofre nao inclui a chave
            raise Recusa(f"Não consegui salvar no cofre do sistema ({type(e).__name__}).") from None

    LER = {
        "/api/casas": lambda q: estado.lista(),
        "/api/casa": lambda q: estado.casa(q.get("slug", [""])[0]),
        "/api/decisoes": lambda q: {**estado.decididas(), "sem_endereco": estado.sem_endereco(),
                                    "usadas": estado.consultas(), "limite": int(configuracao.valor("GOOGLE_LIMITE_MES"))},
        "/api/config": lambda q: estado.config(),
        "/api/jev": lambda q: estado.progresso(),
    }
    FAZER = {
        "/api/decidir": lambda p: estado.responde(p),
        "/api/desfazer": lambda p: feito(estado.desfaz(p.get("id"))),
        "/api/conferir": lambda p: feito(estado.confere(p.get("slug"), bool(p.get("sim")))),
        "/api/gerar": lambda p: estado.roda("--offline"),
        "/api/buscar": lambda p: estado.busca([str(s) for s in p.get("slugs") or []]),
        "/api/config": lambda p: feito(salva_config(p)),
        "/api/chave": lambda p: feito(chave_nova(p)),
        "/api/testar": lambda p: testa_llm(),
        "/api/jev/iniciar": lambda p: feito(estado.inicia_jev(p.get("slug"))),
        "/api/jev/parar": lambda p: feito(estado.analise.parar.set()),
    }

    class Pedido(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def responde(self, status, corpo, tipo="application/json"):
            if not isinstance(corpo, bytes):
                corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            for h, v in {
                "Content-Type": tipo + "; charset=utf-8", "Content-Length": str(len(corpo)),
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; connect-src 'self'; "
                "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'self'",
            }.items():
                self.send_header(h, v)
            self.end_headers()
            self.wfile.write(corpo)

        def confiavel(self):
            """So a propria pagina pode usar a API: outro site aberto no navegador nao."""
            casa = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            origem = self.headers.get("Origin")
            return self.headers.get("Host") in casa and (origem is None or origem in {"http://" + c for c in casa})

        def atende(self, funcao, arg):
            try:
                self.responde(200, funcao(arg))
            except Recusa as e:
                self.responde(400, {"erro": str(e)})
            except (ConnectionError, BrokenPipeError):
                pass
            except Exception as e:
                print(f"erro em {self.path.split('?')[0]}: {type(e).__name__}: {e}", file=sys.stderr)
                self.responde(500, {"erro": f"Algo deu errado ({type(e).__name__}). Veja o terminal."})

        def do_GET(self):
            u = urlparse(self.path)
            if not self.confiavel():
                return self.responde(403, {"erro": "Acesso negado."})
            if u.path in ARQUIVOS:
                nome, tipo = ARQUIVOS[u.path]
                return self.responde(200, (PAGINA / nome).read_bytes(), tipo)
            if u.path in LER:
                return self.atende(LER[u.path], parse_qs(u.query))
            self.responde(404, {"erro": "Não encontrado."})

        def do_POST(self):
            # o cabecalho proprio obriga o navegador a pedir licenca antes, e aqui ninguem da
            if not self.confiavel() or self.headers.get("X-Revisao") != "1":
                return self.responde(403, {"erro": "Acesso negado."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 100_000:
                    raise ValueError
                p = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(p, dict):
                    raise ValueError
            except ValueError:
                return self.responde(400, {"erro": "Pedido inválido."})
            if self.path not in FAZER:
                return self.responde(404, {"erro": "Não encontrado."})
            self.atende(FAZER[self.path], p)

    return ThreadingHTTPServer(("127.0.0.1", porta), Pedido)


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="backslashreplace")
    ap = argparse.ArgumentParser(description="Pagina de revisao, so neste computador")
    ap.add_argument("--porta", type=int, default=8010)
    ap.add_argument("--nao-abrir", action="store_true", help="nao abre o navegador")
    args = ap.parse_args()
    if not geo.ENTRADA.exists():
        sys.exit(f"Nao encontrei {geo.ENTRADA}. Rode 2_extracao.py primeiro.")
    try:
        estado = Estado()
    except ValueError as e:
        sys.exit(f"Parei para nao perder a sua revisao: {e}")
    servidor = cria_servidor(estado, args.porta)
    url = f"http://127.0.0.1:{args.porta}"
    print(f"Revisão aberta em {url}\nPara encerrar, use Ctrl+C.")
    if not args.nao_abrir:
        webbrowser.open(url)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrado.")


if __name__ == "__main__":
    main()
