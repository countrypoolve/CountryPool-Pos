/* CountryPoolPOS Web — operación: mesas, panel de cuenta, cobro, billar, cuentas, por cobrar, promociones. */
'use strict';

const MOTIVOS_QUITAR = ['Error del mesero', 'El cliente lo devolvió', 'Producto agotado', 'Se cargó en otra mesa', 'Otro'];
const MOTIVOS_CANCELAR = ['El cliente se fue sin consumir', 'Cuenta duplicada', 'Error al abrir', 'Otro'];
const MOTIVOS_PAGO = ['Pago mal registrado', 'Método equivocado', 'Monto equivocado', 'Pago rechazado', 'Otro'];
const MOTIVOS_REABRIR = ['Cobro con error', 'Faltó cargar un producto', 'Cambio de método de pago', 'Facturar la cuenta', 'Otro'];
const ICONO_METODO = { PAGO_MOVIL_BS: '📱', PUNTO_VENTA_BS: '💳', EFECTIVO_BS: '💵', EFECTIVO_USD: '💲', USDT_ZELLE_USD: '🪙', TARJETA_CREDITO_BS: '💳' };

let cuentaAbierta = null;      // id de la cuenta mostrada en el panel
function alEvento(evento, d) {
  if (cuentaAbierta && d && (d.id === cuentaAbierta || d.order_id === cuentaAbierta)) {
    if (evento === 'mesa_cerrada') { cerrarPanel(); return; }
    recargarPanel();
  }
  if (d && d.id) { const card = document.querySelector(`.tcard[data-id="${d.id}"]`); if (card) card.classList.add('flash'); }
}

