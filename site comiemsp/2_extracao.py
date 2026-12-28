#!/usr/bin/env python3
"""
Etapa 2 - Extracao estruturada das mencoes de restaurante via LLM.

Usa o SDK da OpenAI, entao funciona com qualquer provedor que exponha a API
no formato OpenAI: OpenRouter (default), DeepSeek, OpenAI, Groq, Together,
Ollama local, etc. So muda base_url + modelo.

Le o arquivo privado posts.jsonl e produz o arquivo privado mencoes.jsonl,
onde cada linha e uma mencao a um restaurante com prato, sentimento, faixa de
preco e citacao.

Pre-requisitos:
    pip install openai

Configuracao (OpenRouter servido pela Baidu, o default):
    export LLM_API_KEY=...                       # chave em openrouter.ai/keys
    # base_url, modelo e provedor ja vem prontos, nao precisa mexer

Outros provedores - basta sobrescrever:
    export LLM_BASE_URL=https://api.deepseek.com    ; export LLM_MODEL=deepseek-flash
    export LLM_BASE_URL=https://api.openai.com/v1   ; export LLM_MODEL=gpt-4o-mini
    export LLM_BASE_URL=https://api.groq.com/openai/v1
    export LLM_BASE_URL=http://localhost:11434/v1   ; export LLM_MODEL=qwen2.5  # Ollama

Uso:
    python 2_extracao.py --limite 20    # teste barato primeiro
    python 2_extracao.py                # processa tudo que falta
    python 2_extracao.py --paralelo 8   # acelera com requisicoes concorrentes
    python 2_extracao.py --do-zero      # extrai tudo de novo com o prompt atual

--do-zero grava em mencoes.nova.jsonl e so troca o arquivo oficial quando todos
os posts terminarem; o antigo vai para old_files/. Pode interromper e repetir o
mesmo comando para continuar.

O script e retomavel: guarda os ids de post ja processados e nunca
reprocessa, entao pode interromper com Ctrl+C sem perder trabalho.
"""

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

try:
    from openai import OpenAI
except ImportError:
    sys.exit("Falta a dependencia. Rode: pip install openai")

# Dados brutos/intermediarios ficam fora da raiz servida pelo site.
# Pode ser sobrescrito para outro disco/local seguro.
RAIZ = Path(__file__).resolve().parent
DIR = Path(os.environ.get("COMIEMSP_DATA_DIR", RAIZ.parent / "site comiemsp-private-data"))
ENTRADA = DIR / "posts.jsonl"
SAIDA = DIR / "mencoes.jsonl"
PROCESSADOS = DIR / ".processados"

# OpenRouter, servido so pela Baidu, e o padrao. Credenciais nunca ficam no codigo.
BASE_URL = os.environ.get("LLM_BASE_URL", "https://openrouter.ai/api/v1")
MODELO = os.environ.get("LLM_MODEL", "deepseek/deepseek-v4.1-flash-1214")
# So vale no OpenRouter. Vazio deixa o OpenRouter escolher qualquer provedor.
PROVEDOR = os.environ.get("LLM_PROVIDER", "baidu").strip()
API_KEY = os.environ.get("LLM_API_KEY")

MAX_CHARS_POR_PARTE = 12000  # thread maior que isso vira varias chamadas
MAX_TOKENS_RESPOSTA = 8000
MAX_TENTATIVAS = 4

# Alguns provedores (sobretudo proxies) rejeitam response_format sem avisar:
# respondem 200 com corpo fora do formato em vez de erro. Nesses casos o
# script nao tem como detectar sozinho, entao da para desligar na mao.
SEM_JSON_MODE = os.environ.get("LLM_SEM_JSON_MODE", "").strip() not in ("", "0")

