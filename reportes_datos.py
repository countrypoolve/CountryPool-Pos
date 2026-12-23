"""Copia de la parte de DATOS y EXPORTACION de v4_reportes.py (Centro de Reportes del escritorio), sin pantallas:
datos_reporte, datos_por_cobrar, exportar_excel_reporte, generar_pdf_reporte, generar_pdf_estado_cuenta..."""
from __future__ import annotations

import math
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from typing import Callable, Optional

import models
import models_ext


def fmt_money(v: float) -> str:   # (v4_common)
    return f"${v:,.2f}"


def fmt_bs(v: float) -> str:      # (v4_common)
    return f"Bs {v:,.2f}"


FUENTE = "Segoe UI"
CAT_CRONOMETRO = "CONTROL DE MESAS (CRONÓMETRO)"
CAT_BILLAR = "BILLAR"
NOMBRE_CRONOMETRO = "Tiempo de billar (cronómetro)"
SIN_MESERO = "(sin mesero)"
DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

MONEDAS = {
    "$ + Bs (BCV)": "bcv",
    "Solo $": "usd",
    "$ + Bs (EUR)": "eur",
}

# Colores de las series (meseros / categorias).
COLORES_SERIE = ["#b8842f", "#1f6b4a", "#2f5f9e", "#b23b2e", "#7a5fa0", "#2a8c9a", "#e08a1f", "#c2577a"]
COLOR_OTROS = "#8b95a1"


# ===========================================================================
#  Utilidades puras
# ===========================================================================

def _parse_fecha(s: str) -> date:
    return datetime.strptime((s or "").strip(), "%Y-%m-%d").date()


def _iso(d: date) -> str:
    return d.strftime("%Y-%m-%d")


def rango_atajo(nombre: str, hoy: str) -> tuple[str, str]:
    """(desde, hasta) para un atajo: 'hoy', 'semana', 'mes', 'mes_pasado', '7dias'."""
    h = _parse_fecha(hoy)
    if nombre == "hoy":
        return _iso(h), _iso(h)
    if nombre == "semana":
        return _iso(h - timedelta(days=h.weekday())), _iso(h)
    if nombre == "mes":
        return _iso(h.replace(day=1)), _iso(h)
    if nombre == "mes_pasado":
        fin = h.replace(day=1) - timedelta(days=1)
        return _iso(fin.replace(day=1)), _iso(fin)
    if nombre == "7dias":
        return _iso(h - timedelta(days=6)), _iso(h)
    raise ValueError(f"Atajo desconocido: {nombre}")


def _norm_mesero(m) -> str:
    return (m or "").strip() or SIN_MESERO


def _cat_efectiva(cat) -> str:
    """El cronometro de billar se reporta como BILLAR."""
    cat = (cat or "").strip()
    if cat == CAT_CRONOMETRO:
        return CAT_BILLAR
    return cat or "(sin categoría)"


def _es_cronometro(cat) -> bool:
    return (cat or "").strip() == CAT_CRONOMETRO


def _pct(parte: float, total: float) -> float:
    return (parte / total * 100.0) if total else 0.0


def _fmt_cant(q: float) -> str:
    return f"{q:,.0f}" if abs(q - round(q)) < 1e-9 else f"{q:,.1f}"


def _fmt_fecha_corta(iso: str) -> str:
    try:
        d = _parse_fecha(iso)
        return f"{d.day:02d}/{d.month:02d}"
    except ValueError:
        return iso or ""


def _fmt_fecha_larga(iso: str) -> str:
    try:
        d = _parse_fecha(iso)
        return f"{d.day:02d}/{d.month:02d}/{d.year}"
    except ValueError:
        return iso or ""


def _dias_entre(fecha_iso: str, hoy: str) -> int:
    try:
        return max(0, (_parse_fecha(hoy) - _parse_fecha(fecha_iso)).days)
    except ValueError:
        return 0


def _filas_ventas(conn, desde: str, hasta: str):
    """Renglones de las cuentas PAGADAS del rango (una fila por item; las cuentas sin
    items aparecen una vez con producto NULL)."""
    return conn.execute(
        "SELECT o.id AS oid, o.mesero AS mesero, d.the_date AS fecha, "
        "       d.exchange_rate AS bcv, d.exchange_rate_eur AS eur, "
        "       p.category AS cat, p.name AS nombre, i.quantity AS qty, i.unit_price AS precio "
        "FROM orders o JOIN days d ON d.id = o.day_id "
        "LEFT JOIN order_items i ON i.order_id = o.id "
        "LEFT JOIN products p ON p.id = i.product_id "
        "WHERE o.status = ? AND d.the_date >= ? AND d.the_date <= ? "
        "ORDER BY d.the_date, o.id, i.id",
        (models.STATUS_PAGADA, desde, hasta),
    ).fetchall()


def _total_ventas(conn, desde: str, hasta: str, mesero: Optional[str], categoria: Optional[str]) -> float:
    total = 0.0
    for r in _filas_ventas(conn, desde, hasta):
        if mesero and _norm_mesero(r["mesero"]) != mesero:
            continue
        if r["qty"] is None:
            continue
        if categoria and _cat_efectiva(r["cat"]) != categoria:
            continue
        total += float(r["qty"]) * float(r["precio"] or 0)
    return total


