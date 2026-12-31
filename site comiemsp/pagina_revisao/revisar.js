"use strict";
const $ = id => document.getElementById(id);
const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = n => new Intl.NumberFormat("pt-BR").format(n || 0);
const dolar = n => "US$ " + new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n);
const plural = (n, um, varios) => `${fmt(n)} ${n === 1 ? um : varios}`;
const dobra = t => String(t ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
/* t: endereço do post; c: id do comentário, para abrir direto nele */
const linkReddit = (u, c) => { const l = soReddit(u); return l && /^\w+$/.test(c || "") ? l.replace(/\/?$/, "/") + c + "/" : l; };
const soReddit = u => /^https:\/\/(www\.|old\.)?reddit\.com\//.test(u || "") ? u : "";
const TONS = { positivo: "Elogio", misto: "Dividido", negativo: "Crítica", informacao: "Só informação" };
const PAGINA = 150;

let casas = [], aba = "nomes", mostrando = PAGINA;
let atual = null;      // lugar aberto
let tela = "lugar";    // lugar | decisoes | config
let filtro = "";       // nome usado para filtrar os comentários
let recentes = new Set();  // discordâncias decididas desde que o lugar foi aberto
let abertos = new Set();   // textos longos e posts que você abriu
let painel = null;     // { tipo: "mover"|"separar"|"juntar", alvo }
let resultado = null;  // última geração
let relogio = null, some = null, pedido = 0;

/* ─── tema: segue o sistema, a não ser que você escolha ─── */
const escuro = matchMedia("(prefers-color-scheme:dark)");
const temaSalvo = () => { try { return localStorage.getItem("tema") || "sistema"; } catch { return "sistema"; } };
function pintaTema() {
  const t = temaSalvo();
  document.documentElement.dataset.tema = t === "sistema" ? (escuro.matches ? "escuro" : "claro") : t;
}
escuro.addEventListener("change", pintaTema);
pintaTema();

/* ─── conversa com o servidor local ────────────────────── */
async function api(caminho, corpo) {
  let r;
  try {
    r = await fetch("/api/" + caminho, corpo === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json", "X-Revisao": "1" }, body: JSON.stringify(corpo),
    });
  } catch { throw new Error("A página perdeu contato com o programa. Confira se o revisar.py ainda está aberto."); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.erro || "Algo deu errado.");
  return d;
}
function avisa(texto, desfazer) {
  clearTimeout(some);
  $("aviso").innerHTML = `<span>${esc(texto)}</span>` + (desfazer ? `<button type="button">Desfazer</button>` : "");
  $("aviso").hidden = false;
  if (desfazer) $("aviso").querySelector("button").onclick = () => { $("aviso").hidden = true; faz(() => api("desfazer", { id: desfazer }), "Desfeito."); };
  some = setTimeout(() => { $("aviso").hidden = true; }, desfazer ? 12000 : 7000);
}
/* Uma ação por vez, em fila: nenhum clique se perde, e o clique duplo no mesmo botão conta uma vez. */
let fila = Promise.resolve();
const naFila = new Set();
function faz(acao, texto, desfazer, id = desfazer || String(acao)) {
  if (naFila.has(id)) return Promise.resolve(false);
  naFila.add(id);
  return fila = fila.then(() => executa(acao, texto, desfazer)).finally(() => naFila.delete(id));
}
async function executa(acao, texto, desfazer) {
  try {
    await acao();
    painel = null;
    await atualiza();
    if (texto) avisa(texto, desfazer);
    return true;
  } catch (e) { avisa(e.message); return false; }
}

/* Classificação: aparece marcada na hora e é salva em seguida, na mesma fila das outras ações. */
const CONTA = { positivo: "positivas", misto: "mistas", negativo: "negativas", informacao: "informativas" };
const salvando = new Map();  // comentário → { valor }, até o programa confirmar
function marcaFala(c, id, valor) {
  for (const f of c.falas.filter(f => f.id === id)) {
    c[CONTA[f.sentimento]]--; c[CONTA[valor]]++;
    f.sentimento = valor; f.decidido = !!f.jev || valor !== f.original;
  }
}
async function buscaLugar(slug) {
  const c = await api("casa?slug=" + encodeURIComponent(slug));
  for (const [id, s] of salvando) marcaFala(c, id, s.valor);
  return c;
}
function classifica(slug, f, valor) {
  const eraDecidido = f.decidido, marca = { valor };
  if (emDisputa(f)) recentes.add(f.id);
  salvando.set(f.id, marca);
  marcaFala(atual, f.id, valor);
  pintaMantendo();
  avisa(`${f.jev && f.original === valor ? "Mantido" : "Classificado"} como ${TONS[valor].toLowerCase()}.`, eraDecidido ? null : "sentimento:" + f.id);
  const pronto = () => { if (salvando.get(f.id) === marca) salvando.delete(f.id); };
  fila = fila.then(async () => {
    try {
      const r = await api("decidir", { slug, tipo: "sentimento", alvo: f.id, valor });
      pronto();
      const c = casas.find(c => c.slug === slug);
      if (c) c.falas = r.falas;
      pintaDecididas(r.novas); pintaListaMantendo();
    } catch (e) {
      pronto(); avisa("Não salvei a classificação. " + e.message);
      if (tela === "lugar" && atual?.slug === slug) try { atual = await buscaLugar(slug); pintaMantendo(); } catch { /* o aviso já está na tela */ }
    }
  });
}

