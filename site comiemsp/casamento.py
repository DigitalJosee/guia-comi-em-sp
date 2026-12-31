"""
Decide se um lugar devolvido por um provedor de mapas e mesmo o restaurante
citado no Reddit. Nao faz rede: recebe candidatos prontos, entao vale para
qualquer fonte e pode ser testado sem gastar consulta.

Candidato: {"nome", "endereco", "lat", "lon", "tipos": [...], "fechado": bool, ...}
"""

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

ACEITA = 0.8

# Palavras que dizem o tipo de casa, agrupadas por sinonimo. Ajudam a separar
# "Bar do Joao" de "Padaria do Joao", mas nao identificam a casa sozinhas.
TIPO_DE_CASA = {p: grupo for grupo, palavras in {
    "bar": "bar boteco botequim",
    "padaria": "padaria panificadora paes",
    "cafe": "cafe cafeteria coffee",
    "pizza": "pizza pizzas pizzaria pizzeria",
    "burger": "burger burgers burguer burguers hamburger hamburguer hamburgueria",
    "churrasco": "churrascaria espetaria",
    "doce": "sorveteria confeitaria doceria doces",
}.items() for p in palavras.split()}
LIGACOES = set("a o as os e de do da dos das em no na".split())
GENERICAS = set(TIPO_DE_CASA) | LIGACOES | set(
    "restaurante restaurant bistro cantina lanchonete lanches forneria grill sp".split()
)
# So explicam sobra no nome do provedor: "Barakah" -> "Barakah Cozinha Arabe".
DESCRITIVAS = GENERICAS | set(
    "cozinha comida culinaria gastronomia cuisine food foods kitchen house bbq "
    "sushi ramen lamen izakaya temaki tonkotsu deli sandwich sandwiches shop "
    "esfiharia esfihas parrillada pastelaria taqueria cervejaria gelateria shawarma peruano peruana "
    "steakhouse steak carnes massas trattoria osteria parrilla rotisserie "
    "emporio mercado sorvetes gelato bakery brunch vegano vegetariano saudavel "
    "arabe japonesa japones coreana korean chinesa italiana italiano mexicana "
    "napoletana napolitana siria sirio libanesa mexico oriental tailandesa brasileira buffet delivery unidade loja oficial".split()
)
TIPOS_COMIDA = {
    "food", "restaurant", "bar", "cafe", "bakery", "pub", "ice_cream",
    "fast_food", "food_court", "food_store", "marketplace", "market",
    "meal_takeaway", "coffee_shop", "brewery", "biergarten",
}


@lru_cache(maxsize=2 ** 17)  # os mesmos nomes e trechos voltam milhares de vezes
def normaliza(texto):
    s = re.sub(r"[º°ª]", "", str(texto or "").lower())  # "89ºC" e "89°C"
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"['’`´]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    # "Sao" sozinho faz parte do nome (Sao Carlos); so a cidade vira "sp"
    return re.sub(r"\bsao paulo\b", "sp", s)


def _nucleo(tokens):
    return [t for t in tokens if t not in GENERICAS]


def _colado(tokens):
    """Nome sem o tipo de casa e sem espacos: "Los Dos" e "LosDos Cantina" -> "losdos"."""
    return "".join(t for t in tokens if t not in GENERICAS or t in LIGACOES)


def _so_erro_de_digitacao(na, nb):
    """Palavra a palavra, e so em palavra longa: 'Lina' e 'Linda' sao outra casa."""
    if len(na) != len(nb):
        return False
    return all(
        x == y or (min(len(x), len(y)) >= 6 and SequenceMatcher(None, x, y).ratio() >= 0.85)
        for x, y in zip(na, nb)
    )


def semelhanca_nome(citado, candidato, contexto=""):
    """0 a 1. `contexto` (endereco, bairro) explica sobras como 'Sukiya Liberdade'."""
    a, b = normaliza(citado).split(), normaliza(candidato).split()
    if not a or not b:
        return 0.0
    if "".join(a) == "".join(b):
        return 1.0

    na, nb = _nucleo(a), _nucleo(b)
    if not na or not nb:
        return 0.0  # so palavras genericas: exige igualdade exata, ja testada
    if {"nao", "aqui"} <= set(b):
        return 0.0  # "DELIVERY Notorious Fish (restaurante nao e aqui!)"

    ta = {TIPO_DE_CASA[t] for t in a if t in TIPO_DE_CASA}
    tb = {TIPO_DE_CASA[t] for t in b if t in TIPO_DE_CASA}
    if ta and tb and not ta & tb:
        return 0.6 if na == nb else 0.0

    lugar = set(normaliza(contexto).split())
    if set(na) <= lugar and set(a) != set(b):
        return 0.7  # "Pizza da Mooca" e "Grill da Mooca": so o bairro coincide
    if "".join(na) == "".join(nb) or _colado(a) == _colado(b):
        return 0.95
    if _so_erro_de_digitacao(na, nb):
        return 0.85

    if nb[:len(na)] == na:
        sobra = set(nb[len(na):]) - DESCRITIVAS
        if not sobra:
            return 0.93
        # nucleo curto ou numero sobrando ("Paris 6") nao identifica a casa
        if len("".join(na)) < 5 or any(t.isdigit() for t in sobra):
            return 0.7
        if not sobra - lugar:
            return 0.9
        # uma palavra so ("Santana") serve a casas demais
        return 0.82 if len(na) > 1 else 0.7
    if set(nb) <= DESCRITIVAS or len("".join(nb)) < 4:
        return 0.0  # "Sushi Bar" e "The Coffee" nao identificam ninguem
    if na[:len(nb)] == nb:
        sobra = set(na[len(nb):]) - DESCRITIVAS
        return 0.9 if not sobra and len("".join(nb)) >= 5 else 0.7
    return _nome_no_meio(na, nb, lugar)


