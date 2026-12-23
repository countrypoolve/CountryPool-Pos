/* CountryPoolPOS Web — gestión y administración: inventario, propinas, cierre, gastos, reportes, productos,
   nómina, usuarios, auditoría y configuración. */
'use strict';

const hoyISO = () => (S.dia && (S.dia.fecha || S.dia.fecha_negocio)) || new Date().toISOString().slice(0, 10);
const primeroDeMes = () => hoyISO().slice(0, 8) + '01';

/** Repite la llamada pidiendo el PIN de un admin si el servidor lo exige (inventario, cupo). */
async function conPin(fn, titulo = 'Autorización') {
  try { return await fn(''); }
  catch (e) {
    if (e.codigo !== 'PIN_ADMIN') throw e;
    const v = await modal({ titulo, texto: e.message, campos: [{ name: 'pin', label: 'PIN de un administrador', type: 'password', required: true }], ok: 'Autorizar' });
    if (!v) return null;
    return fn(v.pin);
  }
}
function tabs(c, lista, activa, alCambiar) {
  const bar = h(`<div class="chips" style="margin-bottom:16px">${lista.map(([id, t]) => `<button class="chip ${id === activa ? 'on' : ''}" data-t="${id}">${t}</button>`).join('')}</div>`);
  $$('[data-t]', bar).forEach(b => b.onclick = () => alCambiar(b.dataset.t));
  c.appendChild(bar);
}
function tabla(cols, filas, vacio = 'Sin datos') {
  return `<div class="table-wrap"><table class="t"><thead><tr>${cols.map(c => `<th class="${c.r ? 'r' : ''}">${esc(c.t)}</th>`).join('')}</tr></thead>
    <tbody>${filas.length ? filas.map(f => `<tr>${cols.map(c => `<td class="${c.r ? 'r' : ''} ${c.cls || ''}">${c.f(f)}</td>`).join('')}</tr>`).join('')
      : `<tr><td colspan="${cols.length}" class="muted" style="text-align:center;padding:28px">${esc(vacio)}</td></tr>`}</tbody></table></div>`;
}
function selectorProductos(label = 'Productos') {
  // filas producto + cantidad, con buscador: devuelve {el, leer()}
  const el = h(`<div><div class="field"><label>${esc(label)}</label><input class="input" placeholder="Buscar producto…" data-b></div><div data-lista style="max-height:300px;overflow:auto"></div></div>`);
  const cant = {};
  const pintar = f => {
    f = (f || '').toLowerCase();
    $('[data-lista]', el).innerHTML = S.productos.filter(p => !f || p.name.toLowerCase().includes(f)).slice(0, 60).map(p =>
      `<div class="payline"><span class="grow">${esc(p.name)} <span class="faint">${esc(p.category)}</span></span>
        <input class="input" type="number" min="0" step="1" data-p="${p.id}" value="${cant[p.id] || ''}" style="width:90px"></div>`).join('');
    $$('[data-p]', el).forEach(i => i.oninput = () => { cant[i.dataset.p] = Number(i.value || 0); });
  };
  $('[data-b]', el).oninput = e => pintar(e.target.value);
  pintar('');
  return { el, leer: () => Object.entries(cant).filter(([, c]) => c > 0).map(([p, c]) => [Number(p), c]) };
}

