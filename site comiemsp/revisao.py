"""
Planilhas de revisao manual, na pasta privada. Abra no Excel, preencha a coluna
"decisao" com s (sim) ou n (nao), salve e rode 3_geocode.py de novo.

revisao_nomes.csv    dois nomes que talvez sejam a mesma casa
revisao_lugares.csv  enderecos que o script nao teve seguranca de aceitar

O que voce ja decidiu nunca e apagado nem perguntado outra vez.
"""

import csv
import io
import os
from collections import defaultdict
from difflib import SequenceMatcher

from casamento import _nucleo, normaliza

CAMPOS_NOMES = ["decisao", "manter", "mencoes_manter", "juntar", "mencoes_juntar",
                "motivo", "bairros_manter", "bairros_juntar", "slug_manter", "slug_juntar"]
CAMPOS_LUGARES = ["decisao", "casa", "mencoes", "bairros_citados", "nome_no_mapa",
                  "endereco", "motivo", "link", "slug", "place_id"]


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