// ---------------------------------------------------------------- MESAS
RENDER.mesas = async c => {
  const [r, cat] = await Promise.all([GET('/api/mesas'), GET('/api/catalogo-mesas')]);
  S.catalogoMesas = cat;
  if (!r.dia_abierto) {
    c.innerHTML = `<div class="empty"><div class="big">🌙</div><b>No hay día abierto</b><p class="muted">Abre el día para empezar a vender.</p>
      ${operaTodo() ? '<button class="btn primary lg" id="e-abrir">Abrir día</button>' : ''}</div>`;
    $('#e-abrir')?.addEventListener('click', abrirDia);
    return;
  }
  const total = r.mesas.reduce((a, m) => a + m.total, 0);
  const credito = r.mesas.filter(m => m.es_credito).length;
  c.innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="lbl">Cuentas abiertas</div><div class="val">${r.mesas.length}</div><div class="sub">${credito} a crédito</div></div>
      <div class="kpi"><div class="lbl">Consumo en mesas</div><div class="val money">${fmt$(total)}</div><div class="sub">${S.dia && S.dia.tasa ? fmtBs(total * S.dia.tasa) : ''}</div></div>
      <div class="kpi"><div class="lbl">Mesas libres</div><div class="val">${cat.mesas.length - cat.ocupadas.length}</div><div class="sub">de ${cat.mesas.length}</div></div>
    </div>
    <div class="section-head"><h3>Cuentas abiertas</h3><div class="grow"></div>
      <div class="search" style="margin:0;min-width:220px"><input class="input" id="f-mesas" placeholder="Buscar mesa o cliente"></div>
      <button class="btn primary" id="btn-nueva">＋ Abrir cuenta</button></div>
    <div class="tables" id="tables"></div>`;
  const pintar = filtro => {
    const f = (filtro || '').toLowerCase();
    const lista = r.mesas.filter(m => !f || `${m.mesa} ${m.cliente} ${m.mesero}`.toLowerCase().includes(f));
    const box = $('#tables');
    box.innerHTML = '';
    lista.forEach((m, i) => {
      const billar = cat.billares.includes((m.mesa || '').trim());
      const card = h(`<div class="tcard ${m.es_credito ? 'credito' : ''} ${billar ? 'billar' : ''}" data-id="${m.id}" style="animation-delay:${i * 25}ms">
        <div class="row"><div class="tname grow">${esc(m.mesa)}</div>
          ${m.es_credito ? '<span class="badge gold">Crédito</span>' : ''}${billar ? '<span class="badge blue">🎱</span>' : ''}</div>
        <div class="tclient">${esc(m.cliente || 'Sin nombre')}</div>
        <div class="ttotal">${fmt$(m.total)}</div>
        <div class="tmeta"><span>${m.items.length} producto(s)</span><span>${esc(m.mesero || '—')} · ${hora(m.created_at)}</span></div></div>`);
      card.onclick = () => abrirPanel(m.id);
      box.appendChild(card);
    });
    const nueva = h('<div class="tcard new"><div style="text-align:center"><div style="font-size:30px">＋</div>Abrir cuenta</div></div>');
    nueva.onclick = nuevaCuenta;
    box.appendChild(nueva);
  };
  pintar('');
  $('#f-mesas').oninput = e => pintar(e.target.value);
  $('#btn-nueva').onclick = nuevaCuenta;
};

async function nuevaCuenta(mesaFija) {
  const cat = S.catalogoMesas || await GET('/api/catalogo-mesas');
  const libres = cat.mesas.filter(m => !cat.ocupadas.includes(m));
  if (!libres.length) return aviso('Sin mesas libres', 'Todas las mesas tienen una cuenta abierta.');
  let mesaElegida = typeof mesaFija === 'string' ? mesaFija : '';
  const meseros = S.usuarios.filter(u => u.role === 'MESERO').map(u => u.nombre);
  const responsables = await GET('/api/responsables-credito').catch(() => []);
  const grid = h(`<div><div class="field"><label>Mesa</label><div class="chips" id="m-grid" style="max-height:210px;overflow:auto"></div></div></div>`);
  const box = $('#m-grid', grid);
  for (const m of libres) {
    const ch = h(`<button type="button" class="chip ${m === mesaElegida ? 'on' : ''}">${cat.billares.includes(m) ? '🎱 ' : ''}${esc(m)}</button>`);
    ch.onclick = () => { $$('.chip', box).forEach(x => x.classList.remove('on')); ch.classList.add('on'); mesaElegida = m; };
    box.appendChild(ch);
  }
  const campos = [{ name: 'cliente', label: 'Cliente', placeholder: 'Nombre (opcional)' }];
  if (operaTodo()) campos.push({ name: 'mesero', label: 'Mesero (sin mesero no se cobra el 10%)', type: 'select', options: [['', '— Sin mesero —'], ...meseros] });
  campos.push({ name: 'es_credito', label: 'Cuenta a crédito (va a Cuentas por cobrar)', type: 'checkbox' },
              { name: 'responsable', label: 'Responsable del crédito', list: responsables, placeholder: 'Solo si es a crédito' });
  const r = await modal({
    titulo: 'Abrir cuenta', html: grid, campos, ok: 'Abrir',
    validar: v => !mesaElegida ? 'Elige la mesa' : (v.es_credito && !v.responsable ? 'Una cuenta a crédito necesita el responsable' : null),
    alAceptar: v => POST('/api/mesas', { mesa: mesaElegida, cliente: v.cliente, mesero: v.mesero || '', es_credito: v.es_credito, responsable_credito: v.es_credito ? v.responsable : '' }),
  });
  if (r && r.id) { toast(`${r.mesa} abierta`); await refrescar(); abrirPanel(r.id); }
}

// ---------------------------------------------------------------- PANEL DE CUENTA
let panelEstado = { cat: 'Todas', buscar: '', cant: 1, tab: 'pedido', metodo: null };
function cerrarPanel() { cuentaAbierta = null; $('.drawer')?.remove(); $('.scrim')?.remove(); refrescarPronto(); }
async function abrirPanel(id) {
  cuentaAbierta = id;
  panelEstado = { ...panelEstado, buscar: '', cant: 1, tab: 'pedido', metodo: null };
  $('.drawer')?.remove(); $('.scrim')?.remove();
  const scrim = h('<div class="scrim"></div>'); scrim.onclick = cerrarPanel;
  document.body.append(scrim, h('<div class="drawer"><div class="drawer-head"><div class="title">Cargando…</div></div></div>'));
  await recargarPanel();
}
async function recargarPanel() {
  if (!cuentaAbierta) return;
  const id = cuentaAbierta;
  let mesas, cobro;
  try { [mesas, cobro] = await Promise.all([GET('/api/mesas'), GET(`/api/mesas/${id}/cobro`)]); }
  catch (e) { errorUI(e); return cerrarPanel(); }
  const orden = mesas.mesas.find(m => m.id === id);
  if (!orden) { toast('Esa cuenta ya no está abierta', 'info'); return cerrarPanel(); }
  pintarPanel(orden, cobro);
}
function pintarPanel(o, cobro) {
  const d = $('.drawer'); if (!d) return;
  d.innerHTML = `
    <div class="drawer-head">
      <div class="grow"><div class="title">${esc(o.mesa)} ${o.es_credito ? '<span class="badge gold">Crédito · ' + esc(o.responsable_credito) + '</span>' : ''}</div>
        <div class="muted" style="font-size:13px">${esc(o.cliente || 'Sin nombre')} · Mesero: ${esc(o.mesero || '—')} · #${o.id}</div></div>
      <div class="chips"><button class="chip ${panelEstado.tab === 'pedido' ? 'on' : ''}" data-tab="pedido">🍺 Pedido</button>
        <button class="chip gold ${panelEstado.tab === 'cobro' ? 'on' : ''}" data-tab="cobro">💵 Cobrar</button></div>
      <button class="btn ghost" id="d-x">✕</button></div>
    <div class="drawer-body"><div class="drawer-col left" id="d-left"></div><div class="drawer-col" id="d-right"></div></div>`;
  $('#d-x').onclick = cerrarPanel;
  $$('[data-tab]', d).forEach(b => b.onclick = () => { panelEstado.tab = b.dataset.tab; pintarPanel(o, cobro); });
  pintarOrden($('#d-left'), o, cobro);
  if (panelEstado.tab === 'pedido') pintarCatalogo($('#d-right'), o);
  else pintarCobro($('#d-right'), o, cobro);
}
function pintarOrden(box, o, cobro) {
  box.innerHTML = `<h4 style="margin:0 0 10px;color:var(--muted);font-size:13px;letter-spacing:.06em;text-transform:uppercase">Consumo</h4>
    <div class="order-lines">${o.items.length ? o.items.map(it => `
      <div class="oline"><span class="q">${fmtNum(it.quantity)}</span><span class="n">${esc(it.product_name)}<div class="faint" style="font-size:12px">${fmt$(it.unit_price)} c/u</div></span>
        <span class="p">${fmt$(it.quantity * it.unit_price)}</span><button class="btn ghost sm" data-quitar="${it.id}" title="Quitar">✕</button></div>`).join('')
      : '<div class="empty" style="padding:30px">Todavía no hay productos.<br><span class="faint">Tócalos en la lista para agregarlos.</span></div>'}</div>
    <div class="order-total"><span class="muted">Total${cobro.servicio_usd ? ` + ${cobro.pct_servicio}% servicio` : ''}</span>
      <div style="text-align:right"><div class="money">${fmt$(cobro.total_con_servicio)}</div><div class="faint num">${fmtBs(cobro.total_con_servicio * (cobro.tasa_cobro || 0))}</div></div></div>
    ${cobro.pagado_usd ? `<div class="row" style="justify-content:space-between;padding:4px"><span class="muted">Pagado</span><b class="num">${fmt$(cobro.pagado_usd)}</b></div>
      <div class="row" style="justify-content:space-between;padding:4px"><span class="muted">Falta</span><b class="money">${fmt$(cobro.falta_usd)}</b></div>` : ''}
    <div class="actions-grid">
      <button class="btn sm" data-a="precuenta">🧾 Pre-cuenta</button>
      <button class="btn sm" data-a="mover">↔ Mover</button>
      <button class="btn sm" data-a="unir">⧉ Unir</button>
      <button class="btn sm" data-a="dividir">✂ Dividir</button>
      <button class="btn sm" data-a="credito">${o.es_credito ? '↩ Quitar crédito' : '📒 A crédito'}</button>
      <button class="btn sm" data-a="factura">🧾 Factura</button>
      <button class="btn sm" data-a="editar">✎ Cliente/mesero</button>
      <button class="btn sm" data-a="promo">⭐ Promo</button>
      <button class="btn sm danger" data-a="cancelar">⊘ Cancelar</button>
    </div>`;
  $$('[data-quitar]', box).forEach(b => b.onclick = () => quitarItem(o, Number(b.dataset.quitar)));
  $$('[data-a]', box).forEach(b => b.onclick = () => accionCuenta(b.dataset.a, o, cobro));
}
function pintarCatalogo(box, o) {
  const cats = ['Todas', ...new Set(S.productos.map(p => p.category).filter(c => !/CRON[OÓ]METRO|PROMOCI|IMPUESTO/i.test(c || '')))];
  box.innerHTML = `<div class="search"><input class="input" id="p-buscar" placeholder="Buscar producto…" value="${esc(panelEstado.buscar)}"></div>
    <div class="qty-bar"><span class="muted" style="font-size:13px">Cantidad</span>${[1, 2, 3, 4, 6].map(n => `<button class="chip ${panelEstado.cant === n ? 'on' : ''}" data-cant="${n}">${n}</button>`).join('')}
      <button class="chip" data-cant="otra">…</button></div>
    <div class="cats">${cats.map(c => `<button class="chip ${panelEstado.cat === c ? 'on' : ''}" data-cat="${esc(c)}">${esc(c)}</button>`).join('')}</div>
    <div class="products" id="p-grid"></div>`;
  const grid = $('#p-grid', box);
  const pintar = () => {
    const f = panelEstado.buscar.toLowerCase();
    const lista = S.productos.filter(p => (panelEstado.cat === 'Todas' || p.category === panelEstado.cat) && (!f || p.name.toLowerCase().includes(f)))
      .filter(p => !/CRON[OÓ]METRO|PROMOCI|IMPUESTO/i.test(p.category || ''));   // el tiempo de billar y las promos tienen su propio flujo
    grid.innerHTML = lista.slice(0, 300).map(p => `<button class="pbtn ${p.stock != null && p.stock <= 0 ? 'low' : ''}" data-pid="${p.id}">
      <span class="pn">${esc(p.name)}</span><span><div class="pp">${fmt$(p.precio)}</div><div class="ps">stock ${fmtNum(p.stock)}</div></span></button>`).join('')
      || '<div class="muted">Sin resultados</div>';
    $$('[data-pid]', grid).forEach(b => b.onclick = () => agregarItem(o, Number(b.dataset.pid), b));
  };
  pintar();
  const inp = $('#p-buscar', box);
  inp.oninput = () => { panelEstado.buscar = inp.value; pintar(); };
  $$('[data-cat]', box).forEach(b => b.onclick = () => { panelEstado.cat = b.dataset.cat; $$('[data-cat]', box).forEach(x => x.classList.toggle('on', x === b)); pintar(); });
  $$('[data-cant]', box).forEach(b => b.onclick = async () => {
    let n = b.dataset.cant;
    if (n === 'otra') { const v = await modal({ titulo: 'Cantidad', campos: [{ name: 'n', label: 'Cantidad', type: 'number', step: '0.5', value: 1, required: true }] }); if (!v || !(v.n > 0)) return; n = v.n; }
    panelEstado.cant = Number(n);
    $$('[data-cant]', box).forEach(x => x.classList.toggle('on', Number(x.dataset.cant) === panelEstado.cant));
  });
}
async function agregarItem(o, pid, btn, admin_pin = '') {
  const cant = panelEstado.cant;
  try {
    btn && (btn.disabled = true);
    await POST(`/api/mesas/${o.id}/items`, { product_id: pid, quantity: cant, admin_pin });
    const p = S.productos.find(x => x.id === pid);
    toast(`${fmtNum(cant)} × ${p ? p.name : ''}`);
    panelEstado.cant = 1;
    await recargarPanel();
  } catch (e) {
    if (e.codigo === 'CUPO') {
      const d = e.detail;
      const pin = await pedirPinAdmin('Pasa el cupo semanal', `${d.mensaje}\n\nCupo ${fmt$(d.cupo)} · consumido ${fmt$(d.consumido)} · disponible ${fmt$(d.disponible)}`);
      if (pin) return agregarItem(o, pid, btn, pin);
    } else errorUI(e);
  } finally { btn && (btn.disabled = false); }
}
async function quitarItem(o, itemId) {
  const it = o.items.find(x => x.id === itemId);
  const ctl = await pedirControl(`Quitar ${it ? it.product_name : 'producto'}`, MOTIVOS_QUITAR, 'El stock se devuelve y queda registrado en la auditoría.');
  if (!ctl) return;
  try { await POST(`/api/mesas/${o.id}/items/${itemId}/quitar`, ctl); toast('Producto quitado'); await recargarPanel(); } catch (e) { errorUI(e); }
}

// ---------------------------------------------------------------- COBRO
function pintarCobro(box, o, cobro) {
  const metodos = S.metodos;
  if (!panelEstado.metodo || !metodos.some(x => x.code === panelEstado.metodo)) panelEstado.metodo = metodos[0] && metodos[0].code;
  const m = () => metodos.find(x => x.code === panelEstado.metodo) || metodos[0];
  const falta = cobro.falta_usd > 0.004, sobra = cobro.sobra_usd > 0.004;
  box.innerHTML = `<div class="pay">
    <div class="pay-top">
      <div class="pay-due ${falta ? '' : 'ok'}"><div class="lbl">${falta ? 'Falta por cobrar' : (sobra ? 'Pagó de más' : 'Cuenta saldada')}</div>
        <div class="big">${fmt$(falta ? cobro.falta_usd : cobro.sobra_usd)}</div>
        <div class="bs">${falta ? fmtBs(cobro.falta_bs) + ' · ' : ''}tasa ${fmtNum(cobro.tasa_cobro)}</div></div>
      <div class="pay-break">
        <span class="muted">Consumo</span><span class="r">${fmt$(cobro.total_usd)}</span>
        <span class="muted">Servicio<button class="link" id="c-serv" ${cobro.mesero ? '' : 'disabled title="Sin mesero no hay servicio"'}>${cobro.pct_servicio}% ✎</button></span><span class="r">${fmt$(cobro.servicio_usd)}</span>
        <span class="tot">Total</span><span class="r tot">${fmt$(cobro.total_con_servicio)}</span>
        <span class="muted">Pagado</span><span class="r">${fmt$(cobro.pagado_usd)}</span></div>
    </div>
    ${cobro.pagos.length ? `<div class="paylist">${cobro.pagos.map(p => `<div class="payline"><span>${ICONO_METODO[p.method] || '•'}</span>
      <span class="grow">${esc(p.etiqueta)} <span class="faint" style="font-size:11.5px">${hora(p.created_at)}</span></span>
      <b class="num">${p.moneda === 'USD' ? fmt$(p.amount) : fmtBs(p.amount)}</b><button class="btn ghost sm" data-anular="${p.id}" title="Anular pago">✕</button></div>`).join('')}</div>` : ''}
    ${falta ? `
      <div class="methods">${metodos.map(x => `<button class="method ${x.code === panelEstado.metodo ? 'on' : ''}" data-m="${x.code}"><span class="mi">${ICONO_METODO[x.code] || '•'}</span><span>${esc(x.etiqueta)}</span></button>`).join('')}</div>
      <div class="pay-entry" id="c-entry"><div class="amount"><span class="cur" id="c-cur"></span><input id="c-monto" inputmode="decimal" autocomplete="off"></div>
        <input class="input ref hidden" id="c-ref" placeholder="Referencia" autocomplete="off"></div>
      <div class="numpad">${['7', '8', '9', '⌫', '4', '5', '6', 'C', '1', '2', '3', '.'].map(k => `<button class="key ${/[⌫C]/.test(k) ? 'fn' : ''}" data-k="${k}">${k === 'C' ? 'Borrar' : k}</button>`).join('')}
        <button class="key" data-k="0">0</button><button class="key" data-k="00">00</button><button class="key fn wide" data-k="exacto">Monto exacto</button></div>
      <div class="pay-go"><button class="btn gold" id="c-pagar">Registrar pago</button></div>`
    : `<div class="pay-go">${o.items.length ? '<button class="btn primary" id="c-cerrar">✓ Cerrar cuenta</button>' : ''}</div>`}
  </div>`;
  const monto = $('#c-monto', box);
  let limpio = true;
  const ajustarMetodo = () => {
    const mm = m(); if (!mm || !monto) return;
    $('#c-cur', box).textContent = mm.moneda === 'USD' ? '$' : 'Bs';
    monto.value = cobro.sugeridos[mm.code] ?? '';
    limpio = true;
    $('#c-ref', box).classList.toggle('hidden', !mm.lleva_referencia);
    $('#c-entry', box).classList.toggle('con-ref', !!mm.lleva_referencia);
  };
  ajustarMetodo();
  monto?.addEventListener('input', () => { limpio = false; });
  $$('[data-m]', box).forEach(b => b.onclick = () => { panelEstado.metodo = b.dataset.m; $$('[data-m]', box).forEach(x => x.classList.toggle('on', x === b)); ajustarMetodo(); });
  $$('.numpad .key', box).forEach(k => k.onclick = () => {
    const v = k.dataset.k;
    if (v === 'exacto') return ajustarMetodo();
    if (v === 'C') { monto.value = ''; limpio = false; return; }
    if (limpio) { monto.value = ''; limpio = false; }
    if (v === '⌫') monto.value = monto.value.slice(0, -1);
    else if (v === '.' && monto.value.includes('.')) return;
    else monto.value += v;
  });
  $('#c-pagar', box)?.addEventListener('click', async () => {
    const mm = m(); const amount = Number(String(monto.value).replace(',', '.'));
    if (!(amount > 0)) return toast('Escribe el monto', 'warn');
    const ref = $('#c-ref', box).value.trim();
    if (mm.lleva_referencia && !ref) { $('#c-ref', box).focus(); return toast('Este método lleva referencia', 'warn'); }
    const btn = $('#c-pagar', box); btn.disabled = true;
    try {
      await POST(`/api/mesas/${o.id}/pagos`, { method: mm.code, amount, referencia: ref });
      toast(`${mm.etiqueta}: ${mm.moneda === 'USD' ? fmt$(amount) : fmtBs(amount)}`, 'ok', 'Pago registrado');
      await recargarPanel();
    } catch (e) { errorUI(e); btn.disabled = false; }
  });
  $('#c-serv', box)?.addEventListener('click', async () => {
    const v = await modal({ titulo: 'Servicio', campos: [{ name: 'pct', label: 'Porcentaje de servicio', type: 'chips', options: [[0, '0%'], [5, '5%'], [10, '10%']], value: cobro.pct_servicio }] });
    if (!v) return;
    try { await POST(`/api/mesas/${o.id}/servicio`, { pct: Number(v.pct) }); await recargarPanel(); } catch (e) { errorUI(e); }
  });
  $$('[data-anular]', box).forEach(b => b.onclick = async () => {
    const ctl = await pedirControl('Anular pago', MOTIVOS_PAGO, 'El pago se quita de la cuenta y queda en la auditoría.');
    if (!ctl) return;
    try { await POST(`/api/mesas/${o.id}/pagos/${b.dataset.anular}/anular`, ctl); toast('Pago anulado'); await recargarPanel(); } catch (e) { errorUI(e); }
  });
  $('#c-cerrar', box)?.addEventListener('click', () => cerrarCuenta(o, cobro));
}
async function cerrarCuenta(o, cobro, extra = {}) {
  try {
    await POST(`/api/mesas/${o.id}/cerrar`, extra);
    cobrado();
    const id = o.id;
    cerrarPanel();
    if (S.impresion && S.impresion.disponible && S.impresion.auto_al_cerrar) {   // Configuración: imprimir solo al cerrar
      const t = await GET(`/api/mesas/${id}/recibo`); await imprimirTicket(t.texto); return;
    }
    const puede = S.impresion && S.impresion.disponible;
    const r = await modal({ titulo: `Cuenta #${id} cobrada`, texto: '¿Imprimir el recibo?', ok: puede ? '🖨 Imprimir recibo' : 'Ver recibo', cancelar: 'Listo' });
    if (r) { const t = await GET(`/api/mesas/${id}/recibo`); ticketDirecto('Recibo', t.texto); }
  } catch (e) {
    if (e.codigo === 'SOBRANTE') {
      const d = e.detail;
      const meseros = S.usuarios.filter(u => u.role === 'MESERO').map(u => u.nombre);
      const v = await modal({
        titulo: `El cliente pagó ${fmt$(d.sobra_usd)} de más`, texto: '¿Qué es ese sobrante?',
        campos: [{ name: 'motivo', label: 'Motivo', type: 'chips', options: d.motivos.map(x => [x.code, x.etiqueta]) },
                 { name: 'mesero', label: 'Mesero que recibe la propina', type: 'select', options: [['', cobro.mesero ? `El de la cuenta (${cobro.mesero})` : '—'], ...meseros] }],
        validar: x => !x.motivo ? 'Elige el motivo' : null,
      });
      if (v) return cerrarCuenta(o, cobro, { sobrante_motivo: v.motivo, sobrante_mesero: v.mesero });
    } else errorUI(e);
  }
}

