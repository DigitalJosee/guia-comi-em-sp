/* Guia Comi em SP — leitura de data/restaurantes.json e desenho do guia.
   Sem build step. Leaflet no mapa, MapLibre GL só no desenho do fundo.

   Telas: no celular, mapa ou lista ocupam tudo; no computador ficam lado a lado.
   A ficha do lugar e os filtros são gavetas com endereço próprio (#lugar/… e
   #filtros), para o botão voltar do aparelho fechar a gaveta. */
"use strict";

const PAGINA = 60;
const PRECOS = { barato: "Barato", medio: "Médio", caro: "Caro" };
const ORDENS = {
  mencoes: "Mais comentados", score: "Mais elogiados", piores: "Mais criticados",
  perto: "Mais perto", nome: "Nome",
};
const OPINIOES = { elogiado: "Só elogiados", criticado: "Só criticados", min3: "3 ou mais menções" };
const ONDE = { area: "Área do mapa", mapa: "Todo o mapa", tudo: "Também sem endereço" };
const VAZIO = { busca: "", bairro: "", cozinha: "", preco: "", ordem: "mencoes", onde: "" };

let dados = [];
let visiveis = [];
let mostrando = PAGINA;
let posicaoUsuario = null;
let camadaBase = null;
let ficha = null;      // lugar aberto na gaveta
let selecao = null;    // { r, u } tocado no mapa, no celular
let rascunho = null;   // filtros em edição, antes de aplicar

const porId = new Map();
let unidades = [];     // { r, u, m, n } de todas as casas, mais citadas antes
const contagens = { bairro: [], cozinha: [] };
const estado = { ...VAZIO, trilhas: new Set() };

const $ = id => document.getElementById(id);
const fmt = n => new Intl.NumberFormat("pt-BR").format(n || 0);
const plural = (n, um, varios) => `${fmt(n)} ${n === 1 ? um : varios}`;
const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const maiuscula = t => t ? t[0].toUpperCase() + t.slice(1) : "";

const telaLarga = matchMedia("(min-width:900px)");
const largo = () => telaLarga.matches;
const folha = $("folha");

/* busca insensível a acento: "acai" acha "açaí" */
const dobra = t => String(t ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

function urlSegura(valor) {
  try {
    const u = new URL(valor, location.href);
    return ["http:", "https:"].includes(u.protocol) ? u.href : "";
  } catch { return ""; }
}
let fimAviso;
function avisa(texto) {
  $("aviso").textContent = texto;
  clearTimeout(fimAviso);
  fimAviso = setTimeout(() => { $("aviso").textContent = ""; }, 5000);
}

/* ─── mapa ──────────────────────────────────────────────── */
/* começa no centro expandido, onde está a maior parte dos lugares */
const mapa = L.map("mapa", {
  center: largo() ? [-23.562, -46.665] : [-23.55, -46.655],
  zoom: 14, maxZoom: 19, zoomControl: false, preferCanvas: true,
});
mapa.attributionControl.setPrefix(false);
// a tolerância deixa os pontos pequenos fáceis de acertar com o dedo
const canvas = L.canvas({ padding: 0.4, tolerance: largo() ? 3 : 10 });
const camadaPontos = L.layerGroup().addTo(mapa);
mapa.createPane("destaque").style.zIndex = 450;
mapa.getPane("destaque").style.pointerEvents = "none";
const camadaDestaque = L.layerGroup().addTo(mapa);
const pincelDestaque = L.svg({ pane: "destaque" });
$("aproximar").onclick = () => mapa.zoomIn();
$("afastar").onclick = () => mapa.zoomOut();

/* A tinta vem da nota ponderada, não do score cru: assim um lugar com uma
   menção positiva sai cinza (ninguém falou o suficiente) em vez de azul-forte. */
function tintaDe(nota) {
  if (nota >= 0.25) return "--azul";
  if (nota <= -0.25) return "--rosa";
  return "--neutro";
}
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

/* getComputedStyle é caro e isso roda por marcador: cacheia por tema */
let paleta = {};
function recarregaPaleta() {
  paleta = { "--azul": css("--azul"), "--rosa": css("--rosa"), "--neutro": css("--neutro"), "--folha": css("--folha"), "--tinta": css("--tinta") };
}
const tinta = nome => paleta[nome] || css(nome);
function raio(n) { return Math.min(4 + Math.sqrt(n) * 0.55, 12); }

/* Fundo do mapa: OpenFreeMap (vetorial, sem chave de API). Se o estilo, o WebGL
   ou os dados não carregarem, cai para o raster do OpenStreetMap. */
const ESTILOS = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};
const CREDITO_OSM = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
const CREDITO_OFM = '<a href="https://openfreemap.org">OpenFreeMap</a> &copy; <a href="https://www.openmaptiles.org/">OpenMapTiles</a> ' + CREDITO_OSM;
const estilosProntos = {};
let temaDaBase = null;

function temWebGL() {
  try { return !!document.createElement("canvas").getContext("webgl2"); } catch { return false; }
}
async function carregaEstilo(nome) {
  if (!estilosProntos[nome]) {
    const r = await fetch(ESTILOS[nome], { signal: AbortSignal.timeout(8000) });
    if (!r.ok) throw new Error(`estilo do mapa: HTTP ${r.status}`);
    const estilo = await r.json();
    if (nome === "dark") {
      // os nomes de rua do estilo original quase somem no fundo preto
      for (const c of estilo.layers) if (c.type === "symbol" && c.layout?.["text-field"]) {
        c.paint = { ...c.paint, "text-color": "#a9adb8", "text-halo-color": "#0c0c0c", "text-halo-width": 1.2 };
      }
    }
    estilosProntos[nome] = estilo;
  }
  return estilosProntos[nome];
}
function poeBase(camada) {
  if (camadaBase) mapa.removeLayer(camadaBase);
  camadaBase = camada.addTo(mapa);
}
function baseReserva(erro) {
  console.warn("Mapa principal indisponível, usando OpenStreetMap.", erro);
  poeBase(L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { attribution: CREDITO_OSM, maxZoom: 19 }));
}