# A palavra "json" precisa aparecer no prompt quando se usa response_format
# json_object - exigencia da DeepSeek e tambem da OpenAI.
PROMPT = """Voce recebe um post do subreddit r/ComiEmSP (comunidade brasileira sobre restaurantes em Sao Paulo) junto com seus comentarios.

Extraia TODAS as mencoes a estabelecimentos gastronomicos (restaurantes, bares, padarias, cafes, food trucks, docerias).

Para cada mencao, devolva um objeto com:
- "restaurante": nome do estabelecimento, sem bairro nem enfeites. Ex: "z deli do itaim" -> "Z Deli". Corrija grafia so se o proprio texto mostrar a forma correta. Se o nome estiver ambiguo ou nao der para identificar, ignore a mencao.
- "nome_citado": o nome exatamente como aparece no texto, copiado sem corrigir. Ex: "z deli do itaim".
- "bairro": bairro, rua, estacao ou shopping onde fica A UNIDADE de que a pessoa fala. Apenas UM lugar, sem juntar com barra ou "e". Se for fora da cidade de Sao Paulo, use o nome da cidade. null se o texto nao disser.
- "trecho_bairro": o trecho literal do texto que mostra esse bairro (ate 120 caracteres). null se bairro for null.
- "cozinha": tipo de cozinha em uma ou duas palavras (ex: "japonesa", "pizzaria", "boteco", "cafeteria", "padaria"). null se nao der para dizer.
- "sentimento": "positivo", "negativo" ou "misto".
- "pratos": lista de pratos ou itens especificos citados. Lista vazia se nenhum.
- "faixa_preco": "barato", "medio", "caro" ou null. Baseie-se no que o texto diz, nao em suposicao.
- "citacao": um trecho curto e literal do texto (ate 200 caracteres) que sustenta o sentimento.
- "confianca": "alta", "media" ou "baixa" - o quanto voce confia que essa mencao e uma avaliacao real do lugar.

Regras importantes:
- Uma mencao por par (restaurante, opiniao). Se tres pessoas elogiam o mesmo lugar no mesmo post, gere tres mencoes.
- Se alguem apenas PERGUNTA sobre um lugar sem opinar, nao gere mencao.
- Nao invente nada. Se o texto nao diz, use null ou lista vazia.
- Redes com varias unidades: mantenha o nome da rede em "restaurante" e a unidade em "bairro" quando houver.
- NAO use o que voce sabe sobre o restaurante para preencher bairro: so vale o que esta escrito no post ou nos comentarios.
- Se o TITULO ou CORPO diz o bairro do restaurante principal do post, vale tambem para comentarios sobre esse mesmo restaurante, mas nunca para outros restaurantes citados.
- Em listas ("Leggera, Carlos, Pizza da Mooca"), o bairro de um item nao vale para os outros. Se o bairro faz parte do nome ("Pizza da Mooca"), isso nao e o bairro.
- Bairro que a pessoa so usa como ponto de partida ("moro na Saude, vale ir ate...") nao conta.

Responda apenas com um json valido no formato {"mencoes": [...]}, sem texto antes ou depois. Se nao houver nenhuma mencao valida, devolva {"mencoes": []}."""


