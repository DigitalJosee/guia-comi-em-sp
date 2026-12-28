"""
Transforma o que as pessoas escrevem ("Itaim", "região da Paulista",
"Vila Buarque/Santa Cecília") em um lugar padronizado, com coordenada.

A coordenada serve para comparar com o endereco: no Reddit o mesmo restaurante
aparece como Higienopolis, Consolacao e Vila Buarque, e so a distancia mostra
que e uma casa so.

bairros.json vem do OpenStreetMap ((c) colaboradores do OpenStreetMap, ODbL):
bairros, estacoes, shoppings e cidades da regiao. O que falta la esta em MANUAL,
com coordenada aproximada do centro do bairro ou do trecho comercial da rua.
"""

import json
import math
import re
from collections import namedtuple
from functools import lru_cache
from pathlib import Path

from casamento import normaliza

# tipo: bairro | referencia (rua, estacao, shopping) | cidade
Local = namedtuple("Local", "nome lat lon tipo")
RAIO_KM = {"bairro": 2.2, "referencia": 1.6, "cidade": 7.0}

MANUAL = {
    "centro": ("Centro", -23.5450, -46.6390, "bairro"),
    "paulista": ("Paulista", -23.5614, -46.6559, "referencia"),
    "augusta": ("Augusta", -23.5555, -46.6580, "referencia"),
    "jardins": ("Jardins", -23.5660, -46.6670, "bairro"),
    "bixiga": ("Bixiga", -23.5570, -46.6460, "bairro"),
    "sumare": ("Sumaré", -23.5454, -46.6812, "bairro"),
    "belenzinho": ("Belenzinho", -23.5380, -46.5930, "bairro"),
    "oscar freire": ("Oscar Freire", -23.5610, -46.6700, "referencia"),
    "faria lima": ("Faria Lima", -23.5760, -46.6880, "referencia"),
    "ibirapuera": ("Ibirapuera", -23.5874, -46.6576, "bairro"),
    "vila da saude": ("Vila da Saúde", -23.6200, -46.6330, "bairro"),
    "berrini": ("Berrini", -23.6060, -46.6930, "referencia"),
    "largo do paissandu": ("Largo do Paissandu", -23.5420, -46.6385, "referencia"),
    "campos eliseos": ("Campos Elíseos", -23.5345, -46.6450, "bairro"),
    "arouche": ("Arouche", -23.5420, -46.6465, "referencia"),
    "25 de marco": ("25 de Março", -23.5440, -46.6310, "referencia"),
    "fradique coutinho": ("Fradique Coutinho", -23.5600, -46.6880, "referencia"),
    "vila baruel": ("Vila Baruel", -23.5060, -46.6640, "bairro"),
    "analia franco": ("Anália Franco", -23.5610, -46.5610, "bairro"),
    "alameda santos": ("Alameda Santos", -23.5660, -46.6540, "referencia"),
    "lins de vasconcelos": ("Lins de Vasconcelos", -23.5780, -46.6220, "referencia"),
    "panamby": ("Panamby", -23.6300, -46.7280, "bairro"),
    "vila nova conceicao": ("Vila Nova Conceição", -23.5930, -46.6690, "bairro"),
    "largo da batata": ("Largo da Batata", -23.5670, -46.6940, "referencia"),
    "nova cantareira": ("Nova Cantareira", -23.4790, -46.6150, "referencia"),
    "tutoia": ("Tutóia", -23.5770, -46.6490, "referencia"),
    "congonhas": ("Congonhas", -23.6270, -46.6560, "referencia"),
    "ricardo jafet": ("Ricardo Jafet", -23.6000, -46.6210, "referencia"),
    "jardim paulistano": ("Jardim Paulistano", -23.5700, -46.6850, "bairro"),
    "jardim america": ("Jardim América", -23.5680, -46.6720, "bairro"),
    "praca roosevelt": ("Praça Roosevelt", -23.5485, -46.6470, "referencia"),
    "vergueiro": ("Vergueiro", -23.5690, -46.6400, "referencia"),
    "alto da mooca": ("Alto da Mooca", -23.5660, -46.5830, "bairro"),
    "bela cintra": ("Bela Cintra", -23.5570, -46.6620, "referencia"),
    "copan": ("Copan", -23.5464, -46.6445, "referencia"),
    "frei caneca": ("Frei Caneca", -23.5540, -46.6530, "referencia"),
    "peixoto gomide": ("Peixoto Gomide", -23.5600, -46.6570, "referencia"),
    "braz leme": ("Braz Leme", -23.5100, -46.6430, "referencia"),
    "mackenzie": ("Mackenzie", -23.5475, -46.6520, "referencia"),
    "japan house": ("Japan House", -23.5712, -46.6455, "referencia"),
    "vila zelina": ("Vila Zelina", -23.5890, -46.5660, "bairro"),
    "santa cruz": ("Santa Cruz", -23.5990, -46.6367, "referencia"),
    "shopping paulista": ("Shopping Pátio Paulista", -23.5707, -46.6440, "referencia"),
    "allianz parque": ("Allianz Parque", -23.5275, -46.6785, "referencia"),
    "vila pompeia": ("Pompeia", -23.5330, -46.6850, "bairro"),
    "se": ("Sé", -23.5500, -46.6335, "bairro"),
    "barra funda": ("Barra Funda", -23.5290, -46.6610, "bairro"),
    "jardim das bandeiras": ("Jardim das Bandeiras", -23.5540, -46.6960, "bairro"),
    "jardim das acacias": ("Jardim das Acácias", -23.6230, -46.7000, "bairro"),
    "avenida ipiranga": ("Avenida Ipiranga", -23.5435, -46.6420, "referencia"),
    "alameda campinas": ("Alameda Campinas", -23.5670, -46.6560, "referencia"),
    "reboucas": ("Rebouças", -23.5640, -46.6790, "referencia"),
    "sorocaba": ("Sorocaba", -23.5015, -47.4526, "cidade"),
    "campos do jordao": ("Campos do Jordão", -22.7390, -45.5910, "cidade"),
    "rio de janeiro": ("Rio de Janeiro", -22.9068, -43.1729, "cidade"),
    "vila romana": ("Vila Romana", -23.5310, -46.6950, "bairro"),
}
APELIDOS = {
    "divisa morumbi taboao da serra": "taboao da serra",
    "itaim": "itaim bibi", "bexiga": "bixiga", "pompeia": "vila pompeia",
    "centro historico": "centro", "centro velho": "centro", "centro expandido": "centro",
    "centro historico de sp": "centro", "regiao central": "centro",
    "praca da republica": "republica", "paissandu": "largo do paissandu",
    "largo do arouche": "arouche", "campos elisios": "campos eliseos",
    "santa efigenia": "santa ifigenia", "brooklyn": "brooklin",
    "leopoldina": "vila leopoldina", "vila analia franco": "analia franco",
    "vila analia": "analia franco", "vila clementina": "vila clementino",
    "vila guarani zona sul": "vila guarani", "fradique": "fradique coutinho",
    "conselheiro carrao": "carrao", "vila carrao": "carrao",
    "sao caetano": "sao caetano do sul", "sao bernardo": "sao bernardo do campo",
    "penha de franca": "penha", "patio paulista": "shopping paulista",
    "brigadeiro luis antonio": "brigadeiro", "klabin": "chacara klabin",
    "sao miguel": "sao miguel paulista", "juscelino": "juscelino kubitschek",
    "jk": "juscelino kubitschek", "marechal": "marechal deodoro",
}
# Grande demais para dizer onde fica: nao vira bairro nem busca.
VAGOS = set("sp|zona norte|zona sul|zona leste|zona oeste|zn|zs|zl|zo|abc|abc paulista|"
            "regiao norte|regiao sul|regiao leste|regiao oeste|grande sp|jardim|"
            "marginal tiete|marginal pinheiros|radial leste".split("|"))