async function trocaBase() {
  const nome = temaEfetivo();
  if (nome === temaDaBase) return;
  temaDaBase = nome;
  try {
    if (!L.maplibreGL || !temWebGL()) throw new Error("MapLibre ou WebGL indisponível");
    const estilo = await carregaEstilo(nome);
    if (nome !== temaDaBase) return; // o tema mudou enquanto o estilo carregava
    const camada = L.maplibreGL({ style: estilo, attributionControl: { customAttribution: CREDITO_OFM } });
    poeBase(camada);
    const gl = camada.getMaplibreMap();
    let carregou = false;
    gl.once("load", () => { carregou = true; });
    gl.on("error", ({ error }) => {
      // depois de carregado, a falha de um tile isolado não derruba o mapa
      if (!carregou && camadaBase === camada) setTimeout(() => {
        if (!carregou && camadaBase === camada) baseReserva(error);
      });
    });
  } catch (erro) {
    if (nome === temaDaBase) baseReserva(erro);
  }
}

/* ─── tema: segue o do aparelho ─────────────────────────── */
const escuro = matchMedia("(prefers-color-scheme:dark)");
const temaEfetivo = () => escuro.matches ? "dark" : "light";
escuro.addEventListener("change", () => { trocaBase(); repintaMarcadores(); });

/* ─── geolocalização ────────────────────────────────────── */
let marcaUsuario = null, aroUsuario = null;

function distanciaKm(a, b) {
  const R = 6371, rad = Math.PI / 180;
  const dLat = (b[0] - a[0]) * rad, dLon = (b[1] - a[1]) * rad;
  const m = Math.sin(dLat / 2) ** 2 +
    Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(m));
}
function rotuloDistancia(km) {
  return km < 1 ? `${Math.round(km * 1000)} m` : `${km.toFixed(km < 10 ? 1 : 0)} km`;
}

function localizar(aoAchar) {
  const btn = $("ondeEstou");
  if (!navigator.geolocation) { avisa("Este navegador não oferece localização."); return; }
  btn.setAttribute("aria-busy", "true");
  btn.disabled = true;
  avisa("Procurando onde você está…");
  navigator.geolocation.getCurrentPosition(({ coords }) => {
    posicaoUsuario = [coords.latitude, coords.longitude];
    const p = L.latLng(posicaoUsuario);
    // num canvas próprio, o marcador taparia o clique de todos os pontos
    const acima = { renderer: pincelDestaque, pane: "destaque" };
    if (marcaUsuario) marcaUsuario.remove();
    if (aroUsuario) aroUsuario.remove();
    aroUsuario = L.circle(p, { radius: coords.accuracy, color: tinta("--azul"), weight: 1, fillOpacity: 0.1, interactive: false, ...acima }).addTo(mapa);
    marcaUsuario = L.circleMarker(p, { radius: 8, color: tinta("--tinta"), weight: 4, fillColor: tinta("--folha"), fillOpacity: 1, interactive: false, ...acima }).addTo(mapa);
    for (const r of dados) {
      r._km = r._pontos.length ? Math.min(...r._pontos.map(u => distanciaKm(posicaoUsuario, [u.lat, u.lon]))) : null;
    }
    btn.setAttribute("aria-busy", "false");
    btn.disabled = false;
    avisa("");
    if (aoAchar) aoAchar(); else { mapa.setView(p, 15); desenha(); }
  }, erro => {
    const msg = {
      1: "A permissão de localização foi negada. Libere no navegador para usar “Perto de mim”.",
      2: "Não foi possível determinar onde você está.",
      3: "A localização demorou demais para responder.",
    }[erro.code] || "Não foi possível acessar a localização.";
    btn.setAttribute("aria-busy", "false");
    btn.disabled = false;
    avisa(msg);
    // desliga a trilha que dependia da posição
    estado.trilhas.delete("perto");
    if (estado.ordem === "perto") estado.ordem = "mencoes";
    espelhaControles();
    desenha();
  }, { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 });
}
$("ondeEstou").onclick = () => localizar();

/* ─── filtro e ordem ────────────────────────────────────── */
function passa(r, e = estado) {
  if (e.bairro && !r._bairros.includes(e.bairro)) return false;
  if (e.cozinha && r.cozinha !== e.cozinha) return false;
  if (e.preco && r.faixa_preco !== e.preco) return false;
  const t = e.trilhas;
  if (t.has("elogiado") && !(r._nota > 0)) return false;
  if (t.has("criticado") && !(r._nota < 0)) return false;
  if (t.has("min3") && r.n_mencoes < 3) return false;
  if (t.has("perto") && !(r._km != null && r._km <= 2)) return false;
  if (e.busca && !r._alvo.includes(e.busca)) return false;
  return true;
}

/* Quem busca um nome ou escolhe um bairro quer achar na cidade toda, inclusive
   lugar sem endereço. Fora isso vale a escolha em "Onde procurar". */
function ondeVale(e = estado) {
  if (e.trilhas.has("perto")) return "mapa";
  if (e.busca || e.bairro) return "tudo";
  return e.onde || (largo() ? "area" : "mapa");
}
/* parte do mapa que se vê: sem o que fica atrás da gaveta ou do rodapé */
let alturaPe = 0; // na tela da lista o rodapé some: vale a última medida
function areaVisivel(semGaveta) {
  const m = $("mapa").getBoundingClientRect();
  const gaveta = !semGaveta && largo() && [$("ficha"), $("filtros")].find(g => !g.hidden);
  const esq = gaveta ? Math.max(0, gaveta.getBoundingClientRect().right - m.left) : 0;
  const topoPe = $("rodape").offsetHeight && $("rodape").getBoundingClientRect().top;
  if (topoPe) alturaPe = Math.max(0, m.bottom - topoPe);
  const pe = largo() ? 0 : alturaPe;
  return L.latLngBounds(mapa.containerPointToLatLng([esq, 0]), mapa.containerPointToLatLng([m.width, m.height - pe]));
}
function resultado(e = estado) {
  const onde = ondeVale(e);
  if (onde !== "area") return dados.filter(r => passa(r, e) && (onde === "tudo" || r._pontos.length));
  // só quem tem ponto à vista. O rascunho dos filtros conta o mapa inteiro,
  // que é o que se vê depois de aplicar e a gaveta fechar
  const area = areaVisivel(e !== estado);
  const vistos = new Set();
  for (const x of e === estado ? desenhados : escolhePontos(e)) {
    if (area.contains([x.u.lat, x.u.lon])) vistos.add(x.r);
  }
  return [...vistos];
}

/* Nota ponderada. O score cru empata centenas de lugares em +100, a maioria
   citada uma única vez — sem isso, um comentário solitário pesa igual a
   trinta. O termo PRIOR puxa amostra pequena para o centro: com 1 menção
   positiva a nota efetiva fica em 1/6, com 30 quase não se move. */
const PRIOR = 5;
const notaPonderada = r => ((r.positivas || 0) - (r.negativas || 0)) / ((r.n_mencoes || 1) - (r.informativas || 0) + PRIOR);