/* ─── lista ─────────────────────────────────────────────── */
const daAba = () => casas.filter(c => aba === "nomes" ? c.nomes > 0 : aba === "enderecos" ? c.enderecos > 0 || c.pendentes > 0 : true);
function filtradas() {
  const q = dobra($("busca").value.trim());
  return q ? casas.filter(c => dobra(c.nome).includes(q) || c.slug.includes(q)) : daAba();
}
function pintaLista() {
  const base = daAba(), lista = filtradas(), buscando = !!$("busca").value.trim();
  document.querySelectorAll("[data-aba]").forEach(b => b.setAttribute("aria-pressed", String(!buscando && b.dataset.aba === aba)));
  $("progresso").textContent = buscando ? plural(lista.length, "lugar encontrado", "lugares encontrados")
    : `${fmt(base.filter(c => c.conferido).length)} de ${fmt(base.length)} conferidos · mais duvidosos primeiro`;
  // o que falta conferir vem antes
  const ordem = buscando ? lista : [...lista.filter(c => !c.conferido), ...lista.filter(c => c.conferido)];
  $("casas").innerHTML = ordem.slice(0, mostrando).map(c => `<button class="casa" type="button" data-casa="${esc(c.slug)}" aria-current="${tela === "lugar" && atual?.slug === c.slug}">
    <b>${esc(c.nome)}</b><span class="miudo">${[
      c.conferido ? "conferido" : "",
      c.nomes ? plural(c.nomes + 1, "nome", "nomes") : "", c.enderecos ? plural(c.enderecos, "endereço", "endereços") : "sem endereço",
      c.suspeitas ? `<b class="alerta">${plural(c.suspeitas, "suspeita", "suspeitas")}</b>` : "", c.pendentes ? `${fmt(c.pendentes)} para confirmar` : "",
      c.falas ? plural(c.falas, "comentário a decidir", "comentários a decidir") : "",
    ].filter(Boolean).join(" · ")}</span><span class="n" title="menções">${fmt(c.n)}</span></button>`).join("")
    + (ordem.length > mostrando ? `<button class="link" type="button" id="mais">Mostrar mais ${fmt(Math.min(PAGINA, ordem.length - mostrando))}</button>` : "")
    + (ordem.length ? "" : `<p class="vazio">Nenhum lugar com esse nome.</p>`);
}
/* só o que ainda não entrou nos dados do site */
const pintaDecididas = n => { $("irDecisoes").textContent = n ? plural(n, "decisão", "decisões") : "Decisões"; };
function pintaListaMantendo() { const y = $("casas").scrollTop; pintaLista(); $("casas").scrollTop = y; }
/* Só ao abrir um painel: trocar as opções com o campo em foco trava o navegador por vários segundos. */
let sugeridas = null;
function pintaSugestoes() {
  if (sugeridas === casas) return;
  sugeridas = casas;
  $("lugares").innerHTML = casas.slice().sort((a, b) => b.n - a.n).map(c => `<option value="${esc(c.nome)}">${plural(c.n, "menção", "menções")}</option>`).join("");
}
function abrePainel(p) {
  pintaSugestoes();
  painel = p;
  pintaMantendo();
  $("tela").querySelector("[data-form] input")?.focus({ preventScroll: true });
}
async function carregaLista() {
  const d = await api("casas");
  casas = d.casas;
  pintaDecididas(d.novas);
}

/* ─── lugar ─────────────────────────────────────────────── */
const outro = p => p != null && p >= .5;
const textoJev = p => p == null ? "" : `<p class="jev"><b class="${outro(p) ? "outro" : "mesmo"}">${outro(p) ? "Outro lugar" : "Mesmo lugar"}</b>Jev: ${Math.round(Math.max(p, 1 - p) * 100)}% de certeza</p>`;
const suspeitosAntes = l => [...l].sort((a, b) => outro(b.jev) - outro(a.jev));
const mapa = u => "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(`${u.nome || atual.nome}, ${u.endereco}`) + "&query_place_id=" + encodeURIComponent(u.place_id);
const rua = e => (e || "").replace(/, São Paulo - SP.*$/, "");

