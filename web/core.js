/* CountryPoolPOS Web — núcleo: estado, API con sesión, WebSocket, formularios (modales), avisos y navegación. */
'use strict';

const S = {
  usuario: null,            // {id, nombre, role, token}
  dia: null,                // /api/dia-actual
  productos: [],            // catálogo con precio
  metodos: [],              // métodos de pago
  usuarios: [],             // para elegir mesero
  catalogoMesas: null,      // {mesas, billares, ocupadas}
  vista: 'mesas',
  ws: null, wsVivo: false,
  relojOffsetMs: 0,
};

// ---------------------------------------------------------------- utilidades
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const fmt$ = n => '$' + Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmtBs = n => 'Bs ' + Number(n || 0).toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmtNum = n => Number(n || 0).toLocaleString('es-VE', { maximumFractionDigits: 2 });
const esAdmin = () => S.usuario && S.usuario.role === 'ADMIN';
const operaTodo = () => S.usuario && ['ADMIN', 'CAJERO'].includes(S.usuario.role);
function hhmmss(seg) {
  seg = Math.max(0, Math.round(seg));
  const h = Math.floor(seg / 3600), m = Math.floor((seg % 3600) / 60), s = seg % 60;
  return [h, m, s].map(x => String(x).padStart(2, '0')).join(':');
}
function hora(iso) { try { return new Date(iso.replace(' ', 'T')).toLocaleTimeString('es-VE', { hour: '2-digit', minute: '2-digit' }); } catch { return ''; } }
function h(html) { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; }

// ---------------------------------------------------------------- API
class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : (detail && (detail.mensaje || (Array.isArray(detail) ? detail.map(x => x.msg).join('; ') : detail.codigo))) || 'Error');
    this.status = status; this.detail = detail;
  }
  get codigo() { return this.detail && typeof this.detail === 'object' ? this.detail.codigo : null; }
}
async function api(url, { method = 'GET', body, raw = false } = {}) {
  const opts = { method, headers: {} };
  if (S.usuario && S.usuario.token) opts.headers.Authorization = 'Bearer ' + S.usuario.token;
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  if (method !== 'GET') S.ultimaAccion = Date.now();   // para no repetir el aviso en vivo de lo que hizo este mismo dispositivo
  const res = await fetch(url, opts);
  if (res.status === 401 && S.usuario && !url.endsWith('/api/login')) {
    salir(true);
    throw new ApiError(401, 'La sesión venció. Vuelve a entrar con tu PIN.');
  }
  if (raw) { if (!res.ok) throw new ApiError(res.status, (await res.json().catch(() => ({}))).detail); return res; }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.detail);
  return data;
}
const GET = url => api(url);
const POST = (url, body = {}) => api(url, { method: 'POST', body });
const PUT = (url, body = {}) => api(url, { method: 'PUT', body });
const DEL = url => api(url, { method: 'DELETE' });

async function descargar(url, nombre) {
  try {
    const res = await api(url, { raw: true });
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = nombre; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  } catch (e) { toast(e.message, 'err'); }
}

// ---------------------------------------------------------------- avisos
function toast(msg, tipo = 'ok', titulo = '') {
  let box = $('.toasts');
  if (!box) { box = h('<div class="toasts"></div>'); document.body.appendChild(box); }
  const t = h(`<div class="toast ${tipo}">${titulo ? `<b>${esc(titulo)}</b>` : ''}${esc(msg)}</div>`);
  box.appendChild(t);
  while (box.children.length > 3) box.firstElementChild.remove();   // a lo sumo 3 avisos a la vez
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 260); }, tipo === 'err' ? 6000 : 2600);
}
function cobrado() {
  const b = h('<div class="ok-burst"><div class="c">✓</div></div>');
  document.body.appendChild(b); setTimeout(() => b.remove(), 950);
}
function errorUI(e, porDefecto = 'No se pudo completar') { toast(e && e.message ? e.message : porDefecto, 'err'); }

// ---------------------------------------------------------------- modales
/**
 * modal({titulo, texto, campos:[{name,label,type,value,options,placeholder,required}], html, ok, cancelar, peligro, ancho})
 * Devuelve una promesa con los valores (o null si se cancela). `validar(vals)` puede devolver un texto de error.
 * `alAceptar(vals, ctx)` puede ser async; si lanza, se muestra el error y el modal sigue abierto.
 */