def opciones_filtros(conn, desde: str, hasta: str) -> dict:
    """Valores para los combos: meseros que tienen cuentas (no canceladas) en el rango y
    categorias del catalogo (el cronometro se muestra como BILLAR)."""
    meseros = sorted({
        _norm_mesero(r["mesero"]) for r in conn.execute(
            "SELECT o.mesero FROM orders o JOIN days d ON d.id = o.day_id "
            "WHERE o.status != ? AND d.the_date >= ? AND d.the_date <= ?",
            (models.STATUS_CANCELADA, desde, hasta)).fetchall()
    }, key=str.upper)
    cats = sorted({_cat_efectiva(c) for c in models.list_categories(conn)}, key=str.upper)
    return {"meseros": meseros, "categorias": cats}


def datos_reporte(conn, desde: str, hasta: str, mesero: Optional[str] = None,
                  categoria: Optional[str] = None, hoy: Optional[str] = None) -> dict:
    """Todo lo que muestran la pantalla, el Excel y el PDF del Centro de reportes.

    `desde` / `hasta`: 'AAAA-MM-DD' inclusive. `mesero` / `categoria`: None (o 'Todos' /
    'Todas') = sin filtro. `hoy` permite fijar la fecha de referencia (por defecto la
    fecha de negocio actual) para la antiguedad de las cuentas por cobrar.

    Con filtro de categoria, solo se suman los renglones de esa categoria (y "Cuentas" son
    las cuentas que tienen al menos uno). Gastos y Por cobrar no dependen de los filtros
    de mesero/categoria.
    """
    d0, d1 = _parse_fecha(desde), _parse_fecha(hasta)
    if d1 < d0:
        raise ValueError("La fecha 'hasta' no puede ser anterior a 'desde'.")
    if mesero in ("Todos", ""):
        mesero = None
    if categoria in ("Todas", ""):
        categoria = None
    hoy = hoy or models.fecha_negocio(conn)
    bcv_hoy, eur_hoy = models_ext.tasas_vigentes(conn)

    # --- ventas del rango -------------------------------------------------
    por_dia: dict[str, dict] = {}
    por_mesero: dict[str, dict] = {}
    por_producto: dict[tuple, dict] = {}
    por_cat: dict[str, dict] = {}
    ordenes_vistas: set[int] = set()
    ordenes_por_mesero: dict[str, set] = {}
    ordenes_por_dia: dict[str, set] = {}
    billar_usd = billar_bs_bcv = billar_bs_eur = 0.0
    horas_directas = 0.0
    cronometro_usd = 0.0
    ventas = ventas_bs_bcv = ventas_bs_eur = 0.0

    for r in _filas_ventas(conn, desde, hasta):
        m = _norm_mesero(r["mesero"])
        if mesero and m != mesero:
            continue
        tiene_item = r["qty"] is not None
        cat = _cat_efectiva(r["cat"]) if tiene_item else None
        if categoria and (not tiene_item or cat != categoria):
            continue
        oid, fecha = r["oid"], r["fecha"]
        bcv = float(r["bcv"] or 0) or bcv_hoy
        eur = float(r["eur"] or 0) or eur_hoy
        dia = por_dia.setdefault(fecha, {"fecha": fecha, "total": 0.0, "por_mesero": {},
                                         "billar": 0.0, "tasa_bcv": bcv, "tasa_eur": eur})
        if oid not in ordenes_vistas:
            ordenes_vistas.add(oid)
            ordenes_por_mesero.setdefault(m, set()).add(oid)
            ordenes_por_dia.setdefault(fecha, set()).add(oid)
        por_mesero.setdefault(m, {"mesero": m, "total": 0.0})
        if not tiene_item:
            continue
        monto = float(r["qty"]) * float(r["precio"] or 0)
        qty = float(r["qty"])
        ventas += monto
        ventas_bs_bcv += monto * bcv
        ventas_bs_eur += monto * eur
        dia["total"] += monto
        dia["por_mesero"][m] = dia["por_mesero"].get(m, 0.0) + monto
        por_mesero[m]["total"] += monto
        nombre = NOMBRE_CRONOMETRO if _es_cronometro(r["cat"]) else (r["nombre"] or "(producto eliminado)")
        pp = por_producto.setdefault((nombre, cat), {"nombre": nombre, "categoria": cat, "cantidad": 0.0,
                                                     "total": 0.0, "cronometro": _es_cronometro(r["cat"])})
        pp["cantidad"] += qty
        pp["total"] += monto
        pc = por_cat.setdefault(cat, {"categoria": cat, "total": 0.0, "cantidad": 0.0})
        pc["total"] += monto
        pc["cantidad"] += qty
        if cat == CAT_BILLAR:
            billar_usd += monto
            billar_bs_bcv += monto * bcv
            billar_bs_eur += monto * eur
            dia["billar"] += monto
            if _es_cronometro(r["cat"]):
                cronometro_usd += monto
            else:
                nom = (r["nombre"] or "").strip().upper()
                if nom == "HORA":
                    horas_directas += qty
                elif nom == "30 MIN":
                    horas_directas += 0.5 * qty

    # horas del cronometro: el monto cobrado dividido entre el precio de la HORA (aprox.)
    precio_hora = 0.0
    fila_hora = conn.execute(
        "SELECT id FROM products WHERE category = ? AND UPPER(name) = 'HORA' LIMIT 1", (CAT_BILLAR,)).fetchone()
    if fila_hora:
        try:
            precio_hora = float(models.get_current_price(conn, fila_hora["id"]) or 0)
        except Exception:
            precio_hora = 0.0
    horas = horas_directas
    if cronometro_usd > 0 and precio_hora > 0:
        horas += cronometro_usd / precio_hora
    horas_disponibles = (billar_usd == 0) or (cronometro_usd == 0) or precio_hora > 0 or horas_directas > 0
    horas_estimadas = cronometro_usd > 0

    n_cuentas = len(ordenes_vistas)
    # dias del rango (todos si el rango es corto; si no, solo los que tuvieron ventas)
    n_dias_rango = (d1 - d0).days + 1
    if n_dias_rango <= 45:
        for k in range(n_dias_rango):
            f = _iso(d0 + timedelta(days=k))
            if f not in por_dia:
                dia_row = conn.execute("SELECT exchange_rate, exchange_rate_eur FROM days WHERE the_date = ?", (f,)).fetchone()
                por_dia[f] = {"fecha": f, "total": 0.0, "por_mesero": {}, "billar": 0.0,
                              "tasa_bcv": float(dia_row["exchange_rate"] or 0) if dia_row else bcv_hoy,
                              "tasa_eur": float(dia_row["exchange_rate_eur"] or 0) if dia_row else eur_hoy}
    dias_lista = []
    for f in sorted(por_dia):
        d = por_dia[f]
        d["cuentas"] = len(ordenes_por_dia.get(f, ()))
        d["total_bs_bcv"] = d["total"] * (d["tasa_bcv"] or bcv_hoy)
        d["total_bs_eur"] = d["total"] * (d["tasa_eur"] or eur_hoy)
        dias_lista.append(d)

    meseros_lista = []
    for m, v in por_mesero.items():
        n = len(ordenes_por_mesero.get(m, ()))
        meseros_lista.append({"mesero": m, "cuentas": n, "total": v["total"],
                              "ticket": v["total"] / n if n else 0.0, "pct": _pct(v["total"], ventas)})
    meseros_lista.sort(key=lambda x: (-x["total"], x["mesero"].upper()))

    productos = sorted(por_producto.values(), key=lambda x: (-x["total"], x["nombre"].upper()))
    for p in productos:
        p["pct"] = _pct(p["total"], ventas)
    top = sorted((p for p in productos if not p["cronometro"]),
                 key=lambda x: (-x["cantidad"], -x["total"], x["nombre"].upper()))[:8]
    categorias = sorted(por_cat.values(), key=lambda x: (-x["total"], x["categoria"].upper()))
    for c in categorias:
        c["pct"] = _pct(c["total"], ventas)

    # --- periodo anterior de igual duracion ------------------------------
    d1p = d0 - timedelta(days=1)
    d0p = d1p - timedelta(days=n_dias_rango - 1)
    ventas_prev = _total_ventas(conn, _iso(d0p), _iso(d1p), mesero, categoria)
    variacion = ((ventas - ventas_prev) / ventas_prev * 100.0) if ventas_prev > 0 else None

    # --- gastos ------------------------------------------------------------
    try:
        gastos = float(models.gastos_total_rango(conn, desde, hasta) or 0)
    except Exception:
        gastos = 0.0
    # el margen solo tiene sentido sobre TODAS las ventas (los gastos no se pueden filtrar por mesero/categoria)
    margen = ((ventas - gastos) / ventas * 100.0) if (ventas > 0 and not mesero and not categoria) else None

    cobrar = datos_por_cobrar(conn, hoy)

    return {
        "desde": desde, "hasta": hasta, "mesero": mesero, "categoria": categoria, "hoy": hoy,
        "generado": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "tasa_bcv": bcv_hoy, "tasa_eur": eur_hoy, "moneda": "bcv",
        "periodo_anterior": (_iso(d0p), _iso(d1p)),
        "kpis": {
            "ventas": ventas, "ventas_bs_bcv": ventas_bs_bcv, "ventas_bs_eur": ventas_bs_eur,
            "ventas_prev": ventas_prev, "variacion_pct": variacion,
            "cuentas": n_cuentas, "ticket": ventas / n_cuentas if n_cuentas else 0.0,
            "billar_usd": billar_usd, "billar_bs_bcv": billar_bs_bcv, "billar_bs_eur": billar_bs_eur,
            "billar_horas": horas if horas_disponibles else None,
            "billar_horas_estimadas": horas_estimadas,
            "gastos": gastos, "gastos_bs_bcv": gastos * bcv_hoy, "gastos_bs_eur": gastos * eur_hoy,
            "margen_pct": margen,
            "por_cobrar": cobrar["saldo"], "por_cobrar_mayor15": cobrar["buckets"][2]["total"],
            "por_cobrar_bs_bcv": cobrar["saldo"] * bcv_hoy, "por_cobrar_bs_eur": cobrar["saldo"] * eur_hoy,
        },
        "por_dia": dias_lista,
        "meseros": meseros_lista,
        "productos": productos,
        "top_productos": top,
        "categorias": categorias,
        "cobrar": cobrar,
    }