_ENFEITE = re.compile(r"^(regiao d[aeo]s?|regiao|proximo a[os]?|perto d[aeo]|bairro d[aeo]?|metro|estacao|"
                      r"avenida|av|rua|r|alameda|al|shopping) ")


@lru_cache(maxsize=1)
def _base():
    bruto = json.loads((Path(__file__).with_name("bairros.json")).read_text(encoding="utf-8"))
    base = {k: Local(*v) for k, v in bruto.items()}
    base.update({k: Local(*v) for k, v in MANUAL.items()})
    return base


def distancia_km(lat1, lon1, lat2, lon2):
    rad = math.pi / 180
    m = (math.sin((lat2 - lat1) * rad / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lon2 - lon1) * rad / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(m))


def _um(texto):
    k, enfeitado = normaliza(texto), False
    while k and k not in VAGOS:
        achado = _base().get(APELIDOS.get(k, k))
        # sem o prefixo, "Alameda Santos" nao pode virar a cidade de Santos
        if achado and not (enfeitado and achado.tipo == "cidade"):
            return achado
        curto = _ENFEITE.sub("", k)
        if curto == k:
            return None
        k, enfeitado = curto, True
    return None


@lru_cache(maxsize=None)
def interpreta(texto):
    """Devolve Local ou None se for vago, desconhecido ou dois lugares distantes."""
    if not texto or not isinstance(texto, str):
        return None
    inteiro = _um(texto)
    if inteiro:
        return inteiro
    partes = [p for p in re.split(r"[/,()]| e/ou | e | ou ", texto) if p.strip()]
    if len(partes) < 2:
        return None
    # cidade manda: "Ferrazópolis, São Bernardo do Campo" e fora de Sao Paulo
    locais = [x for x in map(_um, partes) if x]
    for x in locais if len(partes) == 2 and re.search(r"[,(]", texto) else []:
        if x.tipo == "cidade":
            return x
    if not locais or len(locais) < sum(normaliza(p) not in VAGOS for p in partes):
        return None
    a = locais[0]
    if any(distancia_km(a.lat, a.lon, b.lat, b.lon) > 3 for b in locais[1:]):
        return None  # "Moema e Perdizes": sao duas unidades, nao da para saber qual
    return a


def distancia_ate(local, lat, lon):
    return distancia_km(local.lat, local.lon, lat, lon)


def perto(local, lat, lon):
    return distancia_ate(local, lat, lon) <= RAIO_KM[local.tipo]


def do_endereco(endereco):
    """'R. X, 10 - Lj 2 - Mooca, São Paulo - SP, ...' -> 'Mooca' (ou a cidade)."""
    m = re.search(r"(?:^|- )([^,]*), ([^,]+) - SP\b", endereco or "")
    if not m:
        return None
    bairro, cidade = m.group(1).split(" - ")[-1].strip(), m.group(2).strip()
    if normaliza(cidade) != "sp":
        return cidade
    local = _um(re.sub(r"\(.*?\)", "", bairro))
    return local.nome if local else (bairro if not re.search(r"\d", bairro) else None)