def monta_partes(post, comentarios=None):
    """Texto do post em uma ou mais partes. Titulo e corpo se repetem em todas,
    porque e neles que costuma estar o bairro do restaurante principal."""
    cab = [f"TITULO: {post['titulo']}"]
    if post.get("flair"):
        cab.append(f"FLAIR: {post['flair']}")
    if post.get("texto"):
        cab.append(f"CORPO: {post['texto'][:MAX_CHARS_POR_PARTE // 2]}")
    cab = "\n".join(cab) + "\n\nCOMENTARIOS:\n"

    partes, atual, tamanho = [], [], len(cab)
    for c in post.get("comentarios", []) if comentarios is None else comentarios:
        indent = "  " * min(c.get("profundidade", 0), 3)
        linha = f"{indent}[{c['score']} pts] {c['texto']}"[:MAX_CHARS_POR_PARTE // 2]
        if atual and tamanho + len(linha) > MAX_CHARS_POR_PARTE:
            partes.append((cab, atual))
            atual, tamanho = [], len(cab)
        atual.append(linha)
        tamanho += len(linha) + 1
    partes.append((cab, atual))
    return partes


def _plano(texto):
    s = unicodedata.normalize("NFKD", str(texto or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _texto(valor, limite):
    if not isinstance(valor, str):
        return None
    valor = re.sub(r"\s+", " ", valor).strip()[:limite]
    return None if _plano(valor) in ("", "null", "none", "n a") else valor


def valida_mencao(m, texto, descartes):
    """Confere tipos e exige que nome, bairro e citacao existam mesmo no texto."""
    if not isinstance(m, dict):
        descartes["formato"] += 1
        return None
    fonte = f" {_plano(texto)} "

    def existe(trecho):
        p = _plano(trecho)
        return bool(p) and p in fonte

    nome = _texto(m.get("restaurante"), 80)
    if not nome:
        descartes["sem_nome"] += 1
        return None
    citado = _texto(m.get("nome_citado"), 120)
    if not existe(citado):
        citado = nome if existe(nome) else None
    if not citado:
        descartes["nome_fora_do_texto"] += 1
        return None
    sentimento = _plano(m.get("sentimento"))
    if sentimento not in ("positivo", "negativo", "misto"):
        descartes["sentimento_invalido"] += 1
        return None

    bairro, trecho = _texto(m.get("bairro"), 60), _texto(m.get("trecho_bairro"), 160)
    if bairro and not (existe(trecho) or existe(bairro)):
        descartes["bairro_sem_prova"] += 1  # descarta o bairro, nao a mencao
        bairro = trecho = None
    citacao = _texto(m.get("citacao"), 200)
    if citacao and not existe(citacao):
        descartes["citacao_nao_literal"] += 1
        citacao = None
    preco, confianca = _plano(m.get("faixa_preco")), _plano(m.get("confianca"))
    pratos = m.get("pratos") if isinstance(m.get("pratos"), list) else []
    return {
        "restaurante": nome,
        "nome_citado": citado,
        "bairro": bairro,
        "trecho_bairro": trecho if bairro and existe(trecho) else None,
        "cozinha": _texto(m.get("cozinha"), 40),
        "sentimento": sentimento,
        "pratos": [p for p in (_texto(x, 60) for x in pratos[:15]) if p],
        "faixa_preco": preco if preco in ("barato", "medio", "caro") else None,
        "citacao": citacao,
        "confianca": confianca if confianca in ("alta", "media", "baixa") else "baixa",
    }


def limpa(bruto):
    """Remove cerca de bloco de codigo, quando o modelo insiste em usar."""
    bruto = bruto.strip()
    if bruto.startswith("```"):
        bruto = bruto.split("```")[1]
        if bruto.startswith("json"):
            bruto = bruto[4:]
        bruto = bruto.strip()
    return bruto


class RespostaForaDoFormato(Exception):
    """Provedor respondeu algo que nao e uma resposta OpenAI valida."""


def conteudo_da_resposta(resp):
    """
    Extrai o texto da resposta validando o formato antes de indexar.

    O SDK 2.x nao valida estritamente: se o provedor devolve JSON
    duplamente codificado ou um erro com status 200, o objeto que chega
    aqui pode ser uma string. Sem esta checagem o sintoma era
    "'str' object has no attribute 'choices'", que nao diz nada sobre a
    causa real e aparecia repetido em cada post.
    """
    if isinstance(resp, str):
        raise RespostaForaDoFormato(
            f"provedor devolveu texto, nao um objeto: {resp[:200]!r}"
        )
    escolhas = getattr(resp, "choices", None)
    if not escolhas:
        erro = getattr(resp, "error", None)
        if erro:
            raise RespostaForaDoFormato(f"provedor devolveu erro: {str(erro)[:200]}")
        raise RespostaForaDoFormato(
            f"resposta sem 'choices' (tipo {type(resp).__name__}): {str(resp)[:200]}"
        )
    return escolhas[0].message.content or ""


class PararTudo(Exception):
    """Erro de conta ou configuracao: repetir em cada post nao resolve."""


MOTIVO_PARADA = {
    401: "chave recusada. Confira LLM_API_KEY (ela precisa ser do provedor acima).",
    402: "saldo insuficiente no provedor.",
    404: "modelo ou provedor indisponivel. No OpenRouter, confira tambem se "
         "openrouter.ai/settings/privacy permite o provedor escolhido.",
}
gasto = []  # custo de cada chamada em US$, quando o provedor informa


def confere_erro_no_corpo(resp):
    """O OpenRouter pode responder 200 com o erro dentro do corpo."""
    escolhas = getattr(resp, "choices", None)
    erro = getattr(resp, "error", None)
    if not isinstance(erro, dict) and isinstance(escolhas, list) and escolhas:
        erro = getattr(escolhas[0], "error", None)
        if getattr(escolhas[0], "finish_reason", None) == "error" and not isinstance(erro, dict):
            erro = {"message": "geracao interrompida pelo provedor"}
    if isinstance(erro, dict):
        if erro.get("code") in MOTIVO_PARADA:
            raise PararTudo(MOTIVO_PARADA[erro["code"]])
        raise RuntimeError(f"erro do provedor: {str(erro.get('message'))[:120]}")


class RespostaCortada(Exception):
    """Bateu no limite de tokens: o JSON veio pela metade."""


def extrai(cliente, post, descartes):
    """Todas as mencoes validas do post. Levanta erro em vez de devolver parcial,
    para o post nao ser marcado como feito com mencoes faltando."""
    fila, saida = monta_partes(post), []
    while fila:
        cab, linhas = fila.pop(0)
        texto = cab + "\n".join(linhas)
        try:
            brutas = chama_modelo(cliente, texto, post["id"])
        except RespostaCortada:
            if len(linhas) < 2:
                raise
            meio = len(linhas) // 2
            fila[:0] = [(cab, linhas[:meio]), (cab, linhas[meio:])]
            continue
        saida += [v for v in (valida_mencao(m, texto, descartes) for m in brutas) if v]
    return saida


def chama_modelo(cliente, texto, post_id, usa_json_mode=not SEM_JSON_MODE):
    """Uma chamada, com retry em erro transitorio. Devolve a lista crua de mencoes."""
    kwargs = {
        "model": MODELO,
        "max_tokens": MAX_TOKENS_RESPOSTA,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": texto},
        ],
    }
    if "deepseek.com" in BASE_URL:
        # raciocinio vem ligado, custa mais e ignora temperature=0
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    elif "openrouter.ai" in BASE_URL:
        kwargs["extra_body"] = {"reasoning": {"enabled": False}}
        if PROVEDOR:
            kwargs["extra_body"]["provider"] = {
                "only": [PROVEDOR], "allow_fallbacks": False, "require_parameters": True}
    if usa_json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    espera = 2
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            resp = cliente.chat.completions.create(**kwargs)
            custo = getattr(getattr(resp, "usage", None), "cost", None)
            if isinstance(custo, (int, float)):
                gasto.append(custo)
            confere_erro_no_corpo(resp)
        except PararTudo:
            raise
        except Exception as e:
            msg = str(e)
            if getattr(e, "status_code", None) in MOTIVO_PARADA:
                raise PararTudo(f"{MOTIVO_PARADA[e.status_code]}\n    {msg[:200]}") from None
            # Provedor que nao suporta json_object: refaz sem o parametro.
            if usa_json_mode and "response_format" in msg:
                print("    aviso: provedor sem JSON mode, seguindo sem ele")
                kwargs.pop("response_format", None)
                usa_json_mode = False
                continue
            if tentativa == MAX_TENTATIVAS:
                raise
            print(f"    erro transitorio ({msg[:80]}), retry em {espera}s")
            time.sleep(espera)
            espera *= 2
            continue

        try:
            bruto = limpa(conteudo_da_resposta(resp))
            if getattr(resp.choices[0], "finish_reason", None) == "length":
                raise RespostaCortada(f"resposta cortada no post {post_id}")
        except RespostaForaDoFormato as e:
            # Proxy que rejeita response_format calado: responde 200 com corpo
            # torto em vez de erro. Tenta sem JSON mode antes de desistir.
            if usa_json_mode:
                print("    aviso: resposta fora do formato, tentando sem JSON mode")
                kwargs.pop("response_format", None)
                usa_json_mode = False
                continue
            raise RespostaForaDoFormato(
                f"{e}\n    Confira LLM_BASE_URL, LLM_MODEL e LLM_PROVIDER."
            ) from None
        try:
            dados = json.loads(bruto)
        except json.JSONDecodeError:
            if tentativa == MAX_TENTATIVAS:
                raise ValueError(f"JSON invalido {MAX_TENTATIVAS}x no post {post_id}")
            print("    JSON invalido, tentando de novo")
            continue

        if isinstance(dados, list):
            mencoes = dados
        elif isinstance(dados, dict):
            mencoes = dados.get("mencoes", [])
        else:
            raise RespostaForaDoFormato(
                f"JSON de mencoes tem tipo inesperado: {type(dados).__name__}"
            )
        if not isinstance(mencoes, list):
            raise RespostaForaDoFormato("campo 'mencoes' nao e uma lista")
        return mencoes
    raise ValueError(f"sem resposta valida no post {post_id}")


def descarta_incompletos(saida, feitos):
    """Tira linhas de post interrompido no meio da gravacao, que sera refeito."""
    if not saida.exists():
        return
    boas = []
    for linha in saida.read_text(encoding="utf-8").splitlines():
        try:
            if json.loads(linha)["post_id"] in feitos:
                boas.append(linha + "\n")
        except (json.JSONDecodeError, KeyError):
            pass
    tmp = saida.with_suffix(".tmp")
    tmp.write_text("".join(boas), encoding="utf-8")
    tmp.replace(saida)


def conclui_do_zero(saida, processados, aceitar_falhas):
    """Troca o arquivo oficial pelo novo, guardando o antigo."""
    with ENTRADA.open(encoding="utf-8") as f:
        todos = {json.loads(linha)["id"] for linha in f}
    feitos = set(processados.read_text().split()) if processados.exists() else set()
    faltam = len(todos - feitos)
    if faltam and not (aceitar_falhas and feitos and faltam <= len(todos) * 0.05):
        print(f"\nFaltam {faltam} de {len(todos)} posts. O arquivo antigo continua valendo; "
              "rode o mesmo comando para continuar.")
        return
    guarda = DIR / "old_files"
    guarda.mkdir(exist_ok=True)
    marca = datetime.now().strftime("%Y%m%d-%H%M%S")
    for antigo in (SAIDA, PROCESSADOS):
        if antigo.exists():
            shutil.copy2(antigo, guarda / f"{antigo.name.lstrip('.')}.{marca}")
    saida.replace(SAIDA)
    processados.replace(PROCESSADOS)
    print(f"\nExtracao nova em uso. A anterior esta em {guarda} (sufixo {marca}).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limite", type=int, help="processa no maximo N posts")
    ap.add_argument("--paralelo", type=int, default=4,
                    help="requisicoes concorrentes (default 4)")
    ap.add_argument("--do-zero", action="store_true",
                    help="extrai todos os posts de novo, sem tocar no arquivo atual ate terminar")
    ap.add_argument("--aceitar-falhas", action="store_true",
                    help="com --do-zero, conclui mesmo se alguns posts falharem")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    saida = DIR / "mencoes.nova.jsonl" if args.do_zero else SAIDA
    processados = DIR / ".processados.nova" if args.do_zero else PROCESSADOS

    if not API_KEY:
        sys.exit(
            "Defina LLM_API_KEY no ambiente. A chave nao tem valor padrao.\n"
            "OpenRouter: https://openrouter.ai/keys"
        )
    if not ENTRADA.exists():
        sys.exit(f"Nao encontrei {ENTRADA}. Rode 0_importa_dump.py primeiro.")
    DIR.mkdir(parents=True, exist_ok=True)

    feitos = set()
    if processados.exists():
        feitos = set(processados.read_text().split())
    if args.do_zero:
        descarta_incompletos(saida, feitos)

    posts = []
    with ENTRADA.open(encoding="utf-8") as f:
        for linha in f:
            p = json.loads(linha)
            if p["id"] not in feitos:
                posts.append(p)

    if args.limite:
        posts = posts[: args.limite]
    if not posts:
        print("Nada novo para processar.")
        if args.do_zero:
            conclui_do_zero(saida, processados, args.aceitar_falhas)
        return

    via = f" (so {PROVEDOR})" if "openrouter.ai" in BASE_URL and PROVEDOR else ""
    print(f"Provedor: {BASE_URL}{via}")
    print(f"Modelo:   {MODELO}")
    print(f"{len(posts)} posts a processar ({len(feitos)} ja feitos), "
          f"{args.paralelo} em paralelo.\n")

    cliente = OpenAI(api_key=API_KEY, base_url=BASE_URL)
    trava = threading.Lock()
    total = {"mencoes": 0, "feitos": 0, "erros": 0}
    descartes = Counter()

    with saida.open("a", encoding="utf-8") as fout, \
         processados.open("a", encoding="utf-8") as fproc, \
         ThreadPoolExecutor(max_workers=args.paralelo) as pool:

        futuros = {pool.submit(extrai, cliente, p, descartes): p for p in posts}
        try:
            for fut in as_completed(futuros):
                post = futuros[fut]
                try:
                    mencoes = fut.result()
                except PararTudo as e:
                    print(f"\nParei: {e}\nO que ja foi extraido esta salvo.")
                    pool.shutdown(wait=False, cancel_futures=True)
                    sys.exit(1)
                except RespostaForaDoFormato as e:
                    # Erro de formato e do provedor, nao do post: nao melhora
                    # nos proximos. Aborta em vez de repetir 2000 vezes.
                    print(f"\nProvedor incompativel: {e}")
                    pool.shutdown(wait=False, cancel_futures=True)
                    sys.exit(1)
                except Exception as e:
                    total["erros"] += 1
                    print(f"    erro no post {post['id']}: {str(e)[:160]}")
                    if total["erros"] >= 10 and not total["feitos"]:
                        print("\n10 erros seguidos sem nenhum acerto: confira chave, modelo e saldo.")
                        pool.shutdown(wait=False, cancel_futures=True)
                        sys.exit(1)
                    continue

                for m in mencoes:
                    m["post_id"] = post["id"]
                    m["post_url"] = post["url"]
                    m["post_titulo"] = post["titulo"]
                    m["criado_utc"] = post["criado_utc"]

                # Escrita serializada: threads compartilham o mesmo arquivo.
                with trava:
                    for m in mencoes:
                        fout.write(json.dumps(m, ensure_ascii=False) + "\n")
                    fout.flush()
                    fproc.write(post["id"] + "\n")
                    fproc.flush()
                    total["mencoes"] += len(mencoes)
                    total["feitos"] += 1
                    n = total["feitos"]

                print(f"[{n}/{len(posts)}] {len(mencoes)} mencoes | {post['titulo'][:55]}")
        except KeyboardInterrupt:
            print("\nInterrompido. Progresso salvo, os pendentes rodam na proxima vez.")
            pool.shutdown(wait=False, cancel_futures=True)

    print(f"\n{total['mencoes']} mencoes extraidas. Saida: {saida}")
    if gasto:
        print(f"Custo desta execucao: US$ {sum(gasto):.4f}")
    if descartes:
        print("Descartes: " + ", ".join(f"{k} {v}" for k, v in descartes.most_common()))
    if total["erros"]:
        print(f"{total['erros']} posts falharam. Rode o mesmo comando para tentar so eles.")
    if args.do_zero:
        conclui_do_zero(saida, processados, args.aceitar_falhas)


if __name__ == "__main__":
    main()