def _nome_no_meio(na, nb, lugar):
    """O mapa poe algo antes do nome: "Restaurante Lamen ASKA", "MOMA ITAIM - Modern Mamma Osteria"."""
    alvo = "".join(na)
    proprio = len("".join(t for t in na if t not in DESCRITIVAS))
    if len(alvo) < 4 or not proprio:
        return 0.0
    for i in range(len(nb)):
        for j in range(i + 1, len(nb) + 1):
            if "".join(nb[i:j]) != alvo:
                continue
            # bairro so explica o que vem depois: "Bela Dama" na R. Bela Cintra e outra casa
            sobra = (set(nb[:i]) - {"the", "la", "le"} | set(nb[j:]) - lugar) - DESCRITIVAS
            if not sobra:
                return 0.9
            # nome curto no meio de outro ("Emporio do Seu Joao Batista"): voce decide
            return 0.82 if len(alvo) >= 12 and proprio >= 6 and not any(t.isdigit() for t in sobra) else 0.7
    return 0.0


def e_lugar_de_comida(tipos):
    if not tipos:
        return True  # provedor nao informou
    return any(t in TIPOS_COMIDA or t.endswith("_restaurant") for t in tipos)


REVISA = 0.6
MAX_UNIDADES = 10


def decide_unidades(nome, citados, candidatos, na_area, aprovados=(), recusados=(),
                    bairro_firme=True):
    """
    Separa os candidatos em enderecos da casa e casos para revisao humana.
    `nome` pode ser uma lista, quando a casa e citada de mais de um jeito.

    `citados` sao os bairros.Local mencionados (so os que ficam na area do mapa).
    `bairro_firme` diz se ha citacoes de bairro bastantes para contradizer o mapa.
    Devolve (unidades, revisar). Status de cada unidade:
      confirmado  nome confere e fica num bairro citado, ou voce aprovou
      provavel    nome confere, mas ninguem disse o bairro
    O que contradiz o que foi citado vai para revisar, com "motivo".
    Muitos enderecos com o mesmo nome e nenhum bairro citado: nao ha o que perguntar
    na planilha, entao revisar traz so {"enderecos_iguais": quantos}.
    """
    from bairros import distancia_ate, perto  # import tardio: bairros usa normaliza daqui

    nomes = [nome] if isinstance(nome, str) else nome
    vistos, aceitos, revisar = set(), [], []
    for c in candidatos:
        pid = c.get("place_id") or (c.get("lat"), c.get("lon"))
        if pid in vistos or pid in recusados or c.get("lat") is None or not na_area(c):
            continue
        vistos.add(pid)
        aprovado = pid in aprovados
        nota = 1.0 if aprovado else max(
            semelhanca_nome(n, c.get("nome"), c.get("endereco") or "") for n in nomes)
        if nota < REVISA or (not aprovado and not e_lugar_de_comida(c.get("tipos"))):
            continue
        if c.get("fechado"):
            if nota >= ACEITA:
                revisar.append({**c, "motivo": "fechado definitivamente"})
        elif nota < ACEITA:
            revisar.append({**c, "motivo": "nome parecido"})
        else:
            citado = any(perto(b, c["lat"], c["lon"]) for b in citados)
            aceitos.append((nota, aprovado, citado, c))

    if aceitos:
        # nome identico elimina os so parecidos: "Braz" nao leva junto "Braz Trattoria"
        corte = max(n for n, *_ in aceitos) - 0.1
        aceitos = [x for x in aceitos if x[0] >= corte or x[1]]
    confirmados = [{**c, "status": "confirmado"} for _, ap, cit, c in aceitos if ap or cit]
    outros = [c for _, ap, cit, c in aceitos if not (ap or cit)]
    if citados and bairro_firme and not confirmados:
        return [], [{**c, "motivo": "bairro diferente do citado"} for c in outros[:5]] + revisar[:5]
    if len(confirmados) + len(outros) > MAX_UNIDADES:
        if not confirmados:
            return [], [{"enderecos_iguais": len(outros)}]
        outros = []  # rede enorme: so a unidade mais proxima de cada bairro citado
        mais_perto = {id(min(confirmados, key=lambda u: distancia_ate(b, u["lat"], u["lon"])))
                      for b in citados} if confirmados else set()
        confirmados = [u for u in confirmados if id(u) in mais_perto or u.get("place_id") in aprovados]
    unidades = confirmados + [{**c, "status": "provavel"} for c in outros]
    return unidades, [] if unidades else revisar[:5]


def unidade_da_mencao(local, unidades):
    """Indice da unidade de que a mencao fala, ou None se nao der para saber."""
    from bairros import distancia_ate, perto

    com_ponto = [(i, u) for i, u in enumerate(unidades) if u.get("lat") is not None]
    if local is None:
        return com_ponto[0][0] if len(unidades) == 1 and com_ponto else None
    proximas = [(distancia_ate(local, u["lat"], u["lon"]), i) for i, u in com_ponto
                if perto(local, u["lat"], u["lon"])]
    return min(proximas)[1] if proximas else None
