"""
Configuracoes usadas pelos scripts e pela pagina de revisao.

Ordem: variavel de ambiente, depois o que foi salvo na pagina, depois o padrao.
As chaves ficam no Gerenciador de Credenciais do sistema (pacote keyring), nunca
em arquivo. O resto fica em configuracao.json, na pasta privada.
"""

import json
import os
from pathlib import Path

try:
    import keyring
except ImportError:
    keyring = None

RAIZ = Path(__file__).resolve().parent
DIR = Path(os.environ.get("COMIEMSP_DATA_DIR", RAIZ.parent / "site comiemsp-private-data"))
ARQUIVO = DIR / "configuracao.json"
SERVICO = "comi-em-sp"
CHAVES = ("LLM_API_KEY", "GOOGLE_PLACES_API_KEY")
PADRAO = {
    "LLM_BASE_URL": "https://openrouter.ai/api/v1",
    "LLM_MODEL": "deepseek/deepseek-v4.1-flash-1214",
    "LLM_PROVIDER": "baidu",
    "JEV_MODEL": "typesafe/jev-1.16",
    "GOOGLE_LIMITE_MES": "4800",
}


def _salvas():
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        return {k: str(v) for k, v in dados.items() if k in PADRAO}
    except (OSError, ValueError, AttributeError):
        return {}


def valor(nome):
    if nome in os.environ:
        return os.environ[nome].strip()
    return _salvas().get(nome, PADRAO[nome]).strip()


def salva(novos):
    dados = {**_salvas(), **{k: str(v).strip() for k, v in novos.items() if k in PADRAO}}
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = ARQUIVO.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ARQUIVO)


def chave_api(nome):
    if os.environ.get(nome):
        return os.environ[nome]
    if keyring is None:
        return None
    try:
        return keyring.get_password(SERVICO, nome) or None
    except Exception:  # sem cofre no sistema: vale so a variavel de ambiente
        return None


def salva_chave(nome, segredo):
    if nome not in CHAVES:
        raise ValueError("chave desconhecida")
    if keyring is None:
        raise RuntimeError("Falta o pacote keyring. Rode: pip install keyring")
    keyring.set_password(SERVICO, nome, segredo.strip())


def apaga_chave(nome):
    if nome in CHAVES and keyring is not None:
        try:
            keyring.delete_password(SERVICO, nome)
        except keyring.errors.PasswordDeleteError:
            pass