const comparadores = {
  mencoes: (a, b) => b.n_mencoes - a.n_mencoes || b._nota - a._nota,
  score: (a, b) => b._nota - a._nota || b.n_mencoes - a.n_mencoes,
  piores: (a, b) => a._nota - b._nota || b.n_mencoes - a.n_mencoes,
  nome: (a, b) => a.nome.localeCompare(b.nome, "pt-BR"),
  perto: (a, b) => (a._km ?? Infinity) - (b._km ?? Infinity) || b.n_mencoes - a.n_mencoes,
};

/* ─── marcadores: criados uma vez, reaproveitados ─────────
   Cada casa tem um marcador por unidade. */
function criaMarcadores() {
  for (const r of dados) for (const u of r._pontos) {
    // com uma unidade só, o tamanho é o de toda a casa
    const n = r._pontos.length === 1 ? r.n_mencoes : (u.n_mencoes || 1);
    const m = L.circleMarker([u.lat, u.lon], {
      renderer: canvas, radius: raio(n),
      fillColor: tinta(tintaDe(r._nota)), fillOpacity: 1,
      color: tinta("--folha"), weight: 1.5,
    });
    m.on("click", ev => {
      L.DomEvent.stopPropagation(ev);
      // ev.containerPoint é a posição do marcador; a do dedo vem do evento original
      const x = maisPerto(mapa.mouseEventToContainerPoint(ev.originalEvent)) || { r, u };
      tocaPonto(x.r, x.u);
    });
    if (matchMedia("(hover:hover)").matches) {
      m.on("mouseover", () => { destaca(r, u); marcaLinha(r.id); });
      m.on("mouseout", () => { destaca(); marcaLinha(); });
    }
    unidades.push({ r, u, m, n });
  }
  unidades.sort((a, b) => b.n - a.n);
}
/* A folga para o dedo faz vários pontos responderem ao mesmo toque, e o Leaflet
   entrega o último desenhado. Vale o que está mais perto do toque. */
function maisPerto(p) {
  let melhor = null, menor = Infinity;
  for (const x of unidades) {
    if (!camadaPontos.hasLayer(x.m)) continue;
    const q = mapa.latLngToContainerPoint([x.u.lat, x.u.lon]);
    const d = Math.hypot(p.x - q.x, p.y - q.y);
    const fora = Math.max(0, d - x.m.options.radius) + d / 1000;
    if (fora < menor) { menor = fora; melhor = x; }
  }
  return melhor;
}
function repintaMarcadores() {
  recarregaPaleta();
  marcaUsuario?.setStyle({ color: tinta("--tinta"), fillColor: tinta("--folha") });
  for (const { r, m } of unidades) m.setStyle({ fillColor: tinta(tintaDe(r._nota)), color: tinta("--folha") });
  destaca();
}

/* De longe os pontos virariam um borrão: entram os mais citados, e quem ficaria
   por cima de outro só aparece ao aproximar. A conta usa o plano do mundo, não a
   tela, então arrastar o mapa não faz ponto piscar. */
const CELA = 24;
let desenhados = [];
function pintaPontos() {
  desenhados = escolhePontos();
  camadaPontos.clearLayers();
  for (const x of desenhados) camadaPontos.addLayer(x.m);
}
function escolhePontos(e = estado) {
  const z = mapa.getZoom();
  const cabem = new Set(dados.filter(r => passa(r, e)));
  const celas = new Map();
  const escolhidos = [];
  for (const x of unidades) {
    if (!cabem.has(x.r) || !unidadeInteressa(x.r, x.u, e)) continue;
    if (z < 17) {
      const p = mapa.project([x.u.lat, x.u.lon], z);
      const cx = Math.floor(p.x / CELA), cy = Math.floor(p.y / CELA), R = x.m.options.radius;
      let bate = false;
      for (let i = -1; i <= 1 && !bate; i++) for (let j = -1; j <= 1 && !bate; j++) {
        for (const q of celas.get(`${cx + i},${cy + j}`) || []) {
          if (Math.hypot(p.x - q.x, p.y - q.y) < (R + q.R) * 0.75) { bate = true; break; }
        }
      }
      if (bate) continue;
      const k = `${cx},${cy}`;
      if (!celas.has(k)) celas.set(k, []);
      celas.get(k).push({ x: p.x, y: p.y, R });
    }
    escolhidos.push(x);
  }
  return escolhidos;
}
/* com bairro escolhido, uma rede mostra só as unidades de lá, se houver */
function unidadeInteressa(r, u, e = estado) {
  return !e.bairro || u.bairro === e.bairro || !r._pontos.some(v => v.bairro === e.bairro);
}

/* aro escuro e nome: no lugar sob o mouse ou, sem mouse, no que está aberto */
function destaca(r, u) {
  camadaDestaque.clearLayers();
  const passageiro = !!r;
  if (!r) { r = ficha?.r || selecao?.r; u = ficha?.u || selecao?.u; }
  if (!r) return;
  const pontos = (!passageiro && selecao && !ficha) || (passageiro && u) ? [u] : r._pontos;
  for (const v of pontos) {
    const principal = v === (u || r._pontos[0]);
    const m = L.circleMarker([v.lat, v.lon], {
      renderer: pincelDestaque, pane: "destaque", interactive: false, radius: principal ? 15 : 11,
      fillColor: tinta(tintaDe(r._nota)), fillOpacity: 1, color: tinta("--tinta"), weight: 3,
    }).addTo(camadaDestaque);
    if (principal || pontos.length <= 4) {
      // em rede, o bairro diz qual das unidades é
      m.bindTooltip(esc(r.nome) + (r._pontos.length > 1 && v.bairro ? `<small>${esc(v.bairro)}</small>` : ""),
        { permanent: true, direction: "top", offset: [0, -14], className: "rotulo", pane: "destaque" });
    }
  }
}
function marcaLinha(id = ficha?.r.id) {
  for (const el of document.querySelectorAll(".verbete.ativo")) el.classList.remove("ativo");
  if (id) document.querySelector(`.verbete[data-id="${CSS.escape(id)}"]`)?.classList.add("ativo");
}

/* espaço do mapa que sobra entre a busca, o resumo e as gavetas */
function margens() {
  if (!largo()) return { paddingTopLeft: [40, 130], paddingBottomRight: [40, $("rodape").offsetHeight + 40] };
  const tampa = !$("ficha").hidden || !$("filtros").hidden;
  const sobre = tampa && innerWidth >= 1200 ? $("ficha").offsetWidth || $("filtros").offsetWidth : 0;
  return { paddingTopLeft: [sobre + 60, 70], paddingBottomRight: [80, 60] };
}
function enquadra(pontos, maxZoom = 15) {
  if (pontos.length) mapa.fitBounds(pontos.map(u => [u.lat, u.lon]), { ...margens(), maxZoom });
}