// ---------------------------------------------------------------- acciones de cuenta
async function accionCuenta(a, o, cobro) {
  try {
    if (a === 'precuenta') { const t = await GET(`/api/mesas/${o.id}/precuenta`); return ticketDirecto('Pre-cuenta', t.texto); }
    if (a === 'mover') {
      const cat = await GET('/api/catalogo-mesas');
      const libres = cat.mesas.filter(m => !cat.ocupadas.includes(m));
      const v = await modal({ titulo: `Mover ${o.mesa}`, texto: 'Si es un billar con cronómetro hacia una mesa normal, el tiempo se detiene y queda cobrado.',
        campos: [{ name: 'destino', label: 'Mesa destino', type: 'chips', options: libres }], validar: x => !x.destino ? 'Elige la mesa' : null,
        alAceptar: x => POST(`/api/mesas/${o.id}/mover`, { destino: x.destino }) });
      if (v) { toast(`Cuenta movida`); recargarPanel(); }
      return;
    }
    if (a === 'unir') {
      const r = await GET('/api/mesas');
      const otras = r.mesas.filter(m => m.id !== o.id);
      if (!otras.length) return aviso('Unir cuentas', 'No hay otras cuentas abiertas.');
      const box = h(`<div class="chips" style="flex-direction:column;align-items:stretch">${otras.map(m =>
        `<label class="payline" style="cursor:pointer"><input type="checkbox" value="${m.id}"> <span class="grow">${esc(m.mesa)} · ${esc(m.cliente || '')}</span><b class="money">${fmt$(m.total)}</b></label>`).join('')}</div>`);
      const v = await modal({ titulo: `Unir a ${o.mesa}`, texto: 'Las cuentas marcadas pasan a esta y quedan como UNIDAS.', html: box, ok: 'Unir',
        alAceptar: () => { const ids = $$('input:checked', box).map(x => Number(x.value)); if (!ids.length) throw new Error('Marca al menos una cuenta'); return POST(`/api/mesas/${o.id}/unir`, { order_ids: ids }); } });
      if (v) { toast('Cuentas unidas'); recargarPanel(); }
      return;
    }
    if (a === 'dividir') return dividirCuenta(o);
    if (a === 'credito') {
      if (o.es_credito) { await POST(`/api/mesas/${o.id}/credito`, { es_credito: false }); toast('La cuenta ya no es a crédito'); return recargarPanel(); }
      const resp = await GET('/api/responsables-credito').catch(() => []);
      const pedir = async pin => {
        const v = await modal({ titulo: 'Pasar a crédito', campos: [{ name: 'r', label: 'Responsable (trabajador o familiar)', list: resp, required: true }] });
        if (!v) return;
        try { await POST(`/api/mesas/${o.id}/credito`, { es_credito: true, responsable_credito: v.r, admin_pin: pin || '' }); toast('Cuenta a crédito'); recargarPanel(); }
        catch (e) {
          if (e.codigo === 'CUPO') { const p = await pedirPinAdmin('Pasa el cupo semanal', e.detail.mensaje); if (p) { await POST(`/api/mesas/${o.id}/credito`, { es_credito: true, responsable_credito: v.r, admin_pin: p }); toast('Cuenta a crédito'); recargarPanel(); } }
          else errorUI(e);
        }
      };
      return pedir('');
    }
    if (a === 'factura') return facturar(o);
    if (a === 'editar') {
      const meseros = S.usuarios.filter(u => u.role === 'MESERO').map(u => u.nombre);
      const v = await modal({ titulo: 'Cliente y mesero', campos: [
        { name: 'cliente', label: 'Cliente', value: o.cliente },
        ...(operaTodo() ? [{ name: 'mesero', label: 'Mesero', type: 'select', value: o.mesero, options: [['', '— Sin mesero —'], ...meseros] }] : [])] });
      if (!v) return;
      await PUT(`/api/mesas/${o.id}`, { cliente: v.cliente, mesero: v.mesero ?? o.mesero }).catch(errorUI);
      return recargarPanel();
    }
    if (a === 'promo') return elegirPromo({ order_id: o.id, mesa: o.mesa });
    if (a === 'cancelar') {
      const ctl = await pedirControl(`Cancelar la cuenta de ${o.mesa}`, MOTIVOS_CANCELAR, 'No cuenta como venta y el stock vuelve al inventario.');
      if (!ctl) return;
      await POST(`/api/mesas/${o.id}/cancelar`, ctl);
      toast('Cuenta cancelada'); cerrarPanel();
    }
  } catch (e) { errorUI(e); }
}
async function dividirCuenta(o) {
  const cat = await GET('/api/catalogo-mesas');
  const libres = cat.mesas.filter(m => !cat.ocupadas.includes(m));
  const box = h(`<div>
    <div class="field"><label>Mesa de la cuenta nueva</label><select class="input" id="dv-mesa">${[o.mesa, ...libres].map(m => `<option>${esc(m)}</option>`).join('')}</select></div>
    <div class="field"><label>Cliente de la cuenta nueva</label><input class="input" id="dv-cli" placeholder="Ej: Pedro"></div>
    <div class="field"><label>Cuánto pasa de cada producto</label></div>
    ${o.items.map(it => `<div class="payline"><span class="grow">${esc(it.product_name)} <span class="faint">(${fmtNum(it.quantity)})</span></span>
      <input class="input" type="number" min="0" max="${it.quantity}" step="1" value="0" data-it="${it.id}" style="width:90px"></div>`).join('')}</div>`);
  const v = await modal({ titulo: `Dividir ${o.mesa}`, texto: 'Lo que no pases se queda en esta cuenta.', html: box, ok: 'Dividir', ancho: true,
    alAceptar: () => {
      const items = $$('[data-it]', box).map(i => [Number(i.dataset.it), Number(i.value || 0)]).filter(x => x[1] > 0);
      if (!items.length) throw new Error('Indica al menos una cantidad');
      return POST(`/api/mesas/${o.id}/dividir`, { particiones: [{ mesa: $('#dv-mesa', box).value, cliente: $('#dv-cli', box).value, items }] });
    } });
  if (v) { toast('Cuenta dividida'); recargarPanel(); }
}
async function facturar(o) {
  const clientes = await GET('/api/clientes-fiscales').catch(() => []);
  const lista = Array.isArray(clientes) ? clientes : (clientes.clientes || []);
  const v = await modal({ titulo: 'Factura', texto: 'Una sola factura por cuenta. Si ya tiene, se muestra para reimprimir.',
    campos: [{ name: 'rif', label: 'RIF / Cédula', list: lista.map(c => c.rif), required: false },
             { name: 'nombre', label: 'Nombre o razón social', required: true },
             { name: 'domicilio', label: 'Domicilio fiscal' }, { name: 'telefono', label: 'Teléfono' },
             { name: 'agente_retencion', label: 'Agente de retención', type: 'checkbox' }, { name: 'exento_iva', label: 'Exento de IVA', type: 'checkbox' }],
    alMontar: body => {
      const rif = $('[name="rif"]', body);
      rif.addEventListener('change', () => { const c = lista.find(x => x.rif === rif.value); if (c) { for (const k of ['nombre', 'domicilio', 'telefono']) { const el = $(`[name="${k}"]`, body); if (el && c[k]) el.value = c[k]; } } });
    },
    alAceptar: x => POST(`/api/mesas/${o.id}/factura`, x) });
  if (v && v.texto) verTicket(`Factura ${v.numero || ''}`, v.texto);
}

