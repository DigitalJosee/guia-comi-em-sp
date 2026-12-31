# Guia Comi em SP

Mapa e guia dos restaurantes de São Paulo comentados no
[r/ComiEmSP](https://www.reddit.com/r/ComiEmSP/). Os scripts leem um dump do
subreddit, extraem as opiniões com um modelo de linguagem, localizam cada endereço
e geram os dados de um site estático.

**Site: [guia.comiemsp.com.br](https://guia.comiemsp.com.br)**

**Este repositório traz só o código.** Os lugares em `site comiemsp/data/` são fictícios e
servem para abrir o site logo depois de clonar. Os dados reais não estão aqui, porque
reúnem trechos do Reddit e endereços do Google.

A nota de cada lugar resume o que o subreddit comentou. Não é uma avaliação objetiva.

## Como funciona

| Etapa | Script | O que faz | Custo |
|---|---|---|---|
| 0 | `0_importa_dump.py` | Converte o dump do Reddit em `posts.jsonl` | Grátis |
| 2 | `2_extracao.py` | Extrai as menções a restaurantes com um LLM | Cerca de US$ 0,50 a 2 no total (estimativa) |
| 3 | `3_geocode.py` | Agrupa os nomes, localiza os endereços e gera o JSON do site | Dentro da cota grátis do Google |
| Site | `index.html` | Mostra o mapa e a lista | Grátis |

A etapa 1 era a coleta pela API do Reddit. Ela foi substituída pelo dump.

## Estrutura

```text
comi_em_sp/
├── README.md, LICENSE, requirements.txt
├── site comiemsp/                  código e site
│   ├── 0_importa_dump.py           etapa 0
│   ├── 0_baixa_pullpush.py         opcional: completa o dump pela API do PullPush
│   ├── 2_extracao.py               etapa 2
│   ├── 3_geocode.py                etapa 3
│   ├── casamento.py                decide se um resultado do mapa é o restaurante citado
│   ├── bairros.py, bairros.json    padronizam os bairros e guardam as coordenadas
│   ├── revisao.py                  lê e escreve as planilhas de revisão
│   ├── revisar.py, pagina_revisao/ página de revisão, só no seu computador
│   ├── decisoes.py                 aplica o que foi decidido na página
│   ├── textos.py                   comentário completo de cada trecho
│   ├── jev.py                      sugestões de um modelo de decisão
│   ├── configuracao.py             chaves e configurações
│   ├── testes/
│   ├── index.html, assets/         o site
│   └── data/                       dados que o site lê (aqui, de exemplo)
└── site comiemsp-private-data/     dados privados, fora do Git
```

## Ver o site com os dados de exemplo

```powershell
Set-Location "site comiemsp"
python -m http.server 8000 --bind 127.0.0.1
```

Depois abra <http://localhost:8000>.

## Preparação

Testado com Python 3.11. Os comandos deste README são para o PowerShell.

```powershell
pip install -r requirements.txt
```

Todos os comandos seguintes rodam dentro da pasta do site:

```powershell
Set-Location "site comiemsp"
```

Salve as chaves em **Configurações**, na página de revisão (`python revisar.py`, depois da
etapa 2). Elas ficam no Gerenciador de Credenciais do Windows, nunca em arquivo.

Antes disso, ou se preferir, defina no terminal. Elas valem só para aquela janela e têm
prioridade sobre as salvas:

```powershell
$env:LLM_API_KEY = Read-Host "Chave OpenRouter"
$env:GOOGLE_PLACES_API_KEY = Read-Host "Chave Google Places"
```

- **OpenRouter:** crie em [openrouter.ai/keys](https://openrouter.ai/keys), de
  preferência com limite de gasto.
- **Google:** crie em [console.cloud.google.com](https://console.cloud.google.com) e
  ative a **Places API (New)**.

## Rodar tudo do zero

**1. Importe o dump.** Coloque `r_ComiEmSp_posts.jsonl` e `r_ComiEmSp_comments.jsonl`
na pasta privada e rode:

```powershell
python 0_importa_dump.py
```

**2. Extraia as menções.** Teste com 20 posts antes de rodar todos:

```powershell
python 2_extracao.py --do-zero --limite 20
python 2_extracao.py --do-zero
```

Se parar no meio, repita o mesmo comando e ele continua. O `mencoes.jsonl` só é
trocado quando todos os posts terminam, e o anterior vai para `old_files/`.

**3. Localize os restaurantes.** Teste com 50 consultas antes de rodar todas:

```powershell
python 3_geocode.py --do-zero --limite 50
python 3_geocode.py --do-zero
```

O teste já regrava `data/restaurantes.json`, com poucos pontos no mapa. A rodada
completa preenche o resto. Se for publicar um fork, não envie esse arquivo com dados
reais sem conferir os termos do Google e do Reddit.

**4. Revise as planilhas.** Na pasta privada, preencha a coluna `decisao` com `s` ou
`n`, salve em CSV e rode `python 3_geocode.py` de novo, sem `--do-zero`:

- `revisao_nomes.csv`: dois nomes que podem ser a mesma casa.
- `revisao_lugares.csv`: endereços que o script não aceitou sozinho.

**5. Abra o site** em <http://localhost:8000>:

```powershell
python -m http.server 8000 --bind 127.0.0.1
```

Abrir o `index.html` com dois cliques não funciona, porque o navegador bloqueia a
leitura do JSON.

## Revisar pelo navegador

```powershell
python revisar.py
```

Abre uma página que só funciona no seu computador e não vai para o site. Nela você:

- corrige a classificação de um comentário, move para outro lugar ou remove;
- separa um nome que foi juntado ao lugar errado, ou junta dois lugares que são o mesmo;
- recusa um endereço, ou aprova um que ficou na `revisao_lugares.csv`;
- busca no Google o endereço dos lugares separados;
- salva as chaves, os modelos e o limite do Google.

As decisões ficam em `decisoes.json`, na pasta privada, e valem em toda atualização. Para
levar ao site, clique em **Gerar dados do site** e publique a pasta `data/`.

**Só informação** é a classificação do comentário sem opinião. Ele aparece na ficha, mas
não entra na nota.

**Sugestões do Jev:** um modelo de decisão que aponta nomes, endereços e classificações
suspeitos. Só roda quando você clica: em **Analisar com o Jev**, na página de um lugar, ou em
**Analisar os lugares**, em Configurações, para todos. Usa a chave do OpenRouter e não decide
nada. As respostas ficam em `sugestoes_jev.json`, para não pagar duas vezes.

## Atualizar com um dump novo

Troque os dois arquivos do dump na pasta privada, rode `0_importa_dump.py` e escolha:

| Comando | O que entra |
|---|---|
| `python 2_extracao.py` | Só posts ainda não lidos. Comentários novos em posts antigos ficam de fora. |
| `python 2_extracao.py --do-zero` | Tudo, inclusive os comentários novos. Paga a extração inteira de novo. |

Depois rode `3_geocode.py`. Para completar o dump pela API do PullPush:

```powershell
python 0_baixa_pullpush.py
python 0_baixa_pullpush.py --juntar
python 0_importa_dump.py
```

O primeiro comando para se o serviço bloquear por excesso de uso, e continua de onde
parou na próxima vez.

## Opções dos scripts

**`0_importa_dump.py`**

| Opção | Efeito |
|---|---|
| `--flairs "Avaliação"` | Só posts com esse texto no flair |
| `--min-comentarios 3` | Ignora posts com menos comentários que isso |

**`2_extracao.py`**

| Opção | Efeito |
|---|---|
| `--do-zero` | Extrai todos os posts de novo |
| `--limite 20` | Processa no máximo 20 posts |
| `--paralelo 8` | Chamadas ao mesmo tempo (padrão: 4) |
| `--aceitar-falhas` | Com `--do-zero`, conclui mesmo se até 5% dos posts falharem |

**`3_geocode.py`**

| Opção | Efeito |
|---|---|
| `--do-zero` | Não reaproveita localizações já publicadas |
| `--limite 50` | Máximo de consultas nesta execução (padrão: 3.000) |
| `--limite-mes 4000` | Máximo de consultas no mês (padrão: 4.800) |
| `--min-mencoes 10` | Só consulta lugares com pelo menos 10 menções (padrão: 3) |
| `--slug "z deli"` | Consulta este lugar mesmo com poucas menções |
| `--so "z deli"` | Consulta só este lugar e reaproveita o resto |
| `--offline` | Refaz o JSON sem consultar nada |
| `--nominatim` | Usa o OpenStreetMap, grátis e menos preciso |

## Como os lugares são localizados

Cada restaurante é uma **casa** com uma ou mais **unidades**. Um resultado do mapa só é
aceito se o nome, o tipo de lugar e a área de São Paulo conferirem. O endereço também é
comparado com os bairros citados no Reddit.

| Status | Significado | No mapa |
|---|---|---|
| `confirmado` | O nome confere e fica perto de um bairro citado, ou você aprovou | Sim |
| `provavel` | O nome confere, mas os comentários não bastam para confirmar o bairro | Sim |
| Para revisar | O nome é só parecido ou o bairro contradiz os comentários | Não, vai para a planilha |

Uma menção conta para uma unidade quando cita um bairro próximo dela. As outras ficam em
`mencoes_sem_unidade`.

### Limite de consultas do Google

O script usa a Text Search Pro: 5.000 consultas grátis por mês e US$ 32 a cada 1.000
depois disso (conferido em 28/12/2026). São até três consultas por restaurante, e as
respostas ficam guardadas por 30 dias.

O arquivo `consultas_google.json`, na pasta privada, soma as consultas do mês. Em 4.800,
o script para de consultar e usa só o que já está guardado. Ele não enxerga outros
projetos da mesma conta de faturamento; para isso, defina uma cota no Google Cloud.

### Comentários classificados errado

O mais fácil é usar a [página de revisão](#revisar-pelo-navegador). A planilha abaixo
continua valendo; se as duas falarem do mesmo comentário, vale a página.

Não edite o `restaurantes.json`, porque ele é refeito a cada execução. Preencha
`correcoes.csv`, na pasta privada, com um comentário por linha:

| Coluna | O que colocar |
|---|---|
| `sentimento` | A classificação certa: `positivo`, `negativo`, `misto` ou `informacao` |
| `restaurante` | O nome que aparece no site |
| `citacao` | O trecho que aparece no site |
| `link` | O link do post no Reddit |

Só `sentimento` e `citacao` são obrigatórias, mas as outras evitam confusão entre
comentários parecidos. Depois rode `python 3_geocode.py --offline`, que refaz as contagens e
a nota sem consultar o Google, e avisa no fim se não achar algum comentário. A planilha é
criada na primeira execução.

### Correções manuais

Edite `geocode_overrides.json`, na pasta privada:

```json
{
  "aliases": { "89 Café": "89°C Coffee Station" },
  "places": {
    "Nome do lugar": { "consulta": "Nome do lugar, Pinheiros, São Paulo" },
    "Outro lugar": { "lat": -23.56, "lon": -46.68, "endereco": "R. Exemplo, 89 - Pinheiros" }
  },
  "ignore": ["Nome que não é restaurante"]
}
```

- **`aliases`** junta o nome da esquerda ao da direita.
- **`places`** define o texto da busca (`consulta`) ou fixa o ponto (`lat` e `lon`), sem
  consultar o Google. Também aceita `nome`, `bairro`, `endereco`, `place_id` e `primary_type`.
- **`ignore`** remove o lugar do site.

## Trocar o modelo de linguagem

O padrão é o `deepseek/deepseek-v4.1-flash-1214` no OpenRouter, servido só pela Baidu.
Qualquer API no formato da OpenAI funciona. Troque em **Configurações**, na página de
revisão, ou por variável de ambiente, que tem prioridade:

| Variável | Padrão |
|---|---|
| `LLM_BASE_URL` | `https://openrouter.ai/api/v1` |
| `LLM_MODEL` | `deepseek/deepseek-v4.1-flash-1214` |
| `LLM_PROVIDER` | `baidu` (só vale no OpenRouter; um espaço em branco aceita qualquer provedor) |
| `LLM_SEM_JSON_MODE` | Defina como `1` se o provedor não aceitar o modo JSON |
| `COMIEMSP_DATA_DIR` | `../site comiemsp-private-data` |

Exemplo com a DeepSeek direto:

```powershell
$env:LLM_BASE_URL = "https://api.deepseek.com"
$env:LLM_MODEL = "deepseek-flash"
```

Os scripts não leem o `.env` sozinhos. O `.env.example` é só uma referência.

## O site

São três arquivos sem etapa de build, com Leaflet e MapLibre. O fundo do mapa vem do
[OpenFreeMap](https://openfreemap.org), sem chave; se ele falhar, entram os mapas do
OpenStreetMap.

**A nota** é `(positivas - negativas) / (menções + 5)`, sem contar as menções que só trazem informação. O `+5` evita que um único elogio
valha tanto quanto trinta. No mapa, azul é a partir de +25, rosa é de -25 para baixo e
cinza é o meio. O peso é a constante `PRIOR`, em `assets/app.js`.

## Testes

Não chamam serviços pagos:

```powershell
python -m unittest discover testes
```

## Privacidade e publicação

- **Dados privados:** dumps, menções, caches e planilhas ficam fora do Git e da pasta
  servida pelo site. Os scripts não usam o nome dos autores.
- **O que sai da máquina:** o texto dos posts e comentários vai para o provedor do LLM
  (OpenRouter e Baidu, no padrão). Os nomes e bairros dos lugares vão para o Google. As
  sugestões do Jev enviam comentários, posts, nomes e endereços ao OpenRouter.
- **Endereços do Google:** os termos não permitem mostrar resultados do Places em um mapa
  que não seja do Google, e limitam a 30 dias a guarda das coordenadas. O site usa o
  OpenFreeMap, então quem for publicar precisa trocar o mapa ou a fonte dos endereços.
- **Conteúdo do Reddit:** pertence aos autores. O site mostra trechos com link para o
  post original. Confira os termos do Reddit antes de publicar.
- **Bairros:** `bairros.json` contém dados © colaboradores do OpenStreetMap, sob a
  licença [ODbL](https://opendatacommons.org/licenses/odbl/).

## Contato

Sugestões, correções e pedidos de remoção:
[contato@comiemsp.com.br](mailto:contato@comiemsp.com.br).

## Licença

O código está sob a licença [MIT](LICENSE). Ela não cobre `bairros.json`, que segue a ODbL.