/* ao abrir a ficha o mapa mexe o mínimo, porque a lista acompanha o que ele mostra */
function mostraNoMapa(r) {
  const dentro = area => r._pontos.filter(u => area.contains([u.lat, u.lon]));
  if (dentro(areaVisivel()).length) return;
  const atras = dentro(areaVisivel(true));
  if (atras.length) enquadra(atras.slice(0, 1), mapa.getZoom());
  else enquadra(r._pontos);
}

/* ─── peças de texto ────────────────────────────────────── */
function numeroNota(r) {
  // exibe a nota ponderada, a mesma que ordena e tinge — número e posição batem
  const n = Math.round(r._nota * 100);
  return n > 0 ? "+" + n : n < 0 ? "−" + -n : "0";
}
function placar(r) {
  const tot = r.n_mencoes || 1;
  const pct = n => ((n || 0) / tot * 100).toFixed(1) + "%";
  return `<div class="placar" role="img" aria-label="${r.positivas} elogios, ${r.mistas} divididas, ${r.negativas} críticas">` +
    `<i class="p" style="width:${pct(r.positivas)}"></i><i class="m" style="width:${pct(r.mistas)}"></i><i class="n" style="width:${pct(r.negativas)}"></i></div>`;
}
function meta(r, comDistancia = true) {
  return [
    esc(maiuscula(r.cozinha)), PRECOS[r.faixa_preco],
    r._pontos.length > 1 ? `${r._pontos.length} unidades` : esc(r._pontos[0]?.bairro || r.bairro || ""),
    comDistancia && r._km != null ? rotuloDistancia(r._km) : "",
    r._pontos.length ? "" : r.enderecos_iguais ? "vários endereços" : "sem endereço",
  ].filter(Boolean).join(" · ");
}
function linha(r) {
  return `<div class="linha" style="--cor:var(${tintaDe(r._nota)})">
    <h3>${esc(r.nome)}</h3><span class="valor">${numeroNota(r)}</span>
    <p class="meta">${meta(r)}</p><span class="quantas">${plural(r.n_mencoes, "menção", "menções")}</span>
    ${placar(r)}</div>`;
}
const rua = u => (u.endereco || "").split(" - ")[0];
// Formato oficial (Maps URLs). O antigo place/?q=place_id: não abre o lugar no app do iPhone.
// O texto é obrigatório e vale quando o app não acha o place_id.
const noGoogle = (r, u) => "https://www.google.com/maps/search/?api=1&query=" +
  encodeURIComponent(u.endereco ? `${r.nome}, ${u.endereco}` : `${u.lat},${u.lon}`) +
  (u.place_id ? `&query_place_id=${encodeURIComponent(u.place_id)}` : "");
const comoChegar = u => `https://www.google.com/maps/dir/?api=1&destination=${u.lat},${u.lon}` +
  (u.place_id ? `&destination_place_id=${encodeURIComponent(u.place_id)}` : "");

/* ─── lista ─────────────────────────────────────────────── */
function desenha() {
  if (!dados.length) return;
  pintaPontos();
  atualizaLista();
}
/* `fica` é o lugar que não deve sair de onde está na tela quando a lista muda */
function atualizaLista(fica) {
  const linhaDe = () => fica && document.querySelector(`.verbete[data-id="${CSS.escape(fica)}"]`);
  const antes = linhaDe()?.getBoundingClientRect().top;
  visiveis = resultado().sort(comparadores[estado.ordem] || comparadores.mencoes);
  const i = fica ? visiveis.findIndex(r => r.id === fica) : -1;
  mostrando = Math.max(PAGINA, i + 1);
  pintaLista();
  $("lista").scrollTop = 0;
  if (antes != null && linhaDe()) $("lista").scrollTop = linhaDe().getBoundingClientRect().top - antes;
  const n = visiveis.length;
  $("placa").hidden = !n;
  $("contagem").textContent = plural(n, "lugar", "lugares") + { area: n === 1 ? " visível no mapa" : " visíveis no mapa", mapa: " no mapa", tudo: "" }[ondeVale()];
  contaAqui();
}
function contaAqui() {
  const area = areaVisivel();
  const n = unidades.filter(x => passa(x.r) && unidadeInteressa(x.r, x.u) && area.contains([x.u.lat, x.u.lon])).length;
  $("aqui").textContent = visiveis.length || n ? plural(n, "endereço aqui", "endereços aqui") : "Nenhum lugar encontrado";
}

function pintaLista() {
  const alvo = $("lista");
  if (!visiveis.length) { alvo.innerHTML = semNada(); return; }
  const fim = Math.min(mostrando, visiveis.length);
  alvo.innerHTML = visiveis.slice(0, fim).map(r =>
    `<article class="verbete" data-id="${esc(r.id)}" tabindex="0" role="button">${linha(r)}</article>`).join("") +
    (visiveis.length > fim
      ? `<button id="maisBtn" type="button">Ver mais ${Math.min(PAGINA, visiveis.length - fim)} de ${fmt(visiveis.length)}</button>` : "");
  marcaLinha();
}

function semNada() {
  const busca = $("busca").value.trim();
  const ligados = filtrosLigados().map(f => f.nome);
  const lista = ligados.length > 1 ? ligados.slice(0, -1).join(", ") + " e " + ligados.at(-1) : ligados[0];
  let texto, acao = "";
  if (busca && ligados.length) {
    texto = `Não há “${esc(busca)}” com ${ligados.length > 1 ? "os filtros" : "o filtro"} ${esc(lista)}. Tire um filtro ou procure em toda a cidade.`;
    acao = `<button class="botao" type="button" data-acao="so-busca">Buscar “${esc(busca)}” em toda a cidade</button>`;
  } else if (busca) {
    texto = `Ninguém falou de “${esc(busca)}” no que foi lido do r/ComiEmSP. Confira a escrita ou tente um nome mais curto.`;
  } else if (ondeVale() === "area") {
    texto = ligados.length ? `Não há lugares com ${esc(lista)} na área que o mapa mostra.` : "Não há lugares na área que o mapa mostra.";
    acao = `<button class="botao" type="button" data-acao="cidade">Procurar em toda a cidade</button>`;
  } else {
    texto = `Nenhum lugar combina com ${esc(lista || "esses filtros")}. Tire um filtro para ver mais.`;
  }
  return `<div class="vazio"><h2>Nenhum lugar encontrado</h2><p>${texto}</p>${acao}
    <button class="link" type="button" data-acao="limpar">Limpar tudo</button></div>`;
}