function painelMover(f) {
  return `<form class="painel" data-form="mover"><h4>De qual lugar é este comentário?</h4>
    <input name="destino" list="lugares" autocomplete="off" aria-label="Nome do lugar" placeholder="Nome do lugar, que pode ser novo" required>
    <div class="botoes"><button class="botao">Mover comentário</button><button class="botao vazado" type="button" data-acao="cancela">Cancelar</button></div></form>`;
}
const mencoes = c => `${esc(c.nome)} · ${plural(c.n, "menção", "menções")}`;
function painelJuntar(c) {
  return `<form class="painel" data-form="juntar"><h4>Juntar a outro lugar</h4>
    <p>Os comentários e os endereços dos dois viram um lugar só, agora e nas próximas atualizações.</p>
    <input name="destino" list="lugares" autocomplete="off" aria-label="Nome do outro lugar" placeholder="Nome do outro lugar" required>
    <fieldset><legend>Nome que fica</legend>
    <label class="opcao"><input type="radio" name="fica" value="este" checked><span>${mencoes(c)}</span></label>
    <label class="opcao"><input type="radio" name="fica" value="outro"><span id="nomeOutro">O do outro lugar</span></label></fieldset>
    <div class="botoes"><button class="botao">Juntar</button><button class="botao vazado" type="button" data-acao="cancela">Cancelar</button></div></form>`;
}
function painelSeparar(n) {
  return `<form class="painel" data-form="separar"><h4>Separar “${esc(n.nome)}”</h4>
    <p>${n.n === 1 ? "O comentário com esse nome sai" : `Os ${fmt(n.n)} comentários com esse nome saem`} de ${esc(atual.nome)}, agora e nas próximas atualizações.</p>
    <label class="opcao"><input type="radio" name="modo" value="proprio" checked>Virar um lugar próprio</label>
    <label class="opcao"><input type="radio" name="modo" value="outro">Juntar a outro lugar</label>
    <input name="destino" list="lugares" autocomplete="off" aria-label="Nome do outro lugar" placeholder="Nome do outro lugar" hidden>
    <div class="botoes"><button class="botao">Separar</button><button class="botao vazado" type="button" data-acao="cancela">Cancelar</button></div></form>`;
}
/* Discordância ainda sem decisão. A que você acabou de decidir fica no lugar até sair da página do lugar. */
const emDisputa = f => !!f.jev && (!f.decidido || recentes.has(f.id));
const seletor = (f, marcado, nome) => `<div class="tom" role="group" aria-label="${nome}">${Object.entries(TONS).map(([v, t]) =>
  `<button type="button" data-valor="${v}" data-foco="${esc(f.id + v)}" aria-pressed="${marcado === v}">${t}</button>`).join("")}</div>`;
const leitura = (valor, nome) => `<div class="linha" role="img" aria-label="${esc(nome)}: ${esc(TONS[valor])}"><div class="tom lida">${Object.entries(TONS).map(([v, t]) =>
  `<span data-valor="${v}"${valor === v ? " data-sim" : ""}>${t}</span>`).join("")}</div><span class="de">${esc(nome)}</span></div>`;
/* Texto inteiro com o trecho usado na nota em destaque. Se for longo, começa só com o que está em volta. */
const LONGO = 600, VOLTA = 160;
function textoFala(f) {
  if (!f.texto) return `<p class="texto sem">Comentário sem trecho guardado</p>`;
  if (!f.inteiro) return `<p class="texto">${esc(f.texto)}</p>`;
  let [antes, trecho, depois] = f.inteiro.partes;
  const longo = antes.length + trecho.length + depois.length > LONGO, id = "t" + f.id;
  if (longo && !abertos.has(id)) {
    if (antes.length > VOLTA) antes = "…" + antes.slice(-VOLTA).replace(/^\S*\s/, "");
    if (depois.length > VOLTA) depois = depois.slice(0, VOLTA).replace(/\s\S*$/, "") + "…";
  }
  return `<p class="texto">${/\w/.test(antes + depois) ? `${esc(antes)}<mark>${esc(trecho)}</mark>${esc(depois)}` : esc(antes + trecho + depois)}</p>`
    + (longo ? `<div><button class="link" type="button" data-abre="${esc(id)}" data-foco="${esc(id)}" aria-expanded="${abertos.has(id)}">${abertos.has(id) ? "Mostrar menos" : f.inteiro.comentario ? "Ver o comentário inteiro" : "Ver o texto inteiro"}</button></div>` : "");
}
/* O nome do post abre o texto dele. Sem texto, ou se o trecho saiu do próprio post (já está acima), é só o nome.
   É um <a> porque o nome é longo e precisa quebrar no meio da linha, o que <button> não faz. */
