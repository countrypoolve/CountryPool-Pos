"""v9 — Referencia de pago (Pago móvil, Punto de venta, Zelle/USDT) y reporte «Pagos por tipo» con su factura.

* Tabla nueva `pagos_referencia` (payment_id -> referencia). NO se toca la tabla `payments`: la referencia
  queda ligada al pago; si el pago se borra (deshacer), la referencia deja de aparecer sola (JOIN).
* La referencia es OBLIGATORIA para PAGO_MOVIL_BS, PUNTO_VENTA_BS y USDT_ZELLE_USD (en efectivo no se pide).
* `pagos_por_tipo()` agrupa los pagos por tipo, con la cuenta y la factura de cada uno, subtotal por tipo y total.
* `exportar_excel()` arma el mismo reporte en Excel.

No importa `app` ni usa pantalla (los widgets están en v4_cobro / v4_reportes).
"""
from __future__ import annotations

import re
import sqlite3
from typing import Optional

import models
import models_ext

SCHEMA = """
CREATE TABLE IF NOT EXISTS pagos_referencia (
    payment_id INTEGER PRIMARY KEY REFERENCES payments(id),
    referencia TEXT NOT NULL,
    creado_en  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_pagos_referencia_ref ON pagos_referencia(referencia);
"""

METODOS_CON_REFERENCIA = ("PAGO_MOVIL_BS", "PUNTO_VENTA_BS", "USDT_ZELLE_USD")
ETIQUETA_REFERENCIA = {
    "PAGO_MOVIL_BS": "Referencia del pago móvil",
    "PUNTO_VENTA_BS": "Referencia / lote del punto",
    "USDT_ZELLE_USD": "Referencia (Zelle / hash USDT)",
}
MIN_REF, MAX_REF = 3, 60


class ReferenciaError(ValueError):
    """Error mostrable al usuario."""


