"""
Planilhas de revisao manual, na pasta privada. Abra no Excel, preencha a coluna
"decisao" com s (sim) ou n (nao), salve e rode 3_geocode.py de novo.

revisao_nomes.csv    dois nomes que talvez sejam a mesma casa
revisao_lugares.csv  enderecos que o script nao teve seguranca de aceitar

correcoes.csv e preenchida por voce: um comentario por linha, com a classificacao
certa. As correcoes valem em toda execucao e nao mudam o mencoes.jsonl.

O que voce ja decidiu nunca e apagado nem perguntado outra vez.
"""

import csv
import io
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher

from casamento import _nucleo, normaliza

CAMPOS_NOMES = ["decisao", "manter", "mencoes_manter", "juntar", "mencoes_juntar",
                "motivo", "bairros_manter", "bairros_juntar", "slug_manter", "slug_juntar"]
CAMPOS_LUGARES = ["decisao", "casa", "mencoes", "bairros_citados", "nome_no_mapa",
                  "endereco", "motivo", "link", "slug", "place_id"]

CAMPOS_CORRECOES = ["sentimento", "restaurante", "citacao", "link"]
SENTIMENTOS = {"positivo", "negativo", "misto", "informacao"}
MIN_TRECHO = 15  # trecho menor que isso so vale se for a citacao inteira


def le(caminho):
    if not caminho.exists():
        return []
    bruto = caminho.read_bytes()
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("cp1252")  # o Excel em portugues salva assim
    separador = ";" if ";" in texto.split("\n", 1)[0] else ","
    return [{k: (v or "").strip() for k, v in linha.items() if k}
            for linha in csv.DictReader(io.StringIO(texto), delimiter=separador)]


def decisao(linha):
    return {"s": "s", "sim": "s", "n": "n", "nao": "n"}.get(normaliza(linha.get("decisao")))


def _celula(v):
    v = str(v if v is not None else "")
    return "'" + v if v.startswith(("=", "+", "-", "@")) else v  # nome vindo do Reddit nao vira formula


def escreve(caminho, campos, novas, identidade):
    """Junta as linhas novas as decisoes ja tomadas."""
    decididas = {identidade(x): x for x in le(caminho) if decisao(x)}
    pendentes = {identidade(x): x for x in novas if identidade(x) not in decididas}
    tmp = caminho.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, campos, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for x in [*pendentes.values(), *decididas.values()]:
            w.writerow({c: _celula(x.get(c)) for c in campos})
    try:
        os.replace(tmp, caminho)
    except PermissionError:
        print(f"\nATENCAO: feche {caminho.name} no Excel. A versao nova ficou em {tmp.name}.")
    return len(pendentes)


def id_nomes(x):
    return frozenset((x["slug_manter"], x["slug_juntar"]))


def id_lugares(x):
    return x["slug"].lstrip("'"), x["place_id"].lstrip("'")


def cria_correcoes(caminho):
    if not caminho.exists():
        caminho.write_text(";".join(CAMPOS_CORRECOES) + "\n", encoding="utf-8-sig")


def _post(link):
    achado = re.search(r"/comments/([a-z0-9]+)", link or "", re.I)
    return achado.group(1).lower() if achado else None


def corrige_sentimentos(grupos, linhas, nomes=None):
    """Aplica as correcoes nas mencoes ja agrupadas. Devolve (aplicadas, avisos).

    So corrige quando a linha aponta para um unico comentario de uma unica casa:
    na duvida avisa, em vez de mudar a nota do lugar errado.
    """
    aplicadas, avisos = 0, []
    for n, x in enumerate(linhas, 2):  # a linha 1 e o cabecalho
        if not any(x.values()):
            continue
        certo = normaliza(x.get("sentimento"))
        casa, trecho = normaliza(x.get("restaurante")), normaliza(x.get("citacao"))
        link, post = x.get("link"), _post(x.get("link"))
        if certo not in SENTIMENTOS:
            avisos.append(f"linha {n}: sentimento deve ser positivo, negativo, misto ou informacao")
            continue
        if not trecho:
            avisos.append(f"linha {n}: falta a citacao")
            continue
        if link and not post:
            avisos.append(f"linha {n}: o link nao e de um post do Reddit")
            continue

        exatas, parciais = defaultdict(list), defaultdict(list)
        for k, mencoes in grupos.items():
            if casa and casa != k and casa != normaliza((nomes or {}).get(k)) \
                    and all(casa != normaliza(m["restaurante"]) for m in mencoes):
                continue
            for m in mencoes:
                dito = normaliza(m.get("citacao"))
                do_post = _post(m.get("post_url"))
                if not dito or (post and post != do_post):
                    continue
                if dito == trecho:
                    exatas[(k, do_post, dito)].append(m)
                elif min(len(dito), len(trecho)) >= MIN_TRECHO and (trecho in dito or dito in trecho):
                    parciais[(k, do_post, dito)].append(m)
        achados = exatas or parciais
        if len(achados) != 1:
            avisos.append(f"linha {n}: " + (
                f"serve para {len(achados)} comentarios; preencha restaurante, link e a citacao inteira"
                if achados else "nao achei esse comentario"))
            continue
        for m in next(iter(achados.values())):
            m["sentimento"] = certo
        aplicadas += 1
    return aplicadas, avisos


def nomes_parecidos(contagem):
    """{nome normalizado: mencoes} -> [(manter, juntar, motivo)], mais citados antes."""
    ordem = sorted(contagem, key=lambda k: (-contagem[k], k))
    pares = {}

    por_nucleo = defaultdict(list)
    for k in ordem:
        por_nucleo["".join(_nucleo(k.split())) or k].append(k)
    for grupo in por_nucleo.values():
        for k in grupo[1:]:
            pares[(grupo[0], k)] = "mesmo nome sem o tipo de casa"

    por_inicio = defaultdict(list)
    for k in ordem:
        if len(k) >= 6:
            por_inicio[k[:2]].append((k, k.replace(" ", "")))
    for grupo in por_inicio.values():
        for i, (a, ja) in enumerate(grupo):
            for b, jb in grupo[i + 1:]:
                if (a, b) in pares or abs(len(ja) - len(jb)) > 2:
                    continue
                sm = SequenceMatcher(None, ja, jb)
                if sm.quick_ratio() >= 0.88 and sm.ratio() >= 0.88:
                    pares[(a, b)] = "grafia parecida"
    return sorted(((a, b, m) for (a, b), m in pares.items()),
                  key=lambda p: -(contagem[p[0]] + contagem[p[1]]))