function nomePost(f) {
  const id = "p" + f.id;
  return atual.posts[f.post_id]?.texto && (!f.inteiro || f.inteiro.comentario)
    ? `<a class="abre-post" role="button" href="#" data-abre="${esc(id)}" data-foco="${esc(id)}" aria-expanded="${abertos.has(id)}">${esc(f.post || "Ver o post")}</a>` : esc(f.post);
}
const caixaPost = f => abertos.has("p" + f.id) && atual.posts[f.post_id] ? `<p class="post">${esc(atual.posts[f.post_id].texto)}</p>` : "";
function umaFala(f) {
  const link = linkReddit(f.url, f.inteiro?.comentario), disputa = emDisputa(f);
  return `<li class="fala" data-fala="${esc(f.id)}">${textoFala(f)}
    <p class="miudo">${["Citado como " + esc(f.nome), esc(f.bairro), nomePost(f), f.inteiro && !f.inteiro.comentario ? "no texto do post" : "", f.movido ? "movido para cá" : ""].filter(Boolean).join(" · ")}</p>
    ${caixaPost(f)}
    ${disputa ? leitura(f.original, "Atual") + leitura(f.jev.valor, `Jev (${Math.round(f.jev.p * 100)}%)`) : ""}
    <div class="opiniao"><div class="linha">${disputa
      ? seletor(f, f.decidido ? f.sentimento : "", "Decisão") + `<span class="de final">Decisão</span>`
      : seletor(f, f.sentimento, "Classificação atual") + `<span class="de">Atual</span>`}</div>
    <div class="acoes"><button class="link" type="button" data-acao="mover" data-foco="${esc(f.id)}m">Mover</button><button class="link" type="button" data-acao="remover">Remover</button>
      ${link ? `<a class="link" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Ver no Reddit</a>` : ""}</div></div>
    ${painel?.tipo === "mover" && painel.alvo === f.id ? painelMover(f) : ""}</li>`;
}
function listaFalas(falas) {
  const disputa = falas.filter(emDisputa), resto = falas.filter(f => !emDisputa(f));
  const ul = l => `<ul class="falas">${l.map(umaFala).join("")}</ul>`;
  if (!disputa.length) return ul(resto);
  return `<div class="sub"><h4>O Jev discorda em ${fmt(disputa.length)}</h4><p class="miudo">${fmt(disputa.filter(f => f.decidido).length)} de ${plural(disputa.length, "decidido", "decididos")}. Escolha a classificação final.</p></div>${ul(disputa)}`
    + (resto.length ? `<div class="sub"><h4>Outros comentários</h4></div>${ul(resto)}` : "");
}
function pintaLugar() {
  const c = atual;
  if (!c) { $("tela").innerHTML = `<p class="vazio">Escolha um lugar na lista.</p>`; return; }
  if (filtro && !c.falas.some(f => f.chave === filtro)) filtro = "";
  const tot = c.n || 1, larg = n => `data-largura="${(n / tot * 100).toFixed(1)}"`;
  const nomes = new Map(c.nomes.map(n => [n.chave, n]));
  const falas = c.falas.filter(f => !filtro || (filtro === "*" ? !nomes.has(f.chave) : f.chave === filtro));
  $("tela").innerHTML = `<div class="cabeca"><div><h2>${esc(c.nome)}</h2>
      <p class="miudo">${plural(c.n, "menção", "menções")} · ${plural(c.positivas, "elogio", "elogios")}, ${plural(c.mistas, "dividida", "divididas")}, ${plural(c.negativas, "crítica", "críticas")}${c.informativas ? `, ${fmt(c.informativas)} só informação` : ""}</p>
      <div class="placar" aria-hidden="true"><i class="p" ${larg(c.positivas)}></i><i class="m" ${larg(c.mistas)}></i><i class="n1" ${larg(c.negativas)}></i></div></div>
    <button class="botao vazado" type="button" data-acao="jevLugar" ${c.jev.rodando || !c.jev.faltam ? "disabled" : ""}>${c.jev.rodando ? "Jev analisando…" : c.jev.faltam ? "Analisar com o Jev" : "Jev já analisou"}</button>
    ${c.conferido ? `<button class="botao vazado" type="button" data-acao="desconfere">Marcar como não conferido</button>` : `<button class="botao" type="button" data-acao="confere">Conferido, ir para o próximo</button>`}</div>
  <div class="colunas"><section class="secao"><h3>Comentários</h3>
    ${c.nomes.length ? `<div class="chips" role="group" aria-label="Filtrar por nome">${[["", "Todos", c.n], ["*", c.nome, c.principal], ...c.nomes.map(n => [n.chave, n.nome, n.n])]
      .filter(x => x[2]).map(([k, t, n]) => `<button class="chip" type="button" data-filtro="${esc(k)}" data-foco="filtro${esc(k)}" aria-pressed="${filtro === k}">${esc(t)} ${fmt(n)}</button>`).join("")}</div>` : ""}
    ${listaFalas(falas)}</section>
  <div class="lado">
    <section class="secao"><h3>Nomes juntados</h3>
      ${painel?.tipo === "juntar" ? painelJuntar(c) : `<div><button class="botao vazado" type="button" data-acao="juntar">Juntar a outro lugar</button></div>`}
      ${c.nomes.length ? `<ul class="itens">${suspeitosAntes(c.nomes).map(n => `<li data-nome="${esc(n.chave)}"><h4>${esc(n.nome)}</h4>
      <p class="miudo">${plural(n.n, "comentário", "comentários")}</p>${textoJev(n.jev)}
      <div class="acoes"><button class="link" type="button" data-acao="separar">Separar este nome</button><button class="link" type="button" data-filtro="${esc(n.chave)}">Ver comentários</button></div>
      ${painel?.tipo === "separar" && painel.alvo === n.chave ? painelSeparar(n) : ""}</li>`).join("")}</ul>` : `<p class="miudo">Todos os comentários usam o mesmo nome.</p>`}</section>
    <section class="secao"><h3>Endereços no mapa</h3>${c.enderecos.length ? `<ul class="itens">${suspeitosAntes(c.enderecos).map(u => `<li data-pid="${esc(u.place_id)}"><h4>${esc(u.nome || c.nome)}</h4>
      <p class="miudo">${[esc(rua(u.endereco)), plural(u.n, "menção", "menções"), u.status === "provavel" ? "provável" : ""].filter(Boolean).join(" · ")}</p>${textoJev(u.jev)}
      <div class="acoes"><button class="link" type="button" data-acao="recusa">Endereço errado</button><a class="link" href="${esc(mapa(u))}" target="_blank" rel="noopener noreferrer">Ver no Google</a></div></li>`).join("")}</ul>`
      : `<p class="miudo">Este lugar não está no mapa.</p>`}
      ${c.enderecos.length ? "" : `<div><button class="botao vazado" type="button" data-acao="busca">Buscar o endereço no Google</button></div><p class="miudo">Usa até 3 consultas.</p>`}</section>
    ${c.pendentes.length ? `<section class="secao"><h3>Endereços para confirmar</h3><ul class="itens">${c.pendentes.map(u => `<li data-pid="${esc(u.place_id)}"><h4>${esc(u.nome)}</h4>
      <p class="miudo">${esc(rua(u.endereco))} · ${esc(u.motivo)}</p><div class="acoes"><button class="link" type="button" data-acao="aceita">É este</button><button class="link" type="button" data-acao="recusa">Não é</button>
      <a class="link" href="${esc(mapa(u))}" target="_blank" rel="noopener noreferrer">Ver no Google</a></div></li>`).join("")}</ul></section>` : ""}
  </div></div>`;
  if (c.jev.rodando && !relogio) acompanha();
  $("tela").querySelectorAll("[data-largura]").forEach(i => { i.style.width = i.dataset.largura + "%"; });
}