// ---------------------------------------------------------------- INVENTARIO
let invTab = 'stock';
RENDER.inventario = async c => {
  c.innerHTML = '';
  tabs(c, [['stock', '📦 Existencias'], ['historial', '🕘 Historial'], ['reponer', '🛒 Qué reponer'], ['conteos', '📋 Conteos']], invTab, t => { invTab = t; refrescar(); });
  const box = h('<div></div>'); c.appendChild(box);
  if (invTab === 'stock') {
    const r = await GET('/api/inventario');
    const bajos = r.filas.filter(f => f.estado !== 'OK');
    box.innerHTML = `<div class="kpis"><div class="kpi"><div class="lbl">Productos</div><div class="val">${r.filas.length}</div></div>
      <div class="kpi"><div class="lbl">Bajo mínimo</div><div class="val" style="color:${bajos.length ? 'var(--red)' : 'inherit'}">${bajos.length}</div></div></div>
      <div class="section-head"><div class="search" style="margin:0;min-width:240px"><input class="input" id="i-b" placeholder="Buscar"></div><div class="grow"></div>
        <button class="btn" data-a="despacho">⇢ Despacho a barra</button><button class="btn" data-a="compra">＋ Compra</button>
        <button class="btn" data-a="ajuste">± Ajuste</button><button class="btn" data-a="excel">⬆ Conteo desde Excel</button><button class="btn primary" data-a="conteo">✓ Conteo físico</button></div><div id="i-t"></div>`;
    const pintar = f => { f = (f || '').toLowerCase(); $('#i-t', box).innerHTML = tabla([
      { t: 'Producto', f: x => `<b>${esc(x.nombre)}</b><div class="faint" style="font-size:12px">${esc(x.categoria)}</div>` },
      { t: 'Barra', r: 1, f: x => fmtNum(x.barra) }, { t: 'Almacén', r: 1, f: x => fmtNum(x.almacen) },
      { t: 'Mín. barra / alm.', r: 1, f: x => `<span class="faint">${fmtNum(x.min_barra)} / ${fmtNum(x.min_almacen)}</span>` },
      { t: 'Estado', f: x => `<span class="badge ${x.estado === 'OK' ? 'felt' : 'red'}">${esc(x.estado)}</span>` },
      { t: '', r: 1, f: x => esAdmin() ? `<button class="btn ghost sm" data-min="${x.id}">Mínimos</button>` : '' },
    ], r.filas.filter(x => !f || x.nombre.toLowerCase().includes(f)));
      $$('[data-min]', box).forEach(b => b.onclick = async () => {
        const x = r.filas.find(y => y.id === Number(b.dataset.min));
        const v = await modal({ titulo: `Mínimos · ${x.nombre}`, campos: [{ name: 'b', label: 'Mínimo en barra', type: 'number', value: x.min_barra }, { name: 'a', label: 'Mínimo en almacén', type: 'number', value: x.min_almacen }],
          alAceptar: v => PUT(`/api/inventario/${x.id}/minimos`, { min_barra: v.b || 0, min_almacen: v.a || 0 }) });
        if (v) refrescar();
      });
    };
    pintar('');
    $('#i-b', box).oninput = e => pintar(e.target.value);
    $$('[data-a]', box).forEach(b => b.onclick = () => accionInventario(b.dataset.a, r.filas));
  } else if (invTab === 'historial') {
    const r = await GET('/api/inventario/historial');
    box.innerHTML = tabla([
      { t: 'Fecha', f: x => `<span class="faint">${esc(x.created_at)}</span>` }, { t: 'Producto', f: x => esc(x.producto) },
      { t: 'Lugar', f: x => esc(x.location) }, { t: 'Motivo', f: x => `${esc(x.reason)}${x.nota ? `<div class="faint" style="font-size:12px">${esc(x.nota)}</div>` : ''}` },
      { t: 'Cantidad', r: 1, f: x => `<b style="color:${x.delta < 0 ? 'var(--red)' : 'var(--felt)'}">${x.delta > 0 ? '+' : ''}${fmtNum(x.delta)}</b>` },
      { t: 'Usuario', f: x => esc(x.usuario || '') },
      { t: '', r: 1, f: x => x.revertido_por ? '<span class="badge">Deshecho</span>' : (!x.order_id && !x.revierte_a ? `<button class="btn ghost sm" data-undo="${x.id}">↶</button>` : '') },
    ], r.slice(0, 300));
    $$('[data-undo]', box).forEach(b => b.onclick = async () => {
      if (!await confirmar('Deshacer movimiento', 'Se registra el movimiento contrario.', 'Deshacer')) return;
      try { await conPin(pin => POST(`/api/inventario/movimientos/${b.dataset.undo}/deshacer`, { admin_pin: pin })); toast('Movimiento deshecho'); refrescar(); } catch (e) { errorUI(e); }
    });
  } else if (invTab === 'reponer') {
    const r = await GET('/api/inventario/reportes');
    box.innerHTML = `<p class="muted">Ventas del ${esc(r.desde)} al ${esc(r.hasta)} (${r.dias} días). Sugerido para cubrir ${r.dias_objetivo} días.</p>
      <div class="row" style="margin-bottom:12px"><button class="btn" id="i-x">⬇ Excel del inventario general</button></div>` + tabla([
      { t: 'Producto', f: x => `<b>${esc(x.nombre)}</b>` }, { t: 'Vendido', r: 1, f: x => fmtNum(x.vendido) }, { t: 'Prom/día', r: 1, f: x => fmtNum(x.prom_dia) },
      { t: 'Existencia', r: 1, f: x => fmtNum(x.total) }, { t: 'Cobertura', r: 1, f: x => x.cobertura_dias == null ? '—' : fmtNum(x.cobertura_dias) + ' d' },
      { t: 'Sugerido', r: 1, f: x => x.sugerido ? `<b class="money">${fmtNum(x.sugerido)}</b>` : '<span class="faint">0</span>' },
    ], r.filas.filter(x => x.sugerido > 0 || x.estado !== 'OK'), 'Nada que reponer');
    $('#i-x', box).onclick = () => descargar('/api/reportes/inventario-general/excel', 'inventario_general.xlsx');
  } else {
    const r = await GET('/api/inventario/conteos');
    box.innerHTML = `<p class="muted" style="margin-top:0">Cada conteo físico guarda lo esperado, lo contado y lo vendido, para ver qué faltó o sobró.</p>` + tabla([
      { t: 'Fecha', f: x => esc(x.fecha) }, { t: 'Contó', f: x => esc(x.usuario) }, { t: 'Productos', r: 1, f: x => fmtNum(x.n) },
      { t: '', r: 1, f: x => `<button class="btn sm" data-inf="${esc(x.fecha)}|${esc(x.usuario)}">Ver informe</button>` }], r, 'Todavía no hay conteos registrados');
    $$('[data-inf]', box).forEach(b => b.onclick = () => { const [f, u] = b.dataset.inf.split('|'); informeConteo(f, u); });
  }
};
async function informeConteo(fecha, usuario) {
  try {
    const r = await GET(`/api/inventario/conteos/informe?fecha=${encodeURIComponent(fecha)}&usuario=${encodeURIComponent(usuario)}`);
    const t = r.totales;
    const html = h(`<div><div class="kpis">
        <div class="kpi"><div class="lbl">Iguales</div><div class="val">${t.iguales}</div><div class="sub">de ${t.n}</div></div>
        <div class="kpi"><div class="lbl">Faltan</div><div class="val" style="color:var(--red)">${t.faltan}</div><div class="sub">${fmt$(t.valor_faltante)}</div></div>
        <div class="kpi"><div class="lbl">Sobran</div><div class="val" style="color:var(--felt)">${t.sobran}</div><div class="sub">${fmt$(t.valor_sobrante)}</div></div>
        <div class="kpi"><div class="lbl">Neto</div><div class="val money">${fmt$(t.valor_neto)}</div></div></div>
      ${tabla([{ t: 'Producto', f: x => `<b>${esc(x.producto)}</b><div class="faint" style="font-size:12px">${esc(x.ubicacion)}</div>` },
        { t: 'Inicial', r: 1, f: x => fmtNum(x.inicial) }, { t: 'Entradas', r: 1, f: x => fmtNum(x.entradas) }, { t: 'Vendido', r: 1, f: x => fmtNum(x.vendido) },
        { t: 'Mermas', r: 1, f: x => fmtNum(x.mermas) }, { t: 'Esperado', r: 1, f: x => fmtNum(x.esperado) }, { t: 'Contado', r: 1, f: x => `<b>${fmtNum(x.contado)}</b>` },
        { t: 'Dif.', r: 1, f: x => `<b style="color:${x.diferencia < 0 ? 'var(--red)' : x.diferencia > 0 ? 'var(--felt)' : 'inherit'}">${x.diferencia > 0 ? '+' : ''}${fmtNum(x.diferencia)}</b>` },
        { t: 'Valor', r: 1, f: x => fmt$(x.valor) }], r.filas)}</div>`);
    modal({ titulo: `Conteo del ${fecha} · ${usuario}`, html, ok: false, cancelar: 'Cerrar', ancho: true });
  } catch (e) { errorUI(e); }
}
async function conteoDesdeExcel() {
  const input = h('<input type="file" accept=".xlsx,.xlsm">');
  input.onchange = async () => {
    const archivo = input.files[0]; if (!archivo) return;
    const fd = () => { const f = new FormData(); f.append('archivo', archivo); return f; };
    try {
      const v = await api('/api/inventario/conteo/plantilla', { method: 'POST', body: fd() });
      const html = h(`<div><p class="muted">Contado por <b>${esc(v.contado_por || '—')}</b> el ${esc(v.fecha || '')}. ${v.iguales} producto(s) iguales al sistema.</p>
        ${(v.errores || []).length ? `<p style="color:var(--red)">${v.errores.map(esc).join('<br>')}</p>` : ''}
        ${(v.no_encontrados || []).length ? `<p class="faint">No encontrados: ${v.no_encontrados.map(esc).join(', ')}</p>` : ''}
        ${tabla([{ t: 'Producto', f: x => esc(x.producto) }, { t: 'Lugar', f: x => esc(x.ubicacion) }, { t: 'Sistema', r: 1, f: x => fmtNum(x.sistema) },
          { t: 'Contado', r: 1, f: x => `<b>${fmtNum(x.contado)}</b>` }, { t: 'Diferencia', r: 1, f: x => `<b style="color:${x.diferencia < 0 ? 'var(--red)' : 'var(--felt)'}">${x.diferencia > 0 ? '+' : ''}${fmtNum(x.diferencia)}</b>` }],
          v.cambios, 'Todo coincide con el sistema')}</div>`);
      const ok = await modal({ titulo: 'Conteo desde la plantilla', html, ancho: true, ok: 'Aplicar conteo',
        alAceptar: () => conPin(pin => api(`/api/inventario/conteo/plantilla?aplicar=true&admin_pin=${encodeURIComponent(pin)}`, { method: 'POST', body: fd() })) });
      if (ok) { toast('Conteo aplicado'); refrescar(); }
    } catch (e) { errorUI(e); }
  };
  input.click();
}
async function accionInventario(a, filas) {
  if (a === 'excel') return conteoDesdeExcel();
  try {
    if (a === 'despacho' || a === 'compra') {
      const sel = selectorProductos(a === 'despacho' ? 'Cuánto pasa del almacén a la barra' : 'Cuánto entra al almacén');
      const nota = h('<div class="field"><label>Nota</label><input class="input" data-n placeholder="Opcional (factura, proveedor…)"></div>');
      const box = h('<div></div>'); box.append(sel.el, nota);
      const v = await modal({ titulo: a === 'despacho' ? 'Despacho a barra' : 'Registrar compra', html: box, ancho: true, ok: 'Guardar',
        alAceptar: () => { const items = sel.leer(); if (!items.length) throw new Error('Indica al menos una cantidad');
          return conPin(pin => POST(`/api/inventario/${a}`, { items, nota: $('[data-n]', nota).value, admin_pin: pin })); } });
      if (v) { toast('Inventario actualizado'); refrescar(); }
    }
    if (a === 'ajuste') {
      let ubic = 'BARRA';
      const MB = ['MERMA', 'ROTURA', 'CONSUMO INTERNO', 'CORTESÍA', 'VENCIMIENTO', 'AJUSTE MANUAL'];
      const MA = ['MERMA', 'ROTURA', 'VENCIMIENTO', 'DEVOLUCIÓN A PROVEEDOR', 'CONSUMO INTERNO', 'AJUSTE MANUAL'];
      const v = await modal({ titulo: 'Ajuste de inventario', campos: [
        { name: 'pid', label: 'Producto', type: 'select', options: filas.map(f => [f.id, `${f.nombre} (barra ${fmtNum(f.barra)} · alm ${fmtNum(f.almacen)})`]) },
        { name: 'ubic', label: 'Dónde', type: 'chips', options: [['BARRA', 'Barra'], ['ALMACEN', 'Almacén']], value: 'BARRA', onChange: x => { ubic = x; } },
        { name: 'motivo', label: 'Motivo', type: 'select', options: [...new Set([...MB, ...MA])] },
        { name: 'cant', label: 'Cantidad', type: 'number', required: true },
        { name: 'entra', label: 'Suma (solo AJUSTE MANUAL; si no, resta)', type: 'checkbox' },
        { name: 'nota', label: 'Nota (obligatoria en AJUSTE MANUAL)' }],
        validar: x => (ubic === 'BARRA' ? MB : MA).includes(x.motivo) ? null : 'Ese motivo no aplica en ese lugar',
        alAceptar: x => conPin(pin => POST('/api/inventario/ajuste', { product_id: Number(x.pid), ubicacion: ubic, cantidad: x.cant, motivo: x.motivo, entra: x.entra, nota: x.nota, admin_pin: pin })) });
      if (v) { toast('Ajuste registrado'); refrescar(); }
    }
    if (a === 'conteo') {
      const el = h(`<div><p class="muted">Escribe solo lo que contaste. Lo vacío no se toca.</p><input class="input" placeholder="Buscar" data-b style="margin-bottom:8px">
        <div data-l style="max-height:380px;overflow:auto"></div></div>`);
      const vals = {};
      const pintar = f => { f = (f || '').toLowerCase();
        $('[data-l]', el).innerHTML = filas.filter(x => !f || x.nombre.toLowerCase().includes(f)).map(x => `<div class="payline"><span class="grow">${esc(x.nombre)}<div class="faint" style="font-size:11.5px">sistema: ${fmtNum(x.barra)} / ${fmtNum(x.almacen)}</div></span>
          <input class="input" type="number" placeholder="barra" data-cb="${x.id}" value="${vals[x.id]?.[0] ?? ''}" style="width:80px"><input class="input" type="number" placeholder="almacén" data-ca="${x.id}" value="${vals[x.id]?.[1] ?? ''}" style="width:80px"></div>`).join('');
        $$('[data-cb],[data-ca]', el).forEach(i => i.oninput = () => { const id = i.dataset.cb || i.dataset.ca; vals[id] = vals[id] || [null, null]; vals[id][i.dataset.cb ? 0 : 1] = i.value === '' ? null : Number(i.value); });
      };
      $('[data-b]', el).oninput = e => pintar(e.target.value); pintar('');
      const v = await modal({ titulo: 'Conteo físico', html: el, ancho: true, ok: 'Aplicar conteo',
        alAceptar: () => { const conteos = Object.entries(vals).filter(([, x]) => x[0] != null || x[1] != null).map(([id, x]) => [Number(id), x[0], x[1]]);
          if (!conteos.length) throw new Error('No escribiste ningún conteo');
          return conPin(pin => POST('/api/inventario/conteo', { conteos, admin_pin: pin })); } });
      if (v) { toast('Conteo aplicado'); refrescar(); }
    }
  } catch (e) { errorUI(e); }
}