# 🛠 Corrección (14/11/2026): la referencia apunta al pago (`REFERENCES payments(id)`), así que al QUITAR un pago que tenía
# referencia, la base lo rechazaba con «FOREIGN KEY constraint failed» (pasaba al quitar un pago, al reabrir una cuenta
# pagada y al eliminar una cuenta). Ahora, justo antes de que se borre un pago, este disparador guarda su referencia en
# el historial y la suelta, de modo que el pago se puede quitar por cualquier camino. No se pierde el dato.
SCHEMA_BORRADO = """
CREATE TABLE IF NOT EXISTS pagos_referencia_borradas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, payment_id INTEGER NOT NULL, order_id INTEGER, method TEXT, amount REAL,
    referencia TEXT NOT NULL, creado_en TEXT, borrado_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TRIGGER IF NOT EXISTS trg_pagos_referencia_al_borrar_pago
BEFORE DELETE ON payments
BEGIN
    INSERT INTO pagos_referencia_borradas (payment_id, order_id, method, amount, referencia, creado_en)
        SELECT OLD.id, OLD.order_id, OLD.method, OLD.amount, r.referencia, r.creado_en
        FROM pagos_referencia r WHERE r.payment_id = OLD.id;
    DELETE FROM pagos_referencia WHERE payment_id = OLD.id;
END;
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.executescript(SCHEMA_BORRADO)
    conn.commit()


def borradas(conn: sqlite3.Connection, order_id: Optional[int] = None) -> list[dict]:
    """Referencias de pagos que se quitaron (para auditoría)."""
    sql, args = "SELECT * FROM pagos_referencia_borradas", []
    if order_id is not None:
        sql += " WHERE order_id = ?"
        args.append(order_id)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def requiere(metodo: str) -> bool:
    return metodo in METODOS_CON_REFERENCIA


def normalizar(texto: Optional[str]) -> str:
    """Quita espacios sobrantes y pasa a MAYÚSCULAS (para comparar duplicadas)."""
    return re.sub(r"\s+", " ", (texto or "").strip()).upper()


def validar(metodo: str, texto: Optional[str]) -> str:
    """Devuelve la referencia normalizada ('' si el método no la pide y vino vacía). Lanza ReferenciaError."""
    ref = normalizar(texto)
    if not requiere(metodo):
        return ref
    if not ref:
        raise ReferenciaError("Escribe la referencia del pago (es obligatoria en este método).")
    if len(ref) < MIN_REF:
        raise ReferenciaError(f"La referencia es muy corta (mínimo {MIN_REF} caracteres).")
    if len(ref) > MAX_REF:
        raise ReferenciaError(f"La referencia es muy larga (máximo {MAX_REF} caracteres).")
    if not re.fullmatch(r"[A-Z0-9ÁÉÍÓÚÑ ._/#:\-]+", ref):
        raise ReferenciaError("La referencia solo puede llevar letras, números y - _ . / # :")
    return ref


def guardar(conn: sqlite3.Connection, payment_id: int, referencia: str) -> None:
    ref = normalizar(referencia)
    if not ref:
        return
    conn.execute("INSERT OR REPLACE INTO pagos_referencia (payment_id, referencia) VALUES (?, ?)", (payment_id, ref))
    conn.commit()


def obtener(conn: sqlite3.Connection, payment_id: int) -> str:
    r = conn.execute("SELECT referencia FROM pagos_referencia WHERE payment_id = ?", (payment_id,)).fetchone()
    return r["referencia"] if r else ""


def duplicada(conn: sqlite3.Connection, metodo: str, referencia: str, excluir_payment_id: Optional[int] = None) -> Optional[dict]:
    """Otro pago del MISMO método con la misma referencia (aviso de posible duplicado). Devuelve {payment_id, order_id} o None."""
    ref = normalizar(referencia)
    if not ref:
        return None
    r = conn.execute(
        "SELECT p.id AS payment_id, p.order_id AS order_id FROM pagos_referencia r JOIN payments p ON p.id = r.payment_id "
        "WHERE p.method = ? AND r.referencia = ? AND p.id <> ? ORDER BY p.id LIMIT 1",
        (metodo, ref, excluir_payment_id or -1)).fetchone()
    return dict(r) if r else None


def registrar_pago_con_referencia(conn: sqlite3.Connection, order_id: int, metodo: str, monto: float, referencia: str = "") -> int:
    """add_payment + referencia en un solo paso. Valida ANTES de registrar (si falta la referencia no se cobra)."""
    ref = validar(metodo, referencia)
    pid = models.add_payment(conn, order_id, metodo, float(monto))
    if ref:
        guardar(conn, pid, ref)
    return pid


# ---------------------------------------------------------------------------
# Reporte «Pagos por tipo»
# ---------------------------------------------------------------------------
def _tiene_tabla(conn: sqlite3.Connection, nombre: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (nombre,)).fetchone() is not None


def pagos_por_tipo(conn: sqlite3.Connection, desde: str, hasta: str, metodos: Optional[list[str]] = None) -> dict:
    """Pagos del rango (fecha del día de negocio de la cuenta), agrupados por método.

    Cada fila: fecha, pago_id, hora, referencia, cuenta, factura (Nº o ''), cliente, mesa, mesero, monto (moneda del
    método) y equiv_usd. Cada grupo trae n, total (en su moneda) y total_usd. No cuenta cuentas canceladas.
    """
    cond = "d.the_date >= ? AND d.the_date <= ? AND o.status <> ?"
    args: list = [desde, hasta, getattr(models, "STATUS_CANCELADA", "CANCELADA")]
    if metodos:
        cond += " AND p.method IN (%s)" % ",".join("?" * len(metodos))
        args += list(metodos)
    con_factura = _tiene_tabla(conn, "facturas")
    sql = (
        "SELECT p.id AS pago_id, p.method AS metodo, p.amount AS monto, p.created_at AS creado, o.id AS cuenta, "
        "       o.cliente AS cliente, o.mesa AS mesa, o.mesero AS mesero, o.status AS estado, d.the_date AS fecha, "
        "       d.exchange_rate AS bcv, COALESCE(r.referencia, '') AS referencia, "
        + ("COALESCE((SELECT f.numero FROM facturas f WHERE f.order_id = o.id AND f.estado <> 'ANULADA' ORDER BY f.id DESC LIMIT 1), 0) AS factura "
           if con_factura else "0 AS factura ")
        + "FROM payments p JOIN orders o ON o.id = p.order_id JOIN days d ON d.id = o.day_id "
        "LEFT JOIN pagos_referencia r ON r.payment_id = p.id "
        f"WHERE {cond} ORDER BY p.method, d.the_date, p.id")
    bcv_hoy, _eur = models_ext.tasas_vigentes(conn)
    grupos: dict[str, dict] = {}
    orden = [m[0] for m in models.PAYMENT_METHODS]
    for clave, etiqueta, moneda in models.PAYMENT_METHODS:
        if metodos and clave not in metodos:
            continue
        grupos[clave] = {"metodo": clave, "etiqueta": etiqueta, "moneda": moneda, "filas": [], "n": 0, "total": 0.0,
                         "total_usd": 0.0, "sin_referencia": 0}
    for r in conn.execute(sql, args):
        g = grupos.get(r["metodo"])
        if g is None:
            continue
        bcv = float(r["bcv"] or 0) or float(bcv_hoy or 0)
        monto = float(r["monto"])
        if g["moneda"] == "BS":
            equiv = (monto / bcv) if bcv > 0 else 0.0
        else:
            equiv = monto
        fila = {"fecha": r["fecha"], "hora": (r["creado"] or "")[11:16], "pago_id": r["pago_id"], "referencia": r["referencia"],
                "cuenta": r["cuenta"], "factura": int(r["factura"] or 0), "cliente": (r["cliente"] or "").strip(),
                "mesa": (r["mesa"] or "").strip(), "mesero": (r["mesero"] or "").strip(), "estado": r["estado"],
                "monto": monto, "equiv_usd": equiv, "bcv": bcv}
        g["filas"].append(fila)
        g["n"] += 1
        g["total"] += monto
        g["total_usd"] += equiv
        if requiere(r["metodo"]) and not r["referencia"]:
            g["sin_referencia"] += 1
    lista = [grupos[k] for k in orden if k in grupos]
    for g in lista:
        g["total"] = round(g["total"], 2)
        g["total_usd"] = round(g["total_usd"], 2)
    return {"desde": desde, "hasta": hasta, "grupos": lista, "n": sum(g["n"] for g in lista),
            "total_usd": round(sum(g["total_usd"] for g in lista), 2),
            "sin_referencia": sum(g["sin_referencia"] for g in lista),
            "con_facturas": con_factura}


def _txt_factura(n: int) -> str:
    return f"{n:06d}" if n else "—"


MODO_DETALLADO, MODO_TOTAL = "detallado", "total"


def exportar_excel(datos: dict, path: str, modos: Optional[dict] = None) -> None:
    """Excel: hoja «Pagos por tipo» (agrupada, con subtotales y total) y hoja «Totales».
    `modos` = {método: 'detallado' | 'total'} (por defecto todos detallados): en modo total el tipo sale en una sola
    línea con su total y no se listan sus pagos; cada tipo se elige sin afectar a los demás."""
    modos = modos or {}
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Pagos por tipo"
    oscuro = PatternFill("solid", fgColor="1F3B2F")
    dorado = PatternFill("solid", fgColor="E8B64C")
    gris = PatternFill("solid", fgColor="EEF0F2")
    blanco_b = Font(bold=True, color="FFFFFF")
    ws["A1"] = "COUNTRY POOL SPORT BAR, C.A. — Pagos por tipo de pago"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Del {datos['desde']} al {datos['hasta']}"
    cols = ["Fecha", "Hora", "Referencia", "Cuenta", "Factura Nº", "Cliente", "Mesa", "Mesero", "Monto", "Equiv. $"]
    fila = 4
    for g in datos["grupos"]:
        if not g["filas"]:
            continue
        simb = "Bs" if g["moneda"] == "BS" else "$"
        if modos.get(g["metodo"]) == MODO_TOTAL:
            ws.cell(fila, 1, f"{g['etiqueta']}  ({g['n']} pago(s)) — solo total")
            for c in range(1, len(cols) + 1):
                ws.cell(fila, c).fill = oscuro
                ws.cell(fila, c).font = blanco_b
            fila += 1
            ws.cell(fila, 8, f"Total {g['etiqueta']}")
            ws.cell(fila, 9, g["total"])
            ws.cell(fila, 10, g["total_usd"])
            for c in (8, 9, 10):
                ws.cell(fila, c).font = Font(bold=True)
                ws.cell(fila, c).fill = dorado
            ws.cell(fila, 9).number_format = "#,##0.00"
            ws.cell(fila, 10).number_format = "#,##0.00"
            fila += 2
            continue
        ws.cell(fila, 1, f"{g['etiqueta']}  ({g['n']} pago(s))")
        for c in range(1, len(cols) + 1):
            ws.cell(fila, c).fill = oscuro
            ws.cell(fila, c).font = blanco_b
        fila += 1
        for j, t in enumerate(cols, 1):
            cel = ws.cell(fila, j, t if t not in ("Monto",) else f"Monto ({simb})")
            cel.font = Font(bold=True)
            cel.fill = gris
        fila += 1
        for f in g["filas"]:
            vals = [f["fecha"], f["hora"], f["referencia"] or ("(falta)" if requiere(g["metodo"]) else ""), f["cuenta"],
                    _txt_factura(f["factura"]), f["cliente"], f["mesa"], f["mesero"], f["monto"], round(f["equiv_usd"], 2)]
            for j, v in enumerate(vals, 1):
                ws.cell(fila, j, v)
            ws.cell(fila, 9).number_format = "#,##0.00"
            ws.cell(fila, 10).number_format = "#,##0.00"
            fila += 1
        ws.cell(fila, 8, f"Total {g['etiqueta']}")
        ws.cell(fila, 9, g["total"])
        ws.cell(fila, 10, g["total_usd"])
        for c in (8, 9, 10):
            ws.cell(fila, c).font = Font(bold=True)
            ws.cell(fila, c).fill = dorado
        ws.cell(fila, 9).number_format = "#,##0.00"
        ws.cell(fila, 10).number_format = "#,##0.00"
        fila += 2
    ws.cell(fila, 8, "TOTAL GENERAL (equiv. $)")
    ws.cell(fila, 10, datos["total_usd"])
    for c in (8, 9, 10):
        ws.cell(fila, c).font = Font(bold=True, size=12)
        ws.cell(fila, c).fill = dorado
    ws.cell(fila, 10).number_format = "#,##0.00"
    for i, w in enumerate([12, 8, 24, 9, 12, 22, 12, 14, 14, 12], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A4"

    t = wb.create_sheet("Totales")
    t.append(["Tipo de pago", "Moneda", "Pagos", "Total (moneda del método)", "Equiv. $", "Sin referencia"])
    for c in range(1, 7):
        t.cell(1, c).font = Font(bold=True, color="FFFFFF")
        t.cell(1, c).fill = oscuro
    for g in datos["grupos"]:
        t.append([g["etiqueta"], "Bs" if g["moneda"] == "BS" else "$", g["n"], g["total"], g["total_usd"],
                  g["sin_referencia"] if requiere(g["metodo"]) else ""])
    t.append(["TOTAL", "", datos["n"], "", datos["total_usd"], datos["sin_referencia"]])
    for c in range(1, 7):
        t.cell(t.max_row, c).font = Font(bold=True)
        t.cell(t.max_row, c).fill = dorado
    for r in range(2, t.max_row + 1):
        t.cell(r, 4).number_format = "#,##0.00"
        t.cell(r, 5).number_format = "#,##0.00"
    for i, w in enumerate([24, 9, 8, 26, 14, 16], 1):
        t.column_dimensions[get_column_letter(i)].width = w
    wb.save(path)