$("lista").addEventListener("click", e => {
  if (e.target.id === "maisBtn") {
    const antes = mostrando;
    mostrando += PAGINA;
    pintaLista();
    document.querySelectorAll(".verbete")[antes]?.focus({ preventScroll: true });
    return;
  }
  const acao = e.target.dataset.acao;
  if (acao === "so-busca") return aplica({ ...VAZIO, busca: estado.busca, trilhas: new Set() });
  if (acao === "cidade") return aplica({ ...estado, onde: "mapa" });
  if (acao === "limpar") return aplica({ ...VAZIO, trilhas: new Set() });
  const el = e.target.closest(".verbete");
  if (el) abreFicha(porId.get(el.dataset.id));
});
$("lista").addEventListener("keydown", e => {
  if ((e.key !== "Enter" && e.key !== " ") || !e.target.classList.contains("verbete")) return;
  e.preventDefault();
  abreFicha(porId.get(e.target.dataset.id));
});
if (matchMedia("(hover:hover)").matches) {
  $("lista").addEventListener("mouseover", e => {
    const el = e.target.closest(".verbete");
    if (el && largo() && !el.contains(e.relatedTarget)) destaca(porId.get(el.dataset.id));
  });
  $("lista").addEventListener("mouseout", e => {
    const el = e.target.closest(".verbete");
    if (el && !el.contains(e.relatedTarget)) destaca();
  });
}

/* ─── telas do celular ──────────────────────────────────── */
function mostraTela(tela) {
  folha.dataset.tela = tela;
  for (const b of $("navegacao").children) b.setAttribute("aria-pressed", String(b.dataset.tela === tela));
}
$("navegacao").onclick = e => {
  const tela = e.target.dataset.tela;
  if (!tela) return;
  // tocar de novo em Lista volta ao topo, como nos aplicativos
  if (tela === "lista" && folha.dataset.tela === "lista") $("lista").scrollTo({ top: 0, behavior: "smooth" });
  mostraTela(tela);
};

function tocaPonto(r, u) {
  if (largo()) return abreFicha(r, u);
  selecao = { r, u };
  const n = r._pontos.length;
  const resto = [u.status === "provavel" ? "Endereço provável." : "", n > 1 ? `Esta é uma de ${n} unidades.` : ""].filter(Boolean).join(" ");
  $("cartao").innerHTML = `
    <div class="cartao-topo"><span>${n > 1 ? "Unidade " : ""}${esc(u.bairro || r.bairro || "")}</span>
      <button class="link" type="button" data-acao="fechar">Fechar</button></div>
    ${linha(r)}
    <p>${esc(rua(u))}${rua(u) ? ". " : ""}${resto}</p>
    <div class="cartao-acoes"><button class="botao" type="button" data-acao="ficha">Ver opiniões</button>
      <a class="botao vazado" href="${esc(comoChegar(u))}" target="_blank" rel="noopener">Como chegar</a></div>`;
  mostraCartao(true);
  destaca();
  // o cartão não pode esconder o ponto que acabou de ser tocado
  const p = mapa.latLngToContainerPoint([u.lat, u.lon]);
  const { x: w, y: h } = mapa.getSize();
  const pe = h - $("rodape").offsetHeight - 40;
  const dx = p.x < 60 ? p.x - 60 : p.x > w - 60 ? p.x - w + 60 : 0;
  const dy = p.y > pe ? p.y - pe : p.y < 130 ? p.y - 130 : 0;
  if (dx || dy) mapa.panBy([dx, dy]);
}
function mostraCartao(sim) {
  $("cartao").hidden = !sim;
  $("resumo").hidden = sim;
  folha.classList.toggle("com-cartao", sim);
  if (!sim) selecao = null;
}
$("cartao").onclick = e => {
  const acao = e.target.dataset.acao;
  if (acao === "ficha") abreFicha(selecao.r, selecao.u);
  if (acao === "fechar") { mostraCartao(false); destaca(); }
};
mapa.on("click", () => { if (selecao) { mostraCartao(false); destaca(); } });
new ResizeObserver(() => folha.style.setProperty("--rodape", $("rodape").offsetHeight + "px")).observe($("rodape"));

/* ─── gavetas e botão voltar ────────────────────────────── */
let volta = null; // quem abriu a gaveta, para devolver o foco

function vai(hash, dadosDaRota = {}) {
  const troca = !$("ficha").hidden || !$("filtros").hidden;
  if (!troca) volta = document.activeElement;
  // `nossa` diz que há uma página do guia atrás desta, para onde dá para voltar
  const nossa = troca ? !!history.state?.nossa : true;
  history[troca ? "replaceState" : "pushState"]({ nossa, ...dadosDaRota }, "", hash);
  leRota();
}
function fechaGaveta() {
  if (history.state?.nossa) history.back();
  else { history.replaceState(null, "", location.pathname + location.search); leRota(); }
}
function leRota() {
  const hash = location.hash;
  const m = hash.match(/^#lugar\/(.+)$/);
  let r = null;
  try { r = m && porId.get(decodeURIComponent(m[1])); } catch { /* endereço malformado */ }
  const filtros = hash === "#filtros";
  const estavaAberta = !$("ficha").hidden || !$("filtros").hidden;

  $("ficha").hidden = !r;
  $("filtros").hidden = !filtros;
  folha.classList.toggle("com-gaveta", !!r || filtros);
  if (!filtros) rascunho = null;

  const nova = r && ficha?.r !== r;
  const anterior = ficha?.r.id;
  ficha = r ? { r, u: r._pontos[history.state?.unidade] } : null;
  if (r) pintaFicha();
  if (filtros && !rascunho) {
    rascunho = { ...estado, trilhas: new Set(estado.trilhas) };
    fechaProcuras();
    pintaFiltros();
    $("filtrosCorpo").scrollTop = 0;
  }
  // no celular a gaveta cobre tudo: o resto sai do alcance do teclado e do leitor
  const cobre = !largo() && (!!r || filtros);
  for (const id of ["painel", "mapaFaixa", "rodape", "navegacao"]) $(id).inert = cobre;

  if (nova) {
    $("fichaCorpo").scrollTop = 0;
    if (largo() || folha.dataset.tela === "mapa" && !selecao) mostraNoMapa(r);
  }
  // abrir ou fechar a gaveta muda quanto do mapa se vê
  if (ondeVale() === "area") atualizaLista(ficha?.r.id || anterior);
  marcaLinha();
  destaca();
  if (r) $("fichaNome").focus({ preventScroll: true });
  else if (filtros) $("filtrosNome").focus({ preventScroll: true });
  else if (estavaAberta) {
    // a lista pode ter sido refeita: procura a linha do mesmo lugar
    const id = volta?.dataset?.id;
    const alvo = volta?.isConnected ? volta : id && document.querySelector(`.verbete[data-id="${CSS.escape(id)}"]`);
    alvo?.focus({ preventScroll: true });
    volta = null;
  }
}
addEventListener("popstate", () => { if (dados.length) leRota(); });
addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  if (!$("ficha").hidden || !$("filtros").hidden) fechaGaveta();
  else if (selecao) { mostraCartao(false); destaca(); }
});