// ---------------------------------------------------------------- PROPINAS
RENDER.propinas = async c => {
  const r = await GET('/api/propinas');
  const pend = Object.entries(r.pendiente_por_mesero);
  const s = r.servicio;
  c.innerHTML = `<div class="kpis">
      <div class="kpi"><div class="lbl">Fondo de servicio 10%</div><div class="val money">${fmt$(s.equiv_usd)}</div><div class="sub">${fmt$(s.usd)} + ${fmtBs(s.bs)} · ${s.n} cobro(s)</div>
        ${r.puede_pagar && s.n ? '<button class="btn gold sm" id="p-serv" style="margin-top:8px">Pagar fondo</button>' : ''}</div>
      ${pend.map(([m, x]) => `<div class="kpi"><div class="lbl">Propinas · ${esc(m)}</div><div class="val money">${fmt$(x.equiv_usd)}</div>
        <div class="sub">${fmt$(x.usd)} + ${fmtBs(x.bs)} · ${x.n}</div>${r.puede_pagar && x.n ? `<button class="btn primary sm" data-pagar="${esc(m)}" style="margin-top:8px">Pagar</button>` : ''}</div>`).join('')}
    </div>
    <div class="panel"><h4>Últimos pagos</h4>${tabla([
      { t: 'Fecha', f: x => esc(x.pagado_en) }, { t: 'Mesero', f: x => esc(x.mesero) }, { t: 'Cobros', r: 1, f: x => x.n },
      { t: 'Equiv. $', r: 1, f: x => `<span class="money">${fmt$(x.equiv_usd)}</span>` }, { t: 'Pagó', f: x => esc(x.usuario) },
      { t: '', r: 1, f: x => x.anulado ? '<span class="badge red">Anulado</span>' : (r.puede_pagar ? `<button class="btn ghost sm" data-undo="${x.id}">Deshacer</button>` : '') }], r.historial_pagos, 'Sin pagos')}</div>`;
  $$('[data-pagar]', c).forEach(b => b.onclick = async () => {
    const v = await modal({ titulo: `Pagar propinas a ${b.dataset.pagar}`, campos: [{ name: 'nota', label: 'Nota' }], ok: 'Pagar',
      alAceptar: x => POST('/api/propinas/pagar', { mesero: b.dataset.pagar, nota: x.nota }) });
    if (v) { toast('Propinas pagadas'); refrescar(); }
  });
  $('#p-serv')?.addEventListener('click', async () => {
    const v = await modal({ titulo: 'Pagar fondo de servicio', campos: [{ name: 'tasa', label: 'Tasa (Bs por $)', type: 'number', step: '0.0001', value: r.tasa_del_dia }, { name: 'nota', label: 'Nota' }], ok: 'Pagar',
      alAceptar: x => POST('/api/propinas/servicio/pagar', { tasa: x.tasa, nota: x.nota }) });
    if (v) { toast('Fondo pagado'); refrescar(); }
  });
  $$('[data-undo]', c).forEach(b => b.onclick = async () => {
    if (!await confirmar('Deshacer pago', 'Las propinas vuelven a quedar pendientes.', 'Deshacer', true)) return;
    try { await POST(`/api/propinas/pagos/${b.dataset.undo}/deshacer`); refrescar(); } catch (e) { errorUI(e); }
  });
};

// ---------------------------------------------------------------- CIERRE
RENDER.cierre = async c => {
  const d = S.dia || await GET('/api/dia-actual');
  const dias = [...(d.dias_anteriores_sin_cerrar || []), ...(d.abierto ? [{ id: d.id, fecha: d.fecha }] : [])];
  if (!dias.length) { c.innerHTML = '<div class="empty"><div class="big">🔒</div>No hay días abiertos para cerrar</div>'; return; }
  const elegido = Number(c.dataset.dia || dias[dias.length - 1].id);
  const r = await GET(`/api/dia/${elegido}/resumen`);
  const metodos = [['Pago móvil', r.pago_movil_bs, 'bs'], ['Punto de venta', r.punto_venta_bs, 'bs'], ['Efectivo Bs', r.efectivo_bs, 'bs'],
    ['Tarjeta de crédito', r.tarjeta_credito_bs, 'bs'], ['Efectivo $', r.efectivo_usd, 'usd'], ['USDT / Zelle', r.usdt_zelle_usd, 'usd']];
  c.innerHTML = `<div class="section-head"><h3>Día</h3><div class="chips">${dias.map(x => `<button class="chip ${x.id === elegido ? 'on' : ''}" data-d="${x.id}">${esc(x.fecha)}</button>`).join('')}</div></div>
    <div class="kpis">
      <div class="kpi"><div class="lbl">Venta del día</div><div class="val money">${fmt$(r.total_usd)}</div><div class="sub">${fmtBs(r.total_bs)} · tasa ${fmtNum(r.tasa_bcv)}</div></div>
      <div class="kpi"><div class="lbl">Clientes</div><div class="val">${r.clientes}</div><div class="sub">ticket ${fmt$(r.promedio_ticket)}</div></div>
      <div class="kpi"><div class="lbl">Caja</div><div class="val" style="color:${r.cuadrado ? 'var(--felt)' : 'var(--red)'}">${r.cuadrado ? 'Cuadrada' : 'Descuadre'}</div>
        <div class="sub">sobrante ${fmt$(r.sobrante_total)} · faltante ${fmt$(r.faltante_total)}</div></div>
      <div class="kpi"><div class="lbl">Propinas</div><div class="val">${fmt$(r.propina_usd)}</div><div class="sub">${fmtBs(r.propina_bs)} · ${r.propina_n}</div></div>
    </div>
    <div class="grid2"><div class="panel"><h4>Por método de pago</h4>${metodos.map(([n, v, m]) => `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)"><span class="grow">${n}</span><b class="num">${m === 'bs' ? fmtBs(v) : fmt$(v)}</b></div>`).join('')}
      <div class="faint" style="margin-top:8px;font-size:12.5px">Comisión tarjeta: ${fmtBs(r.comision_tarjeta_bs)} · Categoría líder: ${esc(r.categoria_lider || '—')}</div></div>
      <div class="panel"><h4>Cuentas</h4><div class="row" style="justify-content:space-between"><span>Pagadas</span><b>${(r.cuentas_pagadas || []).length}</b></div>
        <div class="row" style="justify-content:space-between"><span>Canceladas</span><b>${(r.cuentas_canceladas || []).length}</b></div>
        <div style="margin-top:20px"><button class="btn danger lg block" id="cz">🔒 Cerrar el día ${esc(r.fecha)}</button></div></div></div>`;
  $$('[data-d]', c).forEach(b => b.onclick = () => { c.dataset.dia = b.dataset.d; refrescar(); });
  $('#cz').onclick = () => cerrarDia(elegido, r.fecha, {});
};
async function cerrarDia(id, fecha, flags) {
  if (!Object.keys(flags).length && !await confirmar(`Cerrar el día ${fecha}`, 'Después de cerrado no se puede vender en ese día.', 'Cerrar día', true)) return;
  try {
    const r = await POST(`/api/dia/${id}/cerrar`, flags);
    toast(`Día ${fecha} cerrado${r.respaldo ? ' · respaldo hecho' : ''}`);
    delete $('#content').dataset.dia; await cargarDia(); refrescar();
  } catch (e) {
    if (e.status === 409 && e.codigo === 'DIFERENCIA_CAJA') {
      const v = await modal({ titulo: 'Diferencia de caja', texto: e.message, ok: 'Declararla como gasto', cancelar: 'Cancelar',
        campos: [{ name: 'forzar', label: 'Cerrar sin declararla (queda solo como dato)', type: 'checkbox' }] });
      if (v) return cerrarDia(id, fecha, { ...flags, confirmar_pendientes: true, declarar_diferencia: !v.forzar, forzar: !!v.forzar });
    } else if (e.status === 409 && e.codigo === 'PENDIENTES') {
      const d = e.detail;
      const lista = [...(d.cuentas || []).map(x => `• ${x.mesa}${x.cliente ? ' · ' + x.cliente : ''} — ${fmt$(x.total)} (#${x.id})`),
                     ...(d.billares || []).map(x => `• ${x.mesa || x} con el cronómetro corriendo`)].join('\n');
      const ir = await modal({ titulo: 'Quedan cosas abiertas', texto: `Antes de cerrar el día hay que cobrar o cancelar:\n\n${lista}`, ok: 'Ir a Mesas', cancelar: 'Cerrar' });
      if (ir) window.ir('mesas');
    } else if (e.status === 409 && !flags.confirmar_pendientes) {
      if (await confirmar('Hay pendientes', e.message + '\n\n¿Cerrar de todos modos?', 'Cerrar igual', true)) return cerrarDia(id, fecha, { ...flags, confirmar_pendientes: true });
    } else errorUI(e);
  }
}

// ---------------------------------------------------------------- GASTOS
RENDER.gastos = async c => {
  const desde = c.dataset.desde || primeroDeMes(), hasta = c.dataset.hasta || hoyISO();
  const r = await GET(`/api/gastos?desde=${desde}&hasta=${hasta}`);
  const T = r.resumen.totales || {};
  const etq = Object.fromEntries(r.categorias.map(x => [x.code, x.etiqueta]));
  c.innerHTML = `<div class="kpis"><div class="kpi"><div class="lbl">Total</div><div class="val money">${fmt$(T.total_usd)}</div><div class="sub">${T.n || 0} gasto(s)</div></div>
      <div class="kpi"><div class="lbl">Pendiente</div><div class="val" style="color:var(--red)">${fmt$(T.pendiente_usd)}</div><div class="sub">${fmtBs(T.pendiente_bs)}</div></div>
      <div class="kpi"><div class="lbl">Pagado</div><div class="val">${fmt$(T.pagado_usd)}</div></div></div>
    <div class="section-head"><input type="date" class="input" id="g-d" value="${desde}" style="width:auto"><input type="date" class="input" id="g-h" value="${hasta}" style="width:auto">
      <div class="grow"></div><button class="btn primary" id="g-n">＋ Nuevo gasto</button></div>` + tabla([
    { t: 'Fecha', f: x => esc(x.fecha) }, { t: 'Categoría', f: x => esc(etq[x.categoria] || x.categoria) }, { t: 'Descripción', f: x => esc(x.descripcion || '') },
    { t: 'Monto', r: 1, f: x => `<span class="money">${fmt$(x.monto_usd)}</span>` },
    { t: 'Estado', f: x => `<span class="badge ${x.estado === 'PAGADO' ? 'felt' : 'gold'}">${esc(x.estado)}</span>${x.metodo_pago ? `<div class="faint" style="font-size:11.5px">${esc(x.metodo_pago)}</div>` : ''}` },
    { t: '', r: 1, f: x => `<button class="btn ghost sm" data-ed="${x.id}" title="Editar">✎</button>${x.estado !== 'PAGADO' ? `<button class="btn sm" data-pg="${x.id}">Pagar</button>` : ''}` }], r.gastos, 'Sin gastos en el período');
  $('#g-d').onchange = e => { c.dataset.desde = e.target.value; refrescar(); };
  $('#g-h').onchange = e => { c.dataset.hasta = e.target.value; refrescar(); };
  $('#g-n').onclick = async () => {
    const v = await modal({ titulo: 'Nuevo gasto', campos: [
      { name: 'categoria', label: 'Categoría', type: 'select', options: r.categorias.map(x => [x.code, x.etiqueta]) }, { name: 'descripcion', label: 'Descripción' },
      { name: 'monto', label: 'Monto', type: 'number', step: '0.01', required: true }, { name: 'moneda', label: 'Moneda', type: 'chips', options: [['BS', 'Bs'], ['USD', '$']], value: 'BS' },
      { name: 'fecha', label: 'Fecha', type: 'date', value: hoyISO(), required: true }], alAceptar: x => POST('/api/gastos', x) });
    if (v) { toast('Gasto registrado'); refrescar(); }
  };
  $$('[data-ed]', c).forEach(b => b.onclick = async () => {
    const g = r.gastos.find(x => x.id === Number(b.dataset.ed));
    const v = await modal({ titulo: 'Editar gasto', texto: 'El monto se carga en $ (el original quedó convertido con la tasa de su fecha).', campos: [
      { name: 'categoria', label: 'Categoría', type: 'select', value: g.categoria, options: r.categorias.map(x => [x.code, x.etiqueta]) },
      { name: 'descripcion', label: 'Descripción', value: g.descripcion },
      { name: 'monto', label: 'Monto', type: 'number', step: '0.01', value: g.monto_usd, required: true },
      { name: 'moneda', label: 'Moneda', type: 'chips', options: [['USD', '$'], ['BS', 'Bs']], value: 'USD' },
      { name: 'fecha', label: 'Fecha', type: 'date', value: g.fecha, required: true }],
      alAceptar: x => PUT(`/api/gastos/${g.id}`, x) });
    if (v) { toast('Gasto actualizado'); refrescar(); }
  });
  $$('[data-pg]', c).forEach(b => b.onclick = async () => {
    const v = await modal({ titulo: 'Pagar gasto', campos: [{ name: 'metodo', label: 'Método', type: 'chips', options: S.metodos.filter(m => m.code !== 'TARJETA_CREDITO_BS').map(m => [m.code, m.etiqueta]) }],
      validar: x => !x.metodo ? 'Elige el método' : null, alAceptar: x => POST(`/api/gastos/${b.dataset.pg}/pagar`, x) });
    if (v) { toast('Gasto pagado'); refrescar(); }
  });
};

