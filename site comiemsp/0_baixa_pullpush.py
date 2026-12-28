#!/usr/bin/env python3
"""
Baixa posts e comentarios novos do r/ComiEmSP pela API publica do PullPush e
junta ao dump que ja existe na pasta privada.

    python 0_baixa_pullpush.py            # baixa o que falta
    python 0_baixa_pullpush.py --juntar   # junta ao dump (guarda copia do antigo)
    python 0_importa_dump.py              # depois, gera o posts.jsonl

Retomavel: Ctrl+C e rodar de novo continua de onde parou. Um pedido por vez,
com pausa, porque o servico e gratuito e costuma estar sobrecarregado. O nome
dos autores nao e guardado.
"""

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("Falta a dependencia. Rode: pip install requests")

DIR = Path(os.environ.get(
    "COMIEMSP_DATA_DIR", Path(__file__).resolve().parent.parent / "site comiemsp-private-data"))
API = "https://api.pullpush.io/reddit/search"
SUB = "ComiEmSP"
PAUSA = 4
TENTATIVAS = 6
SOBREPOSICAO = 2 * 86400  # relê dois dias: o fim do dump pode estar incompleto
TIPOS = {
    "submission": ("r_ComiEmSp_posts.jsonl", "pullpush_posts.jsonl",
                   ("id", "title", "selftext", "score", "num_comments", "created_utc",
                    "link_flair_text", "permalink")),
    "comment": ("r_ComiEmSp_comments.jsonl", "pullpush_comments.jsonl",
                ("id", "body", "score", "created_utc", "link_id", "parent_id", "permalink")),
}


def quando(r):
    return int(float(r["created_utc"]))


def dia(ts):
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y")


def le(caminho):
    if not caminho.exists():
        return []
    saida = []
    with caminho.open(encoding="utf-8", errors="replace") as f:
        for linha in f:
            try:
                saida.append(json.loads(linha))
            except json.JSONDecodeError:
                pass
    return saida


def pede(tipo, depois):
    """Uma pagina, da mais antiga para a mais nova."""
    espera, erro = 10, None
    for tentativa in range(TENTATIVAS):
        if tentativa:
            print(f"    {erro}; nova tentativa em {espera}s", flush=True)
            time.sleep(espera)
            espera = min(espera * 2, 120)
        try:
            r = requests.get(f"{API}/{tipo}/", timeout=90, params={
                "subreddit": SUB, "size": 100, "after": depois,
                "sort": "asc", "sort_type": "created_utc"})
        except requests.RequestException as e:
            erro = type(e).__name__
            continue
        if r.status_code in (403, 429):
            # limite do servico: insistir so prolonga o bloqueio
            sys.exit(f"O PullPush bloqueou por excesso de uso (HTTP {r.status_code}). O que ja "
                     "baixou esta salvo; tente de novo em algumas horas.")
        if r.status_code != 200:
            erro = f"HTTP {r.status_code}"
            continue
        try:
            corpo = r.json()
        except ValueError:
            erro = "resposta ilegivel"
            continue
        if corpo.get("error") or not isinstance(corpo.get("data"), list):
            erro = f"erro da API: {str(corpo.get('error'))[:80]}"
            continue
        return corpo["data"]
    sys.exit(f"Desisti apos {TENTATIVAS} tentativas ({erro}). O que ja baixou esta salvo; "
             "rode o mesmo comando para continuar.")


def baixa(tipo):
    dump, novo, campos = TIPOS[tipo]
    antigos = le(DIR / dump)
    if not antigos:
        sys.exit(f"Nao encontrei {dump} em {DIR}")
    baixados = le(DIR / novo)
    vistos = {r["id"] for r in baixados}
    cursor = max(map(quando, baixados)) - 1 if baixados else max(map(quando, antigos)) - SOBREPOSICAO
    print(f"{tipo}: a partir de {dia(cursor)}", flush=True)

    vazias = 0
    with (DIR / novo).open("a", encoding="utf-8") as f:
        while True:
            bruta = [r for r in pede(tipo, cursor) if r.get("created_utc")]
            pagina = [r for r in bruta
                      if str(r.get("subreddit", "")).lower() == SUB.lower() and r.get("id")]
            ineditos = [r for r in pagina if r["id"] not in vistos]
            fim = max(map(quando, bruta), default=cursor)
            if not ineditos and fim > cursor + 1:
                cursor = fim  # pagina so com repetidos: ainda pode haver algo adiante
                time.sleep(PAUSA)
                continue
            if not ineditos:
                # sob carga a API as vezes devolve vazio: confirma antes de encerrar
                vazias += 1
                if vazias == 2:
                    break
                time.sleep(PAUSA * 2)
                continue
            vazias = 0
            for r in ineditos:
                vistos.add(r["id"])
                f.write(json.dumps({c: r.get(c) for c in campos}, ensure_ascii=False) + "\n")
            f.flush()
            # -1 porque dois itens podem ter o mesmo segundo
            cursor = max(cursor + 1, fim - 1)
            print(f"  +{len(ineditos)} (total {len(vistos)}), ate {dia(cursor)}", flush=True)
            time.sleep(PAUSA)
    return len(vistos)


def junta():
    marca = datetime.now().strftime("%Y%m%d-%H%M%S")
    guarda = DIR / "old_files"
    guarda.mkdir(exist_ok=True)
    for dump, novo, _ in TIPOS.values():
        caminho = DIR / dump
        ids = {r["id"] for r in le(caminho)}
        ineditos = {r["id"]: r for r in le(DIR / novo) if r["id"] not in ids}
        if not ineditos:
            print(f"{dump}: nada novo")
            continue
        shutil.copy2(caminho, guarda / f"{dump}.{marca}")
        tmp = caminho.with_suffix(".tmp")
        shutil.copy2(caminho, tmp)
        with tmp.open("rb+") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
            for r in sorted(ineditos.values(), key=quando):
                f.write((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8"))
        tmp.replace(caminho)
        print(f"{dump}: {len(ids)} + {len(ineditos)} novos. Copia do antigo em {guarda.name}/")
    print("\nProximo passo: python 0_importa_dump.py")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--juntar", action="store_true", help="junta o que foi baixado ao dump")
    if ap.parse_args().juntar:
        junta()
        return
    for tipo in TIPOS:
        baixa(tipo)
    print("\nDownload completo. Proximo passo: python 0_baixa_pullpush.py --juntar")


if __name__ == "__main__":
    main()
