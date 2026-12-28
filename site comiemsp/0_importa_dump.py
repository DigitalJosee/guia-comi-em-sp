#!/usr/bin/env python3
"""
Converte dumps no formato Pushshift para o posts.jsonl privado (nosso schema).

Se voce tem o dump, nao precisa falar com a API do Reddit em momento nenhum.

Uso:
    python 0_importa_dump.py
    python 0_importa_dump.py --flairs "Avaliação"     # so posts de avaliacao
    python 0_importa_dump.py --min-comentarios 3

Entrada esperada (no diretorio privado):
    r_ComiEmSp_posts.jsonl
    r_ComiEmSp_comments.jsonl
Saida:
    <COMIEMSP_DATA_DIR>/posts.jsonl -> mesmo formato que 2_extracao.py consome
"""

import argparse
import json
import os
import sys
from collections import defaultdict

PASTA = os.path.dirname(os.path.abspath(__file__))
# Dumps e intermediarios contem dados de terceiros e ficam fora da raiz publica.
# Use COMIEMSP_DATA_DIR para apontar para um local privado diferente.
DIR_DADOS = os.environ.get(
    "COMIEMSP_DATA_DIR",
    os.path.join(os.path.dirname(PASTA), "site comiemsp-private-data"),
)
ARQ_POSTS = os.path.join(DIR_DADOS, "r_ComiEmSp_posts.jsonl")
ARQ_COMS = os.path.join(DIR_DADOS, "r_ComiEmSp_comments.jsonl")
SAIDA = os.path.join(DIR_DADOS, "posts.jsonl")

# Conteudo que o Reddit apagou. Nao entra no corpus: nao da pra extrair
# opiniao de "[deleted]", e a politica do Reddit pede que conteudo removido
# nao seja mantido.
MORTO = {"[deleted]", "[removed]", ""}

# Comentario muito curto ("isso", "+1", "tambem acho") custa chamada de LLM
# e nao rende mencao. O corte fica baixo de proposito: "Braz e otima" tem
# 14 chars e e uma opiniao valida.
MIN_CHARS_COMENTARIO = 12


def le_jsonl(caminho):
    """Le jsonl tolerando linha corrompida (dump publico costuma ter alguma)."""
    if not os.path.exists(caminho):
        sys.exit(f"Nao encontrei {os.path.basename(caminho)} em {PASTA}")
    ruins = 0
    registros = []
    with open(caminho, encoding="utf-8", errors="replace") as f:
        for linha in f:
            linha = linha.strip()
            if not linha:
                continue
            try:
                registros.append(json.loads(linha))
            except json.JSONDecodeError:
                ruins += 1
    if ruins:
        print(f"  {ruins} linha(s) ilegivel(is) ignorada(s)")
    return registros


def vivo(texto):
    return (texto or "").strip() not in MORTO