function modal(o) {
  return new Promise(resolve => {
    const campos = o.campos || [];
    const wrap = h(`<div class="modal-wrap"><div class="modal ${o.ancho ? 'wide' : ''}">
      <div class="modal-head"><h3>${esc(o.titulo || '')}</h3>${o.texto ? `<p>${esc(o.texto)}</p>` : ''}</div>
      <div class="modal-body"></div>
      <div class="modal-foot">
        ${o.cancelar === false ? '' : `<button class="btn ghost" data-x>${esc(o.cancelar || 'Cancelar')}</button>`}
        ${o.ok === false ? '' : `<button class="btn ${o.peligro ? 'danger' : 'primary'}" data-ok>${esc(o.ok || 'Aceptar')}</button>`}
      </div></div></div>`);
    const body = $('.modal-body', wrap);
    if (o.html) body.appendChild(typeof o.html === 'string' ? h(`<div>${o.html}</div>`) : o.html);
    for (const c of campos) body.appendChild(campo(c));
    const err = h('<div class="modal-err"></div>'); body.appendChild(err);
    document.body.appendChild(wrap);
    const primero = $('input,select,textarea', body); if (primero) setTimeout(() => primero.focus(), 50);
    const cerrar = v => { wrap.remove(); resolve(v); };
    const leer = () => {
      const vals = {};
      for (const c of campos) {
        const el = $(`[name="${c.name}"]`, body);
        if (!el) continue;
        if (c.type === 'checkbox') vals[c.name] = el.checked;
        else if (c.type === 'chips') vals[c.name] = el.dataset.valor || '';
        else if (c.type === 'number') vals[c.name] = el.value === '' ? null : Number(el.value);
        else vals[c.name] = el.value.trim();
      }
      return vals;
    };
    const aceptar = async () => {
      const vals = leer();
      for (const c of campos) if (c.required && (vals[c.name] === '' || vals[c.name] == null)) { err.textContent = `Falta: ${c.label}`; return; }
      if (o.validar) { const m = o.validar(vals); if (m) { err.textContent = m; return; } }
      if (o.alAceptar) {
        const btn = $('[data-ok]', wrap); btn.disabled = true;
        try { const r = await o.alAceptar(vals, { body, err }); cerrar(r === undefined ? vals : r); }
        catch (e) { err.textContent = e.message || 'Error'; btn.disabled = false; }
        return;
      }
      cerrar(vals);
    };
    $('[data-x]', wrap)?.addEventListener('click', () => cerrar(null));
    $('[data-ok]', wrap)?.addEventListener('click', aceptar);
    wrap.addEventListener('click', e => { if (e.target === wrap && o.cerrarFuera !== false) cerrar(null); });
    wrap.addEventListener('keydown', e => {
      if (e.key === 'Escape') cerrar(null);
      if (e.key === 'Enter' && e.target.tagName !== 'TEXTAREA' && o.ok !== false) { e.preventDefault(); aceptar(); }
    });
    if (o.alMontar) o.alMontar(body, { cerrar, aceptar, err });
  });
}
function campo(c) {
  const id = 'f_' + c.name;
  if (c.type === 'checkbox') {
    return h(`<label class="row" style="margin-bottom:12px;cursor:pointer"><input type="checkbox" name="${c.name}" ${c.value ? 'checked' : ''}> ${esc(c.label)}</label>`);
  }
  if (c.type === 'chips') {
    const el = h(`<div class="field"><label>${esc(c.label)}</label><div class="chips" name="${c.name}" data-valor="${esc(c.value ?? '')}"></div></div>`);
    const box = $('.chips', el);
    for (const op of c.options) {
      const [v, t] = Array.isArray(op) ? op : [op, op];
      const ch = h(`<button type="button" class="chip ${String(v) === String(c.value ?? '') ? 'on' : ''}">${esc(t)}</button>`);
      ch.onclick = () => { $$('.chip', box).forEach(x => x.classList.remove('on')); ch.classList.add('on'); box.dataset.valor = v; if (c.onChange) c.onChange(v); };
      box.appendChild(ch);
    }
    return el;
  }
  let input;
  if (c.type === 'select') {
    input = `<select class="input" id="${id}" name="${c.name}">${(c.options || []).map(op => {
      const [v, t] = Array.isArray(op) ? op : [op, op];
      return `<option value="${esc(v)}" ${String(v) === String(c.value ?? '') ? 'selected' : ''}>${esc(t)}</option>`;
    }).join('')}</select>`;
  } else if (c.type === 'textarea') {
    input = `<textarea class="input" id="${id}" name="${c.name}" rows="3" placeholder="${esc(c.placeholder || '')}">${esc(c.value ?? '')}</textarea>`;
  } else {
    input = `<input class="input" id="${id}" name="${c.name}" type="${c.type || 'text'}" value="${esc(c.value ?? '')}"
      placeholder="${esc(c.placeholder || '')}" ${c.step ? `step="${c.step}"` : ''} ${c.list ? `list="${id}_l"` : ''} autocomplete="off">
      ${c.list ? `<datalist id="${id}_l">${c.list.map(x => `<option value="${esc(x)}">`).join('')}</datalist>` : ''}`;
  }
  return h(`<div class="field"><label for="${id}">${esc(c.label)}</label>${input}${c.ayuda ? `<span class="faint" style="font-size:12px">${esc(c.ayuda)}</span>` : ''}</div>`);
}
const confirmar = (titulo, texto, ok = 'Sí, continuar', peligro = false) => modal({ titulo, texto, ok, peligro }).then(v => v !== null);
const aviso = (titulo, texto) => modal({ titulo, texto, ok: 'Entendido', cancelar: false });
/** Imprime en la térmica de la barra (por el servidor). Si no se puede, avisa y devuelve false. */
async function imprimirTicket(texto, silencioso = false) {
  try {
    const r = await POST('/api/imprimir', { texto });
    if (!silencioso) toast(`Enviado a ${r.impresora}`, 'ok', 'Impreso');
    return true;
  } catch (e) {
    toast(e.message, 'err', 'No se pudo imprimir');
    return false;
  }
}
function verTicket(titulo, texto) {
  const puede = S.impresion && S.impresion.disponible;
  return modal({
    titulo, ok: puede ? '🖨 Imprimir' : 'Imprimir desde el navegador', cancelar: 'Cerrar',
    texto: puede ? '' : (S.impresion && S.impresion.motivo) || '',
    html: h(`<div class="print-area"><pre class="ticket">${esc(texto)}</pre></div>`),
    alAceptar: async () => {
      if (puede) { if (await imprimirTicket(texto)) return true; throw new Error('No se pudo imprimir: revisa la impresora y vuelve a intentar.'); }
      window.print(); return true;
    },
  });
}
/** Pre-cuenta / recibo: si la barra puede imprimir, sale directo; si no, se muestra en pantalla. */
async function ticketDirecto(titulo, texto) {
  if (S.impresion && S.impresion.disponible && await imprimirTicket(texto)) return;
  return verTicket(titulo, texto);
}