// ---------------------------------------------------------------- REPORTES
let repTab = 'centro';
RENDER.reportes = async c => {
  c.innerHTML = '';
  tabs(c, [['centro', '📊 Ventas'], ['mes', '📅 Mes por día'], ['diarios', '📒 Diarios contables'], ['valoracion', '💎 Valoración']], repTab, t => { repTab = t; refrescar(); });
  const box = h('<div></div>'); c.appendChild(box);
  const desde = c.dataset.desde || primeroDeMes(), hasta = c.dataset.hasta || hoyISO();
  const filtroFechas = () => {
    const f = h(`<div class="section-head"><input type="date" class="input" data-d value="${desde}" style="width:auto"><span class="muted">a</span><input type="date" class="input" data-h value="${hasta}" style="width:auto"><div class="grow"></div></div>`);
    $('[data-d]', f).onchange = e => { c.dataset.desde = e.target.value; refrescar(); };
    $('[data-h]', f).onchange = e => { c.dataset.hasta = e.target.value; refrescar(); };
    box.appendChild(f); return f;
  };
  if (repTab === 'centro') {
    const f = filtroFechas();
    const mes = c.dataset.mesero || '', cat = c.dataset.categoria || '';
    const q = `desde=${desde}&hasta=${hasta}${mes ? '&mesero=' + encodeURIComponent(mes) : ''}${cat ? '&categoria=' + encodeURIComponent(cat) : ''}`;
    const r = await GET(`/api/reportes/centro?${q}`);
    const k = r.kpis;
    const selM = h(`<select class="input" style="width:auto"><option value="">Todos los meseros</option>${(r.filtros.meseros || []).map(x => `<option ${x === mes ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>`);
    const selC = h(`<select class="input" style="width:auto"><option value="">Todas las categorías</option>${(r.filtros.categorias || []).map(x => `<option ${x === cat ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>`);
    selM.onchange = () => { c.dataset.mesero = selM.value; refrescar(); };
    selC.onchange = () => { c.dataset.categoria = selC.value; refrescar(); };
    const bx = h('<button class="btn sm">⬇ Excel</button>'), bp = h('<button class="btn sm">⬇ PDF</button>');
    f.insertBefore(selC, f.querySelector('.grow')); f.insertBefore(selM, selC);
    f.append(bx, bp);
    bx.onclick = () => descargar(`/api/reportes/centro/excel?${q}`, `ventas_${desde}_${hasta}.xlsx`);
    bp.onclick = () => descargar(`/api/reportes/centro/pdf?${q}`, `ventas_${desde}_${hasta}.pdf`);
    const max = Math.max(1, ...r.por_dia.map(d => d.total));
    box.appendChild(h(`<div>
      <div class="kpis">
        <div class="kpi"><div class="lbl">Ventas</div><div class="val money">${fmt$(k.ventas)}</div><div class="sub">${k.variacion_pct == null ? '' : `${k.variacion_pct >= 0 ? '▲' : '▼'} ${fmtNum(Math.abs(k.variacion_pct))}% vs período anterior`}</div></div>
        <div class="kpi"><div class="lbl">Cuentas</div><div class="val">${k.cuentas}</div><div class="sub">ticket ${fmt$(k.ticket)}</div></div>
        <div class="kpi"><div class="lbl">Billar</div><div class="val">${fmt$(k.billar_usd)}</div><div class="sub">${fmtNum(k.billar_horas)} h</div></div>
        <div class="kpi"><div class="lbl">Gastos</div><div class="val">${fmt$(k.gastos)}</div><div class="sub">margen ${k.margen_pct == null ? '—' : fmtNum(k.margen_pct) + '%'}</div></div>
        <div class="kpi"><div class="lbl">Por cobrar</div><div class="val">${fmt$(k.por_cobrar)}</div><div class="sub">${fmt$(k.por_cobrar_mayor15)} con más de 15 días</div></div>
      </div>
      <div class="panel"><h4>Ventas por día</h4><div style="display:flex;align-items:flex-end;gap:4px;height:180px;padding-top:10px">${r.por_dia.map(d =>
        `<div title="${esc(d.fecha)}: ${fmt$(d.total)}" style="flex:1;min-width:6px;height:${Math.max(2, d.total / max * 100)}%;background:linear-gradient(180deg,var(--gold),var(--felt-2));border-radius:5px 5px 2px 2px;opacity:.9"></div>`).join('')}</div>
        <div class="row faint" style="justify-content:space-between;font-size:11.5px;margin-top:6px"><span>${esc(r.por_dia[0]?.fecha || '')}</span><span>${esc(r.por_dia.at(-1)?.fecha || '')}</span></div></div>
      <div class="grid2" style="margin-top:14px">
        <div class="panel"><h4>Meseros</h4>${r.meseros.map(m => `<div style="margin-bottom:10px"><div class="row"><b class="grow">${esc(m.mesero)}</b><span class="num">${fmt$(m.total)} · ${m.cuentas}</span></div><div class="bar"><span style="width:${m.pct}%"></span></div></div>`).join('') || '<span class="muted">—</span>'}</div>
        <div class="panel"><h4>Categorías</h4>${r.categorias.map(m => `<div style="margin-bottom:10px"><div class="row"><b class="grow">${esc(m.categoria)}</b><span class="num">${fmt$(m.total)}</span></div><div class="bar"><span style="width:${m.pct}%"></span></div></div>`).join('') || '<span class="muted">—</span>'}</div>
      </div>
      <div class="panel" style="margin-top:14px"><h4>Productos más vendidos</h4>${tabla([{ t: 'Producto', f: x => esc(x.nombre) }, { t: 'Categoría', f: x => `<span class="faint">${esc(x.categoria)}</span>` },
        { t: 'Cantidad', r: 1, f: x => fmtNum(x.cantidad) }, { t: 'Total', r: 1, f: x => `<span class="money">${fmt$(x.total)}</span>` }], r.productos.slice(0, 25))}</div></div>`));
  } else if (repTab === 'mes') {
    const [y, m] = (c.dataset.mes || hoyISO().slice(0, 7)).split('-');
    const f = h(`<div class="section-head"><input type="month" class="input" value="${y}-${m}" style="width:auto"><div class="grow"></div></div>`);
    $('input', f).onchange = e => { c.dataset.mes = e.target.value; refrescar(); };
    box.appendChild(f);
    const r = await GET(`/api/reportes/dashboard?year=${Number(y)}&month=${Number(m)}`);
    box.appendChild(h(`<div>${tabla([{ t: 'Fecha', f: x => esc(x.fecha) }, { t: 'Estado', f: x => `<span class="badge">${esc(x.estado)}</span>` }, { t: 'Clientes', r: 1, f: x => x.clientes },
      { t: 'Venta $', r: 1, f: x => `<span class="money">${fmt$(x.total_usd)}</span>` }, { t: 'Venta Bs', r: 1, f: x => fmtBs(x.total_bs) }, { t: 'Ticket', r: 1, f: x => fmt$(x.promedio_ticket) },
      { t: 'Caja', f: x => x.cuadrado ? '<span class="badge felt">OK</span>' : `<span class="badge red">${fmt$(x.sobrante_total - x.faltante_total)}</span>` },
      { t: '', r: 1, f: x => `<button class="btn ghost sm" data-ex="${esc(x.fecha)}">PDF</button>` }], r.dashboard, 'Sin días en este mes')}</div>`));
    $$('[data-ex]', box).forEach(b => b.onclick = () => descargar(`/api/reportes/diarios/pdf?desde=${b.dataset.ex}&hasta=${b.dataset.ex}`, `diario_${b.dataset.ex}.pdf`));
  } else if (repTab === 'diarios') {
    const f = filtroFechas();
    f.append(h('<button class="btn sm">⬇ Excel</button>'), h('<button class="btn sm">⬇ PDF</button>'));
    const [bx, bp] = $$('button', f);
    bx.onclick = () => descargar(`/api/reportes/diarios/excel?desde=${desde}&hasta=${hasta}`, `diarios_${desde}_${hasta}.xlsx`);
    bp.onclick = () => descargar(`/api/reportes/diarios/pdf?desde=${desde}&hasta=${hasta}`, `diarios_${desde}_${hasta}.pdf`);
    const r = await GET(`/api/reportes/diarios?desde=${desde}&hasta=${hasta}`);
    box.appendChild(h(`<div><div class="kpis"><div class="kpi"><div class="lbl">Venta bruta</div><div class="val money">${fmt$(r.venta_neta.venta_bruta)}</div></div>
      <div class="kpi"><div class="lbl">Gastos</div><div class="val">${fmt$(r.venta_neta.gastos_total)}</div></div>
      <div class="kpi"><div class="lbl">Venta neta</div><div class="val" style="color:var(--felt)">${fmt$(r.venta_neta.neta)}</div></div>
      <div class="kpi"><div class="lbl">Por cobrar</div><div class="val">${fmt$(r.cuentas_por_cobrar.total_pendiente)}</div></div></div>
      <div class="panel"><h4>Diarios de pago</h4>${tabla([{ t: 'Diario', f: x => esc(x.nombre) }, { t: 'Movimientos', r: 1, f: x => x.movimientos.length },
        { t: 'Total', r: 1, f: x => `<b class="num">${x.moneda === 'USD' ? fmt$(x.total) : fmtBs(x.total)}</b>` }], r.diarios_pago)}</div></div>`));
  } else {
    const r = await GET('/api/valoracion');
    const tc = r.filas.reduce((a, x) => a + (x.valor_costo || 0), 0), tv = r.filas.reduce((a, x) => a + (x.valor_venta || 0), 0);
    const sinCosto = r.filas.filter(x => !x.costo).length;
    box.innerHTML = `<div class="kpis"><div class="kpi"><div class="lbl">Inventario al costo</div><div class="val money">${fmt$(tc)}</div></div>
      <div class="kpi"><div class="lbl">Al precio de venta</div><div class="val">${fmt$(tv)}</div></div>
      <div class="kpi"><div class="lbl">Sin costo</div><div class="val" style="color:${sinCosto ? 'var(--amber)' : 'inherit'}">${sinCosto}</div></div></div>
      <div class="section-head"><div class="search" style="margin:0;min-width:240px"><input class="input" id="v-b" placeholder="Buscar"></div><div class="grow"></div><button class="btn" id="v-x">⬇ Excel</button></div><div id="v-t"></div>`;
    const pintar = f => { f = (f || '').toLowerCase(); $('#v-t', box).innerHTML = tabla([
      { t: 'Producto', f: x => `<b>${esc(x.nombre)}</b><div class="faint" style="font-size:12px">${esc(x.categoria)}</div>` }, { t: 'Unidades', r: 1, f: x => fmtNum(x.unidades) },
      { t: 'Costo', r: 1, f: x => `<button class="btn ghost sm" data-c="${x.id}">${x.costo ? fmt$(x.costo) : '— poner'}</button>${x.costo_origen && x.costo_origen !== 'real' ? `<div class="faint" style="font-size:11px">${esc(x.costo_origen)}</div>` : ''}` },
      { t: 'Precio', r: 1, f: x => fmt$(x.precio) }, { t: 'Margen', r: 1, f: x => x.margen == null ? '—' : fmtNum(x.margen * 100) + '%' },
      { t: 'Valor costo', r: 1, f: x => `<span class="money">${fmt$(x.valor_costo)}</span>` }], r.filas.filter(x => !f || x.nombre.toLowerCase().includes(f)));
      $$('[data-c]', box).forEach(b => b.onclick = async () => {
        const x = r.filas.find(y => y.id === Number(b.dataset.c));
        const tasaHoy = (S.dia && S.dia.tasa) || 0;
        const v = await modal({ titulo: `Costo de ${x.nombre}`,
          texto: 'Escribe el costo por unidad en $, o usa la calculadora: lo que pagas por la presentación (caja, botella, kilo, bolsa…) y cuántas unidades vendibles rinde.',
          campos: [{ name: 'costo', label: 'Costo en $ por unidad vendida (vacío para borrar)', type: 'number', step: '0.0001', value: x.costo || '' },
            { name: 'pres', label: 'Calculadora · costo de la presentación', type: 'number', step: '0.01' },
            { name: 'mon', label: 'Moneda de ese costo', type: 'chips', options: [['BS', 'Bs'], ['USD', '$']], value: 'BS' },
            { name: 'unid', label: 'Unidades vendibles que rinde (ej. 24 cervezas por caja, 13 tragos por botella)', type: 'number', step: '0.01' },
            { name: 'tasa', label: 'Tasa Bs/$ para convertir', type: 'number', step: '0.0001', value: tasaHoy || '' }],
          alMontar: body => {
            const calc = () => {
              const pres = Number($('[name="pres"]', body).value), unid = Number($('[name="unid"]', body).value), tasa = Number($('[name="tasa"]', body).value);
              const mon = $('[name="mon"]', body).dataset.valor;
              if (pres > 0 && unid > 0 && (mon === 'USD' || tasa > 0)) $('[name="costo"]', body).value = ((mon === 'USD' ? pres : pres / tasa) / unid).toFixed(4);
            };
            $$('[name="pres"],[name="unid"],[name="tasa"]', body).forEach(i => i.addEventListener('input', calc));
            $$('[name="mon"] .chip', body).forEach(ch => ch.addEventListener('click', () => setTimeout(calc, 0)));
          },
          alAceptar: v => PUT('/api/valoracion/costos', { cambios: { [x.id]: v.costo } }) });
        if (v) { toast('Costo guardado'); refrescar(); }
      });
    };
    pintar(''); $('#v-b', box).oninput = e => pintar(e.target.value);
    $('#v-x', box).onclick = () => descargar('/api/valoracion/excel', 'valoracion_inventario.xlsx');
  }
};

// ---------------------------------------------------------------- PRODUCTOS
RENDER.productos = async c => {
  const inactivos = c.dataset.inactivos === '1';
  const r = await GET('/api/admin/productos' + (inactivos ? '?incluir_inactivos=true' : ''));
  c.innerHTML = `<div class="section-head"><div class="search" style="margin:0;min-width:220px"><input class="input" id="pr-b" placeholder="Buscar"></div>
    <select class="input" id="pr-c" style="width:auto"><option value="">Todas las categorías</option>${r.categorias.map(x => `<option>${esc(x)}</option>`).join('')}</select>
    <label class="row" style="cursor:pointer;font-size:13px"><input type="checkbox" id="pr-in" ${inactivos ? 'checked' : ''}> Ver inactivos</label>
    <div class="grow"></div><button class="btn" id="pr-x">⬇ Plantilla Excel</button><button class="btn" id="pr-i">⬆ Importar</button>
    <button class="btn primary" id="pr-n">＋ Producto</button></div><div id="pr-t"></div>`;
  const nombre = id => (r.productos.find(x => x.id === id) || {}).name || `#${id}`;
  const pintar = () => { const f = $('#pr-b').value.toLowerCase(), cat = $('#pr-c').value;
    $('#pr-t').innerHTML = tabla([{ t: 'Producto', f: x => `<b>${esc(x.name)}</b>${x.active ? '' : ' <span class="badge red">Inactivo</span>'}${x.componentes && x.componentes.length ? `<div class="faint" style="font-size:12px">Receta: ${x.componentes.map(k => `${fmtNum(k.quantity)}× ${esc(nombre(k.component_product_id))}`).join(', ')}</div>` : ''}` },
      { t: 'Categoría', f: x => `<span class="faint">${esc(x.category)}</span>` },
      { t: 'Precio', r: 1, f: x => `<span class="money">${fmt$(x.price)}</span>` }, { t: 'Costo', r: 1, f: x => x.costo_usd ? fmt$(x.costo_usd) : '—' },
      { t: 'Stock', r: 1, f: x => `${fmtNum(x.stock)} / ${fmtNum(x.stock_almacen)}` },
      { t: '', r: 1, f: x => `<button class="btn ghost sm" data-e="${x.id}" title="Editar">✎</button><button class="btn ghost sm" data-rc="${x.id}" title="Receta">🧪</button><button class="btn ghost sm" data-h="${x.id}" title="Historial de precios">$</button>${x.active ? `<button class="btn ghost sm" data-del="${x.id}" title="Desactivar">🗑</button>` : ''}` }],
      r.productos.filter(x => (!cat || x.category === cat) && (!f || x.name.toLowerCase().includes(f))));
    $$('[data-e]').forEach(b => b.onclick = () => editarProducto(r, r.productos.find(x => x.id === Number(b.dataset.e))));
    $$('[data-rc]').forEach(b => b.onclick = () => editarReceta(r, r.productos.find(x => x.id === Number(b.dataset.rc))));
    $$('[data-del]').forEach(b => b.onclick = async () => {
      const p = r.productos.find(x => x.id === Number(b.dataset.del));
      if (!await confirmar(`Desactivar ${p.name}`, 'Deja de aparecer para vender. Las cuentas viejas que lo tienen no cambian.', 'Desactivar', true)) return;
      try { await DEL(`/api/admin/productos/${p.id}`); toast('Producto desactivado'); await cargarCatalogos(); refrescar(); } catch (e) { errorUI(e); }
    });
    $$('[data-h]').forEach(b => b.onclick = async () => { const ps = await GET(`/api/admin/productos/${b.dataset.h}/precios`);
      const lista = Array.isArray(ps) ? ps : ps.precios || [];
      modal({ titulo: 'Historial de precios', ok: false, cancelar: 'Cerrar', html: tabla([{ t: 'Desde', f: x => esc(x.valid_from || x.desde || '') }, { t: 'Precio', r: 1, f: x => fmt$(x.price ?? x.precio) }], lista, 'Sin historial') }); });
  };
  pintar();
  $('#pr-b').oninput = pintar; $('#pr-c').onchange = pintar;
  $('#pr-in').onchange = e => { c.dataset.inactivos = e.target.checked ? '1' : ''; refrescar(); };
  $('#pr-n').onclick = () => editarProducto(r, null);
  $('#pr-x').onclick = () => descargar('/api/admin/productos/plantilla', 'plantilla_productos.xlsx');
  $('#pr-i').onclick = () => {
    const input = h('<input type="file" accept=".xlsx">');
    input.onchange = async () => {
      const archivo = input.files[0]; if (!archivo) return;
      if (!await confirmar('Importar productos', `Se van a crear o actualizar los productos y precios según "${archivo.name}". Conviene descargar la plantilla actual antes, como respaldo.`, 'Importar')) return;
      const fd = new FormData(); fd.append('archivo', archivo);
      try { const x = await api('/api/admin/productos/plantilla', { method: 'POST', body: fd });
        const res = Object.entries(x || {}).filter(([, v]) => typeof v !== 'object').map(([k, v]) => `${k.replace(/_/g, ' ')}: ${v}`).join('\n');
        aviso('Importación terminada', res || 'Listo'); await cargarCatalogos(); refrescar(); } catch (er) { errorUI(er); }
    };
    input.click();
  };
};
async function editarProducto(r, p) {
  const v = await modal({ titulo: p ? `Editar ${p.name}` : 'Nuevo producto', campos: [
    { name: 'name', label: 'Nombre', value: p?.name, required: true }, { name: 'category', label: 'Categoría', value: p?.category, list: r.categorias, required: true },
    { name: 'price', label: 'Precio $', type: 'number', step: '0.01', value: p?.price, required: true },
    ...(p ? [{ name: 'precio_desde', label: 'El precio nuevo aplica desde', type: 'date', value: hoyISO() }] : [{ name: 'stock_inicial', label: 'Stock inicial', type: 'number', value: 0 }]),
    { name: 'multiplier', label: 'Unidades que descuenta del inventario (ej. 1)', type: 'number', value: p?.multiplier || 1 }],
    alAceptar: x => p ? PUT(`/api/admin/productos/${p.id}`, { ...x, multiplier: x.multiplier || 1 }) : POST('/api/admin/productos', { ...x, multiplier: x.multiplier || 1 }) });
  if (v) { toast('Producto guardado'); await cargarCatalogos(); refrescar(); }
}
async function editarReceta(r, p) {
  const filas = (p.componentes || []).map(k => ({ id: k.component_product_id, q: k.quantity }));
  const box = h(`<div><p class="muted" style="margin-top:0">Insumos que se descuentan del inventario por cada <b>${esc(p.name)}</b> vendido. Déjalo vacío si se descuenta solo.</p><div data-l></div>
    <button type="button" class="btn sm" data-add>＋ Agregar insumo</button></div>`);
  const opciones = r.productos.filter(x => x.id !== p.id).map(x => `<option value="${x.id}">${esc(x.name)} · ${esc(x.category)}</option>`).join('');
  const pintar = () => {
    $('[data-l]', box).innerHTML = filas.map((f, i) => `<div class="payline"><select class="input grow" data-i="${i}">${opciones}</select>
      <input class="input" type="number" step="0.01" min="0" value="${f.q}" data-q="${i}" style="width:90px"><button type="button" class="btn ghost sm" data-x="${i}">✕</button></div>`).join('') || '<p class="faint">Sin insumos.</p>';
    $$('[data-i]', box).forEach(s => { s.value = filas[s.dataset.i].id; s.onchange = () => { filas[s.dataset.i].id = Number(s.value); }; });
    $$('[data-q]', box).forEach(i => i.oninput = () => { filas[i.dataset.q].q = Number(i.value || 0); });
    $$('[data-x]', box).forEach(b => b.onclick = () => { filas.splice(Number(b.dataset.x), 1); pintar(); });
  };
  $('[data-add]', box).onclick = () => { filas.push({ id: r.productos.find(x => x.id !== p.id).id, q: 1 }); pintar(); };
  pintar();
  const v = await modal({ titulo: `Receta · ${p.name}`, html: box, ancho: true, ok: 'Guardar receta',
    alAceptar: () => PUT(`/api/admin/productos/${p.id}/receta`, { componentes: filas.filter(f => f.q > 0).map(f => [f.id, f.q]) }) });
  if (v) { toast('Receta guardada'); refrescar(); }
}

// ---------------------------------------------------------------- NÓMINA
RENDER.nomina = async c => {
  const r = await GET('/api/nomina/empleados');
  c.innerHTML = `<div class="section-head"><h3>Empleados</h3><div class="grow"></div><button class="btn" id="n-h">🕘 Historial</button><button class="btn primary" id="n-n">＋ Empleado</button></div>
    <div class="tables" id="n-g"></div>`;
  const g = $('#n-g');
  if (!r.empleados.length) g.innerHTML = '<div class="empty" style="grid-column:1/-1"><div class="big">👥</div>Todavía no hay empleados</div>';
  r.empleados.forEach((e, i) => {
    const card = h(`<div class="tcard" style="animation-delay:${i * 25}ms"><div class="row"><div class="tname grow">${esc(e.nombre)}</div>${e.activo ? '' : '<span class="badge red">Inactivo</span>'}</div>
      <div class="tclient">${esc(e.area || '')}${e.alias ? ' · ' + esc(e.alias) : ''}</div><div class="ttotal">${fmt$(e.sueldo_usd)}</div>
      <div class="row" style="margin-top:10px"><button class="btn sm" data-v>Vale</button><button class="btn gold sm" data-p>Pagar</button><button class="btn ghost sm" data-e>✎</button></div></div>`);
    $('[data-v]', card).onclick = ev => { ev.stopPropagation(); valeEmpleado(e); };
    $('[data-p]', card).onclick = ev => { ev.stopPropagation(); pagarEmpleado(e); };
    $('[data-e]', card).onclick = ev => { ev.stopPropagation(); editarEmpleado(r.areas, e); };
    g.appendChild(card);
  });
  $('#n-n').onclick = () => editarEmpleado(r.areas, null);
  $('#n-h').onclick = async () => {
    const lista = await GET('/api/nomina/historial');
    const html = h(`<div>${tabla([{ t: 'Pagado', f: x => `<span class="faint">${esc((x.created_at || '').replace('T', ' ').slice(0, 16))}</span>` },
      { t: 'Empleado', f: x => `<b>${esc(x.empleado)}</b>` }, { t: 'Período', f: x => `${esc(x.desde)} → ${esc(x.hasta)}` },
      { t: 'Sueldo', r: 1, f: x => fmt$(x.sueldo_usd) }, { t: 'Propinas', r: 1, f: x => fmt$(x.propinas_usd) }, { t: 'Créditos', r: 1, f: x => `-${fmt$(x.creditos_usd)}` },
      { t: 'Vales', r: 1, f: x => `-${fmt$(x.vales_usd)}` }, { t: 'Total', r: 1, f: x => `<span class="money">${fmt$(x.total_usd)}</span>` },
      { t: 'Saldo', r: 1, f: x => x.saldo_pendiente_usd > 0.004 ? `<span class="badge gold">${fmt$(x.saldo_pendiente_usd)}</span>` : '' },
      { t: '', r: 1, f: x => x.anulado ? '<span class="badge red">Anulado</span>' : `<button class="btn ghost sm" data-rec="${x.id}">⬇ Recibo</button><button class="btn ghost sm" data-an="${x.id}">Anular</button>` }], lista, 'Todavía no hay pagos de nómina')}</div>`);
    modal({ titulo: 'Historial de nómina', html, ok: false, cancelar: 'Cerrar', ancho: true,
      alMontar: (body, ctx) => {
        $$('[data-rec]', body).forEach(b => b.onclick = () => descargar(`/api/nomina/pagos/${b.dataset.rec}/recibo`, `recibo_nomina_${b.dataset.rec}.pdf`));
        $$('[data-an]', body).forEach(b => b.onclick = async () => {
          if (!await confirmar('Anular pago de nómina', 'Se revierten sus efectos (propinas, créditos y vales vuelven a quedar pendientes).', 'Anular', true)) return;
          try { await POST(`/api/nomina/pagos/${b.dataset.an}/anular`); toast('Pago anulado'); ctx.cerrar(null); } catch (e) { errorUI(e); }
        });
      } });
  };
};
async function editarEmpleado(areas, e) {
  const v = await modal({ titulo: e ? `Editar ${e.nombre}` : 'Nuevo empleado', campos: [
    { name: 'nombre', label: 'Nombre', value: e?.nombre, required: true }, { name: 'alias', label: 'Alias (como aparece de mesero o responsable)', value: e?.alias },
    { name: 'area', label: 'Área', type: 'select', value: e?.area, options: areas }, { name: 'sueldo_usd', label: 'Sueldo $ por período', type: 'number', step: '0.01', value: e?.sueldo_usd, required: true },
    { name: 'activo', label: 'Activo', type: 'checkbox', value: e ? !!e.activo : true }],
    alAceptar: x => e ? PUT(`/api/nomina/empleados/${e.id}`, x) : POST('/api/nomina/empleados', x) });
  if (v) refrescar();
}
async function valeEmpleado(e) {
  const v = await modal({ titulo: `Vale para ${e.nombre}`, campos: [{ name: 'monto', label: 'Monto $', type: 'number', step: '0.01', required: true }, { name: 'nota', label: 'Nota' }, { name: 'fecha', label: 'Fecha', type: 'date', value: hoyISO() }],
    alAceptar: x => POST(`/api/nomina/empleados/${e.id}/vales`, x) });
  if (v) toast('Vale registrado');
}
async function pagarEmpleado(e) {
  const v = await modal({ titulo: `Nómina de ${e.nombre}`, campos: [{ name: 'desde', label: 'Desde', type: 'date', value: primeroDeMes(), required: true },
    { name: 'hasta', label: 'Hasta', type: 'date', value: hoyISO(), required: true },
    { name: 'tasa', label: 'Tasa Bs/$ de esta nómina', type: 'number', step: '0.0001', value: S.dia?.tasa || '' }], ok: 'Calcular' });
  if (!v) return;
  try {
    const c = await POST(`/api/nomina/empleados/${e.id}/calcular`, v);
    const fila = (t, val, cls = '') => `<div class="row" style="padding:7px 0;border-bottom:1px solid var(--line)"><span class="grow ${cls}">${t}</span><b class="num">${val}</b></div>`;
    const html = h(`<div>
      ${fila('Sueldo del período', fmt$(c.sueldo))}
      ${fila(`Propinas pendientes (${c.n_propinas})`, '+' + fmt$(c.propinas), 'muted')}
      ${fila(`Consumo a crédito (${(c.detalle_creditos || []).length} cuenta(s))`, '-' + fmt$(c.creditos), 'muted')}
      ${fila(`Vales (${(c.detalle_vales || []).length})`, '-' + fmt$(c.vales), 'muted')}
      <div class="row" style="padding:12px 0 4px"><span class="grow"><b>Total a pagar</b></span><span style="text-align:right"><div class="money" style="font-size:24px">${fmt$(c.total)}</div><div class="faint num">${fmtBs(c.total_bs)} · tasa ${fmtNum(c.tasa)}</div></span></div>
      ${(c.detalle_creditos || []).length ? `<details style="margin-top:8px"><summary class="muted" style="cursor:pointer">Ver cuentas a crédito</summary>${tabla([{ t: 'Fecha', f: x => esc(x.fecha || '') }, { t: 'Cuenta', f: x => '#' + (x.id || x.order_id || '') }, { t: 'Monto', r: 1, f: x => fmt$(x.saldo_usd ?? x.monto ?? x.total_usd ?? 0) }], c.detalle_creditos)}</details>` : ''}
      ${(c.detalle_vales || []).length ? `<details style="margin-top:8px"><summary class="muted" style="cursor:pointer">Ver vales</summary>${tabla([{ t: 'Fecha', f: x => esc(x.fecha || '') }, { t: 'Nota', f: x => esc(x.nota || '') }, { t: 'Monto', r: 1, f: x => fmt$(x.monto_usd ?? x.monto ?? 0) }], c.detalle_vales)}</details>` : ''}
    </div>`);
    const ok = await modal({ titulo: `Pagar a ${e.nombre} · ${v.desde} → ${v.hasta}`, html, ancho: true,
      campos: [{ name: 'monto', label: 'Monto que se paga ahora (vacío = el total; menos = abono parcial)', type: 'number', step: '0.01' }, { name: 'nota', label: 'Nota' }],
      ok: 'Registrar pago', alAceptar: x => POST(`/api/nomina/empleados/${e.id}/pagar`, { ...v, nota: x.nota, monto: x.monto || null }) });
    if (ok) {
      toast('Pago de nómina registrado');
      if (ok.pago_id && await confirmar('Recibo de nómina', '¿Descargar el recibo en PDF?', 'Descargar')) descargar(`/api/nomina/pagos/${ok.pago_id}/recibo`, `recibo_nomina_${e.nombre}.pdf`);
    }
  } catch (er) { errorUI(er); }
}

// ---------------------------------------------------------------- USUARIOS
RENDER.usuarios = async c => {
  const r = await GET('/api/admin/usuarios');
  c.innerHTML = `<div class="section-head"><h3>Usuarios</h3><div class="grow"></div><button class="btn primary" id="u-n">＋ Usuario</button></div>` + tabla([
    { t: 'Nombre', f: x => `<b>${esc(x.nombre)}</b>` }, { t: 'Rol', f: x => `<span class="badge ${x.role === 'ADMIN' ? 'gold' : x.role === 'CAJERO' ? 'blue' : ''}">${esc(x.role)}</span>` },
    { t: 'Estado', f: x => x.active ? '<span class="badge felt">Activo</span>' : '<span class="badge red">Inactivo</span>' },
    { t: '', r: 1, f: x => `<button class="btn ghost sm" data-e="${x.id}">✎ Editar</button>` }], r);
  const editar = async u => {
    const v = await modal({ titulo: u ? `Editar ${u.nombre}` : 'Nuevo usuario', campos: [{ name: 'nombre', label: 'Nombre', value: u?.nombre, required: true },
      { name: 'pin', label: 'PIN', type: 'password', value: u?.pin, required: true }, { name: 'role', label: 'Rol', type: 'chips', options: ['MESERO', 'CAJERO', 'ADMIN'], value: u?.role || 'MESERO' },
      { name: 'active', label: 'Activo', type: 'checkbox', value: u ? !!u.active : true }],
      alAceptar: x => u ? PUT(`/api/admin/usuarios/${u.id}`, x) : POST('/api/admin/usuarios', x) });
    if (v) { toast('Usuario guardado'); await cargarCatalogos(); refrescar(); }
  };
  $('#u-n').onclick = () => editar(null);
  $$('[data-e]', c).forEach(b => b.onclick = () => editar(r.find(x => x.id === Number(b.dataset.e))));
};

// ---------------------------------------------------------------- AUDITORÍA
RENDER.auditoria = async c => {
  const desde = c.dataset.desde || primeroDeMes();
  const r = await GET(`/api/auditoria?desde=${desde}`);
  c.innerHTML = `<div class="section-head"><span class="muted">Desde</span><input type="date" class="input" id="a-d" value="${desde}" style="width:auto"></div>` + tabla([
    { t: 'Fecha', f: x => `<span class="faint">${esc(x.creado_en || x.fecha || '')}</span>` }, { t: 'Operación', f: x => `<span class="badge red">${esc(x.operacion || '')}</span>` },
    { t: 'Cuenta', f: x => x.order_id ? '#' + x.order_id : '' }, { t: 'Pidió', f: x => `${esc(x.solicitado_por || '')} <span class="faint">${esc(x.rol_solicitante || '')}</span>` },
    { t: 'Autorizó', f: x => esc(x.autorizado_por || '') }, { t: 'Motivo', f: x => esc(x.motivo || '') },
    { t: 'Detalle', f: x => `<span class="faint" style="font-size:12.5px">${esc(x.detalle || '')}</span>` }], r, 'Sin operaciones delicadas en el período');
  $('#a-d').onchange = e => { c.dataset.desde = e.target.value; refrescar(); };
};

// ---------------------------------------------------------------- CONFIGURACIÓN
RENDER.config = async c => {
  const [cfg, fac, imp] = await Promise.all([GET('/api/admin/config'), GET('/api/factura/config'), GET('/api/impresion')]);
  c.innerHTML = `<div class="panel" style="margin-bottom:14px"><h4>🖨 Impresora de tickets (en la PC de la barra)</h4>
      ${imp.disponible ? '' : `<p style="color:var(--amber);margin-top:0">${esc(imp.motivo)}</p>`}
      <div class="grid2"><div class="field"><label>Impresora</label><select class="input" id="im-n"${imp.disponible ? '' : ' disabled'}>
        <option value="">Predeterminada de Windows</option>${[...new Set([...(imp.impresora ? [imp.impresora] : []), ...imp.impresoras])].map(n => `<option ${n === imp.impresora ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></div>
        <div class="field"><label>&nbsp;</label><label class="row" style="cursor:pointer"><input type="checkbox" id="im-a" ${imp.auto_al_cerrar ? 'checked' : ''}> Imprimir el recibo solo al cerrar cada cuenta</label></div></div>
      <div class="row"><button class="btn primary" id="im-s">Guardar</button><button class="btn" id="im-p"${imp.disponible ? '' : ' disabled'}>Imprimir prueba</button>
        <span class="faint" style="font-size:12.5px">Actual: ${esc(imp.impresora || '—')}</span></div></div>
    <div class="grid2">
    <div class="panel"><h4>General</h4><div id="cf-g"></div><button class="btn primary" id="cf-gs">Guardar</button></div>
    <div class="panel"><h4>Factura</h4><div id="cf-f"></div><button class="btn primary" id="cf-fs">Guardar</button></div></div>
    <div class="panel" style="margin-top:14px"><h4>Cupo semanal de crédito</h4>${tabla([{ t: 'Persona', f: x => `<b>${esc(x.nombre)}</b>` },
      { t: 'Cupo', r: 1, f: x => fmt$(x.cupo) }, { t: 'Consumido', r: 1, f: x => fmt$(x.consumido) }, { t: '', r: 1, f: x => `<button class="btn ghost sm" data-cupo="${esc(x.clave)}">✎</button>` }], cfg.cupos)}</div>
    <div class="panel" style="margin-top:14px"><h4>Recetas</h4><p class="muted" style="margin-top:0">Importa la plantilla de recetas (insumos por producto) desde Excel.</p>
      <label class="btn">⬆ Importar recetas<input type="file" accept=".xlsx" id="cf-rec" hidden></label></div>`;
  const g = $('#cf-g'), f = $('#cf-f');
  [{ name: 'billar_tarifa_hora', label: 'Tarifa del billar ($ por hora)', type: 'number', step: '0.5', value: cfg.billar_tarifa_hora },
   { name: 'hora_corte', label: 'Hora de corte del día de negocio', type: 'time', value: cfg.hora_corte },
   { name: 'inv_pedir_pin', label: 'Pedir PIN de admin en movimientos de inventario', type: 'checkbox', value: cfg.inv_pedir_pin },
   { name: 'carpeta_respaldo', label: 'Carpeta de respaldo al cerrar el día (en la PC del servidor)', value: cfg.carpeta_respaldo, placeholder: 'C:/RESPALDOCOUNTRYPOOLSISTEMA' }].forEach(x => g.appendChild(campo(x)));
  [{ name: 'alicuota', label: 'IVA %', type: 'number', value: fac.alicuota }, { name: 'igtf_activo', label: 'Cobrar IGTF', type: 'checkbox', value: fac.igtf_activo },
   { name: 'igtf_alicuota', label: 'IGTF %', type: 'number', value: fac.igtf_alicuota }, { name: 'telefono', label: 'Teléfono en la factura', value: fac.telefono },
   { name: 'mostrar_iva_ticket', label: 'Mostrar IVA en el ticket', type: 'checkbox', value: fac.mostrar_iva_ticket }].forEach(x => f.appendChild(campo(x)));
  const leer = (box, names) => Object.fromEntries(names.map(n => { const el = $(`[name="${n}"]`, box); return [n, el.type === 'checkbox' ? el.checked : el.type === 'number' ? Number(el.value) : el.value]; }));
  $('#cf-gs').onclick = async () => { try { await PUT('/api/admin/config', leer(g, ['billar_tarifa_hora', 'hora_corte', 'inv_pedir_pin', 'carpeta_respaldo'])); toast('Configuración guardada'); } catch (e) { errorUI(e); } };
  $('#cf-fs').onclick = async () => { try { await PUT('/api/factura/config', leer(f, ['alicuota', 'igtf_activo', 'igtf_alicuota', 'telefono', 'mostrar_iva_ticket'])); toast('Factura guardada'); } catch (e) { errorUI(e); } };
  $('#im-s').onclick = async () => {
    try { S.impresion = await PUT('/api/impresion', { impresora: $('#im-n').value, auto_al_cerrar: $('#im-a').checked }); toast('Impresora guardada'); refrescar(); } catch (e) { errorUI(e); }
  };
  $('#im-p').onclick = () => imprimirTicket(['COUNTRY POOL', 'PRUEBA DE IMPRESION', '-'.repeat(32), 'Si lees esto completo, la', 'impresora de tickets esta bien.', '-'.repeat(32), new Date().toLocaleString('es-VE')].join('\n'));
  $$('[data-cupo]', c).forEach(b => b.onclick = async () => {
    const v = await modal({ titulo: 'Cupo semanal', campos: [{ name: 'cupo_usd', label: 'Cupo en $', type: 'number', step: '1', required: true }], alAceptar: x => PUT(`/api/admin/cupos/${encodeURIComponent(b.dataset.cupo)}`, x) });
    if (v) refrescar();
  });
  $('#cf-rec').onchange = async e => {
    const archivo = e.target.files[0]; if (!archivo) return;
    const fd = () => { const f = new FormData(); f.append('archivo', archivo); return f; };
    try {
      const plan = await api('/api/admin/recetas/plantilla', { method: 'POST', body: fd() });   // primero solo el plan
      const resumen = typeof plan.resumen === 'string' ? plan.resumen : JSON.stringify(plan.resumen, null, 1);
      if (!await confirmar('Importar recetas', resumen, 'Aplicar')) return;
      await api('/api/admin/recetas/plantilla?aplicar=true', { method: 'POST', body: fd() });
      toast('Recetas importadas');
    } catch (er) { errorUI(er); } finally { e.target.value = ''; }
  };
};

// ---------------------------------------------------------------- promos (admin)
const DIAS = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'];
async function adminPromos() {
  const todas = await GET('/api/promos?todas=true');
  const box = h(`<div><div class="row" style="margin-bottom:10px"><div class="grow"></div><button class="btn sm" data-rep>📊 Reporte</button><button class="btn primary sm" data-new>＋ Nueva promo</button></div>
    ${tabla([{ t: 'Promo', f: x => `<b>${esc(x.nombre)}</b><div class="faint" style="font-size:12px">${esc(x.resumen)}</div>` },
    { t: 'Precio', r: 1, f: x => fmt$(x.precio_usd) }, { t: 'Estado', f: x => x.vigente ? '<span class="badge felt">Vigente</span>' : `<span class="badge">${esc(x.motivo_no_vigente || 'No vigente')}</span>` },
    { t: '', r: 1, f: x => `<button class="btn ghost sm" data-ed="${x.id}">✎</button><button class="btn ghost sm" data-del="${x.id}">🗑</button>` }], todas, 'No hay promociones')}</div>`);
  modal({ titulo: 'Administrar promociones', html: box, ok: false, cancelar: 'Cerrar', ancho: true,
    alMontar: (body, ctx) => {
      $('[data-new]', body).onclick = () => { ctx.cerrar(null); editarPromo(null); };
      $('[data-rep]', body).onclick = () => { ctx.cerrar(null); reportePromos(); };
      $$('[data-ed]', body).forEach(b => b.onclick = () => { ctx.cerrar(null); editarPromo(todas.find(x => x.id === Number(b.dataset.ed))); });
      $$('[data-del]', body).forEach(b => b.onclick = async () => {
        if (!await confirmar('Quitar promoción', 'Deja de estar disponible.', 'Quitar', true)) return;
        try { await DEL(`/api/admin/promos/${b.dataset.del}`); ctx.cerrar(null); toast('Promoción quitada'); refrescar(); } catch (e) { errorUI(e); } });
    } });
}
async function reportePromos() {
  try {
    const r = await GET(`/api/admin/promos/reporte?desde=${primeroDeMes()}&hasta=${hoyISO()}`);
    const filas = Array.isArray(r) ? r : (r.filas || r.promos || []);
    modal({ titulo: 'Promociones vendidas este mes', ok: false, cancelar: 'Cerrar', ancho: true,
      html: tabla([{ t: 'Promo', f: x => esc(x.nombre || x.promo || '') }, { t: 'Vendidas', r: 1, f: x => fmtNum(x.veces ?? x.cantidad ?? x.n ?? 0) },
        { t: 'Total', r: 1, f: x => `<span class="money">${fmt$(x.ingresos ?? x.total ?? 0)}</span>` }], filas, 'Sin ventas de promos en el mes') });
  } catch (e) { errorUI(e); }
}
async function editarPromo(p) {
  const elegibles = await GET('/api/admin/promos/elegibles');
  const prods = (Array.isArray(elegibles) ? elegibles : elegibles.productos || []).map(x => ({ id: x.id, nombre: x.name || x.nombre, cat: x.category || x.categoria || '' }));
  const opcionesHtml = prods.map(x => `<option value="${x.id}">${esc(x.nombre)}${x.cat ? ' · ' + esc(x.cat) : ''}</option>`).join('');
  const grupos = p ? p.grupos.map(g => ({ etiqueta: g.etiqueta, opciones: g.opciones.map(o => ({ product_id: o.product_id, cantidad: o.cantidad })) }))
    : [{ etiqueta: '', opciones: [{ product_id: prods[0]?.id, cantidad: 1 }] }];
  const dias = new Set(p ? p.dias_lista : []);
  const box = h(`<div>
    <div class="grid2"><div class="field"><label>Nombre</label><input class="input" data-f="nombre" value="${esc(p?.nombre || '')}"></div>
      <div class="field"><label>Precio $</label><input class="input" type="number" step="0.01" data-f="precio" value="${p?.precio_usd ?? ''}"></div></div>
    <div class="grid2"><div class="field"><label>Minutos de billar incluidos (0 = sin billar)</label><input class="input" type="number" step="30" data-f="minutos" value="${p?.minutos ?? 0}"></div>
      <div class="field"><label>Descripción</label><input class="input" data-f="descripcion" value="${esc(p?.descripcion || '')}"></div></div>
    <div class="field"><label>Días (ninguno marcado = todos los días)</label><div class="chips" data-dias>${DIAS.map((d, i) => `<button type="button" class="chip ${dias.has(i) ? 'on' : ''}" data-d="${i}">${d}</button>`).join('')}</div></div>
    <div class="grid2"><div class="field"><label>Desde (opcional)</label><input class="input" type="date" data-f="desde" value="${esc(p?.desde || '')}"></div>
      <div class="field"><label>Hasta (opcional)</label><input class="input" type="date" data-f="hasta" value="${esc(p?.hasta || '')}"></div></div>
    <label class="row" style="margin-bottom:12px;cursor:pointer"><input type="checkbox" data-f="activa" ${!p || p.activa ? 'checked' : ''}> Activa</label>
    <div class="field"><label>Qué incluye · cada grupo con varias opciones es "elige uno"</label></div><div data-g></div>
    <button type="button" class="btn sm" data-addg>＋ Agregar grupo</button></div>`);
  $$('[data-d]', box).forEach(b => b.onclick = () => { const i = Number(b.dataset.d); dias.has(i) ? dias.delete(i) : dias.add(i); b.classList.toggle('on'); });
  const pintar = () => {
    $('[data-g]', box).innerHTML = grupos.map((g, gi) => `<div class="panel" style="padding:10px;margin-bottom:8px">
      <div class="row" style="margin-bottom:6px"><input class="input grow" placeholder="Nombre del grupo (ej. Cerveza)" value="${esc(g.etiqueta)}" data-ge="${gi}">
        <button type="button" class="btn ghost sm" data-gx="${gi}">Quitar grupo</button></div>
      ${g.opciones.map((o, oi) => `<div class="payline" style="margin-bottom:4px"><select class="input grow" data-op="${gi}:${oi}">${opcionesHtml}</select>
        <input class="input" type="number" step="0.5" min="0" value="${o.cantidad}" data-oq="${gi}:${oi}" style="width:80px"><button type="button" class="btn ghost sm" data-ox="${gi}:${oi}">✕</button></div>`).join('')}
      <button type="button" class="btn ghost sm" data-addo="${gi}">＋ opción</button></div>`).join('');
    const par = v => v.split(':').map(Number);
    $$('[data-ge]', box).forEach(i => i.oninput = () => { grupos[i.dataset.ge].etiqueta = i.value; });
    $$('[data-gx]', box).forEach(b => b.onclick = () => { grupos.splice(Number(b.dataset.gx), 1); pintar(); });
    $$('[data-op]', box).forEach(sel => { const [g, o] = par(sel.dataset.op); sel.value = grupos[g].opciones[o].product_id; sel.onchange = () => { grupos[g].opciones[o].product_id = Number(sel.value); }; });
    $$('[data-oq]', box).forEach(i => { const [g, o] = par(i.dataset.oq); i.oninput = () => { grupos[g].opciones[o].cantidad = Number(i.value || 0); }; });
    $$('[data-ox]', box).forEach(b => b.onclick = () => { const [g, o] = par(b.dataset.ox); grupos[g].opciones.splice(o, 1); pintar(); });
    $$('[data-addo]', box).forEach(b => b.onclick = () => {
      const g = grupos[Number(b.dataset.addo)];
      const libre = prods.find(x => !g.opciones.some(o => o.product_id === x.id));   // no repetir producto en el grupo
      g.opciones.push({ product_id: (libre || prods[0])?.id, cantidad: 1 }); pintar();
    });
  };
  $('[data-addg]', box).onclick = () => { grupos.push({ etiqueta: '', opciones: [{ product_id: prods[0]?.id, cantidad: 1 }] }); pintar(); };
  pintar();
  const f = k => $(`[data-f="${k}"]`, box);
  const v = await modal({ titulo: p ? `Editar ${p.nombre}` : 'Nueva promoción', html: box, ancho: true, ok: 'Guardar promo',
    alAceptar: () => {
      const datos = { nombre: f('nombre').value.trim(), precio: Number(f('precio').value), minutos: Number(f('minutos').value || 0), descripcion: f('descripcion').value.trim(),
        dias: [...dias].sort(), desde: f('desde').value || null, hasta: f('hasta').value || null, activa: f('activa').checked,
        grupos: grupos.map(g => ({ etiqueta: g.etiqueta.trim(), opciones: g.opciones.filter(o => o.product_id && o.cantidad > 0) })).filter(g => g.opciones.length) };
      if (!datos.nombre) throw new Error('Falta el nombre');
      if (!(datos.precio > 0)) throw new Error('Falta el precio');
      if (!datos.grupos.length && !datos.minutos) throw new Error('La promo tiene que incluir algún producto o minutos de billar');
      return p ? PUT(`/api/admin/promos/${p.id}`, datos) : POST('/api/admin/promos', datos);
    } });
  if (v) { toast('Promoción guardada'); refrescar(); }
}