/* ─── ficha do lugar ────────────────────────────────────── */
let todasUnidades = false, falasDe = "";
function abreFicha(r, u) {
  if (!r) return;
  todasUnidades = false;
  falasDe = "";
  vai("#lugar/" + encodeURIComponent(r.id), { unidade: u ? r._pontos.indexOf(u) : undefined });
}

const TONS = {
  positivo: ["p", "Elogio", "Elogios"], misto: ["m", "Dividida", "Divididas"], negativo: ["n", "Crítica", "Críticas"],
  informacao: ["", "Só informação", "Só informação"],  // aparece na ficha, mas não conta na nota
};
function pintaFicha() {
  const { r, u } = ficha;
  const pratos = (r.pratos || []).map(p => p.nome + (p.vezes > 1 ? ` (${p.vezes})` : "")).join(", ");
  $("fichaFecha").textContent = largo() ? "Fechar" : folha.dataset.tela === "lista" ? "Voltar à lista" : "Voltar ao mapa";
  $("fichaCorpo").innerHTML = `
    <div class="ficha-nome"><h2 id="fichaNome" tabindex="-1">${esc(r.nome)}</h2><p>${meta(r)}</p></div>
    <div class="ficha-nota" style="--cor:var(${tintaDe(r._nota)})">
      <div><span class="valor">${numeroNota(r)}</span><span>${plural(r.n_mencoes, "menção", "menções")} no r/ComiEmSP</span></div>
      ${placar(r)}
      <div class="contas"><span class="p">${plural(r.positivas, "elogio", "elogios")}</span>
        <span class="m">${plural(r.mistas, "dividida", "divididas")}</span>
        <span class="n">${plural(r.negativas, "crítica", "críticas")}</span></div>
      ${r.informativas ? `<p class="miudo">${r.informativas === 1 ? "1 menção só traz informação e não conta" : `${fmt(r.informativas)} menções só trazem informação e não contam`} na nota.</p>` : ""}
    </div>
    ${blocoEnderecos(r)}
    ${pratos ? `<section class="bloco"><h3>Pratos citados</h3><p>${esc(maiuscula(pratos))}</p></section>` : ""}
    <section class="bloco" id="fichaFalas"></section>`;
  pintaFalas();
  const destino = u || r._pontos[0];
  $("fichaPe").innerHTML = destino
    ? `<a class="botao" href="${esc(comoChegar(destino))}" target="_blank" rel="noopener">Como chegar${r._pontos.length > 1 && destino.bairro ? `: ${esc(destino.bairro)}` : ""}</a>` : "";
}
function blocoEnderecos(r) {
  const n = r._pontos.length;
  if (!n) {
    return `<section class="bloco"><h3>Endereço</h3><p>${r.enderecos_iguais
      ? `Há pelo menos ${fmt(r.enderecos_iguais)} endereços com esse nome, e nenhum comentário diz de qual fala.`
      : "Este lugar ainda não tem endereço confirmado no mapa."}</p></section>`;
  }
  const cabem = todasUnidades || n <= 4 ? r._pontos : r._pontos.slice(0, 3);
  const itens = cabem.map(u => {
    const local = [rua(u), u.status === "provavel" ? "endereço provável" : ""].filter(Boolean).join(" · ");
    return `<li><a href="${esc(noGoogle(r, u))}" target="_blank" rel="noopener"><b>${esc(u.bairro || "Ver no Google Maps")}</b>` +
      `<small>${esc(local)}</small>${n > 1 && u.n_mencoes ? `<span>${plural(u.n_mencoes, "menção", "menções")}</span>` : ""}</a></li>`;
  }).join("");
  const sobra = n > 1 && r.mencoes_sem_unidade
    ? `<p class="miudo">${r.mencoes_sem_unidade === 1 ? "1 menção não diz de qual unidade fala." : `${fmt(r.mencoes_sem_unidade)} menções não dizem de qual unidade falam.`}</p>` : "";
  return `<section class="bloco"><h3>${n > 1 ? "Unidades" : "Endereço"}</h3><ul class="unidades">${itens}</ul>` +
    (cabem.length < n ? `<button class="link" type="button" data-acao="unidades">Ver as outras ${n - cabem.length} unidades</button>` : "") +
    `${sobra}</section>`;
}
function pintaFalas() {
  const falas = ficha.r.citacoes || [];
  const tons = Object.keys(TONS).filter(t => falas.some(c => c.sentimento === t));
  $("fichaFalas").hidden = !falas.length;
  $("fichaFalas").innerHTML = `<h3>O que disseram</h3>` +
    (tons.length > 1 ? `<div class="chips" role="group" aria-label="Tipo de opinião">` +
      ["", ...tons].map(t => `<button class="chip" type="button" data-falas="${t}" aria-pressed="${falasDe === t}">${t ? TONS[t][2] : "Todas"}</button>`).join("") + `</div>` : "") +
    `<div class="falas">` + falas.filter(c => !falasDe || c.sentimento === falasDe).map(c => {
      const [classe, nome] = TONS[c.sentimento] || TONS.misto;
      const link = urlSegura(c.url);
      return `<blockquote class="fala"><b class="${classe}">${nome}</b><p>${esc(c.texto)}</p>` +
        (link ? `<a class="link" href="${esc(link)}" target="_blank" rel="noopener" title="${esc(c.post)}" aria-label="Ver no Reddit: ${esc(c.post || "comentário")}">Ver no Reddit</a>` : "") +
        `</blockquote>`;
    }).join("") + `</div>`;
}
$("fichaCorpo").onclick = e => {
  if (e.target.dataset.acao === "unidades") {
    todasUnidades = true;
    e.target.closest(".bloco").outerHTML = blocoEnderecos(ficha.r);
    $("fichaCorpo").querySelectorAll(".unidades a")[3]?.focus({ preventScroll: true });
  }
  if (e.target.dataset.falas !== undefined) {
    falasDe = e.target.dataset.falas;
    pintaFalas();
    $("fichaFalas").querySelector(`[data-falas="${falasDe}"]`)?.focus({ preventScroll: true });
  }
};
$("fichaFecha").onclick = fechaGaveta;
$("compartilha").onclick = async () => {
  const url = location.href;
  // no celular abre o menu do aparelho; no computador copia o link
  if (navigator.share && !largo()) {
    try { await navigator.share({ title: `${ficha.r.nome} no Guia Comi em SP`, url }); return; }
    catch (erro) { if (erro.name === "AbortError") return; }
  }
  try { await navigator.clipboard.writeText(url); avisa("Link copiado."); }
  catch { avisa(`Não deu para copiar. O link é ${url}`); }
};

