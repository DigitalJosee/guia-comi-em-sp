"""
Sugestoes do Jev, um modelo de decisao: recebe contexto e perguntas e devolve
probabilidades. Aqui ele so aponta casos suspeitos; quem decide e voce.

Usa a API de decisoes do OpenRouter (/decisions), com a mesma chave da LLM.
O que ja foi respondido fica em sugestoes_jev.json e nao e pago de novo.
"""

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

from casamento import normaliza

PRECO_TOKEN = 0.042 / 1_000_000  # US$, so entrada; conferido em docs.typesafe.ai em 30/12/2026
FALAS_POR_PEDIDO = 25
LETRAS_POR_PEDIDO = 60_000  # o limite do modelo e 64 mil tokens por pedido
PARALELO = 6
TENTATIVAS = 4

CLASSES = {
    "positivo": "The author recommends or praises the place, its food or service. Naming the place in reply to "
                "a post that asks for suggestions is a recommendation, even if the comment is only the name",
    "misto": "The author gives both praise and criticism",
    "negativo": "The author criticises or advises against the place, its food, price or service",
    "informacao": "No opinion and no recommendation: only an address, opening hours, a question, or saying they have been there",
}


class PararJev(Exception):
    """Chave, saldo ou modelo: insistir nao adianta."""