def datos_por_cobrar(conn, hoy: Optional[str] = None) -> dict:
    """Cuentas a credito ABIERTAS agrupadas por cliente, con antiguedad en dias (hoy -
    fecha de la cuenta). Buckets: 0-7, 8-15 y mas de 15 dias."""
    hoy = hoy or models.fecha_negocio(conn)
    r = models_ext.resumen_cuentas_por_cobrar_por_cliente(conn)
    bcv, eur = r["tasa_bcv"], r["tasa_eur"]
    buckets = [{"clave": "0-7", "label": "0 a 7 días", "total": 0.0, "n": 0},
               {"clave": "8-15", "label": "8 a 15 días", "total": 0.0, "n": 0},
               {"clave": "+15", "label": "Más de 15 días", "total": 0.0, "n": 0}]
    clientes = []
    for g in r["clientes"]:
        cuentas = []
        for c in g["cuentas"]:
            if c.get("estado") != "PENDIENTE":
                continue
            saldo = float(c.get("saldo_usd") or 0)
            if saldo <= 0.005:
                continue
            dias = _dias_entre(c.get("fecha") or "", hoy)
            b = buckets[0] if dias <= 7 else (buckets[1] if dias <= 15 else buckets[2])
            b["total"] += saldo
            b["n"] += 1
            cuentas.append({"id": c["id"], "fecha": c.get("fecha") or "", "mesa": c.get("mesa") or "",
                            "mesero": c.get("mesero") or "", "total": float(c.get("total_usd") or 0),
                            "pagado": float(c.get("pagado_usd") or 0), "saldo": saldo, "dias": dias})
        if not cuentas:
            continue
        cuentas.sort(key=lambda c: (c["fecha"], c["id"]))
        saldo_c = sum(c["saldo"] for c in cuentas)
        clientes.append({
            "cliente": g["cliente"], "responsables": g["responsables"], "n": len(cuentas),
            "saldo": saldo_c, "saldo_bs_bcv": saldo_c * bcv, "saldo_bs_eur": saldo_c * eur,
            "dias_max": max(c["dias"] for c in cuentas), "cuentas": cuentas,
        })
    clientes.sort(key=lambda c: (-c["saldo"], c["cliente"].upper()))
    saldo = sum(c["saldo"] for c in clientes)
    return {"tasa_bcv": bcv, "tasa_eur": eur, "clientes": clientes, "saldo": saldo,
            "n_cuentas": sum(c["n"] for c in clientes), "buckets": buckets, "hoy": hoy}