// ---------------------------------------------------------------- BILLAR
let relojBillar = null;
RENDER.billar = async c => {
  const r = await GET('/api/billar');
  S.relojOffsetMs = new Date(r.servidor_ahora).getTime() - Date.now();
  const promos = (await GET('/api/promos').catch(() => [])).filter(p => p.minutos > 0 && p.vigente);
  c.innerHTML = `<div class="section-head"><h3>Mesas de pool</h3><div class="grow"></div><span class="muted">Tarifa <b class="money">${fmt$(r.mesas[0]?.tarifa_hora)}</b>/hora</span></div>
    <div class="pools" id="pools"></div>`;
  const box = $('#pools');
  r.mesas.forEach((m, i) => box.appendChild(tarjetaBillar(m, i, promos)));
  clearInterval(relojBillar);
  relojBillar = setInterval(() => {
    if (S.vista !== 'billar' || !document.getElementById('pools')) return clearInterval(relojBillar);
    r.mesas.forEach(m => tickBillar(m));
  }, 1000);
  r.mesas.forEach(m => tickBillar(m));
};
function segundosBillar(m) {
  let s = m.acumulado_seg || 0;
  if (m.inicio) s += Math.max(0, (Date.now() + S.relojOffsetMs - new Date(m.inicio).getTime()) / 1000);
  return s;
}
function tickBillar(m) {
  const card = document.querySelector(`.pool[data-mesa="${CSS.escape(m.mesa)}"]`); if (!card) return;
  const activo = ['En Juego', 'PAUSADO', 'TIEMPO AGOTADO'].includes(m.estado);
  const seg = activo ? segundosBillar(m) : 0;
  const ring = $('.ring-fg', card), time = $('.time', card), monto = $('.pmonto', card);
  const C = 2 * Math.PI * 72;
  let frac = 0, txt = '00:00:00', color = 'var(--felt)';
  if (activo && m.modo !== 'abierto') {
    const total = m.minutos * 60, rest = total - seg;
    frac = total ? Math.min(1, seg / total) : 0;
    txt = rest > 0 ? hhmmss(rest) : '+' + hhmmss(-rest);
    if (rest <= 0) { color = 'var(--red)'; card.classList.add('agotada'); }
    else if (rest < 300) color = 'var(--amber)';
  } else if (activo) {
    frac = (seg % 1800) / 1800; txt = hhmmss(seg);
    const min = Math.floor(seg / 60);
    const bloques = min <= 0 ? 1 : Math.floor((min - 1) / 30) + 1;   // igual que el escritorio: bloques de 30 min hacia arriba
    if (monto) monto.textContent = fmt$(bloques * m.tarifa_hora / 2);
  }
  if (m.estado === 'PAUSADO') color = 'var(--amber)';
  if (ring) { ring.style.strokeDashoffset = String(C * (1 - frac)); ring.style.stroke = color; }
  if (time) time.textContent = txt;
}
function tarjetaBillar(m, i, promos) {
  const activo = ['En Juego', 'PAUSADO', 'TIEMPO AGOTADO'].includes(m.estado);
  const cls = m.estado === 'En Juego' ? 'activa' : m.estado === 'PAUSADO' ? 'pausada' : m.estado === 'TIEMPO AGOTADO' ? 'agotada' : '';
  const badge = { 'En Juego': '<span class="badge felt"><span class="dot pulse"></span> En juego</span>', 'PAUSADO': '<span class="badge gold">❚❚ Pausado</span>',
    'TIEMPO AGOTADO': '<span class="badge red">⏰ Tiempo agotado</span>', 'COBRADO': '<span class="badge blue">Tiempo cobrado</span>' }[m.estado] || '<span class="badge">Libre</span>';
  const C = 2 * Math.PI * 72;
  const card = h(`<div class="pool ${cls}" data-mesa="${esc(m.mesa)}" style="animation-delay:${i * 50}ms">
    <div class="pname"><span>🎱 ${esc(m.mesa)}</span>${badge}</div>
    <div class="ring"><svg width="168" height="168" viewBox="0 0 168 168">
      <circle cx="84" cy="84" r="72" fill="none" stroke="var(--surface-3)" stroke-width="10"/>
      <circle class="ring-fg" cx="84" cy="84" r="72" fill="none" stroke="var(--felt)" stroke-width="10" stroke-linecap="round"
        stroke-dasharray="${C}" stroke-dashoffset="${C}" style="transition:stroke-dashoffset .9s linear, stroke .3s"/></svg>
      <div class="center"><div class="time">00:00:00</div><div class="mode">${activo ? (m.modo === 'abierto' ? 'Tiempo libre' : `Bloque ${m.minutos} min`) : 'Disponible'}</div></div></div>
    <div class="pcli">${esc(m.cliente || '')}${m.promo_minutos_cubiertos ? ` · <span class="badge gold">${m.promo_minutos_cubiertos} min promo</span>` : ''}</div>
    <div class="pmonto">${fmt$(m.monto_actual)}</div>
    <div class="pact"></div></div>`);
  const act = $('.pact', card);
  const btn = (txt, cls, fn) => { const b = h(`<button class="btn ${cls}">${txt}</button>`); b.onclick = async () => { b.disabled = true; try { await fn(); } catch (e) { errorUI(e); } finally { b.disabled = false; } }; act.appendChild(b); };
  if (!activo) {
    btn('▶ Iniciar', 'primary', () => iniciarBillar(m, promos));
    if (m.estado === 'COBRADO') btn('🧾 Ver cuenta', '', () => abrirCuentaDeMesa(m.mesa));
  } else {
    if (m.modo !== 'abierto') { btn('－30', 'sm', () => POST(`/api/billar/${encodeURIComponent(m.mesa)}/tiempo`, { minutos: -30 }).then(refrescar)); btn('＋30', 'sm', () => POST(`/api/billar/${encodeURIComponent(m.mesa)}/tiempo`, { minutos: 30 }).then(refrescar)); }
    if (m.estado === 'PAUSADO') btn('▶ Reanudar', 'primary sm', () => POST(`/api/billar/${encodeURIComponent(m.mesa)}/reanudar`).then(refrescar));
    else btn('❚❚ Pausar', 'sm', () => POST(`/api/billar/${encodeURIComponent(m.mesa)}/pausar`).then(refrescar));
    btn('■ Cobrar tiempo', 'gold sm', async () => {
      if (!await confirmar(`Cobrar el tiempo de ${m.mesa}`, 'Se detiene el cronómetro y el monto queda en la cuenta de la mesa.', 'Cobrar tiempo')) return;
      await POST(`/api/billar/${encodeURIComponent(m.mesa)}/cobrar`);
      toast(`Tiempo de ${m.mesa} cargado a la cuenta`); await refrescar(); abrirCuentaDeMesa(m.mesa);
    });
    btn('🧾', 'ghost sm', () => abrirCuentaDeMesa(m.mesa));
  }
  return card;
}
async function abrirCuentaDeMesa(mesa) {
  const r = await GET('/api/mesas');
  const o = r.mesas.find(x => (x.mesa || '').trim() === mesa);
  if (o) abrirPanel(o.id); else toast('Esa mesa no tiene cuenta abierta', 'info');
}
async function iniciarBillar(m, promos) {
  let minutos = 0;
  const durs = h(`<div class="field"><label>Modalidad</label><div class="chips">
    <button type="button" class="chip on" data-min="0">⏱ Tiempo libre</button>${m.duraciones.map(d => `<button type="button" class="chip" data-min="${d}">${d >= 60 ? (d / 60) + ' h' : d + ' min'}</button>`).join('')}</div>
    <span class="faint" style="font-size:12px">Libre: bloques de 30 min (${fmt$(m.tarifa_hora / 2)} c/u, mínimo uno). Bloque: prepago y alarma al terminar.</span></div>`);
  $$('[data-min]', durs).forEach(b => b.onclick = () => { $$('[data-min]', durs).forEach(x => x.classList.remove('on')); b.classList.add('on'); minutos = Number(b.dataset.min); });
  const v = await modal({ titulo: `Iniciar ${m.mesa}`, html: durs, campos: [{ name: 'cliente', label: 'Cliente', placeholder: 'Nombre (opcional)' }], ok: '▶ Iniciar',
    alAceptar: x => POST(`/api/billar/${encodeURIComponent(m.mesa)}/iniciar`, { cliente: x.cliente, minutos }) });
  if (v) { toast(`${m.mesa} en juego`); refrescar(); }
}