async function abre(slug, foca = true) {
  const meu = ++pedido;
  let c;
  try { c = await buscaLugar(slug); } catch (e) { avisa(e.message); await atualiza(); return; }
  if (meu !== pedido) return;  // outro lugar foi aberto enquanto este carregava
  atual = c; tela = "lugar"; filtro = ""; recentes = new Set(); abertos = new Set(); painel = null;
  history.replaceState(null, "", "#" + encodeURIComponent(slug));
  pintaLugar(); pintaLista();
  $("tela").scrollTop = 0;
  if (foca) $("tela").focus({ preventScroll: true });
}
/* Depois de cada decisão: recarrega sem perder a posição nem o foco. */
async function atualiza() {
  await carregaLista();
  if (tela === "decisoes") await pintaDecisoes();
  else if (tela === "config") { /* os campos podem ter texto não salvo */ }
  else if (atual) {
    if (casas.some(c => c.slug === atual.slug)) atual = await buscaLugar(atual.slug);
    else atual = null;
    pintaMantendo();
  }
  pintaListaMantendo();
}

/* ─── decisões ──────────────────────────────────────────── */
async function pintaDecisoes() {
  const d = await api("decisoes");
  if (tela !== "decisoes") return;
  const r = resultado, sem = d.sem_endereco;
  const itens = l => `<ul>${l.map(x => `<li class="decisao"><span>${esc(x.tipo)}</span><div><h4>${esc(x.titulo)}</h4><p>${esc(x.detalhe)}</p></div>${x.desfeita
    ? `<span>Desfeita</span>` : `<button class="link" type="button" data-desfaz="${esc(x.id)}">Desfazer</button>`}</li>`).join("")}</ul>`;
  $("tela").innerHTML = `<div class="cabeca"><div><h2>Decisões</h2><p class="miudo">Todas valem também nas próximas atualizações.</p></div></div>
    <div class="decisoes">
    ${r ? `<div class="caixa" id="resultado"><h3>Dados gerados</h3><p>${[plural(r.mudaram, "lugar mudou", "lugares mudaram"), r.novos ? plural(r.novos, "é novo", "são novos") : "", r.sairam ? plural(r.sairam, "saiu", "saíram") : ""].filter(Boolean).join(", ")}.${r.consultas ? ` ${plural(r.consultas, "consulta", "consultas")} ao Google.` : ""}</p>
      ${r.avisos.map(a => `<p>${esc(a)}</p>`).join("")}<p class="miudo">Falta publicar com commit e push.</p></div>` : ""}
    ${sem.length ? `<div class="caixa"><h3>Sem endereço ainda</h3><p>${sem.map(s => esc(s.nome) + (s.pendentes ? " (tem endereço para confirmar)" : "")).join(", ")}</p>
      <div class="botoes"><button class="botao vazado" type="button" data-acao="buscaTodos" data-slugs="${esc(JSON.stringify(sem.map(s => s.slug)))}">Buscar no Google</button>
      <span class="miudo">Até ${fmt(3 * Math.min(sem.length, 20))} consultas · ${fmt(d.usadas)} de ${fmt(d.limite)} usadas neste mês</span></div></div>` : ""}
    ${d.avisos.length ? `<div class="caixa"><h3>Não aplicadas</h3>${d.avisos.map(a => `<p>${esc(a)}</p>`).join("")}</div>` : ""}
    <section><h3>Ainda não aplicadas${d.por_aplicar.length ? ` <span class="conta">${fmt(d.por_aplicar.length)}</span>` : ""}</h3>
      <p class="miudo">${d.por_aplicar.length ? "Entram no site quando você clicar em Gerar dados do site e publicar." : d.aplicadas.length ? "Nada pendente: os dados do site já têm todas as suas decisões." : "Você ainda não decidiu nada nesta página."}</p>${itens(d.por_aplicar)}</section>
    ${d.aplicadas.length ? `<section class="historico"><h3>Já aplicadas <span class="conta">${fmt(d.aplicadas.length)}</span></h3><p class="miudo">Já estão nos dados do site, ou só confirmam o que estava lá.</p>${itens(d.aplicadas)}</section>` : ""}</div>`;
}
async function gera(botao, acao, texto) {
  const antes = botao.textContent;
  botao.disabled = true; botao.textContent = texto;
  try { resultado = await acao(); return true; } catch (e) { avisa(e.message); return false; }
  finally { botao.disabled = false; botao.textContent = antes; }
}