def texto_estado_cuenta(cliente: dict, tasa_bcv: float, hoy: Optional[str] = None) -> str:
    """Resumen listo para pegar en WhatsApp (saldos en $ y en Bs a la tasa BCV)."""
    hoy = hoy or date.today().strftime("%Y-%m-%d")
    con_bs = tasa_bcv and tasa_bcv > 0
    lineas = ["*Estado de cuenta - Country Pool*", f"Cliente: {cliente['cliente']}",
              f"Fecha: {_fmt_fecha_larga(hoy)}", ""]
    for c in cliente["cuentas"]:
        mesa = f" {c['mesa']}" if c.get("mesa") else ""
        txt = (f"- {_fmt_fecha_larga(c['fecha'])}{mesa}: total {fmt_money(c['total'])}"
               f", abonado {fmt_money(c['pagado'])}, saldo {fmt_money(c['saldo'])}")
        if con_bs:
            txt += f" ({fmt_bs(c['saldo'] * tasa_bcv)})"
        lineas.append(txt)
    lineas.append("")
    saldo = sum(c["saldo"] for c in cliente["cuentas"])
    tot = f"*SALDO TOTAL: {fmt_money(saldo)}"
    if con_bs:
        tot += f" / {fmt_bs(saldo * tasa_bcv)}"
    lineas.append(tot + "*")
    if con_bs:
        lineas.append(f"(Tasa BCV: {tasa_bcv:,.2f} Bs por $)")
    return "\n".join(lineas)


# ===========================================================================
#  Exportacion a Excel
# ===========================================================================

def _bs_modo(datos: dict) -> Optional[str]:
    m = datos.get("moneda", "bcv")
    return m if m in ("bcv", "eur") else None


def _txt_filtros(datos: dict) -> str:
    return (f"Mesero: {datos.get('mesero') or 'Todos'}  |  Categoría: {datos.get('categoria') or 'Todas'}")