// ---------------------------------------------------------------- CUENTAS DEL DÍA
let cuentasTab = 'cuentas';
RENDER.cuentas = async c => {
  if (operaTodo()) {
    c.innerHTML = '';
    const bar = h(`<div class="chips" style="margin-bottom:16px"><button class="chip ${cuentasTab === 'cuentas' ? 'on' : ''}" data-ct="cuentas">🧾 Cuentas</button>
      <button class="chip ${cuentasTab === 'mov' ? 'on' : ''}" data-ct="mov">🕘 Registro de movimientos</button></div>`);
    $$('[data-ct]', bar).forEach(b => b.onclick = () => { cuentasTab = b.dataset.ct; refrescar(); });
    const box = h('<div></div>'); c.append(bar, box);
    if (cuentasTab === 'mov') return movimientos(box, c);
    box.dataset.fecha = c.dataset.fecha || '';
    return cuentasDelDia(box, c);
  }
  return cuentasDelDia(c, c);
};
async function movimientos(box, c) {
  const desde = c.dataset.movDesde || (S.dia && (S.dia.fecha || S.dia.fecha_negocio)) || '';
  const r = await GET('/api/movimientos' + (desde ? `?desde=${desde}` : ''));
  box.innerHTML = `<div class="section-head"><span class="muted">Desde</span><input type="date" class="input" id="mv-d" value="${esc(desde)}" style="width:auto">
    <div class="grow"></div><span class="faint">${r.length} movimiento(s)</span></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>Hora</th><th>Qué pasó</th><th>Cuenta</th><th>Cliente</th><th>Mesa</th><th>Detalle</th><th>Usuario</th></tr></thead><tbody>
    ${r.map(x => `<tr><td class="faint">${esc(x.creado_en)}</td><td><span class="badge">${esc(x.tipo_texto || x.tipo)}</span></td><td>${x.order_id ? '#' + x.order_id : ''}</td>
      <td>${esc(x.cliente || '')}</td><td>${esc(x.desde || '')}${x.hasta ? ' → ' + esc(x.hasta) : ''}</td><td class="faint">${esc(x.detalle || '')}</td><td>${esc(x.usuario || '')}</td></tr>`).join('')
      || '<tr><td colspan="7" class="muted" style="text-align:center;padding:28px">Sin movimientos</td></tr>'}</tbody></table></div>`;
  $('#mv-d', box).onchange = e => { c.dataset.movDesde = e.target.value; refrescar(); };
}
async function cuentasDelDia(c, raiz) {
  const fecha = raiz.dataset.fecha || '';
  const r = await GET('/api/cuentas' + (fecha ? `?fecha=${fecha}` : ''));
  const est = { ABIERTA: 'felt', PAGADA: 'blue', CANCELADA: 'red', UNIDA: '' };
  const pagadas = r.cuentas.filter(x => x.status === 'PAGADA');
  c.innerHTML = `<div class="kpis">
      <div class="kpi"><div class="lbl">Cuentas</div><div class="val">${r.cuentas.length}</div></div>
      <div class="kpi"><div class="lbl">Cobradas</div><div class="val">${pagadas.length}</div><div class="sub money">${fmt$(pagadas.reduce((a, x) => a + x.total, 0))}</div></div>
    </div>
    <div class="section-head"><h3>Cuentas del ${esc(r.fecha)}</h3><div class="grow"></div>
      <input type="date" class="input" id="cu-fecha" value="${esc(r.fecha)}" style="width:auto">
      <div class="chips" id="cu-f"><button class="chip on" data-f="">Todas</button><button class="chip" data-f="ABIERTA">Abiertas</button><button class="chip" data-f="PAGADA">Pagadas</button><button class="chip" data-f="CANCELADA">Canceladas</button></div></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>#</th><th>Mesa</th><th>Cliente</th><th>Mesero</th><th>Estado</th><th>Hora</th><th class="r">Total</th><th></th></tr></thead><tbody id="cu-body"></tbody></table></div>`;
  const pintar = f => {
    $('#cu-body').innerHTML = r.cuentas.filter(x => !f || x.status === f).map(x => `<tr>
      <td class="faint">${x.id}</td><td><b>${esc(x.mesa)}</b></td><td>${esc(x.cliente || '')}</td><td>${esc(x.mesero || '')}</td>
      <td><span class="badge ${est[x.status] || ''}">${esc(x.status)}</span>${x.es_credito ? ' <span class="badge gold">Crédito</span>' : ''}</td>
      <td class="faint">${hora(x.created_at)}</td><td class="r money">${fmt$(x.total)}</td>
      <td class="r">${x.status === 'ABIERTA' ? `<button class="btn sm" data-ver="${x.id}">Abrir</button>` : ''}
        ${x.status === 'PAGADA' ? `<button class="btn sm ghost" data-rec="${x.id}">🧾</button><button class="btn sm" data-reab="${x.id}">↺ Reabrir</button>` : ''}</td></tr>`).join('')
      || '<tr><td colspan="8" class="muted" style="text-align:center;padding:30px">Sin cuentas</td></tr>';
    $$('[data-ver]').forEach(b => b.onclick = () => abrirPanel(Number(b.dataset.ver)));
    $$('[data-rec]').forEach(b => b.onclick = async () => { try { const t = await GET(`/api/mesas/${b.dataset.rec}/recibo`); verTicket(`Recibo #${b.dataset.rec}`, t.texto); } catch (e) { errorUI(e); } });
    $$('[data-reab]').forEach(b => b.onclick = () => reabrir(Number(b.dataset.reab)));
  };
  pintar('');
  $$('#cu-f .chip').forEach(b => b.onclick = () => { $$('#cu-f .chip').forEach(x => x.classList.toggle('on', x === b)); pintar(b.dataset.f); });
  $('#cu-fecha').onchange = e => { raiz.dataset.fecha = e.target.value; refrescar(); };
}
async function reabrir(id) {
  try {
    const p = await GET(`/api/cuentas/${id}/reabrir`);
    const txt = `Se anulan ${p.pagos.length} pago(s): ${p.pagos.map(x => `${x.etiqueta} ${fmtNum(x.amount)}`).join(', ') || '—'}.` + (p.dia_cerrado ? '\n⚠ El día de esa cuenta ya está cerrado: se volverá a abrir.' : '');
    const ctl = await pedirControl(`Reabrir la cuenta #${id}`, MOTIVOS_REABRIR, txt);
    if (!ctl) return;
    await POST(`/api/cuentas/${id}/reabrir`, ctl);
    toast('Cuenta reabierta'); abrirPanel(id);
  } catch (e) { errorUI(e); }
}