/** Operación controlada (v12 del escritorio): motivo + PIN de admin si quien la pide no es admin. */
async function pedirControl(titulo, motivos, consecuencias = '') {
  const campos = [{ name: 'motivo', label: 'Motivo', type: 'chips', options: motivos, value: '' },
                  { name: 'otro', label: 'Detalle (si elegiste "Otro")', placeholder: 'Opcional' }];
  if (!esAdmin()) campos.push({ name: 'admin_pin', label: 'PIN de un administrador', type: 'password', required: true });
  const v = await modal({
    titulo, texto: consecuencias, campos, ok: 'Autorizar', peligro: true,
    validar: x => !x.motivo ? 'Elige el motivo' : (x.motivo === 'Otro' && !x.otro ? 'Escribe el detalle del motivo' : null),
  });
  if (!v) return null;
  return { motivo: v.motivo === 'Otro' ? `Otro: ${v.otro}` : v.motivo, admin_pin: v.admin_pin || '' };
}
async function pedirPinAdmin(titulo, texto) {
  if (esAdmin()) return '';
  const v = await modal({ titulo, texto, campos: [{ name: 'pin', label: 'PIN de un administrador', type: 'password', required: true }], ok: 'Autorizar' });
  return v ? v.pin : null;
}

// ---------------------------------------------------------------- navegación
const VISTAS = [
  { id: 'mesas', ico: '🍺', txt: 'Mesas', grupo: 'Operación', roles: ['ADMIN', 'CAJERO', 'MESERO'], movil: true },
  { id: 'billar', ico: '🎱', txt: 'Billar', grupo: 'Operación', roles: ['ADMIN', 'CAJERO', 'MESERO'], movil: true },
  { id: 'cuentas', ico: '🧾', txt: 'Cuentas del día', grupo: 'Operación', roles: ['ADMIN', 'CAJERO', 'MESERO'], movil: true },
  { id: 'porcobrar', ico: '📒', txt: 'Por cobrar', grupo: 'Operación', roles: ['ADMIN', 'CAJERO', 'MESERO'] },
  { id: 'promos', ico: '⭐', txt: 'Promociones', grupo: 'Operación', roles: ['ADMIN', 'CAJERO', 'MESERO'] },
  { id: 'inventario', ico: '📦', txt: 'Inventario', grupo: 'Gestión', roles: ['ADMIN', 'CAJERO'] },
  { id: 'propinas', ico: '💰', txt: 'Propinas', grupo: 'Gestión', roles: ['ADMIN', 'CAJERO'] },
  { id: 'cierre', ico: '🔒', txt: 'Cierre del día', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'gastos', ico: '🧮', txt: 'Cuentas por pagar', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'reportes', ico: '📊', txt: 'Reportes', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'productos', ico: '🏷️', txt: 'Productos', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'nomina', ico: '👥', txt: 'Nómina', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'usuarios', ico: '🔑', txt: 'Usuarios', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'auditoria', ico: '🛡️', txt: 'Auditoría', grupo: 'Administración', roles: ['ADMIN'] },
  { id: 'config', ico: '⚙️', txt: 'Configuración', grupo: 'Administración', roles: ['ADMIN'] },
];
const RENDER = {};   // id -> async function(contenedor)