/* ─── configurações ─────────────────────────────────────── */
const campo = (c, n, rotulo, nota = "", extra = "") => {
  const doAmbiente = c.do_ambiente.includes(n);
  return `<div class="campo"><label for="${n}">${rotulo}</label><input id="${n}" name="${n}" value="${esc(c.valores[n])}" autocomplete="off" spellcheck="false" ${extra} ${doAmbiente ? "disabled" : ""}>
    ${doAmbiente || nota ? `<p class="miudo">${doAmbiente ? "Definido por variável de ambiente, que vale mais que esta página." : nota}</p>` : ""}</div>`;
};
const campoChave = (c, n) => {
  const o = c.chaves[n];
  return `<form class="campo" data-chave="${n}"><label for="${n}">Chave</label><div><input id="${n}" name="segredo" type="password" autocomplete="off" placeholder="${o ? "Cole uma chave nova para trocar" : "Cole a chave aqui"}" ${o === "ambiente" ? "disabled" : ""}>
    <button class="botao vazado" ${o === "ambiente" ? "disabled" : ""}>${o ? "Trocar" : "Salvar"}</button></div>
    <p class="miudo">${o === "salva" ? "Salva. A página nunca mostra a chave." : o === "ambiente" ? "Vem de uma variável de ambiente, que vale mais que esta página." : "Nenhuma chave salva."}</p></form>`;
};
function textoProva(j) {
  if (!j.prova.total) return "";
  return `<p class="miudo">Teste com as suas respostas: das ${fmt(j.prova.total)} vezes em que você disse não, o Jev também desconfiou em ${fmt(j.prova.achou)}. Entre os ${fmt(j.juntos.total)} nomes e endereços em uso, ele desconfia de ${fmt(j.juntos.suspeitos)}.</p>`;
}
function pintaJev(j, c) {
  const pronto = c.openrouter && c.chaves.LLM_API_KEY;
  $("jev").innerHTML = (j.rodando
    ? `<div class="botoes"><button class="botao vazado" type="button" data-acao="paraJev">Parar</button><span class="miudo">Analisando: ${fmt(j.feitos)} de ${fmt(j.total)} pedidos</span></div>`
    : `<div class="botoes"><button class="botao" type="button" data-acao="jev" ${pronto && c.jev.faltam ? "" : "disabled"}>Analisar os lugares</button>
       <span class="miudo">${!c.openrouter ? "Só funciona com o endereço do OpenRouter." : !c.chaves.LLM_API_KEY ? "Salve a chave da LLM primeiro." : c.jev.faltam ? `Cerca de ${dolar(Math.max(c.jev.estimativa, .01))} (estimativa)` : "Tudo já foi analisado."}</span></div>`)
    + (j.mensagem ? `<p>${esc(j.mensagem)}</p>` : "") + (c.jev.gasto ? `<p class="miudo">Já usado: cerca de ${dolar(c.jev.gasto)}.</p>` : "") + textoProva(c.jev);
}
async function pintaConfig() {
  const c = await api("config");
  if (tela !== "config") return;
  $("tela").innerHTML = `<div class="cabeca"><div><h2>Configurações</h2><p class="miudo">As chaves ficam no Gerenciador de Credenciais do Windows, fora do projeto e do GitHub.</p></div></div>
    <div class="config"><section><div><h3>Extração dos comentários</h3><p>O modelo que lê os posts e encontra os lugares.</p></div>
      <form data-form="llm">${campo(c, "LLM_BASE_URL", "Endereço da API")}${campo(c, "LLM_MODEL", "Modelo")}${campo(c, "LLM_PROVIDER", "Provedor no OpenRouter", "Vazio aceita qualquer provedor.")}
        <div class="botoes"><button class="botao vazado">Salvar</button></div></form>
      ${campoChave(c, "LLM_API_KEY")}
      <div class="botoes"><button class="botao vazado" type="button" data-acao="testar" ${c.chaves.LLM_API_KEY ? "" : "disabled"}>Testar conexão</button><span class="miudo" id="teste" role="status"></span></div></section>
    <div class="apoio"><section><div><h3>Sugestões do Jev</h3><p>Aponta os casos suspeitos. Quem decide é você.</p></div>
      <form data-form="jev">${campo(c, "JEV_MODEL", "Modelo", "Usa a mesma chave do OpenRouter.")}<div class="botoes"><button class="botao vazado">Salvar</button></div></form><div class="secao" id="jev"></div></section>
    <section><div><h3>Google Places</h3><p>Busca o endereço dos lugares.</p></div>${campoChave(c, "GOOGLE_PLACES_API_KEY")}
      <form data-form="google">${campo(c, "GOOGLE_LIMITE_MES", "Limite de consultas por mês", `${fmt(c.usadas)} usadas neste mês. O Google cobra a partir de 5.000.`, 'inputmode="numeric"')}<div class="botoes"><button class="botao vazado">Salvar</button></div></form></section>
    <section><div><h3>Aparência</h3></div><div class="campo"><label for="tema">Tema</label><select id="tema">${[["sistema", "Seguir o sistema"], ["claro", "Claro"], ["escuro", "Escuro"]].map(([v, t]) => `<option value="${v}" ${temaSalvo() === v ? "selected" : ""}>${t}</option>`).join("")}</select></div></section></div></div>`;
  $("tema").onchange = e => { try { localStorage.setItem("tema", e.target.value); } catch { /* sem armazenamento: vale só agora */ } pintaTema(); };
  pintaJev(c.jev, c);
  if (c.jev.rodando) acompanha(c);
}
/* c: configurações abertas, se a análise começou por lá */
function acompanha(c) {
  clearTimeout(relogio);
  relogio = setTimeout(async () => {
    try {
      const j = await api("jev");
      if (j.rodando) { if (c && tela === "config") pintaJev(j, c); acompanha(c); return; }
      relogio = null;
      avisa(j.mensagem || "Análise encerrada.");
      await carregaLista(); pintaLista();
      if (tela === "config") { const n = await api("config"); if (tela === "config") pintaJev(n.jev, n); }
      else if (tela === "lugar") await atualiza();
    } catch (e) { relogio = null; avisa(e.message); }
  }, 1200);
}