// ---------------------------------------------------------------- POR COBRAR
RENDER.porcobrar = async c => {
  const [r, cupos] = await Promise.all([GET('/api/cuentas-por-cobrar'), GET('/api/cupos').catch(() => [])]);
  const total = r.clientes.reduce((a, x) => a + x.saldo_usd, 0);
  c.innerHTML = `<div class="kpis">
      <div class="kpi"><div class="lbl">Por cobrar</div><div class="val money">${fmt$(total)}</div><div class="sub">${fmtBs(total * (r.tasa_bcv || 0))} a tasa de hoy</div></div>
      <div class="kpi"><div class="lbl">Clientes</div><div class="val">${r.clientes.length}</div></div>
    </div>
    ${cupos.length ? `<div class="panel" style="margin-bottom:14px"><h4>Cupo semanal de crédito</h4>${cupos.map(q => {
      const pct = q.cupo ? Math.min(100, (q.consumido / q.cupo) * 100) : 0;
      return `<div style="margin-bottom:10px"><div class="row"><b class="grow">${esc(q.nombre)}</b><span class="num">${fmt$(q.consumido)} / ${fmt$(q.cupo)}</span></div>
        <div class="bar"><span style="width:${pct}%;${pct >= 100 ? 'background:var(--red)' : ''}"></span></div></div>`; }).join('')}</div>` : ''}
    <div id="pc-list"></div>`;
  const box = $('#pc-list');
  if (!r.clientes.length) { box.innerHTML = '<div class="empty"><div class="big">✨</div>No hay cuentas por cobrar</div>'; return; }
  for (const cl of r.clientes) {
    const p = h(`<div class="panel"><div class="row" style="margin-bottom:10px"><div class="grow"><b style="font-size:16px">${esc(cl.cliente)}</b>
      <div class="faint" style="font-size:12.5px">Responsable: ${esc(cl.responsables.join(', '))} · ${cl.n_pendientes} cuenta(s)</div></div>
      <div style="text-align:right"><div class="money" style="font-size:20px">${fmt$(cl.saldo_usd)}</div><div class="faint num">${fmtBs(cl.saldo_bs_bcv)}</div></div>
      ${esAdmin() ? `<button class="btn sm" data-pdf="${esc(cl.cliente)}" title="Estado de cuenta en PDF">⬇ PDF</button>` : ''}</div>
      <div class="table-wrap"><table class="t"><thead><tr><th>Fecha</th><th>Mesa</th><th>Estado</th><th class="r">Total</th><th class="r">Pagado</th><th class="r">Saldo</th><th></th></tr></thead><tbody>
      ${cl.cuentas.map(x => `<tr><td>${esc(x.fecha)}</td><td>${esc(x.mesa)}</td><td><span class="badge ${x.estado === 'PENDIENTE' ? 'gold' : 'felt'}">${esc(x.estado)}</span></td>
        <td class="r">${fmt$(x.total_usd)}</td><td class="r">${fmt$(x.pagado_usd)}</td><td class="r money">${fmt$(x.saldo_usd)}</td>
        <td class="r">${x.saldo_usd > 0.004 ? `<button class="btn gold sm" data-cob="${x.id}">Cobrar</button>` : ''}</td></tr>`).join('')}</tbody></table></div></div>`);
    $$('[data-cob]', p).forEach(b => b.onclick = () => { panelEstado.tab = 'cobro'; abrirPanelCredito(Number(b.dataset.cob)); });
    $$('[data-pdf]', p).forEach(b => b.onclick = () => descargar(`/api/reportes/estado-cuenta/pdf?cliente=${encodeURIComponent(b.dataset.pdf)}`, `estado_cuenta_${b.dataset.pdf}.pdf`));
    box.appendChild(p);
  }
};
async function abrirPanelCredito(id) {
  // las cuentas a crédito de días anteriores no salen en /api/mesas (que es solo el día de hoy): se cobran en una ventana
  const cobro = await GET(`/api/mesas/${id}/cobro`);
  const o = { id, mesa: 'Crédito', cliente: cobro.responsable_credito, mesero: cobro.mesero, es_credito: true, responsable_credito: cobro.responsable_credito, items: [{}] };
  const box = h('<div></div>');
  const recargarOriginal = window.recargarPanel, cerrarOriginal = window.cerrarPanel;
  let cerrarVentana = () => { };
  const restaurar = () => { window.recargarPanel = recargarOriginal; window.cerrarPanel = cerrarOriginal; };
  cuentaAbierta = null;
  window.recargarPanel = async () => { try { pintarCobro(box, o, await GET(`/api/mesas/${id}/cobro`)); } catch (e) { errorUI(e); } };
  window.cerrarPanel = () => { cerrarVentana(); };   // al cerrar la cuenta (cerrarCuenta) se cierra esta ventana
  pintarCobro(box, o, cobro);
  await modal({ titulo: `Cobrar cuenta a crédito #${id} · ${cobro.responsable_credito}`, html: box, ok: false, cancelar: 'Cerrar', ancho: true,
    alMontar: (body, ctx) => { cerrarVentana = () => ctx.cerrar(null); } });
  restaurar();
  refrescar();
}