/* ─── filtros ───────────────────────────────────────────── */
function filtrosLigados(e = estado) {
  return [
    e.bairro && { campo: "bairro", nome: e.bairro },
    e.cozinha && { campo: "cozinha", nome: maiuscula(e.cozinha) },
    e.preco && { campo: "preco", nome: PRECOS[e.preco] || e.preco },
    ...[...e.trilhas].map(t => ({ campo: "trilha", valor: t, nome: OPINIOES[t] || "Perto de mim" })),
  ].filter(Boolean);
}
function alternaTrilha(e, t) {
  if (!e.trilhas.delete(t)) e.trilhas.add(t);
  // elogiado e criticado se excluem
  if (t === "elogiado") e.trilhas.delete("criticado");
  if (t === "criticado") e.trilhas.delete("elogiado");
}

/* atalhos fixos no lugar; o que veio da gaveta de filtros entra antes, com × */
function pintaAtalhos() {
  const fixos = [["trilha", "perto", "Perto de mim"], ["trilha", "elogiado", "Só elogiados"],
    ...(largo() ? [["trilha", "criticado", "Só criticados"]]
      : contagens.cozinha.slice(0, 2).map(([v]) => ["cozinha", v, maiuscula(v)]))];
  const ligado = (c, v) => c === "trilha" ? estado.trilhas.has(v) : estado[c] === v;
  const extras = filtrosLigados().filter(f => !fixos.some(([c, v]) => c === f.campo && v === (f.valor || estado[c])));
  $("atalhos").innerHTML =
    extras.map(f => `<button class="chip" type="button" aria-pressed="true" data-campo="${f.campo}" data-valor="${esc(f.valor || estado[f.campo])}" aria-label="Tirar filtro ${esc(f.nome)}">${esc(f.nome)} ×</button>`).join("") +
    fixos.map(([c, v, nome]) => `<button class="chip" type="button" aria-pressed="${ligado(c, v)}" data-campo="${c}" data-valor="${esc(v)}">${esc(nome)}</button>`).join("");
  const n = filtrosLigados().length;
  $("abreFiltros").textContent = n ? `Filtros (${n})` : "Filtros";
}
$("atalhos").onclick = e => {
  const b = e.target.closest(".chip");
  if (!b) return;
  const { campo, valor } = b.dataset;
  const novo = { ...estado, trilhas: new Set(estado.trilhas) };
  if (campo === "trilha") alternaTrilha(novo, valor);
  else novo[campo] = novo[campo] === valor ? "" : valor;
  aplica(novo);
  [...$("atalhos").children].find(x => x.dataset.valor === valor)?.focus({ preventScroll: true });
};

function chipsDe(campo) {
  const e = rascunho;
  if (campo === "preco") return Object.entries(PRECOS);
  if (campo === "opiniao") return Object.entries(OPINIOES);
  if (campo === "onde") return Object.entries(ONDE);
  if (campo === "ordem") return Object.entries(ORDENS);
  const procura = document.querySelector(`.grupo[data-campo=${campo}] .procura`);
  const termo = dobra(procura.value.trim());
  let nomes = contagens[campo].map(([v]) => v);
  if (!procura.hidden && termo) nomes = nomes.filter(v => dobra(v).includes(termo));
  nomes = nomes.slice(0, procura.hidden ? 6 : 24);
  if (e[campo] && !nomes.includes(e[campo])) nomes.unshift(e[campo]);
  return nomes.map(v => [v, maiuscula(v)]);
}
function pintaFiltros() {
  const e = rascunho;
  for (const g of $("filtrosCorpo").children) {
    const campo = g.dataset.campo;
    const ligado = v => campo === "opiniao" ? e.trilhas.has(v) : campo === "onde" ? ondeVale(e) === v : e[campo] === v;
    g.querySelector(".chips").innerHTML = chipsDe(campo).map(([v, nome]) =>
      `<button class="chip" type="button" data-valor="${esc(v)}" aria-pressed="${ligado(v)}">${esc(nome)}</button>`).join("") ||
      `<p class="nota-campo">Nada com esse nome.</p>`;
  }
  const forcado = e.trilhas.has("perto") ? "“Perto de mim” procura até 2 km de você." :
    e.busca || e.bairro ? "Com busca ou bairro, vale a cidade toda." : "";
  $("ondeNota").textContent = forcado;
  for (const b of document.querySelectorAll('[data-campo=onde] .chip')) b.disabled = !!forcado;
  const n = resultado(e).length;
  $("filtrosAplica").textContent = n ? `Ver ${plural(n, "lugar", "lugares")}` : "Nenhum lugar com esses filtros";
}
function fechaProcuras() {
  for (const g of document.querySelectorAll(".grupo:has(.procura)")) {
    g.querySelector(".procura").value = "";
    g.querySelector(".procura").hidden = true;
    g.querySelector("[data-procura]").setAttribute("aria-expanded", "false");
  }
}
$("filtrosCorpo").onclick = e => {
  const g = e.target.closest(".grupo");
  if (!g) return;
  if (e.target.matches("[data-procura]")) {
    const campo = g.querySelector(".procura");
    campo.hidden = !campo.hidden;
    campo.value = "";
    e.target.setAttribute("aria-expanded", String(!campo.hidden));
    pintaFiltros();
    if (!campo.hidden) campo.focus();
    return;
  }
  const b = e.target.closest(".chip");
  if (!b) return;
  const campo = g.dataset.campo, v = b.dataset.valor;
  if (campo === "opiniao") alternaTrilha(rascunho, v);
  else if (campo === "ordem" || campo === "onde") rascunho[campo] = v;
  else rascunho[campo] = rascunho[campo] === v ? "" : v;
  pintaFiltros();
  [...g.querySelectorAll(".chip")].find(x => x.dataset.valor === v)?.focus({ preventScroll: true });
};
$("filtrosCorpo").oninput = () => pintaFiltros();
$("abreFiltros").onclick = () => $("filtros").hidden ? vai("#filtros") : fechaGaveta();
$("filtrosFecha").onclick = fechaGaveta;
$("filtrosLimpa").onclick = () => {
  rascunho = { ...VAZIO, busca: rascunho.busca, trilhas: new Set() };
  fechaProcuras();
  pintaFiltros();
};
$("filtrosAplica").onclick = () => {
  const novo = rascunho;
  fechaGaveta();
  aplica(novo);
};