def exportar_excel_reporte(datos: dict, path: str) -> None:
    """Libro con las hojas Resumen, Por día, Por producto, Por mesero y Por cobrar."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    oro = PatternFill("solid", fgColor="B8842F")
    gris = PatternFill("solid", fgColor="E2E6EA")
    borde = Border(bottom=Side(style="thin", color="C7CDD3"))
    f_head = Font(bold=True, color="FFFFFF")
    f_tit = Font(bold=True, size=14, color="8A5F22")
    usd = '"$"#,##0.00'
    bsf = '"Bs" #,##0.00'
    pctf = '0.0"%"'
    k = datos["kpis"]
    bs = _bs_modo(datos)
    tasa_sufijo = {"bcv": "BCV", "eur": "EUR"}.get(bs or "", "")

    wb = Workbook()

    def hoja(titulo, primero=False):
        ws = wb.active if primero else wb.create_sheet()
        ws.title = titulo
        return ws

    def encabezado(ws, fila, cols):
        for j, t in enumerate(cols, 1):
            c = ws.cell(row=fila, column=j, value=t)
            c.fill, c.font = oro, f_head
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def anchos(ws, valores):
        for j, w in enumerate(valores, 1):
            ws.column_dimensions[get_column_letter(j)].width = w

    def titulo_hoja(ws, texto):
        ws["A1"] = texto
        ws["A1"].font = f_tit
        ws["A2"] = f"Período: {_fmt_fecha_larga(datos['desde'])} al {_fmt_fecha_larga(datos['hasta'])}   |   {_txt_filtros(datos)}"
        ws["A2"].font = Font(italic=True, color="5B6572")

    # --- Resumen ------------------------------------------------------------
    ws = hoja("Resumen", primero=True)
    titulo_hoja(ws, "Country Pool - Centro de reportes")
    ws["A3"] = f"Generado: {datos['generado']}   |   Tasa BCV: {datos['tasa_bcv']:,.2f}   |   Tasa EUR: {datos['tasa_eur']:,.2f}"
    ws["A3"].font = Font(italic=True, color="5B6572")
    encabezado(ws, 5, ["Indicador", "Valor ($)", "Valor (Bs " + tasa_sufijo + ")" if bs else "", "Detalle"])
    var = k["variacion_pct"]
    horas = k["billar_horas"]
    filas = [
        ("Ventas (cuentas pagadas)", k["ventas"], k.get(f"ventas_bs_{bs}") if bs else None,
         (f"{var:+.1f}% vs. período anterior ({_fmt_fecha_larga(datos['periodo_anterior'][0])} al "
          f"{_fmt_fecha_larga(datos['periodo_anterior'][1])})" if var is not None else "Sin período anterior comparable")),
        ("Cuentas pagadas", k["cuentas"], None, f"Ticket promedio ${k['ticket']:,.2f}"),
        ("Ticket promedio", k["ticket"], None, ""),
        ("Billar", k["billar_usd"], k.get(f"billar_bs_{bs}") if bs else None,
         ("Horas jugadas: " + (f"{horas:,.1f}" + (" (aprox.)" if k["billar_horas_estimadas"] else "")) if horas is not None
          else "Horas no disponibles")),
        ("Gastos del rango", k["gastos"], k.get(f"gastos_bs_{bs}") if bs else None,
         f"Margen estimado: {k['margen_pct']:.1f}%" if k["margen_pct"] is not None else "Margen: no disponible (sin ventas o con filtros)"),
        ("Por cobrar (crédito pendiente, hoy)", k["por_cobrar"], k.get(f"por_cobrar_bs_{bs}") if bs else None,
         f"Con más de 15 días: ${k['por_cobrar_mayor15']:,.2f}"),
    ]
    for i, (nom, v, vbs, det) in enumerate(filas, 6):
        ws.cell(row=i, column=1, value=nom).font = Font(bold=True)
        c = ws.cell(row=i, column=2, value=v)
        c.number_format = "0" if nom == "Cuentas pagadas" else usd
        if vbs is not None:
            ws.cell(row=i, column=3, value=vbs).number_format = bsf
        ws.cell(row=i, column=4, value=det)
        for j in range(1, 5):
            ws.cell(row=i, column=j).border = borde
    fila = 6 + len(filas) + 1
    ws.cell(row=fila, column=1, value="Por categoría").font = Font(bold=True, color="8A5F22")
    encabezado(ws, fila + 1, ["Categoría", "Ventas ($)", "Cantidad", "% del total"])
    for i, c in enumerate(datos["categorias"], fila + 2):
        ws.cell(row=i, column=1, value=c["categoria"])
        ws.cell(row=i, column=2, value=c["total"]).number_format = usd
        ws.cell(row=i, column=3, value=c["cantidad"]).number_format = "#,##0.##"
        ws.cell(row=i, column=4, value=c["pct"]).number_format = pctf
    anchos(ws, [38, 16, 18, 70])

    # --- Por día --------------------------------------------------------------
    ws = hoja("Por día")
    titulo_hoja(ws, "Ventas por día")
    meseros = [m["mesero"] for m in datos["meseros"]]
    cols = ["Fecha", "Cuentas", "Ventas ($)"] + ([f"Ventas (Bs {tasa_sufijo})"] if bs else []) + ["Tasa"] * (1 if bs else 0) \
        + [f"{m} ($)" for m in meseros]
    encabezado(ws, 4, cols)
    r0 = 5
    for i, d in enumerate(datos["por_dia"], r0):
        ws.cell(row=i, column=1, value=d["fecha"])
        ws.cell(row=i, column=2, value=d["cuentas"])
        ws.cell(row=i, column=3, value=d["total"]).number_format = usd
        j = 4
        if bs:
            ws.cell(row=i, column=j, value=d[f"total_bs_{bs}"]).number_format = bsf
            ws.cell(row=i, column=j + 1, value=d[f"tasa_{bs}"]).number_format = "#,##0.00"
            j += 2
        for m in meseros:
            ws.cell(row=i, column=j, value=d["por_mesero"].get(m, 0.0)).number_format = usd
            j += 1
    ult = r0 + len(datos["por_dia"])
    ws.cell(row=ult, column=1, value="TOTAL").font = Font(bold=True)
    ws.cell(row=ult, column=2, value=sum(d["cuentas"] for d in datos["por_dia"])).font = Font(bold=True)
    c = ws.cell(row=ult, column=3, value=k["ventas"])
    c.number_format, c.font = usd, Font(bold=True)
    j = 4
    if bs:
        c = ws.cell(row=ult, column=j, value=k[f"ventas_bs_{bs}"])
        c.number_format, c.font = bsf, Font(bold=True)
        j += 2
    for m in datos["meseros"]:
        c = ws.cell(row=ult, column=j, value=m["total"])
        c.number_format, c.font = usd, Font(bold=True)
        j += 1
    for j in range(1, len(cols) + 1):
        ws.cell(row=ult, column=j).fill = gris
    ws.freeze_panes = "A5"
    anchos(ws, [13, 10, 14] + ([18, 10] if bs else []) + [16] * len(meseros))

    # --- Por producto -----------------------------------------------------------
    ws = hoja("Por producto")
    titulo_hoja(ws, "Ventas por producto")
    encabezado(ws, 4, ["Producto", "Categoría", "Cantidad", "Ventas ($)", "% del total"])
    for i, p in enumerate(datos["productos"], 5):
        ws.cell(row=i, column=1, value=p["nombre"])
        ws.cell(row=i, column=2, value=p["categoria"])
        ws.cell(row=i, column=3, value=p["cantidad"]).number_format = "#,##0.##"
        ws.cell(row=i, column=4, value=p["total"]).number_format = usd
        ws.cell(row=i, column=5, value=p["pct"]).number_format = pctf
    ult = 5 + len(datos["productos"])
    ws.cell(row=ult, column=1, value="TOTAL").font = Font(bold=True)
    c = ws.cell(row=ult, column=4, value=sum(p["total"] for p in datos["productos"]))
    c.number_format, c.font = usd, Font(bold=True)
    for j in range(1, 6):
        ws.cell(row=ult, column=j).fill = gris
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:E{max(5, ult - 1)}"
    anchos(ws, [40, 34, 12, 14, 12])

    # --- Por mesero --------------------------------------------------------------
    ws = hoja("Por mesero")
    titulo_hoja(ws, "Ventas por mesero")
    encabezado(ws, 4, ["Mesero", "Cuentas", "Ventas ($)", "Ticket promedio ($)", "% del total"])
    for i, m in enumerate(datos["meseros"], 5):
        ws.cell(row=i, column=1, value=m["mesero"])
        ws.cell(row=i, column=2, value=m["cuentas"])
        ws.cell(row=i, column=3, value=m["total"]).number_format = usd
        ws.cell(row=i, column=4, value=m["ticket"]).number_format = usd
        ws.cell(row=i, column=5, value=m["pct"]).number_format = pctf
    ult = 5 + len(datos["meseros"])
    ws.cell(row=ult, column=1, value="TOTAL").font = Font(bold=True)
    ws.cell(row=ult, column=2, value=sum(m["cuentas"] for m in datos["meseros"])).font = Font(bold=True)
    c = ws.cell(row=ult, column=3, value=sum(m["total"] for m in datos["meseros"]))
    c.number_format, c.font = usd, Font(bold=True)
    for j in range(1, 6):
        ws.cell(row=ult, column=j).fill = gris
    anchos(ws, [28, 10, 14, 20, 12])

    # --- Por cobrar ----------------------------------------------------------------
    ws = hoja("Por cobrar")
    cob = datos["cobrar"]
    ws["A1"] = "Cuentas por cobrar (crédito pendiente)"
    ws["A1"].font = f_tit
    ws["A2"] = f"Al {_fmt_fecha_larga(cob['hoy'])}  |  Tasa BCV {cob['tasa_bcv']:,.2f}  |  no depende de los filtros"
    ws["A2"].font = Font(italic=True, color="5B6572")
    encabezado(ws, 4, ["Antigüedad", "Cuentas", "Saldo ($)"])
    for i, b in enumerate(cob["buckets"], 5):
        ws.cell(row=i, column=1, value=b["label"])
        ws.cell(row=i, column=2, value=b["n"])
        ws.cell(row=i, column=3, value=b["total"]).number_format = usd
    encabezado(ws, 9, ["Cliente", "Cuentas", "Saldo ($)", "Saldo (Bs BCV)", "Saldo más antiguo (días)"])
    fila = 10
    for c in cob["clientes"]:
        ws.cell(row=fila, column=1, value=c["cliente"]).font = Font(bold=True)
        ws.cell(row=fila, column=2, value=c["n"])
        ws.cell(row=fila, column=3, value=c["saldo"]).number_format = usd
        ws.cell(row=fila, column=4, value=c["saldo_bs_bcv"]).number_format = bsf
        ws.cell(row=fila, column=5, value=c["dias_max"])
        fila += 1
    ws.cell(row=fila, column=1, value="TOTAL").font = Font(bold=True)
    ws.cell(row=fila, column=2, value=cob["n_cuentas"]).font = Font(bold=True)
    c = ws.cell(row=fila, column=3, value=cob["saldo"])
    c.number_format, c.font = usd, Font(bold=True)
    c = ws.cell(row=fila, column=4, value=cob["saldo"] * cob["tasa_bcv"])
    c.number_format, c.font = bsf, Font(bold=True)
    for j in range(1, 6):
        ws.cell(row=fila, column=j).fill = gris
    fila += 2
    ws.cell(row=fila, column=1, value="Detalle por cuenta").font = Font(bold=True, color="8A5F22")
    encabezado(ws, fila + 1, ["Cliente", "Fecha", "Mesa", "Total ($)", "Pagado ($)", "Saldo ($)", "Días"])
    fila += 2
    for c in cob["clientes"]:
        for ct in c["cuentas"]:
            ws.cell(row=fila, column=1, value=c["cliente"])
            ws.cell(row=fila, column=2, value=ct["fecha"])
            ws.cell(row=fila, column=3, value=ct["mesa"])
            ws.cell(row=fila, column=4, value=ct["total"]).number_format = usd
            ws.cell(row=fila, column=5, value=ct["pagado"]).number_format = usd
            ws.cell(row=fila, column=6, value=ct["saldo"]).number_format = usd
            ws.cell(row=fila, column=7, value=ct["dias"])
            fila += 1
    anchos(ws, [28, 14, 16, 16, 24, 14, 8])

    wb.save(path)


# ===========================================================================
#  Exportacion a PDF
# ===========================================================================

def _estilos_pdf():
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    base = getSampleStyleSheet()
    return colors, {
        "titulo": ParagraphStyle("t", parent=base["Title"], fontName="Helvetica-Bold", fontSize=16,
                                 textColor=colors.HexColor("#8a5f22"), alignment=0, spaceAfter=2),
        "sub": ParagraphStyle("s", parent=base["Normal"], fontName="Helvetica", fontSize=8.5,
                              textColor=colors.HexColor("#5b6572"), spaceAfter=4),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=10.5,
                             textColor=colors.HexColor("#8a5f22"), spaceBefore=8, spaceAfter=3),
        "n": ParagraphStyle("n", parent=base["Normal"], fontName="Helvetica", fontSize=8),
        "kv": ParagraphStyle("kv", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=12, leading=14),
        "kl": ParagraphStyle("kl", parent=base["Normal"], fontName="Helvetica", fontSize=7.5,
                             textColor=colors.HexColor("#5b6572")),
    }


def _tabla_pdf(filas, anchos, colors, alinear_der=(), total=False, fuente=7.6):
    from reportlab.platypus import Table, TableStyle
    t = Table(filas, colWidths=anchos, repeatRows=1)
    est = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#b8842f")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), fuente),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#c7cdd3")),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for j in alinear_der:
        est.append(("ALIGN", (j, 0), (j, -1), "RIGHT"))
    if total and len(filas) > 1:
        est += [("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e6ea"))]
    t.setStyle(TableStyle(est))
    return t


def _trunc(s: str, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def generar_pdf_reporte(datos: dict, path: str) -> None:
    """PDF A4 con titulo, rango, KPIs y tablas (sin graficos)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    colors, st = _estilos_pdf()
    k = datos["kpis"]
    bs = _bs_modo(datos)
    suf = {"bcv": "BCV", "eur": "EUR"}.get(bs or "", "")
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm,
                            title="Country Pool - Centro de reportes", author="CountryPoolPOS")
    ancho = A4[0] - 28 * mm
    el = [Paragraph("Country Pool - Centro de reportes", st["titulo"]),
          Paragraph(f"Período: <b>{_fmt_fecha_larga(datos['desde'])}</b> al <b>{_fmt_fecha_larga(datos['hasta'])}</b>"
                    f" &nbsp;|&nbsp; {_txt_filtros(datos)}<br/>Generado: {datos['generado']}"
                    f" &nbsp;|&nbsp; Tasa BCV {datos['tasa_bcv']:,.2f} &nbsp;|&nbsp; Tasa EUR {datos['tasa_eur']:,.2f}",
                    st["sub"])]

    # KPIs
    var = k["variacion_pct"]
    horas = k["billar_horas"]
    kp = [
        ("VENTAS", fmt_money(k["ventas"]),
         (f"{var:+.1f}% vs. período anterior" if var is not None else "sin período anterior")
         + (f"<br/>{fmt_bs(k['ventas_bs_' + bs])}" if bs else "")),
        ("CUENTAS", str(k["cuentas"]), f"Ticket promedio {fmt_money(k['ticket'])}"),
        ("BILLAR", fmt_money(k["billar_usd"]),
         (f"{horas:,.1f} h" + (" (aprox.)" if k["billar_horas_estimadas"] else "") + " jugadas") if horas is not None else "horas no disponibles"),
        ("GASTOS", fmt_money(k["gastos"]),
         f"Margen est. {k['margen_pct']:.1f}%" if k["margen_pct"] is not None else "margen no disponible"),
        ("POR COBRAR", fmt_money(k["por_cobrar"]), f"+15 días: {fmt_money(k['por_cobrar_mayor15'])}"),
    ]
    celdas = [[Paragraph(f"{a}", st["kl"]) for a, _, _ in kp],
              [Paragraph(b, st["kv"]) for _, b, _ in kp],
              [Paragraph(c, st["kl"]) for _, _, c in kp]]
    t = Table(celdas, colWidths=[ancho / 5] * 5)
    t.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#c7cdd3")),
        ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e6ea")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f6f7f8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 2),
    ]))
    el += [t]

    # Por día
    el.append(Paragraph("Ventas por día", st["h2"]))
    cab = ["Fecha", "Cuentas", "Ventas ($)"] + ([f"Ventas (Bs {suf})"] if bs else [])
    filas = [cab]
    for d in datos["por_dia"]:
        f = [f"{_fmt_fecha_larga(d['fecha'])} {DIAS_SEMANA[_parse_fecha(d['fecha']).weekday()]}", d["cuentas"], f"{d['total']:,.2f}"]
        if bs:
            f.append(f"{d['total_bs_' + bs]:,.2f}")
        filas.append(f)
    tot = ["TOTAL", sum(d["cuentas"] for d in datos["por_dia"]), f"{k['ventas']:,.2f}"]
    if bs:
        tot.append(f"{k['ventas_bs_' + bs]:,.2f}")
    filas.append(tot)
    n = len(cab)
    anch = [ancho * 0.30, ancho * 0.12, ancho * 0.18] + ([ancho * 0.22] if bs else [])
    el.append(_tabla_pdf(filas, anch, colors, alinear_der=range(1, n), total=True))

    # Por mesero + por categoria
    el.append(Paragraph("Ventas por mesero", st["h2"]))
    filas = [["Mesero", "Cuentas", "Ventas ($)", "Ticket ($)", "%"]]
    for m in datos["meseros"]:
        filas.append([_trunc(m["mesero"], 30), m["cuentas"], f"{m['total']:,.2f}", f"{m['ticket']:,.2f}", f"{m['pct']:.1f}%"])
    el.append(_tabla_pdf(filas, [ancho * 0.36, ancho * 0.12, ancho * 0.18, ancho * 0.18, ancho * 0.12], colors, alinear_der=(1, 2, 3, 4)))

    el.append(Paragraph("Ventas por categoría", st["h2"]))
    filas = [["Categoría", "Cantidad", "Ventas ($)", "%"]]
    for c in datos["categorias"]:
        filas.append([_trunc(c["categoria"], 40), f"{c['cantidad']:,.1f}".rstrip("0").rstrip("."), f"{c['total']:,.2f}", f"{c['pct']:.1f}%"])
    el.append(_tabla_pdf(filas, [ancho * 0.46, ancho * 0.16, ancho * 0.20, ancho * 0.14], colors, alinear_der=(1, 2, 3)))

    el.append(Paragraph("Productos más vendidos (por ventas, top 25)", st["h2"]))
    filas = [["Producto", "Categoría", "Cantidad", "Ventas ($)", "%"]]
    for p in datos["productos"][:25]:
        filas.append([_trunc(p["nombre"], 34), _trunc(p["categoria"], 22), f"{p['cantidad']:,.1f}".rstrip("0").rstrip("."),
                      f"{p['total']:,.2f}", f"{p['pct']:.1f}%"])
    el.append(_tabla_pdf(filas, [ancho * 0.36, ancho * 0.24, ancho * 0.12, ancho * 0.16, ancho * 0.12], colors, alinear_der=(2, 3, 4)))
    if len(datos["productos"]) > 25:
        el.append(Paragraph(f"... y {len(datos['productos']) - 25} productos más (ver el Excel).", st["sub"]))

    # Por cobrar
    cob = datos["cobrar"]
    el.append(Paragraph(f"Cuentas por cobrar - antigüedad (al {_fmt_fecha_larga(cob['hoy'])})", st["h2"]))
    filas = [["Antigüedad"] + [b["label"] for b in cob["buckets"]] + ["Total"],
             ["Saldo ($)"] + [f"{b['total']:,.2f} ({b['n']})" for b in cob["buckets"]] + [f"{cob['saldo']:,.2f} ({cob['n_cuentas']})"]]
    el.append(_tabla_pdf(filas, [ancho * 0.16, ancho * 0.21, ancho * 0.21, ancho * 0.21, ancho * 0.21], colors, alinear_der=(1, 2, 3, 4)))
    el.append(Spacer(1, 4))
    filas = [["Cliente", "Cuentas", "Saldo ($)", "Saldo (Bs BCV)", "Más antiguo (días)"]]
    for c in cob["clientes"]:
        filas.append([_trunc(c["cliente"], 32), c["n"], f"{c['saldo']:,.2f}", f"{c['saldo_bs_bcv']:,.2f}", c["dias_max"]])
    if len(filas) == 1:
        filas.append(["(sin cuentas por cobrar)", "", "", "", ""])
    el.append(_tabla_pdf(filas, [ancho * 0.34, ancho * 0.12, ancho * 0.16, ancho * 0.20, ancho * 0.18], colors, alinear_der=(1, 2, 3, 4)))
    doc.build(el)