function vistasPermitidas() { return VISTAS.filter(v => v.roles.includes(S.usuario.role)); }

function armarShell() {
  const app = $('#app');
  app.innerHTML = '';
  const permitidas = vistasPermitidas();
  let grupo = '';
  let navHtml = '';
  for (const v of permitidas) {
    if (v.grupo !== grupo) { grupo = v.grupo; navHtml += `<div class="nav-group">${esc(grupo)}</div>`; }
    navHtml += `<div class="nav-item" data-v="${v.id}"><span class="ico">${v.ico}</span>${esc(v.txt)}<span class="cnt hidden" data-cnt="${v.id}"></span></div>`;
  }
  const movil = permitidas.filter(v => v.movil).concat([{ id: '_mas', ico: '☰', txt: 'Más' }]);
  app.appendChild(h(`<div class="shell">
    <aside class="side">
      <div class="brand"><div class="brand-ball"></div><div><h1>COUNTRY POOL</h1><small>SPORT BAR</small></div></div>
      ${navHtml}
      <div class="side-foot"><div class="user-chip"><div class="avatar">${esc(S.usuario.nombre[0] || '?')}</div>
        <div class="grow"><div style="font-weight:700">${esc(S.usuario.nombre)}</div><div class="faint" style="font-size:12px">${esc(S.usuario.role)}</div></div>
        <button class="btn ghost sm" id="btn-salir" title="Salir">⎋</button></div></div>
    </aside>
    <div class="main">
      <header class="topbar"><h2 id="titulo-vista"></h2><div class="spacer"></div>
        <span class="live" id="live"><span class="dot pulse"></span><span class="hide-sm">En vivo</span></span>
        <div class="daybox" id="daybox"></div></header>
      <section class="content" id="content"></section>
    </div>
    <nav class="bottom-nav">${movil.map(v => `<div class="nav-item" data-v="${v.id}"><span class="ico">${v.ico}</span>${esc(v.txt)}</div>`).join('')}</nav>
  </div>`));
  $$('.nav-item[data-v]').forEach(n => n.addEventListener('click', () => n.dataset.v === '_mas' ? menuMas() : ir(n.dataset.v)));
  $('#btn-salir').onclick = () => salir();
}
function menuMas() {
  const otras = vistasPermitidas().filter(v => !v.movil);
  const box = h(`<div class="chips" style="flex-direction:column;align-items:stretch">${otras.map(v =>
    `<button class="btn" data-v="${v.id}" style="justify-content:flex-start">${v.ico} ${esc(v.txt)}</button>`).join('')}
    <button class="btn danger" data-v="_salir">⎋ Salir</button></div>`);
  modal({ titulo: 'Más secciones', html: box, ok: false, cancelar: 'Cerrar',
    alMontar: (body, ctx) => $$('[data-v]', body).forEach(b => b.onclick = () => { ctx.cerrar(null); b.dataset.v === '_salir' ? salir() : ir(b.dataset.v); }) });
}
async function ir(vista) {
  if (!vistasPermitidas().some(v => v.id === vista)) vista = 'mesas';
  S.vista = vista;
  location.hash = vista;
  $$('.nav-item[data-v]').forEach(n => n.classList.toggle('on', n.dataset.v === vista));
  const v = VISTAS.find(x => x.id === vista);
  $('#titulo-vista').textContent = v ? v.txt : '';
  await refrescar();
}
async function refrescar() {
  const c = $('#content');
  if (!c || !RENDER[S.vista]) return;
  try { await RENDER[S.vista](c); }
  catch (e) { c.innerHTML = `<div class="empty"><div class="big">⚠️</div>${esc(e.message)}</div>`; }
}
let _refrescoPendiente = null;
function refrescarPronto() {   // varios eventos seguidos -> un solo refresco
  clearTimeout(_refrescoPendiente);
  _refrescoPendiente = setTimeout(() => { if (!document.querySelector('.modal-wrap')) refrescar(); }, 250);
}