async function vai(nova) {
  tela = nova; painel = null;
  history.replaceState(null, "", nova === "lugar" ? "#" + encodeURIComponent(atual?.slug || "") : "#" + nova + "/");
  $("irDecisoes").setAttribute("aria-pressed", String(nova === "decisoes"));
  $("irConfig").setAttribute("aria-pressed", String(nova === "config"));
  pintaLista();
  $("tela").scrollTop = 0;
  $("tela").innerHTML = `<p class="vazio">Carregando…</p>`;
  try { await (nova === "decisoes" ? pintaDecisoes() : pintaConfig()); } catch (e) { $("tela").innerHTML = `<p class="vazio">${esc(e.message)}</p>`; }
  $("tela").focus({ preventScroll: true });
}

/* ─── cliques ───────────────────────────────────────────── */
$("busca").oninput = () => { mostrando = PAGINA; pintaLista(); $("casas").scrollTop = 0; };
$("abas").onclick = e => { const b = e.target.closest("[data-aba]"); if (!b) return; aba = b.dataset.aba; $("busca").value = ""; mostrando = PAGINA; pintaLista(); $("casas").scrollTop = 0; };
$("casas").onclick = e => {
  if (e.target.id === "mais") { mostrando += PAGINA; const y = $("casas").scrollTop; pintaLista(); $("casas").scrollTop = y; return; }
  const b = e.target.closest("[data-casa]"); if (b) abre(b.dataset.casa);
};
$("irDecisoes").onclick = () => vai("decisoes");
$("irConfig").onclick = () => vai("config");
$("gerar").onclick = async e => {
  const botao = e.currentTarget;
  await fila;  // o que você acabou de escolher precisa entrar
  if (!await gera(botao, () => api("gerar", {}), "Gerando…")) return;
  try { await carregaLista(); } catch (err) { avisa(err.message); }
  await vai("decisoes");
};