def generar_pdf_estado_cuenta(cliente: dict, path: str, tasa_bcv: float = 0.0, hoy: Optional[str] = None) -> None:
    """PDF A4 del estado de cuenta de un cliente (cuentas pendientes con saldo)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    colors, st = _estilos_pdf()
    hoy = hoy or date.today().strftime("%Y-%m-%d")
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=f"Estado de cuenta - {cliente['cliente']}", author="CountryPoolPOS")
    ancho = A4[0] - 32 * mm
    saldo = sum(c["saldo"] for c in cliente["cuentas"])
    el = [Paragraph("Country Pool - Estado de cuenta", st["titulo"]),
          Paragraph(f"Cliente: <b>{cliente['cliente']}</b> &nbsp;|&nbsp; Fecha: {_fmt_fecha_larga(hoy)}"
                    + (f" &nbsp;|&nbsp; Tasa BCV: {tasa_bcv:,.2f}" if tasa_bcv else ""), st["sub"]), Spacer(1, 6)]
    cab = ["Fecha", "Mesa", "Total ($)", "Pagado ($)", "Saldo ($)"] + (["Saldo (Bs BCV)"] if tasa_bcv else [])
    filas = [cab]
    for c in cliente["cuentas"]:
        f = [_fmt_fecha_larga(c["fecha"]), _trunc(c["mesa"], 22), f"{c['total']:,.2f}", f"{c['pagado']:,.2f}", f"{c['saldo']:,.2f}"]
        if tasa_bcv:
            f.append(f"{c['saldo'] * tasa_bcv:,.2f}")
        filas.append(f)
    tot = ["TOTAL", "", f"{sum(c['total'] for c in cliente['cuentas']):,.2f}",
           f"{sum(c['pagado'] for c in cliente['cuentas']):,.2f}", f"{saldo:,.2f}"]
    if tasa_bcv:
        tot.append(f"{saldo * tasa_bcv:,.2f}")
    filas.append(tot)
    anch = [0.16, 0.22, 0.14, 0.14, 0.14] + ([0.20] if tasa_bcv else [])
    s = sum(anch)
    el.append(_tabla_pdf(filas, [ancho * a / s for a in anch], colors, alinear_der=range(2, len(cab)), total=True, fuente=9))
    doc.build(el)


# ===========================================================================
