"""
Decisoes tomadas na pagina de revisao (revisar.py), em decisoes.json na pasta privada.

O 3_geocode.py aplica todas em toda execucao, antes de contar as mencoes:

sentimento  a classificacao certa de um comentario
lugar       o comentario e de outro lugar (destino) ou de nenhum (destino vazio)
nome        um nome sai da casa em que foi juntado e vira outra, ou vai para o destino
endereco    uma unidade nao e da casa, ou foi aceita por voce
casa        um lugar inteiro passa a fazer parte de outro

O mencoes.jsonl nao muda. Quando uma extracao nova traz outro trecho do mesmo
comentario, a decisao ainda vale se so um comentario daquele post servir.
"""

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache

from casamento import normaliza

ARQUIVO = "decisoes.json"
TIPOS = ("sentimento", "lugar", "nome", "endereco", "casa")
SENTIMENTOS = ("positivo", "misto", "negativo", "informacao")
MIN_TRECHO = 15


@lru_cache(maxsize=None)
def _chave(nome):
    """
    Normaliza o nome para agrupar variacoes: 'Z Deli!' e 'z  deli' -> 'z deli'.

    NAO remove prefixo generico. Remover fundia lugares distintos:
    'Bar do Joao' e 'Padaria do Joao' viravam ambos 'do joao'.
    O prefixo e tratado depois, em fundir_prefixos(), que so junta quando
    o prefixo e o MESMO ou quando um dos lados nao tem prefixo nenhum.
    """
    s = unicodedata.normalize("NFKD", str(nome).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def chave(nome):
    return _chave(str(nome))


def carrega(caminho):
    vazio = {"decisoes": [], "conferidos": {}, "desfeitas": []}
    if not caminho.exists():
        return vazio
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        lista = dados["decisoes"]
        if not all(d["tipo"] in TIPOS and d["alvo"] for d in lista):
            raise KeyError("tipo")
        return {"decisoes": lista, "conferidos": dict(dados.get("conferidos") or {}),
                "desfeitas": list(dados.get("desfeitas") or [])}
    except (ValueError, KeyError, TypeError) as e:
        # seguir sem as decisoes desfaria a revisao inteira sem ninguem perceber
        raise ValueError(f"nao consegui ler {caminho}: {e}") from None


def id_mencao(m):
    """Identifica o comentario pelo conteudo, porque o mencoes.jsonl nao tem id."""
    partes = [str(m.get("post_id") or m.get("post_url") or ""), chave(m["restaurante"]), normaliza(m.get("citacao"))]
    if not partes[2]:  # sem trecho, dois comentarios do mesmo post ficariam iguais
        partes.append(json.dumps({k: v for k, v in m.items() if not k.startswith("_")},
                                 sort_keys=True, ensure_ascii=False))
    return hashlib.sha1("|".join(partes).encode("utf-8")).hexdigest()[:16]


def marca(mencoes, decisoes):
    """Anota em cada mencao o que foi decidido para ela. Devolve avisos.

    _id         identificador do comentario
    _sentimento classificacao corrigida
    _destino    nome da casa certa, ou None para tirar do site
    """
    por_id, por_post = defaultdict(list), defaultdict(list)
    for m in mencoes:
        m["_id"] = id_mencao(m)
        por_id[m["_id"]].append(m)
        por_post[str(m.get("post_id"))].append(m)

    def parecida(d):
        trecho = normaliza(d.get("citacao"))
        achadas = {}
        for m in por_post.get(str(d.get("post_id")), []):
            dito = normaliza(m.get("citacao"))
            if chave(m["restaurante"]) == chave(d.get("restaurante") or "") and \
                    min(len(dito), len(trecho)) >= MIN_TRECHO and (dito in trecho or trecho in dito):
                achadas.setdefault(m["_id"], []).append(m)
        return next(iter(achadas.values())) if len(achadas) == 1 else []

    avisos, nomes = [], {}
    for d in decisoes:
        if d["tipo"] == "nome":
            nomes[d["alvo"]] = d
        if d["tipo"] not in ("sentimento", "lugar"):
            continue
        alvos = por_id.get(d["alvo"]) or parecida(d)
        if not alvos:
            avisos.append(f"comentario nao encontrado: {d.get('restaurante')}, \"{(d.get('citacao') or '')[:60]}\"")
        for m in alvos:
            if d["tipo"] == "sentimento":
                m["_sentimento"] = d["valor"]
            else:
                m["_destino"] = d.get("destino") or None
    for m in mencoes:  # a decisao sobre o comentario vale mais que a sobre o nome
        d = nomes.get(chave(m["restaurante"]))
        if d and "_destino" not in m:
            m["_destino"] = d["destino"]
    return avisos


def separados(decisoes):
    """Nomes que viraram casa propria: nao voltam a ser juntados por apelido."""
    return {d["alvo"] for d in decisoes if d["tipo"] == "nome" and chave(d["destino"]) == d["alvo"]}


def coloca(grupos, desviadas, acha, proprios):
    """Poe as mencoes desviadas na casa certa, criando a que ainda nao existe."""
    for m in desviadas:
        if m["_destino"] is None:
            continue
        alvo = chave(m["_destino"])
        k = alvo if alvo in proprios else acha(m["_destino"])
        if alvo != chave(m["restaurante"]):
            m["_de"] = m["restaurante"]
            m["restaurante"] = m["_destino"]  # senao a casa ganharia o nome da outra
        grupos.setdefault(k, []).append(m)


def junta_casas(grupos, decisoes, acha, foi):
    """Aplica as decisoes "casa", na ordem em que foram tomadas, e anota em foi {slug que saiu: slug que ficou}.

    Devolve (nomes das casas que receberam outra, ajustes de endereco, avisos).
    """
    nomes, ajustes, avisos = {}, defaultdict(lambda: (set(), [])), []
    for i, d in enumerate(decisoes):
        if d["tipo"] != "casa":
            continue
        a, b = acha(d["alvo"]), acha(d["para"])
        if a == b or a not in grupos:
            continue
        if b not in grupos:
            avisos.append(f"lugar nao encontrado: {d['destino']}, que receberia {d['casa']}")
            continue
        # se depois de juntar voce separou esse nome, ele continua separado
        ficam = [m for m in grupos[a] if chave(m["restaurante"]) == a] if a in separados(decisoes[i + 1:]) else []
        vao = [m for m in grupos[a] if not any(m is x for x in ficam)]
        # sem isto, a casa menor perderia o nome para a que chegou
        nomes.setdefault(b, Counter(m["restaurante"] for m in grupos[b]).most_common(1)[0][0])
        grupos[b].extend(vao)
        if ficam:
            grupos[a] = ficam
            ajustes[a][1].extend(d["unidades"])
            ajustes[b][0].update(u["place_id"] for u in d["unidades"])
            continue
        del grupos[a]
        foi[a] = b
        fora, aceitas = ajustes.pop(a, (set(), []))
        ajustes[b][1].extend(aceitas + d["unidades"])
    return nomes, ajustes, avisos


def enderecos(decisoes, acha, r):
    """Completa r, {casa: (place_ids recusados, unidades aceitas)}, com as decisoes "endereco"."""
    for d in decisoes:
        if d["tipo"] == "endereco":
            k = acha(d["slug"])
            if d.get("aceito"):
                r[k][1].append(d["unidade"])
            else:
                r[k][0].add(d["place_id"])
    return r