// ---------------------------------------------------------------- PROMOCIONES
RENDER.promos = async c => {
  const promos = await GET('/api/promos');
  c.innerHTML = `<div class="section-head"><h3>Promociones vigentes hoy</h3><div class="grow"></div>${esAdmin() ? '<button class="btn" id="pr-admin">⚙ Administrar</button>' : ''}</div>
    <div class="tables" id="pr-grid"></div>`;
  $('#pr-admin')?.addEventListener('click', () => typeof adminPromos === 'function' && adminPromos());
  const g = $('#pr-grid');
  if (!promos.length) g.innerHTML = '<div class="empty" style="grid-column:1/-1"><div class="big">⭐</div>No hay promociones vigentes hoy</div>';
  promos.forEach((p, i) => {
    const card = h(`<div class="tcard" style="animation-delay:${i * 30}ms"><div class="row"><div class="tname grow">${esc(p.nombre)}</div>${p.minutos ? `<span class="badge blue">🎱 ${p.minutos} min</span>` : ''}</div>
      <div class="tclient" style="white-space:normal;min-height:34px">${esc(p.descripcion || p.resumen)}</div><div class="ttotal">${fmt$(p.precio_usd)}</div>
      <div class="tmeta"><span>${esc(p.resumen).slice(0, 60)}</span></div></div>`);
    card.onclick = () => elegirPromo({ promo: p });
    g.appendChild(card);
  });
};
async function elegirPromo({ order_id = null, mesa = '', promo = null }) {
  let p = promo;
  if (!p) {
    const promos = await GET('/api/promos');
    if (!promos.length) return aviso('Promociones', 'No hay promociones vigentes hoy.');
    const v = await modal({ titulo: 'Elegir promoción', campos: [{ name: 'id', label: 'Promoción', type: 'chips', options: promos.map(x => [x.id, `${x.nombre} · ${fmt$(x.precio_usd)}`]) }], validar: x => !x.id ? 'Elige una' : null });
    if (!v) return;
    p = promos.find(x => String(x.id) === String(v.id));
  }
  const elecciones = {};
  const box = h('<div></div>');
  for (const g of p.grupos.filter(g => g.elegir)) {
    box.appendChild(campo({ name: 'g' + g.id, label: g.etiqueta, type: 'chips', options: g.opciones.map(o => [o.id, `${fmtNum(o.cantidad)}× ${o.nombre}`]),
      onChange: val => { elecciones[g.id] = Number(val); } }));
  }
  let destino = mesa, destinoOrden = order_id;
  if (!order_id) {
    const [r, cat] = await Promise.all([GET('/api/mesas'), GET('/api/catalogo-mesas')]);
    const opciones = p.minutos ? cat.billares : [...r.mesas.map(m => m.mesa), ...cat.mesas.filter(x => !cat.ocupadas.includes(x))];
    box.appendChild(campo({ name: 'dest', label: p.minutos ? 'Billar' : 'Mesa (abierta o libre)', type: 'chips', options: [...new Set(opciones)], onChange: v => {
      destino = v; const o = r.mesas.find(m => m.mesa === v); destinoOrden = o ? o.id : null; } }));
  }
  const v = await modal({ titulo: p.nombre, texto: `${p.resumen}\nPrecio: ${fmt$(p.precio_usd)}`, html: box, ok: 'Aplicar promo',
    validar: () => p.grupos.some(g => g.elegir && !elecciones[g.id]) ? 'Elige una opción en cada grupo' : (!destino && !destinoOrden ? 'Elige la mesa' : null),
    alAceptar: () => POST(`/api/promos/${p.id}/aplicar`, { order_id: p.minutos ? null : destinoOrden, mesa: destino || '', elecciones }) });
  if (v) { toast(`${p.nombre} aplicada`); cuentaAbierta ? recargarPanel() : refrescar(); }
}