// ---------------------------------------------------------------- día de negocio (barra superior)
async function cargarDia() {
  S.dia = await GET('/api/dia-actual');
  const box = $('#daybox'); if (!box) return;
  const viejos = S.dia.dias_anteriores_sin_cerrar || [];
  const aviso = viejos.length ? `<span class="badge red" title="${esc(viejos.map(d => d.fecha).join(', '))}">⚠ ${viejos.length}<span class="hide-sm"> día(s) sin cerrar</span></span>` : '';
  if (S.dia.abierto) {
    box.innerHTML = `<span class="badge felt"><span class="dot"></span> ${esc(S.dia.fecha)}</span>
      <span class="hide-sm muted">Tasa <b class="num" style="color:var(--text)">${fmtNum(S.dia.tasa)}</b></span>${aviso}`;
  } else if (S.dia.cerrado_hoy) {
    box.innerHTML = `<span class="badge red">Día ${esc(S.dia.fecha_negocio)} cerrado</span>${aviso}`;
  } else {
    box.innerHTML = `<span class="badge gold">Sin día abierto</span><button class="btn primary sm" id="btn-abrir-dia">Abrir día</button>${aviso}`;
    $('#btn-abrir-dia').onclick = abrirDia;
  }
}
async function abrirDia() {
  let sugerida = '', sugeridaEur = '';
  try { const t = await GET('/api/tasa-bcv'); if (t.ok) { sugerida = t.tasa; sugeridaEur = t.tasa_eur || ''; } } catch { }
  const v = await modal({
    titulo: `Abrir el día ${S.dia.fecha_negocio}`, texto: sugerida ? 'Tasa BCV consultada en línea (puedes corregirla).' : 'No se pudo consultar la tasa en línea: escríbela.',
    campos: [{ name: 'tasa', label: 'Tasa BCV (Bs por $)', type: 'number', step: '0.0001', value: sugerida, required: true },
             { name: 'tasa_eur', label: 'Tasa euro (Bs por €) — opcional', type: 'number', step: '0.0001', value: sugeridaEur }],
    ok: 'Abrir día', validar: x => x.tasa > 0 ? null : 'La tasa debe ser mayor que cero',
    alAceptar: x => POST('/api/dia/abrir', { tasa: x.tasa, tasa_eur: x.tasa_eur || null }),
  });
  if (v) { toast('Día abierto'); await cargarDia(); refrescar(); }
}

// ---------------------------------------------------------------- tiempo real
function conectarWS() {
  if (!S.usuario) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(S.usuario.token)}`);
  S.ws = ws;
  ws.onopen = () => { S.wsVivo = true; const l = $('#live'); if (l) { l.classList.remove('off'); l.lastElementChild.textContent = 'En vivo'; } };
  ws.onclose = () => {
    S.wsVivo = false;
    const l = $('#live'); if (l) { l.classList.add('off'); l.lastElementChild.textContent = 'Reconectando…'; }
    if (S.usuario) setTimeout(conectarWS, 2500);
  };
  ws.onmessage = ev => {
    let m; try { m = JSON.parse(ev.data); } catch { return; }
    const e = m.event, d = m.data || {};
    const propio = Date.now() - (S.ultimaAccion || 0) < 2000;   // lo acaba de hacer este dispositivo: ya mostró su aviso
    const toast = propio ? () => { } : window.toast;
    if (e === 'dia_abierto' || e === 'dia_cerrado') { cargarDia(); toast(e === 'dia_abierto' ? 'Se abrió el día' : 'Se cerró el día', 'info'); }
    if (e === 'productos_cambiaron') cargarCatalogos();
    if (e === 'mesa_abierta' && d.mesa) toast(`${d.mesa}${d.cliente ? ' · ' + d.cliente : ''}`, 'info', 'Mesa abierta');
    if (e === 'mesa_cerrada' && d.cerrada) toast(`Cuenta #${d.order_id} cobrada`, 'info');
    if (typeof alEvento === 'function') alEvento(e, d);
    refrescarPronto();
  };
}

