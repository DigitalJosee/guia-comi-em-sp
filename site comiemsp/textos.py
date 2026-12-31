"""
Reencontra, no posts.jsonl, o comentario inteiro de onde saiu cada trecho guardado.

O mencoes.jsonl so tem o trecho (ate 200 letras) e o id do post. O texto completo
fica na pasta privada e so aparece na pagina de revisao; nada disto vai para o site.
"""

import json
import unicodedata
from functools import lru_cache
from html import unescape


def carrega(caminho):
    """{id do post: post}. Sem o arquivo, a pagina mostra so o trecho."""
    posts = {}
    try:
        with caminho.open(encoding="utf-8") as f:
            for linha in f:
                try:
                    p = json.loads(linha)
                    posts[str(p["id"])] = p
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return posts


def _plano(texto):
    """(letras e numeros sem acento, posicao de cada um no original), com um espaco entre palavras."""
    letras, onde = [], []
    for i, c in enumerate(texto):
        for x in unicodedata.normalize("NFKD", c.lower()):
            if x.isalnum():
                letras.append(x)
                onde.append(i)
            elif not unicodedata.combining(x) and letras and letras[-1] != " ":
                letras.append(" ")
                onde.append(i)
    return "".join(letras), onde


@lru_cache(maxsize=2 ** 16)  # o mesmo post volta para cada lugar citado nele
def _so_plano(texto):
    return _plano(texto)[0]


def divide(texto, trecho, exato=False):
    """[antes, trecho, depois] do texto original, ou None se o trecho nao esta nele."""
    ini = texto.find(trecho)
    if ini >= 0:
        fim = ini + len(trecho)
    elif exato:
        return None
    else:  # a extracao junta espacos e linhas, e pode mudar acento ou pontuacao
        t = _so_plano(trecho).strip()
        k = _so_plano(texto).find(t) if t else -1
        if k < 0:
            return None
        onde = _plano(texto)[1]
        ini, fim = onde[k], onde[k + len(t) - 1] + 1
    return [unescape(x) for x in (texto[:ini], texto[ini:fim], texto[fim:])]


def procura(post, trecho):
    """{"partes", "comentario"} de onde saiu o trecho. comentario e None se foi do corpo do post.
    None quando nao achou, ou quando comentarios diferentes tem o mesmo trecho."""
    if not post or not trecho:
        return None
    for exato in (True, False):  # a busca literal e rapida e resolve quase todos
        achados = [(c, p) for c in post.get("comentarios") or [] if (p := divide(c.get("texto") or "", trecho, exato))]
        if achados:
            break
    if achados:
        if len({c["texto"] for c, _ in achados}) > 1:
            return None
        c, partes = achados[0]
        return {"partes": partes, "comentario": c.get("id")}
    partes = divide(post.get("texto") or "", trecho)
    return partes and {"partes": partes, "comentario": None}
