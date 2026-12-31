#!/usr/bin/env python3
"""
Etapa 3 - Agrega mencoes por restaurante e busca coordenadas.

Le o arquivo privado de mencoes e produz data/restaurantes.json, que e o
unico arquivo de dados que o site consome.

Pre-requisitos:
    pip install requests

Uso:
    export GOOGLE_PLACES_API_KEY=...
    python 3_geocode.py
    python 3_geocode.py --nominatim   # usa Nominatim/OSM (gratis)
    python 3_geocode.py --do-zero     # nao reaproveita localizacao ja publicada

Geocodificacao: Google Places API por padrao (Text Search Pro).
Para voltar ao Nominatim/OSM gratuito: --nominatim

Arquivos importantes:
    data/restaurantes.json         saída pública consumida pelo site
    $COMIEMSP_DATA_DIR/geocache.json          cache tecnico privado
    $COMIEMSP_DATA_DIR/geocode_overrides.json edições manuais persistentes
    $COMIEMSP_DATA_DIR/correcoes.csv          comentários com a classificação corrigida
    $COMIEMSP_DATA_DIR/decisoes.json          o que foi decidido na página de revisão
    data/manifest.json              proveniência da saída pública

Cada restaurante e uma casa com uma ou mais unidades (enderecos). As respostas do
Google ficam em cache por 30 dias, entao rodar de novo depois de preencher as
planilhas de revisao nao gasta consulta.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from collections import Counter, defaultdict
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("Falta a dependencia. Rode: pip install requests")

import configuracao
import decisoes
import revisao
from bairros import do_endereco, interpreta, perto
from casamento import decide_unidades, unidade_da_mencao
from decisoes import chave

RAIZ = Path(__file__).resolve().parent
# Menções e cache podem conter texto de terceiros; ficam fora da raiz pública.
DIR = Path(os.environ.get("COMIEMSP_DATA_DIR", RAIZ.parent / "site comiemsp-private-data"))
PUBLIC_DIR = RAIZ / "data"
ENTRADA = DIR / "mencoes.jsonl"
SAIDA = PUBLIC_DIR / "restaurantes.json"
CACHE = DIR / "geocache.json"
CONTADOR = DIR / "consultas_google.json"
OVERRIDES = DIR / "geocode_overrides.json"
MANIFESTO = PUBLIC_DIR / "manifest.json"
REVISAO_NOMES = "revisao_nomes.csv"
REVISAO_LUGARES = "revisao_lugares.csv"
CORRECOES = "correcoes.csv"

NOMINATIM = "https://nominatim.openstreetmap.org/search"
GOOGLE_PLACES = "https://places.googleapis.com/v1/places:searchText"
USER_AGENT = "comiemsp-mapa/1.0 (projeto pessoal de mapa de restaurantes)"
INTERVALO_NOMINATIM = 1.1  # segundos, politica do Nominatim obriga 1 req/s
INTERVALO_GOOGLE = 0.1    # Google aceita bem mais que 1 req/s; ainda segura um pouco

# Caixa delimitadora da cidade de Sao Paulo (esq, cima, dir, baixo).
VIEWBOX = "-46.83,-23.36,-46.36,-23.82"
# Bounding box de segurança para impedir que resultados obviamente fora de
# São Paulo entrem no mapa. A validação não substitui um polígono municipal.
LON_MIN, LON_MAX = -46.83, -46.36
LAT_MIN, LAT_MAX = -23.82, -23.36

# Confianca minima da mencao para entrar no agregado.
CONFIANCA_ACEITA = {"alta", "media"}

GOOGLE_API_KEY = configuracao.chave_api("GOOGLE_PLACES_API_KEY")

PREFIXOS = ("restaurante ", "bar ", "padaria ", "cafe ", "pizzaria ", "boteco ")

OVERRIDES_PADRAO = {
    "aliases": {},
    "places": {},
    "ignore": [],
}


class ErroGeocode(Exception):
    """Erro transitorio/configuracao do provedor. Nao deve virar cache permanente."""


class PararConsultas(Exception):
    """Limite atingido ou chave recusada: nao adianta seguir consultando."""


# Os termos do Google limitam a 30 dias a guarda de coordenadas.
VALIDADE_CACHE = timedelta(days=30)
limite_consultas = 0
consultas_feitas = 0

# O Google da 5.000 Text Search Pro gratis por mes; a folga cobre imprevistos.
LIMITE_MES = int(configuracao.valor("GOOGLE_LIMITE_MES"))
limite_mes = LIMITE_MES


def mes_google():
    """A cota vira a meia-noite do dia 1 no horario do Pacifico. UTC-8 fixo: no
    horario de verao de la vira uma hora depois, o que so erra para o lado seguro."""
    return datetime.now(timezone(timedelta(hours=-8))).strftime("%Y-%m")


def le_contador():
    """Consultas por mes, somando todas as execucoes deste script."""
    if not CONTADOR.exists():
        return {}
    try:
        dados = json.loads(CONTADOR.read_text(encoding="utf-8"))
        return {str(m): int(n) for m, n in dados.items()}
    except (ValueError, AttributeError, TypeError):
        # contar de zero aqui poderia estourar a cota sem ninguem perceber
        raise PararConsultas(f"nao consegui ler {CONTADOR}. Corrija o numero do mes, "
                             'no formato {"2026-12": 1234}.') from None


def conta_consulta():
    """Registra antes de enviar: se algo falhar no meio, sobra e nao falta."""
    dados, mes = le_contador(), mes_google()
    if dados.get(mes, 0) >= limite_mes:
        raise PararConsultas(f"trava mensal: {dados[mes]} consultas em {mes}, limite {limite_mes}")
    dados[mes] = dados.get(mes, 0) + 1
    escreve_json_atomico(CONTADOR, dados)


def slug_para_id(slug):
    """Id amigavel usado no site."""
    return slug.replace(" ", "-")


def normaliza_lista_chaves(valores):
    return {chave(v) for v in valores or [] if chave(v)}


def carrega_json(caminho, padrao):
    if not caminho.exists():
        return padrao
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"JSON invalido em {caminho}: {e}")


def salva_overrides_padrao_se_precisar():
    if not OVERRIDES.exists():
        OVERRIDES.write_text(json.dumps(OVERRIDES_PADRAO, ensure_ascii=False, indent=2), encoding="utf-8")


def carrega_overrides():
    salva_overrides_padrao_se_precisar()
    bruto = carrega_json(OVERRIDES, OVERRIDES_PADRAO)
    aliases = {}
    for origem, destino in (bruto.get("aliases") or {}).items():
        origem_k = chave(origem)
        destino_k = chave(destino)
        if origem_k and destino_k:
            aliases[origem_k] = destino_k

    places = {}
    for slug, dados in (bruto.get("places") or {}).items():
        slug_k = chave(slug)
        if slug_k and isinstance(dados, dict):
            places[slug_k] = dados

    ignore = normaliza_lista_chaves(bruto.get("ignore"))
    return {"aliases": aliases, "places": places, "ignore": ignore}


def resolve_alias(k, aliases):
    """Segue aliases encadeados, com protecao contra loop."""
    vistos = set()
    while k in aliases and k not in vistos:
        vistos.add(k)
        k = aliases[k]
    return k


def aplica_override_nome(k, nome, override):
    return override.get("nome") or nome


def aplica_override_campo(valor, override, campo):
    if campo in override:
        return override[campo]
    return valor


def override_para_local(override):
    """
    Converte uma entrada manual de places em local geocodificado.

    Basta ter place_id OU lat/lon. Se tiver place_id mas nao lat/lon, o site
    ganha o link do Google Maps; se tiver lat/lon, ganha marcador no mapa.
    """
    if not isinstance(override, dict):
        return None
    tem_place_id = bool(override.get("place_id"))
    tem_coord = override.get("lat") is not None and override.get("lon") is not None
    if not tem_place_id and not tem_coord:
        return None
    return {
        "lat": override.get("lat"),
        "lon": override.get("lon"),
        "endereco": override.get("endereco"),
        "place_id": override.get("place_id"),
        "primary_type": override.get("primary_type"),
        "types": override.get("types", []),
        "fonte": "manual",
    }


def fundir_prefixos(grupos):
    """
    Junta 'Restaurante Z Deli' com 'Z Deli', mas mantem 'Bar do Joao'
    separado de 'Padaria do Joao'.

    Regra: uma chave com prefixo so e absorvida se existir a MESMA chave
    sem o prefixo. Assim o nucleo do nome precisa bater exatamente.
    """
    for k in sorted(list(grupos), key=len, reverse=True):
        if k not in grupos:
            continue
        for pref in PREFIXOS:
            if k.startswith(pref):
                nucleo = k[len(pref):]
                if nucleo and nucleo in grupos:
                    grupos[nucleo].extend(grupos.pop(k))
                break
    return grupos


def carrega_cache():
    return carrega_json(CACHE, {}) if CACHE.exists() else {}


def carrega_restaurantes_anteriores():
    if not SAIDA.exists():
        return {}
    dados = carrega_json(SAIDA, [])
    if not isinstance(dados, list):
        return {}
    anteriores = {}
    for r in dados:
        if not isinstance(r, dict):
            continue
        slug = chave(r.get("slug") or r.get("nome") or "")
        if slug:
            anteriores[slug] = r
    return anteriores


def local_em_sao_paulo(local):
    """Rejeita coordenadas obviamente fora da área alvo do mapa.

    Um override explícito contendo apenas place_id continua válido: o site
    pode mostrar o link, mas não cria marcador sem lat/lon.
    """
    if not local:
        return False
    if local.get("lat") is None and local.get("lon") is None:
        return bool(local.get("place_id"))
    try:
        lat = float(local.get("lat"))
        lon = float(local.get("lon"))
    except (TypeError, ValueError):
        return False
    return LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX


def unidades_anteriores(rest):
    """Unidades ja publicadas. O formato antigo tinha um ponto so, sem conferencia."""
    if not rest:
        return []
    if "unidades" in rest:
        return [u for u in rest["unidades"] if local_em_sao_paulo(u)]
    antigo = {c: rest.get(c) for c in ("lat", "lon", "endereco", "place_id", "primary_type", "fonte")}
    if antigo["lat"] is None or not local_em_sao_paulo(antigo):
        return []
    return [{**antigo, "status": "provavel"}]


def consulta_nominatim(consulta):
    """Uma busca no OSM, no formato de casamento.py. Respeita 1 req/s."""
    try:
        r = requests.get(
            NOMINATIM,
            params={"q": consulta, "format": "json", "limit": 10, "viewbox": VIEWBOX, "bounded": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=20,
        )
    except requests.RequestException as e:
        raise ErroGeocode(f"erro de rede (nominatim) em '{consulta}': {type(e).__name__}") from e
    time.sleep(INTERVALO_NOMINATIM)
    if r.status_code in (403, 429):
        raise PararConsultas(f"Nominatim HTTP {r.status_code}")
    if r.status_code != 200:
        raise ErroGeocode(f"Nominatim HTTP {r.status_code}")
    return [{
        "nome": h.get("display_name", "").split(",")[0], "endereco": h.get("display_name"),
        "lat": float(h["lat"]), "lon": float(h["lon"]), "tipos": [h.get("type") or ""],
        "fechado": False, "place_id": None, "primary_type": None,
    } for h in r.json()]


def consulta_google(consulta):
    """Uma chamada paga ao Text Search. Devolve candidatos no formato de casamento.py."""
    global consultas_feitas
    if consultas_feitas >= limite_consultas:
        raise PararConsultas(f"limite de {limite_consultas} consultas atingido")
    conta_consulta()
    consultas_feitas += 1
    try:
        r = requests.post(
            GOOGLE_PLACES,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": GOOGLE_API_KEY,
                # todos do SKU Text Search Pro; incluir campo Enterprise encarece tudo
                "X-Goog-FieldMask": ",".join(f"places.{c}" for c in (
                    "id", "displayName", "location", "formattedAddress", "types",
                    "primaryType", "primaryTypeDisplayName", "businessStatus")),
            },
            json={
                "textQuery": consulta,
                "languageCode": "pt-BR",
                "regionCode": "BR",
                "pageSize": 20,
                "locationBias": {"rectangle": {
                    "low": {"latitude": LAT_MIN, "longitude": LON_MIN},
                    "high": {"latitude": LAT_MAX, "longitude": LON_MAX},
                }},
            },
            timeout=20,
        )
    except requests.RequestException as e:
        raise ErroGeocode(f"erro de rede (google) em '{consulta}': {type(e).__name__}") from e
    time.sleep(INTERVALO_GOOGLE)
    if r.status_code in (400, 401, 403, 429):
        # chave, permissao ou cota: insistir so repetiria o erro milhares de vezes
        raise PararConsultas(f"Google Places HTTP {r.status_code}: {r.text[:300]}")
    if r.status_code != 200:
        raise ErroGeocode(f"Google Places HTTP {r.status_code}: {r.text[:160]}")

    candidatos = []
    for p in r.json().get("places", []):
        loc = p.get("location") or {}
        candidatos.append({
            "nome": (p.get("displayName") or {}).get("text"),
            "endereco": p.get("formattedAddress"),
            "lat": loc.get("latitude"),
            "lon": loc.get("longitude"),
            "tipos": p.get("types") or [],
            "fechado": p.get("businessStatus") == "CLOSED_PERMANENTLY",
            "place_id": p.get("id"),
            "primary_type": (p.get("primaryTypeDisplayName") or {}).get("text") or p.get("primaryType"),
        })
    return candidatos


def candidatos(consulta, cache, args):
    """Candidatos de uma busca, do cache se ainda valer. O cache guarda a resposta
    e nao a decisao: mudar regra ou revisar planilha nao gasta consulta."""
    chave_cache = f"{'osm' if args.nominatim else 'google'}-v2:{consulta}"
    agora = datetime.now(timezone.utc)
    guardado = cache.get(chave_cache)
    if guardado and agora - datetime.fromisoformat(guardado["em"]) < VALIDADE_CACHE:
        return guardado["lugares"]
    if args.parado:
        raise PararConsultas("sem novas consultas")  # o cache acima continua valendo
    lugares = (consulta_nominatim if args.nominatim else consulta_google)(consulta)
    cache[chave_cache] = {"em": agora.isoformat(), "lugares": lugares}
    if len(cache) % 25 == 0:
        escreve_json_atomico(CACHE, cache)  # consulta paga nao pode se perder
    return lugares


def limpa_cache(cache):
    """Tira o que venceu e o formato antigo, que nao guardava o nome do lugar."""
    if any(not (isinstance(v, dict) and "em" in v) for v in cache.values()):
        guarda = DIR / "old_files"
        guarda.mkdir(exist_ok=True)
        escreve_json_atomico(guarda / "geocache.formato-antigo.json", cache)
    limite = datetime.now(timezone.utc) - VALIDADE_CACHE
    return {k: v for k, v in cache.items()
            if isinstance(v, dict) and "em" in v and datetime.fromisoformat(v["em"]) > limite}


def le_mencoes():
    """Mencoes que entram no site e quantas ficaram de fora por baixa confianca."""
    mencoes, descartadas = [], 0
    with ENTRADA.open(encoding="utf-8") as f:
        for linha in f:
            try:
                m = json.loads(linha)
            except json.JSONDecodeError:
                continue
            if not m.get("restaurante"):
                continue
            confianca = chave(m.get("confianca", ""))
            if confianca and confianca not in CONFIANCA_ACEITA:
                descartadas += 1
                continue
            mencoes.append(m)
    return mencoes, descartadas


def agrega_grupos(overrides, mencoes=None):
    descartadas = 0
    if mencoes is None:
        mencoes, descartadas = le_mencoes()
    grupos = defaultdict(list)
    ignoradas = 0
    for m in mencoes:
        k = resolve_alias(chave(m["restaurante"]), overrides["aliases"])
        if k in overrides["ignore"]:
            ignoradas += 1
            continue
        grupos[k].append(m)

    # Mesmas letras, espaco diferente: "Shin Zushi" e "Shinzushi" sao a mesma casa.
    por_letras = defaultdict(list)
    for k in grupos:
        por_letras[k.replace(" ", "")].append(k)
    for iguais in por_letras.values():
        iguais.sort(key=lambda k: (-len(grupos[k]), k))
        for k in iguais[1:]:
            grupos[iguais[0]].extend(grupos.pop(k))

    antes = len(grupos)
    grupos = fundir_prefixos(grupos)
    fundidos_prefixo = antes - len(grupos)
    return grupos, descartadas, ignoradas, fundidos_prefixo


def escolhe_mais_frequente(valores):
    valores = [v for v in valores if v]
    # Counter desempata pela ordem de chegada. Com set() o empate mudava a cada
    # execucao, mudava o texto da consulta e pagava a mesma busca de novo.
    return Counter(valores).most_common(1)[0][0] if valores else None


def monta_restaurante(k, mencoes, unidades, override):
    nomes = defaultdict(int)
    for m in mencoes:
        nomes[m["restaurante"]] += 1
    nome = max(nomes, key=nomes.get)
    nome = aplica_override_nome(k, nome, override)

    locais = [interpreta(m.get("bairro")) for m in mencoes]
    contagem = Counter(x.nome for x in locais if x)
    bairro = aplica_override_campo(
        contagem.most_common(1)[0][0] if contagem
        else next((u["bairro"] for u in unidades if u.get("bairro")), None), override, "bairro")

    placar = [Counter() for _ in unidades]
    for m, local in zip(mencoes, locais):
        i = unidade_da_mencao(local, unidades)
        if i is not None:
            placar[i][m.get("sentimento")] += 1
    unidades = [{
        **{c: u.get(c) for c in ("bairro", "endereco", "lat", "lon", "place_id",
                                 "primary_type", "fonte", "status")},
        "n_mencoes": sum(p.values()), "positivas": p["positivo"],
        "negativas": p["negativo"], "mistas": p["misto"],
    } for u, p in zip(unidades, placar)]
    unidades.sort(key=lambda u: (-u["n_mencoes"], u["status"] != "confirmado"))
    principal = unidades[0] if unidades else {}
    bairros_todos = list(dict.fromkeys(
        [b for b in [bairro, *(n for n, _ in contagem.most_common()),
                     *(u["bairro"] for u in unidades)] if b]))

    cozinhas = [m["cozinha"] for m in mencoes if m.get("cozinha")]
    cozinha = aplica_override_campo(escolhe_mais_frequente(cozinhas), override, "cozinha")

    precos = [m["faixa_preco"] for m in mencoes if m.get("faixa_preco")]
    preco = aplica_override_campo(escolhe_mais_frequente(precos), override, "faixa_preco")

    pos = sum(1 for m in mencoes if m.get("sentimento") == "positivo")
    neg = sum(1 for m in mencoes if m.get("sentimento") == "negativo")
    mis = sum(1 for m in mencoes if m.get("sentimento") == "misto")
    inf = sum(1 for m in mencoes if m.get("sentimento") == "informacao")  # aviso, sem opiniao

    pratos = defaultdict(int)
    for m in mencoes:
        for p in m.get("pratos") or []:
            pratos[p.strip().lower()] += 1
    top_pratos = sorted(pratos.items(), key=lambda x: -x[1])[:8]

    citacoes = [
        {
            "texto": m["citacao"],
            "sentimento": m.get("sentimento"),
            "url": m.get("post_url"),
            "post": m.get("post_titulo"),
        }
        for m in mencoes
        if m.get("citacao")
    ][:12]

    return {
        "nome": nome,
        "slug": k,
        "id": slug_para_id(k),
        "bairro": bairro,
        "bairros": bairros_todos,
        "cozinha": cozinha,
        "faixa_preco": preco,
        # ponto da unidade principal, para quem so quer um
        **{c: principal.get(c) for c in ("lat", "lon", "endereco", "place_id",
                                         "primary_type", "fonte", "status")},
        "unidades": unidades,
        "mencoes_sem_unidade": len(mencoes) - sum(u["n_mencoes"] for u in unidades),
        "n_mencoes": len(mencoes),
        "positivas": pos,
        "negativas": neg,
        "mistas": mis,
        **({"informativas": inf} if inf else {}),
        "score": round((pos - neg) / max(len(mencoes) - inf, 1), 2),
        "pratos": [{"nome": p, "vezes": v} for p, v in top_pratos],
        "citacoes": citacoes,
    }


def pedido_pelo_nome(k, args):
    return k in normaliza_lista_chaves(args.slug)


def sha256_arquivo(caminho):
    h = hashlib.sha256()
    with caminho.open("rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest()


def escreve_json_atomico(caminho, valor):
    """Evita deixar o JSON público truncado se o processo for interrompido."""
    temporario = caminho.with_suffix(caminho.suffix + ".tmp")
    texto = json.dumps(valor, ensure_ascii=False, indent=1)
    for tentativa in range(6):
        try:
            temporario.write_text(texto, encoding="utf-8")
            temporario.replace(caminho)
            return
        except PermissionError:  # antivirus ou indexador do Windows segurando o arquivo
            if tentativa == 5:
                raise
            time.sleep(0.3)


def busca_unidades(k, nome, mencoes, cache, anteriores, overrides, revisados, args):
    """Devolve (unidades, origem, revisar)."""
    override = overrides["places"].get(k, {})
    local_manual = override_para_local(override)
    if local_manual:
        if local_em_sao_paulo(local_manual):
            return [{**local_manual, "status": "confirmado"}], "manual", []
        print(f"    override fora da área de São Paulo rejeitado: {nome}")
        return [], "falha", []

    antigas = [] if args.do_zero else unidades_anteriores(anteriores.get(k))
    iguais = (anteriores.get(k) or {}).get("enderecos_iguais")
    sem_consulta = (antigas, "reuso" if antigas else "nao_consultado",
                    [{"enderecos_iguais": iguais}] if iguais and not antigas and not args.do_zero else [])
    fora = args.so and k not in args.so
    if args.offline or fora or (not args.so and len(mencoes) < args.min_mencoes and not pedido_pelo_nome(k, args)):
        return sem_consulta

    citados = Counter(x for x in (interpreta(m.get("bairro")) for m in mencoes)
                      if x and local_em_sao_paulo({"lat": x.lat, "lon": x.lon}))
    # Todo mundo falou da unidade de Itu ou Campinas: nao ha o que por no mapa.
    if not citados and any(interpreta(m.get("bairro")) for m in mencoes):
        if not any(not m.get("bairro") for m in mencoes):
            return [], "fora_da_area", []

    aprovados, recusados = revisados.get(k, (set(), set()))

    # Um bairro solto em 70 mencoes pode ser engano; um em duas ja pesa.
    firme = sum(citados.values()) >= 0.15 * len(mencoes)

    # aprovado na planilha entra mesmo se veio da busca de outro nome da casa
    extras_aprovados = [args.por_id[p] for p in sorted(aprovados) if p in args.por_id]

    # "Make Hommus" e "Make Hummus Not War" juntados: vale o que bater com qualquer um
    # dos nomes usados de verdade, nao so com o mais comum.
    usos = Counter(m["restaurante"] for m in mencoes)
    nomes = [nome] + [n for n, v in usos.items() if n != nome and v >= 0.2 * len(mencoes)]

    def decide(lugares):
        return decide_unidades(nomes, list(citados), [*lugares, *extras_aprovados], local_em_sao_paulo,
                               aprovados, recusados, firme)

    try:
        if override.get("consulta"):
            lugares = candidatos(override["consulta"], cache, args)
            return (*_origem(decide(lugares)),)
        lugares = list(candidatos(f"{nome}, São Paulo, SP", cache, args))
        unidades, revisar = decide(lugares)
        # Bairro citado sem unidade achada: procura la. Ate duas buscas extras.
        extras = 0
        for local, vezes in citados.most_common():
            if extras == 2 or (vezes < 2 and unidades):
                break
            if any(perto(local, u["lat"], u["lon"]) for u in unidades):
                continue
            extras += 1
            lugares += candidatos(f"{nome}, {local.nome}, São Paulo, SP", cache, args)
            unidades, revisar = decide(lugares)
        return _origem((unidades, revisar))
    except PararConsultas as e:
        if not args.parado:
            print(f"\nConsultas encerradas: {e}\nSigo só com o que já está guardado.\n")
        args.parado = True
        return sem_consulta
    except ErroGeocode as e:
        print(f"    {e}")
        return sem_consulta


def _origem(resultado):
    unidades, revisar = resultado
    return unidades, "consulta" if unidades else "falha", revisar


def carrega_revisados():
    """{slug: (place_ids aprovados, recusados)} a partir da planilha."""
    r = defaultdict(lambda: (set(), set()))
    for x in revisao.le(DIR / REVISAO_LUGARES):
        d, (slug, pid) = revisao.decisao(x), revisao.id_lugares(x)
        if d:
            r[slug][0 if d == "s" else 1].add(pid)
    return r


def junta_nomes_aprovados(grupos):
    """Aplica as linhas com "s" de revisao_nomes.csv. Um nome pode aparecer em varias
    linhas: todos os ligados entre si viram uma casa, com o slug do mais citado.
    Devolve {slug que saiu: slug que ficou}."""
    vizinhos = defaultdict(set)
    for x in revisao.le(DIR / REVISAO_NOMES):
        a, b = x.get("slug_manter"), x.get("slug_juntar")
        if revisao.decisao(x) == "s" and a and b:
            vizinhos[a].add(b)
            vizinhos[b].add(a)
    destino, vistos = {}, set()
    for inicio in list(vizinhos):
        if inicio in vistos:
            continue
        ligados, fila = {inicio}, [inicio]
        while fila:
            novos = vizinhos[fila.pop()] - ligados
            ligados |= novos
            fila.extend(novos)
        vistos |= ligados
        vivos = sorted((k for k in ligados if k in grupos), key=lambda k: (-len(grupos[k]), k))
        for k in vivos[1:]:
            grupos[vivos[0]].extend(grupos.pop(k))
        destino.update({k: vivos[0] for k in ligados if vivos and k != vivos[0]})
    return destino


def leva_revisoes(revisados, destino):
    """O endereco decidido para um nome vale para a casa em que ele foi juntado."""
    for de, para in destino.items():
        if de in revisados:
            for i in (0, 1):
                revisados[para][i].update(revisados[de][i])
    for aprovados, recusados in revisados.values():
        recusados -= aprovados


def agrupa(overrides, revisados, dados, mencoes=None):
    """Todas as juncoes e decisoes, na ordem em que valem. A pagina de revisao usa a
    mesma funcao, para mostrar exatamente o que vai para o site."""
    descartadas = 0
    if mencoes is None:
        mencoes, descartadas = le_mencoes()
    lista = dados["decisoes"]
    avisos = decisoes.marca(mencoes, lista)
    grupos, _, ignoradas, fundidos = agrega_grupos(
        overrides, [m for m in mencoes if "_destino" not in m])
    juntados = junta_nomes_aprovados(grupos)
    leva_revisoes(revisados, juntados)

    casa_de = {chave(m["restaurante"]): k for k, v in grupos.items() for m in v}
    letras = {k.replace(" ", ""): k for k in grupos}
    proprios = decisoes.separados(lista)
    foi = {}  # casas juntadas inteiras na pagina de revisao

    def origem(nome):
        c = chave(nome)
        if c in grupos or c in foi or c in proprios:
            return c
        k = resolve_alias(c, overrides["aliases"])
        k = juntados.get(k, k)
        return k if k in grupos or k in foi else casa_de.get(c) or letras.get(c.replace(" ", "")) or c

    def acha(nome):
        """Slug atual da casa com esse nome, mesmo que ela tenha sido juntada a outra."""
        k = origem(nome)
        while k in foi:
            k = foi[k]
        return k

    decisoes.coloca(grupos, [m for m in mencoes if "_destino" in m], acha, proprios)

    corrigidos, avisos_correcoes = revisao.corrige_sentimentos(
        grupos, revisao.le(DIR / CORRECOES),
        {k: v.get("nome") for k, v in overrides["places"].items()})
    for m in mencoes:
        m["_base"] = m.get("sentimento")
        if "_sentimento" in m:  # decidido na pagina vale mais que na planilha
            m["sentimento"] = m["_sentimento"]

    nomes, ajustes, avisos_casas = decisoes.junta_casas(grupos, lista, acha, foi)
    avisos += avisos_casas
    for k, nome in nomes.items():
        overrides["places"][k] = {"nome": nome, **overrides["places"].get(k, {})}
    for de in foi:
        revisados[acha(de)][0].update(revisados[de][0])
    # o que foi decidido na casa que saiu ja esta nos enderecos que ela levou
    decisoes.enderecos([d for d in lista if d["tipo"] == "endereco" and origem(d["slug"]) not in foi], acha, ajustes)
    for k, (fora, aceitas) in ajustes.items():
        pids = {u["place_id"] for u in aceitas}
        revisados[k][0].update(pids)
        revisados[k][0].difference_update(fora)
        revisados[k][1].difference_update(pids)
        revisados[k][1].update(fora)
    return {"grupos": grupos, "descartadas": descartadas, "ignoradas": ignoradas,
            "fundidos": fundidos, "juntados": juntados, "corrigidos": corrigidos,
            "avisos_correcoes": avisos_correcoes, "avisos": avisos, "enderecos": ajustes,
            "separados": proprios, "acha": acha}


def ajusta_unidades(unidades, ajuste):
    """Tira os enderecos recusados e devolve os aceitos na pagina de revisao."""
    fora, aceitas = ajuste
    ficam = [u for u in unidades if u.get("place_id") not in fora]
    tem = {u.get("place_id") for u in ficam}
    novas = {u["place_id"]: dict(u) for u in aceitas if u["place_id"] not in tem | fora}
    return ficam + list(novas.values())


def herda_anteriores(grupos, anteriores):
    """Se a casa trocou de slug, leva junto os enderecos que ela ja tinha."""
    for k, mencoes in grupos.items():
        if k not in anteriores:
            for c in dict.fromkeys(chave(m["restaurante"]) for m in mencoes if "_destino" not in m):
                if c in anteriores and c not in grupos:
                    anteriores[k] = anteriores[c]
                    break
    return anteriores


def main():
    # Nomes em português podem não ser representáveis no code page do terminal
    # Windows; nunca deixe uma linha de log abortar a geração.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")

    ap = argparse.ArgumentParser()
    ap.add_argument("--nominatim", action="store_true",
                    help="usa Nominatim/OSM (gratis) em vez do Google Places")
    ap.add_argument("--do-zero", action="store_true",
                    help="nao reaproveita nenhuma localizacao ja publicada")
    ap.add_argument("--slug", action="append", default=[],
                    help="consulta este restaurante mesmo abaixo do minimo. Pode repetir.")
    ap.add_argument("--so", action="append", default=[],
                    help="consulta SOMENTE este restaurante; o resto fica como esta. Pode repetir.")
    ap.add_argument("--offline", action="store_true",
                    help="reagrega as mencoes sem fazer novas consultas de geocode")
    ap.add_argument("--min-mencoes", type=int, default=3,
                    help="so consulta lugares com ao menos N mencoes (padrao: 3)")
    ap.add_argument("--limite", type=int, default=3000,
                    help="maximo de consultas pagas nesta execucao (padrao: 3000)")
    ap.add_argument("--limite-mes", type=int, default=LIMITE_MES,
                    help=f"maximo de consultas pagas no mes, somando execucoes (padrao: {LIMITE_MES})")
    args = ap.parse_args()
    global limite_consultas, limite_mes
    limite_consultas = args.limite
    limite_mes = args.limite_mes
    args.so = normaliza_lista_chaves(args.so)
    args.parado = False  # vira True se a cota acabar ou a chave for recusada

    if not ENTRADA.exists():
        sys.exit(f"Nao encontrei {ENTRADA}. Rode 2_extracao.py primeiro.")

    if args.offline:
        print("Geocode: offline (reusa somente locais anteriores/manual)\n")
    elif args.nominatim:
        print("Geocode: Nominatim/OSM (gratis, 1 req/s)\n")
    else:
        if not GOOGLE_API_KEY:
            sys.exit(
                "Falta a chave do Google. Salve em Configurações (python revisar.py)\n"
                "ou defina GOOGLE_PLACES_API_KEY no ambiente.\n"
                "Chave em console.cloud.google.com, ative 'Places API (New)'.\n"
                "Ou rode com --nominatim/--offline."
            )
        try:
            usadas = le_contador().get(mes_google(), 0)
        except PararConsultas as e:
            sys.exit(f"Parei antes de consultar: {e}")
        print(f"Geocode: Google Places API (ate {args.limite} consultas nesta execucao)")
        print(f"Neste mes: {usadas} de {limite_mes} ja usadas por este script\n")

    overrides = carrega_overrides()
    revisados = carrega_revisados()
    revisao.cria_correcoes(DIR / CORRECOES)
    try:
        dados = decisoes.carrega(DIR / decisoes.ARQUIVO)
    except ValueError as e:
        sys.exit(f"Parei para nao perder a sua revisao: {e}")
    feito = agrupa(overrides, revisados, dados)
    grupos, descartadas, ignoradas, juntados = feito["grupos"], feito["descartadas"], feito["ignoradas"], feito["juntados"]
    fundidos_prefixo, corrigidos, avisos_correcoes = feito["fundidos"], feito["corrigidos"], feito["avisos_correcoes"]
    if juntados:
        print(f"{len(juntados)} nomes juntados pela planilha de revisao.")

    if dados["decisoes"]:
        print(f"{len(dados['decisoes'])} decisoes da pagina de revisao.")
    if corrigidos:
        print(f"{corrigidos} comentarios com a classificacao corrigida.")

    if fundidos_prefixo:
        print(f"{fundidos_prefixo} grupos fundidos por prefixo generico.")
    if overrides["aliases"]:
        print(f"{len(overrides['aliases'])} aliases manuais carregados.")
    if overrides["places"]:
        print(f"{len(overrides['places'])} overrides de lugar carregados.")
    if ignoradas:
        print(f"{ignoradas} mencoes ignoradas por override.")

    print(f"{len(grupos)} restaurantes distintos ({descartadas} mencoes de baixa confianca descartadas).")
    print("Geocodificando...\n")

    cache = limpa_cache(carrega_cache())
    args.por_id = {c["place_id"]: c for v in cache.values() for c in v["lugares"] if c.get("place_id")}
    anteriores = herda_anteriores(grupos, carrega_restaurantes_anteriores())
    saida = []
    acertos = falhas = 0
    origens = Counter()
    donos = {}  # place_id -> (slug, nome) da casa mais citada
    para_revisar, mesmo_lugar = [], []
    interrompido = False

    try:
        for i, (k, mencoes) in enumerate(
            # mais citados primeiro: gastam a cota antes e ganham disputa de place_id
            sorted(grupos.items(), key=lambda g: (-len(g[1]), g[0])), 1
        ):
            override = overrides["places"].get(k, {})
            nome = aplica_override_nome(
                k, escolhe_mais_frequente([m["restaurante"] for m in mencoes]), override)
            unidades, origem, revisar = busca_unidades(
                k, nome, mencoes, cache, anteriores, overrides, revisados, args)
            if k in feito["enderecos"]:
                unidades = ajusta_unidades(unidades, feito["enderecos"][k])
            origens[origem] += 1

            livres = []
            for u in unidades:
                u = {**u, "bairro": u.get("bairro") or do_endereco(u.get("endereco")),
                     "fonte": u.get("fonte") or ("nominatim" if args.nominatim else "google")}
                pid = u.get("place_id")
                if pid in donos:
                    # dois nomes no mesmo endereco: quase sempre e a mesma casa
                    mesmo_lugar.append((donos[pid], k))
                    continue
                if pid:
                    donos[pid] = k
                livres.append(u)

            rest = monta_restaurante(k, mencoes, livres, override)
            for c in revisar:
                if "enderecos_iguais" in c:  # o site avisa; nao vira linha da planilha
                    rest["enderecos_iguais"] = c["enderecos_iguais"]
            revisar = [c for c in revisar if "enderecos_iguais" not in c]
            saida.append(rest)
            acertos += bool(livres)
            falhas += not livres
            for c in revisar:
                para_revisar.append({
                    "casa": nome, "mencoes": len(mencoes),
                    "bairros_citados": ", ".join(rest["bairros"][:5]),
                    "nome_no_mapa": c.get("nome"), "endereco": c.get("endereco"),
                    "motivo": c["motivo"], "slug": k, "place_id": c.get("place_id"),
                    "link": f"https://www.google.com/maps/place/?q=place_id:{c.get('place_id')}",
                })
            print(f"[{i}/{len(grupos)}] {origem:14} {len(livres)} un. {nome} ({len(mencoes)} mencoes)")

    except KeyboardInterrupt:
        interrompido = True
        print("\nInterrompido. A saída pública não será substituída por uma geração parcial.")

    DIR.mkdir(parents=True, exist_ok=True)
    if interrompido:
        escreve_json_atomico(CACHE, cache)
        raise SystemExit(130)
    PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    escreve_json_atomico(CACHE, cache)

    # Mais mencionados primeiro.
    saida.sort(key=lambda r: (-r["n_mencoes"], r["slug"]))
    escreve_json_atomico(SAIDA, saida)

    manifest = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # Não exponha caminho absoluto da máquina no artefato público.
        "input": "private-data/mencoes.jsonl",
        "input_sha256": sha256_arquivo(ENTRADA),
        "mentions_in": sum(len(v) for v in grupos.values()),
        "restaurants_out": len(saida),
        "with_coordinates": acertos,
        "units": sum(len(r["unidades"]) for r in saida),
        "geocoder": "offline" if args.offline else ("nominatim" if args.nominatim else "google"),
        "model": os.environ.get("LLM_MODEL"),
        "notes": "Generated from private intermediate data; validate before publication.",
    }
    escreve_json_atomico(MANIFESTO, manifest)

    contagem = {k: len(v) for k, v in grupos.items()}
    sugestoes = [(a, b, "mesmo endereço no mapa") for a, b in dict.fromkeys(mesmo_lugar)]
    sugestoes += [s for s in revisao.nomes_parecidos(contagem) if max(contagem[s[0]], contagem[s[1]]) > 1]
    # nome separado na pagina nao volta como pergunta
    sugestoes = [s for s in sugestoes if not {s[0], s[1]} & feito["separados"]]
    por_slug = {r["slug"]: r for r in saida}
    unicas = {}
    for a, b, motivo in sugestoes:
        unicas.setdefault(frozenset((a, b)), {
            "manter": por_slug[a]["nome"], "mencoes_manter": contagem[a],
            "juntar": por_slug[b]["nome"], "mencoes_juntar": contagem[b], "motivo": motivo,
            "bairros_manter": ", ".join(por_slug[a]["bairros"][:4]),
            "bairros_juntar": ", ".join(por_slug[b]["bairros"][:4]),
            "slug_manter": a, "slug_juntar": b,
        })
    if feito["avisos"]:
        print(f"\nATENCAO: {len(feito['avisos'])} decisoes da pagina de revisao nao foram aplicadas:")
        for aviso in feito["avisos"]:
            print(f"  {aviso}")
    # No fim, porque a lista de casas acima passa de mil linhas.
    if avisos_correcoes:
        print(f"\nATENCAO: {len(avisos_correcoes)} linhas de {CORRECOES} nao foram aplicadas:")
        for aviso in avisos_correcoes:
            print(f"  {aviso}")

    n_nomes = revisao.escreve(DIR / REVISAO_NOMES, revisao.CAMPOS_NOMES,
                              list(unicas.values()), revisao.id_nomes)
    n_lugares = None
    if args.so:  # so estas casas foram consultadas: as pendencias das outras continuam
        para_revisar += [x for x in revisao.le(DIR / REVISAO_LUGARES)
                         if not revisao.decisao(x) and x["slug"] not in args.so]
    if not args.offline:
        n_lugares = revisao.escreve(DIR / REVISAO_LUGARES, revisao.CAMPOS_LUGARES,
                                    para_revisar, revisao.id_lugares)

    status = Counter(u["status"] for r in saida for u in r["unidades"])
    print(f"\n{len(saida)} casas, {acertos} no mapa ({acertos * 100 // max(len(saida), 1)}%), "
          f"{sum(status.values())} unidades: {status['confirmado']} confirmadas, {status['provavel']} prováveis.")
    print("Origem: " + ", ".join(f"{o} {n}" for o, n in origens.most_common()))
    print(f"Consultas ao Google nesta execução: {consultas_feitas}")
    if not args.offline and not args.nominatim:
        print(f"Consultas ao Google no mês: {le_contador().get(mes_google(), 0)} de {limite_mes}")
    print(f"\nPara revisar em {DIR}:")
    print(f"  {REVISAO_NOMES}: {n_nomes} pares de nomes")
    if n_lugares is not None:
        print(f"  {REVISAO_LUGARES}: {n_lugares} endereços")
    print(f"Overrides: {OVERRIDES}")
    print(f"Saida: {SAIDA}")
    if falhas:
        print(f"\n{falhas} sem coordenada aparecem numa lista lateral no site, fora do mapa.")


if __name__ == "__main__":
    main()