// ---------------------------------------------------------------- sesión
async function cargarCatalogos() {
  const [p, m, u, imp] = await Promise.all([GET('/api/productos'), GET('/api/metodos-pago'), GET('/api/usuarios'),
    GET('/api/impresion').catch(() => ({ disponible: false, motivo: 'Servidor sin impresión' }))]);
  S.productos = p; S.metodos = m; S.usuarios = u; S.impresion = imp;
}
async function entrar(usuario) {
  S.usuario = usuario;
  try { sessionStorage.setItem('cp_sesion', JSON.stringify(usuario)); } catch { }
  armarShell();
  await cargarCatalogos();
  await cargarDia();
  conectarWS();
  const inicial = (location.hash || '').replace('#', '');
  await ir(inicial || 'mesas');
}
async function salir(vencida = false) {
  if (!vencida && S.usuario) { try { await POST('/api/logout'); } catch { } }
  S.usuario = null;
  try { sessionStorage.removeItem('cp_sesion'); } catch { }
  if (S.ws) { try { S.ws.close(); } catch { } }
  pantallaLogin(vencida ? 'La sesión venció. Vuelve a entrar.' : '');
}
function pantallaLogin(msg = '') {
  const app = $('#app');
  app.innerHTML = '';
  let pin = '';
  const el = h(`<div class="login"><div class="login-card">
    <div class="brand"><div class="brand-ball"></div><div><h1>COUNTRY POOL</h1><small>SPORT BAR · POS</small></div></div>
    <div class="pin-dots" id="dots">${'<span></span>'.repeat(4)}</div>
    <div class="keypad">${[1, 2, 3, 4, 5, 6, 7, 8, 9].map(n => `<button class="key" data-k="${n}">${n}</button>`).join('')}
      <button class="key fn" data-k="del">⌫</button><button class="key" data-k="0">0</button><button class="key fn" data-k="ok">Entrar</button></div>
    <div class="modal-err" id="login-err" style="margin-top:14px">${esc(msg)}</div></div></div>`);
  app.appendChild(el);
  const dots = $('#dots');
  const pintar = () => {
    const n = Math.max(4, pin.length);
    dots.innerHTML = Array.from({ length: n }, (_, i) => `<span class="${i < pin.length ? 'on' : ''}"></span>`).join('');
  };
  const enviar = async () => {
    if (!pin) return;
    try {
      const r = await POST('/api/login', { pin });
      await entrar(r);
    } catch (e) {
      dots.classList.add('error'); $('#login-err').textContent = 'PIN incorrecto';
      setTimeout(() => { dots.classList.remove('error'); pin = ''; pintar(); }, 450);
    }
  };
  const tecla = k => {
    $('#login-err').textContent = '';
    if (k === 'del') pin = pin.slice(0, -1);
    else if (k === 'ok') return enviar();
    else if (pin.length < 8) pin += k;
    pintar();
  };
  $$('.key', el).forEach(b => b.onclick = () => tecla(b.dataset.k));
  const teclado = e => {
    if (!$('.login')) { document.removeEventListener('keydown', teclado); return; }
    if (/^[0-9]$/.test(e.key)) tecla(e.key);
    else if (e.key === 'Backspace') tecla('del');
    else if (e.key === 'Enter') tecla('ok');
  };
  document.addEventListener('keydown', teclado);
  pintar();
}

window.addEventListener('DOMContentLoaded', async () => {
  let guardada = null;
  try { guardada = JSON.parse(sessionStorage.getItem('cp_sesion') || 'null'); } catch { }
  if (guardada && guardada.token) {
    S.usuario = guardada;
    try { await GET('/api/dia-actual'); await entrar(guardada); return; } catch { S.usuario = null; }
  }
  pantallaLogin();
});
setInterval(() => { if (S.usuario) cargarDia().catch(() => { }); }, 60000);