const curto = t => t && t.length > 50 ? t.slice(0, 50).trim() + "…" : t;
$("tela").addEventListener("click", async e => {
  const b = e.target.closest("button, [data-abre]"); if (!b || b.disabled) return;
  const { acao, valor, filtro: f, desfaz, abre: qual } = b.dataset;
  if (qual) { e.preventDefault(); if (!abertos.delete(qual)) abertos.add(qual); return pintaMantendo(); }
  if (desfaz) return faz(() => api("desfazer", { id: desfaz }), "Desfeito.", null, "desfaz" + desfaz);
  if (f !== undefined) { filtro = f; painel = null; pintaLugar(); $("tela").scrollTop = 0; [...$("tela").querySelectorAll(".chip")].find(x => x.dataset.filtro === f)?.focus({ preventScroll: true }); return; }
  const slug = atual?.slug, nome = atual?.nome;
  const fala = b.closest("[data-fala]")?.dataset.fala, pid = b.closest("[data-pid]")?.dataset.pid, item = b.closest("[data-nome]")?.dataset.nome;
  if (valor) {
    if (b.getAttribute("aria-pressed") === "true") return;
    return classifica(slug, atual.falas.find(x => x.id === fala), valor);
  }
  if (acao === "mover") return abrePainel({ tipo: "mover", alvo: fala });
  if (acao === "juntar") return abrePainel({ tipo: "juntar" });
  if (acao === "separar") return abrePainel({ tipo: "separar", alvo: item });
  if (acao === "cancela") { painel = null; return pintaMantendo(); }
  if (acao === "remover") return faz(() => api("decidir", { slug, tipo: "lugar", alvo: fala, remover: true }), `Comentário removido de ${nome}.`, "lugar:" + fala);
  if (acao === "recusa" || acao === "aceita") {
    const u = [...atual.enderecos, ...atual.pendentes].find(x => x.place_id === pid);
    return faz(() => api("decidir", { slug, tipo: "endereco", alvo: pid, aceito: acao === "aceita" }),
      `${curto(rua(u.endereco))}: ${acao === "aceita" ? "endereço aceito" : "endereço retirado"}.`, `endereco:${slug}|${pid}`);
  }
  if (acao === "confere") {
    const ordem = filtradas().filter(c => !c.conferido), i = ordem.findIndex(c => c.slug === slug);
    const proximo = ordem[i + 1] || ordem.find(c => c.slug !== slug);
    if (await faz(() => api("conferir", { slug, sim: true }))) proximo ? abre(proximo.slug) : avisa("Você conferiu todos desta lista.");
    return;
  }
  if (acao === "desconfere") return faz(() => api("conferir", { slug, sim: false }));
  if (acao === "busca" || acao === "buscaTodos") {
    const slugs = acao === "busca" ? [slug] : JSON.parse(b.dataset.slugs);
    if (await gera(b, () => api("buscar", { slugs }), "Buscando…")) {
      await atualiza();
      const r = resultado, achou = acao === "busca" && atual ? (atual.enderecos.length ? " Endereço encontrado." : atual.pendentes.length ? " Achei endereços para você confirmar." : " Nenhum endereço encontrado.") : "";
      avisa(`${plural(r.consultas, "consulta usada", "consultas usadas")}.${achou}${r.avisos.length ? " " + r.avisos[0] : ""}`);
    }
    return;
  }
  if (acao === "testar") {
    b.disabled = true; $("teste").textContent = "Testando…";
    try { $("teste").textContent = (await api("testar", {})).mensagem; } catch (err) { $("teste").textContent = err.message; } finally { b.disabled = false; }
    return;
  }
  if (acao === "jevLugar") {
    b.disabled = true; b.textContent = "Jev analisando…";
    try { await api("jev/iniciar", { slug }); acompanha(); }
    catch (err) { avisa(err.message); b.disabled = false; b.textContent = "Analisar com o Jev"; }
    return;
  }
  if (acao === "jev") {
    b.disabled = true;
    try { await api("jev/iniciar", {}); const c = await api("config"); pintaJev(c.jev, c); acompanha(c); } catch (err) { avisa(err.message); b.disabled = false; }
    return;
  }
  if (acao === "paraJev") { b.disabled = true; api("jev/parar", {}).catch(err => avisa(err.message)); }
});
function pintaMantendo() {
  const y = $("tela").scrollTop, foco = document.activeElement?.dataset?.foco;
  pintaLugar();
  $("tela").scrollTop = y;
  if (foco) [...$("tela").querySelectorAll("[data-foco]")].find(b => b.dataset.foco === foco)?.focus({ preventScroll: true });
}
/* Ao escolher o outro lugar, mostra o nome dele e sugere manter o mais citado. */
$("tela").addEventListener("keydown", e => {   // espaço também aciona, como em todo botão
  if (e.key === " " && e.target.matches("a[data-abre]")) { e.preventDefault(); e.target.click(); }
});
$("tela").addEventListener("input", e => {
  const f = e.target.form;
  if (f?.dataset.form !== "juntar" || e.target.name !== "destino") return;
  const q = dobra(e.target.value.trim()), c = casas.find(c => c.slug !== atual.slug && dobra(c.nome) === q);
  $("nomeOutro").innerHTML = c ? mencoes(c) : "O do outro lugar";
  if (c) f.fica.value = c.n > atual.n ? "outro" : "este";
});
$("tela").addEventListener("change", e => {
  if (e.target.name !== "modo") return;
  const campo = e.target.form.destino, outro = e.target.value === "outro";
  campo.hidden = !outro; campo.required = outro;
  if (outro) campo.focus();
});
$("tela").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, slug = atual?.slug;
  if (f.dataset.form === "mover") {
    const destino = f.destino.value.trim(), alvo = painel.alvo;
    return faz(() => api("decidir", { slug, tipo: "lugar", alvo, destino }), `Comentário movido para ${destino}.`, "lugar:" + alvo);
  }
  if (f.dataset.form === "juntar") {
    const destino = f.destino.value.trim(), fica = f.fica.value;
    let r;
    if (await faz(async () => {
      r = await api("decidir", { slug, tipo: "casa", destino, fica });
      if (atual?.slug !== slug || r.slug === slug) return;
      atual.slug = r.slug; filtro = ""; recentes = new Set();  // abre o lugar que ficou
      if (tela === "lugar") history.replaceState(null, "", "#" + encodeURIComponent(r.slug));
    }, "", null, "juntar")) { $("tela").scrollTop = 0; avisa(`${r.saiu} agora faz parte de ${r.ficou}.`, r.id); }
    return;
  }
  if (f.dataset.form === "separar") {
    const destino = f.modo.value === "outro" ? f.destino.value.trim() : "", alvo = painel.alvo;
    return faz(() => api("decidir", { slug, tipo: "nome", alvo, destino }), "Nome separado.", "nome:" + alvo);
  }
  const botao = f.querySelector("button");
  botao.disabled = true;
  try {
    if (f.dataset.chave) {
      const segredo = f.segredo.value;
      f.segredo.value = "";
      await api("chave", { nome: f.dataset.chave, segredo });
      avisa("Chave salva.");
    } else {
      await api("config", Object.fromEntries(new FormData(f)));
      avisa("Configurações salvas.");
    }
    // atualiza sem apagar o que ainda não foi salvo nos outros campos
    const texto = [...$("tela").querySelectorAll("input:not([type=password])")].filter(i => !f.contains(i)).map(i => [i.id, i.value]);
    const y = $("tela").scrollTop;
    await pintaConfig();
    for (const [id, v] of texto) if ($(id) && !$(id).disabled) $(id).value = v;
    $("tela").scrollTop = y;
  } catch (err) { avisa(err.message); botao.disabled = false; }
});

/* ─── começo ────────────────────────────────────────────── */
(async () => {
  try {
    await carregaLista();
    pintaLista();
    const h = decodeURIComponent(location.hash.slice(1));
    if (h === "decisoes/" || h === "config/") return vai(h.slice(0, -1));
    const c = casas.find(x => x.slug === h) || filtradas().find(x => !x.conferido) || casas[0];
    if (c) await abre(c.slug, false); else pintaLugar();
  } catch (e) { $("tela").innerHTML = `<p class="vazio">${esc(e.message)}</p>`; }
})();