def calcula_profundidade(comentarios_do_post):
    """
    Reconstroi a profundidade de cada comentario pela cadeia de parent_id.

    parent_id vem prefixado: t3_xxx = filho do post (profundidade 0),
    t1_xxx = resposta a outro comentario. Como o dump nao vem ordenado,
    resolve por passadas ate estabilizar em vez de assumir ordem.
    """
    por_id = {c["id"]: c for c in comentarios_do_post}
    profundidade = {}

    for c in comentarios_do_post:
        pai = (c.get("parent_id") or "")
        if pai.startswith("t3_"):
            profundidade[c["id"]] = 0

    # Cada passada resolve um nivel. O limite evita loop infinito se o dump
    # tiver ciclo ou pai faltando.
    for _ in range(60):
        mudou = False
        for c in comentarios_do_post:
            if c["id"] in profundidade:
                continue
            pai_id = (c.get("parent_id") or "").split("_")[-1]
            if pai_id in profundidade:
                profundidade[c["id"]] = profundidade[pai_id] + 1
                mudou = True
        if not mudou:
            break

    # Pai ausente do dump: trata como raiz em vez de descartar o texto.
    for c in comentarios_do_post:
        profundidade.setdefault(c["id"], 0)
    return profundidade


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flairs", default=None,
                    help="So posts cujo flair contenha este texto (ex: 'Avaliação')")
    ap.add_argument("--min-comentarios", type=int, default=0,
                    help="Descarta post com menos comentarios uteis que isso")
    args = ap.parse_args()

    print("Lendo dumps...")
    posts = le_jsonl(ARQ_POSTS)
    coms = le_jsonl(ARQ_COMS)
    print(f"  {len(posts)} posts, {len(coms)} comentarios")

    # Agrupa comentarios por post. link_id vem como t3_<id>.
    por_post = defaultdict(list)
    for c in coms:
        if not vivo(c.get("body")):
            continue
        if len(c["body"].strip()) < MIN_CHARS_COMENTARIO:
            continue
        alvo = (c.get("link_id") or "").split("_")[-1]
        if alvo:
            por_post[alvo].append(c)

    # Comentarios cujo post nao veio no dump ficam de fora. O post entra como novo
    # na extracao quando um dump completo o trouxer.
    ausentes = set(por_post) - {p["id"] for p in posts}
    if ausentes:
        print(f"  {len(ausentes)} posts ausentes do dump: "
              f"{sum(len(por_post[i]) for i in ausentes)} comentarios ficam de fora")

    os.makedirs(os.path.dirname(SAIDA), exist_ok=True)

    escritos = 0
    pulados_flair = 0
    pulados_vazios = 0
    total_coms = 0

    with open(SAIDA, "w", encoding="utf-8") as saida:
        for p in posts:
            flair = p.get("link_flair_text") or ""
            if args.flairs and args.flairs.lower() not in flair.lower():
                pulados_flair += 1
                continue

            meus = por_post.get(p["id"], [])
            if len(meus) < args.min_comentarios:
                pulados_vazios += 1
                continue

            titulo = (p.get("title") or "").strip()
            texto = p.get("selftext") or ""
            if not vivo(texto):
                texto = ""
            # Post sem titulo nem comentario nao tem o que extrair.
            if not titulo and not texto and not meus:
                pulados_vazios += 1
                continue

            prof = calcula_profundidade(meus)
            # Ordena por score: se 2_extracao.py precisar truncar por limite de
            # contexto, o que sobra e o comentario mais votado.
            meus.sort(key=lambda c: -(c.get("score") or 0))

            registro = {
                "id": p["id"],
                "titulo": titulo,
                "texto": texto,
                "score": p.get("score") or 0,
                "n_comentarios": len(meus),
                "criado_utc": int(float(p.get("created_utc") or 0)),
                "flair": flair,
                "url": "https://www.reddit.com" + (p.get("permalink") or ""),
                "comentarios": [
                    {
                        "id": c["id"],
                        "texto": c["body"].strip(),
                        "score": c.get("score") or 0,
                        "profundidade": prof[c["id"]],
                        "criado_utc": int(float(c.get("created_utc") or 0)),
                    }
                    for c in meus
                ],
            }
            saida.write(json.dumps(registro, ensure_ascii=False) + "\n")
            escritos += 1
            total_coms += len(meus)

    print(f"\nEscrevi {escritos} posts com {total_coms} comentarios em {SAIDA}")
    if pulados_flair:
        print(f"  {pulados_flair} pulados pelo filtro de flair")
    if pulados_vazios:
        print(f"  {pulados_vazios} pulados por nao ter conteudo aproveitavel")
    print("\nNota: o campo 'autor' nao e importado. O mapa nao usa, e nao guardar")
    print("dado de usuario evita a regra do Reddit de deletar em 48h.")
    print("\nProximo passo:  python 2_extracao.py --do-zero --limite 20   (teste barato)")


if __name__ == "__main__":
    main()