def _pedido(estado, perguntas):
    """perguntas: {id da sugestao: pergunta}. O hash evita pagar duas vezes pela mesma coisa."""
    itens = {}
    for sid, q in perguntas.items():
        h = hashlib.sha1(json.dumps([estado, q], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
        itens[sid] = (h, q)
    return estado, itens


def _estado_casa(casa):
    return {"restaurant": casa["nome"], "city": "São Paulo, Brazil",
            "google_listings": [f"{u['nome'] or casa['nome']}, {u['endereco']}" for u in casa["enderecos"][:8]],
            "reddit_comments": casa["falas"][:8]}


def _pergunta_nome(casa, n):
    return {"type": "noul",
            "instructions": f'Is "{n["nome"]}" the same restaurant as "{casa["nome"]}"? Different spellings, '
                            "short names and nicknames count as the same restaurant. "
                            f'Reddit comments that say "{n["nome"]}": ' + json.dumps(n["falas"][:4], ensure_ascii=False),
            "criteria": {"true": "Same restaurant or a branch of it",
                         "false": "A different business that only has a similar name"}}


def _pergunta_endereco(casa, u):
    return {"type": "noul",
            "instructions": f'Is the Google listing "{u["nome"] or casa["nome"]}", at "{u["endereco"]}", '
                            f'a location of the restaurant "{casa["nome"]}" that the comments talk about?',
            "criteria": {"true": "It is this restaurant or one of its branches",
                         "false": "It is a different business"}}


def _estado_post(titulo, texto):
    return {"context": "A Reddit post about restaurants in São Paulo, in Brazilian Portuguese. "
                       "Each question names the text to judge; the rest is only background.",
            "post_title": titulo or "unknown", "post_text": texto or "(no text)"}


def _pergunta_fala(f):
    onde = ("the post itself (post_text)" if f["do_post"] else
            "this comment, a reply to the post: " + json.dumps(f["texto"], ensure_ascii=False))
    fundo = "" if f["do_post"] else "The post was written by someone else or earlier: use it only as background, never as this opinion. "
    return {"type": "choice", "criteria": CLASSES,
            "instructions": f'What does the author say about "{f["casa"]}" in {onde}? {fundo}Judge only the opinion about '
                            f'"{f["casa"]}", not about other places. The part that mentions it: '
                            + json.dumps(f["trecho"], ensure_ascii=False)}


def _lotes(falas, usado):
    """Divide os comentarios de um post para nao passar do limite de um pedido."""
    lote, letras = {}, usado
    for f in falas:
        q = _pergunta_fala(f)
        n = len(json.dumps(q, ensure_ascii=False))
        if lote and (len(lote) == FALAS_POR_PEDIDO or letras + n > LETRAS_POR_PEDIDO):
            yield lote
            lote, letras = {}, usado
        lote[f["id"]] = q
        letras += n
    if lote:
        yield lote


def monta(casas, falas, recusas):
    """
    casas    [{nome, id, nomes: [{id, nome, falas}], enderecos: [{id, nome, endereco}], falas}]
    falas    [{id, casa, trecho, texto, do_post, post_id, titulo, post}]: texto e o comentario
             inteiro, post e o texto do post; do_post diz que o trecho saiu do proprio post
    recusas  casas no mesmo formato, com o que voce ja respondeu "n": servem de prova
    """
    pedidos = []
    for casa in [*casas, *recusas]:
        q = {n["id"]: _pergunta_nome(casa, n) for n in casa["nomes"]}
        q.update({u["id"]: _pergunta_endereco(casa, u) for u in casa["enderecos"] if u.get("id")})
        if q:
            pedidos.append(_pedido(_estado_casa(casa), q))
    por_post = {}
    for f in falas:
        por_post.setdefault((f["post_id"], f["titulo"], f["post"]), []).append(f)
    for (_, titulo, texto), fs in por_post.items():
        estado = _estado_post(titulo, texto)
        pedidos += [_pedido(estado, lote) for lote in _lotes(fs, len(titulo or "") + len(texto or ""))]
    return pedidos


def falta(pedidos, itens):
    """So o que ainda nao foi respondido, ou mudou desde a resposta."""
    r = []
    for estado, qs in pedidos:
        novas = {sid: v for sid, v in qs.items() if itens.get(sid, {}).get("h") != v[0]}
        if novas:
            r.append((estado, novas))
    return r


def estima(pedidos):
    letras = sum(len(json.dumps(e, ensure_ascii=False)) + sum(len(json.dumps(q, ensure_ascii=False)) for _, q in qs.values())
                 for e, qs in pedidos)
    return letras / 3 * PRECO_TOKEN  # 3 letras por token: portugues gasta mais que ingles


def carrega(caminho):
    try:
        d = json.loads(caminho.read_text(encoding="utf-8"))
        # "fala|" sao respostas ao prompt antigo, que nao informava o titulo do post
        return {"itens": {s: v for s, v in d["itens"].items() if not s.startswith("fala|")}, "tokens": int(d.get("tokens", 0))}
    except (OSError, ValueError, KeyError, TypeError):
        return {"itens": {}, "tokens": 0}


def _responde(q, a):
    """Resposta da API -> o que guardamos. None se vier fora do formato."""
    try:
        if q["type"] == "noul":
            p = float(a["noul"])
            return {"p": round(1 - p, 3)} if 0 <= p <= 1 else None  # p = chance de ser OUTRO lugar
        escolha = a["choice"]
        p = float((a.get("probabilities") or {}).get(escolha, a.get("confidence")))
        return {"v": escolha, "p": round(p, 3)} if escolha in CLASSES and 0 <= p <= 1 else None
    except (KeyError, TypeError, ValueError):
        return None


def pergunta(url, chave, modelo, estado, qs, espera=time.sleep):
    nomes = {f"q{i}": sid for i, sid in enumerate(qs)}
    corpo = {"model": modelo, "state": estado, "questions": {n: qs[sid][1] for n, sid in nomes.items()}}
    erro = ""
    for t in range(TENTATIVAS):
        if t:
            espera(2 ** t)
        try:
            r = requests.post(url, json=corpo, timeout=60, headers={"Authorization": f"Bearer {chave}"})
        except requests.RequestException as e:
            erro = f"erro de rede: {type(e).__name__}"
            continue
        if r.status_code in (401, 402, 403, 404):
            raise PararJev({401: "a chave foi recusada", 402: "acabou o saldo no OpenRouter",
                            403: "a chave atingiu o limite de gasto ou está bloqueada",
                            404: "modelo não encontrado"}[r.status_code])
        if r.status_code == 200:
            try:
                d = r.json()
                respostas = d["answers"]
                tokens = int((d.get("usage") or {}).get("input_tokens") or 0)
            except (ValueError, KeyError, TypeError, AttributeError):
                erro = "resposta fora do formato"
                continue
            saida = {}
            for n, sid in nomes.items():
                v = _responde(qs[sid][1], respostas.get(n) or {})
                if v:
                    saida[sid] = {**v, "h": qs[sid][0]}
            return saida, tokens
        erro = f"HTTP {r.status_code}"
        if r.status_code not in (408, 429) and r.status_code < 500:
            break
    raise RuntimeError(erro)


class Analise:
    """Roda em segundo plano e grava aos poucos: parar no meio nao perde o que ja foi pago."""

    def __init__(self, caminho):
        self.caminho = caminho
        self.dados = carrega(caminho)
        self.trava = threading.Lock()
        self.parar = threading.Event()
        self.rodando = False
        self.feitos = self.total = self.erros = 0
        self.mensagem = ""

    def inicia(self, url, chave, modelo, pedidos):
        with self.trava:
            if self.rodando:
                raise RuntimeError("A análise já está rodando.")
            self.rodando, self.feitos, self.erros, self.total = True, 0, 0, len(pedidos)
            self.mensagem = ""
            self.parar.clear()
        threading.Thread(target=self._roda, args=(url, chave, modelo, pedidos), daemon=True).start()

    def grava(self):
        with self.trava:
            texto = json.dumps(self.dados, ensure_ascii=False)
        tmp = self.caminho.with_suffix(".tmp")
        tmp.write_text(texto, encoding="utf-8")
        os.replace(tmp, self.caminho)

    def _roda(self, url, chave, modelo, pedidos):
        def um(p):
            return None if self.parar.is_set() else pergunta(url, chave, modelo, *p)
        try:
            with ThreadPoolExecutor(PARALELO) as pool:
                for f in as_completed([pool.submit(um, p) for p in pedidos]):
                    try:
                        r = f.result()
                    except PararJev as e:
                        self.mensagem = f"Parei: {e}."
                        self.parar.set()
                        continue
                    except Exception as e:
                        self.erros += 1
                        if self.erros >= 5 and not self.feitos:
                            self.mensagem = f"Parei depois de 5 erros seguidos ({e})."
                            self.parar.set()
                        continue
                    if r is None:
                        continue
                    with self.trava:
                        self.dados["itens"].update(r[0])
                        self.dados["tokens"] += r[1]
                        self.feitos += 1
                    if self.feitos % 40 == 0:
                        self.grava()
            if not self.mensagem:
                self.mensagem = "Análise interrompida." if self.parar.is_set() else "Análise concluída."
            if self.erros:
                self.mensagem += f" {self.erros} pedidos falharam; rode de novo para completar."
        finally:
            try:
                self.grava()
            finally:
                self.rodando = False


def id_fala(ident):
    return f"opiniao|{ident}"


def id_nome(casa, nome):
    return f"nome|{normaliza(casa)}|{normaliza(nome)}"


def id_endereco(casa, place_id):
    return f"endereco|{normaliza(casa)}|{place_id}"