/* ponto único de mudança de filtro, busca e ordem */
function aplica(novo) {
  const mudouLugar = novo.bairro !== estado.bairro || novo.busca !== estado.busca;
  Object.assign(estado, novo);
  if ((estado.trilhas.has("perto") || estado.ordem === "perto") && !posicaoUsuario) {
    espelhaControles();
    salva();
    localizar(() => { mapa.setView(posicaoUsuario, 15); desenha(); });
    return;
  }
  espelhaControles();
  salva();
  if (selecao && !passa(selecao.r)) mostraCartao(false);
  desenha();
  destaca();
  // busca ou bairro novo: leva o mapa até o resultado se ele não estiver à vista
  if (mudouLugar && (estado.bairro || estado.busca)) {
    const achados = unidades.filter(x => passa(x.r) && unidadeInteressa(x.r, x.u)).map(x => x.u);
    const area = mapa.getBounds();
    if (achados.length && (estado.bairro || !achados.some(u => area.contains([u.lat, u.lon])))) {
      // casa citada no bairro mas com endereço em outro não deve afastar o mapa
      const doBairro = achados.filter(u => u.bairro === estado.bairro);
      enquadra(doBairro.length ? doBairro : achados);
    }
  }
}

let debounce;
$("busca").oninput = e => {
  clearTimeout(debounce);
  debounce = setTimeout(() => aplica({ ...estado, busca: dobra(e.target.value.trim()) }), 180);
};
// "buscar" no teclado do celular: recolhe o teclado e mostra os achados
$("busca").onkeydown = e => {
  if (e.key !== "Enter") return;
  clearTimeout(debounce);
  aplica({ ...estado, busca: dobra(e.target.value.trim()) });
  if (!largo()) { e.target.blur(); if (estado.busca) mostraTela("lista"); }
};
$("fOrdem").onchange = e => aplica({ ...estado, ordem: e.target.value });

/* ─── mapa em movimento ─────────────────────────────────── */
let zoomPintado = null;
mapa.on("moveend", () => {
  if (!dados.length) return;
  if (zoomPintado !== mapa.getZoom()) { zoomPintado = mapa.getZoom(); pintaPontos(); }
  if (ondeVale() === "area") atualizaLista(ficha?.r.id);
  else contaAqui();
});

/* ─── o que fica guardado entre visitas ─────────────────── */
const GUARDA = "guia-estado-2";
function salva() {
  localStorage.setItem(GUARDA, JSON.stringify({ ...estado, busca: "", trilhas: [...estado.trilhas] }));
}
function restaura() {
  // chaves da interface anterior
  localStorage.removeItem("guia-estado");
  localStorage.removeItem("guia-tema");
  try {
    const s = JSON.parse(localStorage.getItem(GUARDA) || "null");
    if (!s) return;
    // filtro salvo de uma versão anterior dos dados pode não existir mais
    const existe = (campo, v) => contagens[campo].some(([x]) => x === v) ? v : "";
    Object.assign(estado, {
      bairro: existe("bairro", s.bairro), cozinha: existe("cozinha", s.cozinha),
      preco: PRECOS[s.preco] ? s.preco : "", onde: ONDE[s.onde] ? s.onde : "",
      // a posição não persiste entre visitas, então "perto" não volta ligado
      ordem: ORDENS[s.ordem] && s.ordem !== "perto" ? s.ordem : "mencoes",
      trilhas: new Set((Array.isArray(s.trilhas) ? s.trilhas : []).filter(t => OPINIOES[t])),
    });
  } catch { localStorage.removeItem(GUARDA); }
}
function espelhaControles() {
  if (dobra($("busca").value.trim()) !== estado.busca) $("busca").value = estado.busca;
  $("fOrdem").value = estado.ordem;
  pintaAtalhos();
}
telaLarga.addEventListener("change", () => {
  if (!dados.length) return;
  mostraCartao(false);
  mapa.invalidateSize();
  pintaAtalhos();
  leRota();
  desenha();
});

/* ─── carregamento ──────────────────────────────────────── */
function contaValores(chave) {
  const c = new Map();
  // só lugares no mapa contam: são os que a pessoa consegue visitar
  for (const r of dados) for (const v of new Set([r[chave]].flat().filter(Boolean))) c.set(v, (c.get(v) || 0) + (r._pontos.length ? 1 : 0));
  return [...c].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "pt-BR"));
}
recarregaPaleta();
trocaBase();
fetch("data/restaurantes.json")
  .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
  .then(json => {
    const lista = Array.isArray(json) ? json : [];
    for (const r of lista) {
      r.id = r.id || r.slug || r.nome;
      r.n_mencoes = Number(r.n_mencoes) || 0;
      r._km = null;
      // dados antigos tinham um ponto por casa, sem a lista de unidades
      r._pontos = (Array.isArray(r.unidades) ? r.unidades : [r]).filter(u => u.lat != null && u.lon != null);
      r._bairros = Array.isArray(r.bairros) ? r.bairros : [r.bairro].filter(Boolean);
      r._nota = notaPonderada(r);
      // índice de busca pré-calculado: evita reconstruir string a cada tecla
      r._alvo = dobra([r.nome, ...r._bairros, r.cozinha, r.faixa_preco,
        ...(r.pratos || []).map(p => p.nome)].filter(Boolean).join(" "));
      porId.set(r.id, r);
    }
    dados = lista;
    contagens.bairro = contaValores("_bairros");
    contagens.cozinha = contaValores("cozinha");

    $("statLugares").textContent = fmt(dados.length);
    $("statFalas").textContent = fmt(dados.reduce((s, r) => s + r.n_mencoes, 0));

    restaura();
    espelhaControles();
    criaMarcadores();
    zoomPintado = mapa.getZoom();
    desenha();
    leRota();
  })
  .catch(erro => { console.error(erro); $("falha").classList.add("mostra"); });
