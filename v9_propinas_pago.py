"""v9 — Pago de propinas por mesero (SOLO edición PRUEBA).

Las propinas se van acumulando por mesero. Con «Pagar propinas» el administrador paga TODO lo pendiente de un
mesero y su saldo queda en cero. Se paga cada moneda como se dejó ($ en $, Bs en Bs).

  * Tablas nuevas `propinas_pagos` (un recibo por pago) y `propinas_pagadas` (qué propinas cubre cada pago).
    No se toca la tabla `propinas` ni el cierre del día: es solo un registro, NO mueve la caja.
  * «Deshacer pago» devuelve esas propinas a pendientes (el pago queda anulado en el historial, no se borra).

No importa `app`. La ventana (tkinter) está al final del archivo.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

import models
import v4_propinas as pr
import v13_cobro as v13

SCHEMA = """
CREATE TABLE IF NOT EXISTS propinas_pagos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mesero      TEXT NOT NULL,
    pagado_en   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    hasta_fecha TEXT NOT NULL,
    n           INTEGER NOT NULL,
    usd         REAL NOT NULL DEFAULT 0,
    bs          REAL NOT NULL DEFAULT 0,
    equiv_usd   REAL NOT NULL DEFAULT 0,
    usuario     TEXT NOT NULL DEFAULT '',
    nota        TEXT NOT NULL DEFAULT '',
    anulado     INTEGER NOT NULL DEFAULT 0,
    anulado_por TEXT NOT NULL DEFAULT '',
    anulado_en  TEXT
);
CREATE TABLE IF NOT EXISTS propinas_pagadas (
    propina_id INTEGER PRIMARY KEY REFERENCES propinas(id),
    pago_id    INTEGER NOT NULL REFERENCES propinas_pagos(id)
);
CREATE INDEX IF NOT EXISTS idx_propinas_pagadas_pago ON propinas_pagadas(pago_id);
"""


class PagoError(ValueError):
    """Error mostrable al usuario."""


FONDO = "SERVICIO 10%"   # 🚀 v17f: «mesero» con que se registran los pagos del fondo del servicio 10 %


def ensure(conn: sqlite3.Connection) -> None:
    pr.ensure_schema(conn)
    conn.executescript(SCHEMA)
    # 🚀 v17f: el 10 % que se anotó como propina individual y todavía NO se pagó pasa al fondo del servicio 10 %
    # (lo ya pagado no se toca). Idempotente.
    conn.execute("UPDATE propinas SET motivo = ? WHERE motivo = ? AND anulada = 0 AND nota LIKE 'Servicio %al cobrar' "
                 "AND id NOT IN (SELECT propina_id FROM propinas_pagadas)", (pr.SERVICIO, pr.PROPINA))
    # 🚀 v17h: el fondo del 10 % se paga a la tasa que diga el administrador
    cols = {r[1] for r in conn.execute("PRAGMA table_info(propinas_pagos)")}
    for c in ("tasa_pago", "total_bs_pago", "total_usd_pago"):
        if c not in cols:
            conn.execute(f"ALTER TABLE propinas_pagos ADD COLUMN {c} REAL NOT NULL DEFAULT 0")
    conn.commit()


def pendientes_servicio(conn: sqlite3.Connection, hasta: Optional[str] = None) -> list[dict]:
    """🚀 v17f: el servicio 10 % sin pagar (de todos los meseros: el mesero es solo la traza de quién lo cobró)."""
    sql = ("SELECT p.*, o.cliente, o.mesa FROM propinas p JOIN orders o ON o.id = p.order_id "
           "WHERE p.anulada = 0 AND p.motivo = ? AND p.id NOT IN (SELECT propina_id FROM propinas_pagadas)")
    args: list = [pr.SERVICIO]
    if hasta:
        sql += " AND p.fecha <= ?"
        args.append(hasta)
    return [dict(r) for r in conn.execute(sql + " ORDER BY p.fecha, p.id", args)]


def resumen_servicio(conn: sqlite3.Connection, hasta: Optional[str] = None) -> dict:
    filas = pendientes_servicio(conn, hasta)
    t = _sumar(filas)
    por: dict[str, dict] = {}
    for f in filas:
        m = (f["mesero"] or "").strip() or "(sin mesero)"
        d = por.setdefault(m, {"mesero": m, "n": 0, "usd": 0.0, "en_usd": 0.0, "en_bs": 0.0})
        d["n"] += 1
        d["usd"] += float(f["monto_usd"] or 0)                       # equivalente en $ (para comparar)
        if f.get("moneda") == pr.BS:                                 # v17h: cómo lo dejó el cliente
            d["en_bs"] += float(f["monto"] or 0)
        else:
            d["en_usd"] += float(f["monto"] or 0)
    t["por_mesero"] = sorted(por.values(), key=lambda d: -d["usd"])
    return t


def historial_servicio_dias(conn: sqlite3.Connection, desde: Optional[str] = None, hasta: Optional[str] = None) -> list[dict]:
    """🚀 v17h: el fondo del 10 % día por día -- cómo lo dejaron (en $ y en Bs), la tasa de ESE día y el equivalente total en $
    y en Bs, con su estado (pagado / pendiente). Cada 10 % ya queda guardado con su tasa al cobrarlo, así el historial no
    cambia aunque la tasa cambie después. Del día más reciente al más viejo."""
    sql = ("SELECT p.fecha, p.moneda, p.monto, p.monto_usd, p.monto_bs, p.tasa, pp.pago_id, d.exchange_rate AS tasa_dia "
           "FROM propinas p LEFT JOIN propinas_pagadas pp ON pp.propina_id = p.id LEFT JOIN days d ON d.the_date = p.fecha "
           "WHERE p.anulada = 0 AND p.motivo = ?")
    args: list = [pr.SERVICIO]
    if desde:
        sql += " AND p.fecha >= ?"
        args.append(desde)
    if hasta:
        sql += " AND p.fecha <= ?"
        args.append(hasta)
    dias: dict[str, dict] = {}
    for r in conn.execute(sql, args):
        d = dias.setdefault(r["fecha"], {"fecha": r["fecha"], "n": 0, "en_usd": 0.0, "en_bs": 0.0, "eq_usd": 0.0, "eq_bs": 0.0,
                                         "tasa": float(r["tasa_dia"] or 0), "tasas": set(), "pagadas": 0, "pagos": set()})
        d["n"] += 1
        if r["moneda"] == pr.BS:
            d["en_bs"] += float(r["monto"] or 0)
        else:
            d["en_usd"] += float(r["monto"] or 0)
        d["eq_usd"] += float(r["monto_usd"] or 0)
        d["eq_bs"] += float(r["monto_bs"] or 0)
        if r["tasa"]:
            d["tasas"].add(round(float(r["tasa"]), 4))
        if r["pago_id"]:
            d["pagadas"] += 1
            d["pagos"].add(r["pago_id"])
    out = []
    for d in sorted(dias.values(), key=lambda x: x["fecha"], reverse=True):
        if not d["tasa"] and d["tasas"]:
            d["tasa"] = max(d["tasas"])
        d["estado"] = "PAGADO" if d["pagadas"] == d["n"] else ("PENDIENTE" if not d["pagadas"] else "PARCIAL")
        if d["tasa"]:   # el equivalente, a la tasa de ESE día (la misma que se muestra)
            d["eq_usd"] = d["en_usd"] + d["en_bs"] / d["tasa"]
            d["eq_bs"] = d["en_usd"] * d["tasa"] + d["en_bs"]
        for k in ("en_usd", "en_bs", "eq_usd", "eq_bs"):
            d[k] = round(d[k], 2)
        d["tasas"] = sorted(d["tasas"])
        d["pagos"] = sorted(d["pagos"])
        out.append(d)
    return out


def venta_del_dia(conn: sqlite3.Connection, desde: Optional[str] = None, hasta: Optional[str] = None) -> dict[str, float]:
    """🧪 v18 (ajustado 2026-12-20: el billar/cronómetro SÍ paga servicio 10 %): {fecha: venta_del_día} -- la venta
    sobre la que se calcula el servicio 10 % (todo lo pagado o a crédito ESE día; lo que esté en
    `v13_cobro.CATEGORIAS_SIN_SERVICIO` queda afuera, hoy esa tupla está vacía). Mismo criterio que usa el cobro
    real, para que la «Fórmula» de abajo sea comparable con lo que el sistema de verdad cobró."""
    marcas = ",".join("?" for _ in v13.CATEGORIAS_SIN_SERVICIO)
    sql = (f"SELECT d.the_date AS fecha, oi.quantity * oi.unit_price AS monto "
           f"FROM order_items oi JOIN orders o ON o.id = oi.order_id JOIN days d ON d.id = o.day_id "
           f"JOIN products p ON p.id = oi.product_id "
           f"WHERE (o.status = 'PAGADA' OR (o.status = 'ABIERTA' AND o.es_credito = 1)) "
           f"AND p.category NOT IN ({marcas})")
    args: list = list(v13.CATEGORIAS_SIN_SERVICIO)
    if desde:
        sql += " AND d.the_date >= ?"
        args.append(desde)
    if hasta:
        sql += " AND d.the_date <= ?"
        args.append(hasta)
    out: dict[str, float] = {}
    for r in conn.execute(sql, args):
        out[r["fecha"]] = out.get(r["fecha"], 0.0) + float(r["monto"] or 0)
    return {k: round(v, 2) for k, v in out.items()}


PCT_SERVICIO_VERIFICACION = 10.0   # el 10 % de servicio, para la fórmula de verificación (igual al de v13_cobro.PCT_PROPINA)


def verificacion_servicio_dias(conn: sqlite3.Connection, desde: Optional[str] = None, hasta: Optional[str] = None,
                               alicuota: Optional[float] = None) -> list[dict]:
    """🧪 v18: por cada día, compara lo que el sistema cobró de servicio 10 % (`historial_servicio_dias`, ya en $)
    contra una fórmula de verificación independiente -- venta del día × 10 % ÷ (1 + IVA) -- para detectar si algo
    se descuadró. El precio del POS ya incluye el IVA, así que dividir entre (1 + IVA) dentro de la fórmula
    desglosa la base imponible antes de aplicar el 10 %, igual que se explicó en el reporte manual que ya se
    llevaba. `diferencia` = cobrado - fórmula (debería rondar $0; una diferencia grande avisa de un descuadre,
    no es automáticamente un error del sistema -- puede ser, por ejemplo, un % de servicio distinto al 10 % fijado
    a mano en alguna cuenta, ver `v13_cobro.fijar_pct`)."""
    if alicuota is None:
        import v9_factura as vf
        alicuota = vf.configuracion(conn)["alicuota"]
    divisor = 1 + float(alicuota or 0) / 100
    ventas = venta_del_dia(conn, desde, hasta)
    historial = historial_servicio_dias(conn, desde, hasta)
    cobrado_por_dia = {d["fecha"]: d["eq_usd"] for d in historial}
    tasa_por_dia = {d["fecha"]: d["tasa"] for d in historial}
    out = []
    for fecha in sorted(set(ventas) | set(cobrado_por_dia), reverse=True):
        venta = ventas.get(fecha, 0.0)
        cobrado = cobrado_por_dia.get(fecha, 0.0)
        tasa = tasa_por_dia.get(fecha, 0.0)
        formula = round(venta * PCT_SERVICIO_VERIFICACION / 100 / divisor, 2) if divisor > 0 else 0.0
        out.append({
            "fecha": fecha, "venta_dia": venta, "cobrado_usd": cobrado, "formula": formula,
            "diferencia": round(cobrado - formula, 2), "tasa": tasa, "equivale_bs": round(cobrado * tasa, 2) if tasa else 0.0,
        })
    return out


def exportar_verificacion_servicio(dias: list[dict], ruta: str, alicuota: float = 16.0) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Verificación 10%"
    ws.append(["Fecha", "Venta del día", f"Cobrado en $ (sistema)", f"Fórmula (10% ÷ {1 + alicuota / 100:g})",
              "Diferencia", "Tasa", "Equivale en Bs"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2F5F9E")
    for d in dias:
        ws.append([d["fecha"], d["venta_dia"], d["cobrado_usd"], d["formula"], d["diferencia"], d["tasa"], d["equivale_bs"]])
    if dias:
        ws.append(["TOTAL", round(sum(d["venta_dia"] for d in dias), 2), round(sum(d["cobrado_usd"] for d in dias), 2),
                   round(sum(d["formula"] for d in dias), 2), round(sum(d["diferencia"] for d in dias), 2), "",
                   round(sum(d["equivale_bs"] for d in dias), 2)])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for col, w in zip("ABCDEFG", [12, 14, 20, 20, 12, 10, 16]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    wb.save(ruta)


def exportar_historial_servicio(dias: list[dict], ruta: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Servicio 10% por día"
    ws.append(["Fecha", "Cuentas", "Cobrado en $", "Cobrado en Bs", "Tasa del día", "Equivalente $", "Equivalente Bs", "Estado"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2F5F9E")
    for d in dias:
        ws.append([d["fecha"], d["n"], d["en_usd"], d["en_bs"], d["tasa"], d["eq_usd"], d["eq_bs"], d["estado"].capitalize()])
    if dias:
        ws.append(["TOTAL", sum(d["n"] for d in dias), round(sum(d["en_usd"] for d in dias), 2), round(sum(d["en_bs"] for d in dias), 2),
                   "", round(sum(d["eq_usd"] for d in dias), 2), round(sum(d["eq_bs"] for d in dias), 2), ""])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for col, w in zip("ABCDEFGH", [12, 9, 14, 16, 12, 14, 16, 11]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    wb.save(ruta)


def a_tasa(usd: float, bs: float, tasa: float) -> dict:
    """🚀 v17h: lo pendiente (parte en $ y parte en Bs) llevado a UNA tasa: todo en Bs o todo en $."""
    tasa = float(tasa or 0)
    if tasa <= 0:
        return {"tasa": 0.0, "total_bs": 0.0, "total_usd": 0.0}
    return {"tasa": tasa, "total_bs": round(float(usd) * tasa + float(bs), 2), "total_usd": round(float(usd) + float(bs) / tasa, 2)}


def tasa_del_dia(conn: sqlite3.Connection) -> float:
    try:
        r = conn.execute("SELECT exchange_rate FROM days WHERE the_date = ?", (models.fecha_negocio(conn),)).fetchone()
        if not r or not r[0]:
            r = conn.execute("SELECT exchange_rate FROM days WHERE exchange_rate > 0 ORDER BY the_date DESC LIMIT 1").fetchone()
        return float(r[0]) if r and r[0] else 0.0
    except sqlite3.Error:
        return 0.0


def pagar_servicio(conn: sqlite3.Connection, usuario: str = "", hasta: Optional[str] = None, nota: str = "",
                   tasa: Optional[float] = None) -> int:
    """🚀 v17f: paga TODO el fondo del servicio 10 % pendiente hasta `hasta` (un recibo «SERVICIO 10%»).
    v17h: `tasa` = Bs por dólar a la que se paga; queda guardada con el total en Bs y en $ a esa tasa."""
    hasta = hasta or models.fecha_negocio(conn)
    filas = pendientes_servicio(conn, hasta)
    if not filas:
        raise PagoError("No hay servicio 10 % pendiente de pago.")
    if tasa is not None and not float(tasa) > 0:
        raise PagoError("La tasa de pago debe ser mayor que 0.")
    t = _sumar(filas)
    at = a_tasa(t["usd"], t["bs"], tasa or 0)
    try:
        cur = conn.execute(
            "INSERT INTO propinas_pagos (mesero, hasta_fecha, n, usd, bs, equiv_usd, usuario, nota, tasa_pago, total_bs_pago, total_usd_pago) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (FONDO, hasta, t["n"], t["usd"], t["bs"], t["equiv_usd"], (usuario or "").strip(), (nota or "").strip(),
             at["tasa"], at["total_bs"], at["total_usd"]))
        pago_id = cur.lastrowid
        conn.executemany("INSERT INTO propinas_pagadas (propina_id, pago_id) VALUES (?, ?)", [(f["id"], pago_id) for f in filas])
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise
    return pago_id


def _sumar(filas: list[dict]) -> dict:
    t = pr._sumar(filas)
    t["desde"] = min((f["fecha"] for f in filas), default="")
    t["hasta"] = max((f["fecha"] for f in filas), default="")
    return t


def pendientes(conn: sqlite3.Connection, mesero: str, hasta: Optional[str] = None) -> list[dict]:
    """Propinas (motivo PROPINA, vigentes) de un mesero que todavía no se han pagado, de la más vieja a la más nueva."""
    sql = ("SELECT p.*, o.cliente, o.mesa FROM propinas p JOIN orders o ON o.id = p.order_id "
           "WHERE p.anulada = 0 AND p.motivo = ? AND lower(p.mesero) = lower(?) "
           "AND p.id NOT IN (SELECT propina_id FROM propinas_pagadas)")
    args: list = [pr.PROPINA, (mesero or "").strip()]
    if hasta:
        sql += " AND p.fecha <= ?"
        args.append(hasta)
    sql += " ORDER BY p.fecha, p.id"
    return [dict(r) for r in conn.execute(sql, args)]


def resumen(conn: sqlite3.Connection, mesero: str, hasta: Optional[str] = None) -> dict:
    """Total pendiente de un mesero: n, usd, bs (cada moneda como se dejó), equiv_usd, desde, hasta."""
    return _sumar(pendientes(conn, mesero, hasta))


def pagar(conn: sqlite3.Connection, mesero: str, usuario: str = "", hasta: Optional[str] = None, nota: str = "") -> int:
    """Paga todo lo pendiente del mesero hasta `hasta` (por defecto, hoy). Devuelve el id del pago."""
    mesero = (mesero or "").strip()
    if not mesero:
        raise PagoError("Elige el mesero.")
    hasta = hasta or models.fecha_negocio(conn)
    filas = pendientes(conn, mesero, hasta)
    if not filas:
        raise PagoError("Este mesero no tiene propinas pendientes de pago.")
    t = _sumar(filas)
    try:
        cur = conn.execute(
            "INSERT INTO propinas_pagos (mesero, hasta_fecha, n, usd, bs, equiv_usd, usuario, nota) VALUES (?,?,?,?,?,?,?,?)",
            (mesero, hasta, t["n"], t["usd"], t["bs"], t["equiv_usd"], (usuario or "").strip(), (nota or "").strip()))
        pago_id = cur.lastrowid
        conn.executemany("INSERT INTO propinas_pagadas (propina_id, pago_id) VALUES (?, ?)",
                         [(f["id"], pago_id) for f in filas])
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise
    return pago_id


def historial(conn: sqlite3.Connection, mesero: Optional[str] = None, limite: int = 30) -> list[dict]:
    sql = "SELECT * FROM propinas_pagos"
    args: list = []
    if mesero:
        sql += " WHERE lower(mesero) = lower(?)"
        args.append(mesero)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limite))
    return [dict(r) for r in conn.execute(sql, args)]


def ultimo_pago_vigente(conn: sqlite3.Connection, mesero: str) -> Optional[dict]:
    r = conn.execute("SELECT * FROM propinas_pagos WHERE anulado = 0 AND lower(mesero) = lower(?) ORDER BY id DESC LIMIT 1",
                     ((mesero or "").strip(),)).fetchone()
    return dict(r) if r else None


def deshacer(conn: sqlite3.Connection, pago_id: int, usuario: str = "") -> None:
    """Anula un pago: sus propinas vuelven a pendientes. El pago queda en el historial como anulado."""
    p = conn.execute("SELECT * FROM propinas_pagos WHERE id = ?", (pago_id,)).fetchone()
    if p is None:
        raise PagoError("El pago no existe.")
    if p["anulado"]:
        raise PagoError("Ese pago ya estaba deshecho.")
    try:
        conn.execute("DELETE FROM propinas_pagadas WHERE pago_id = ?", (pago_id,))
        conn.execute("UPDATE propinas_pagos SET anulado = 1, anulado_por = ?, anulado_en = datetime('now','localtime') WHERE id = ?",
                     ((usuario or "").strip(), pago_id))
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def pendientes_de_todos(conn: sqlite3.Connection) -> dict[str, dict]:
    """{mesero: resumen} de todos los meseros (los que no tienen nada pendiente salen con n = 0)."""
    return {m: resumen(conn, m) for m in pr.meseros(conn)}


def total_pagado(conn: sqlite3.Connection, mesero: Optional[str] = None) -> dict:
    sql = "SELECT COUNT(*) c, COALESCE(SUM(usd),0) u, COALESCE(SUM(bs),0) b FROM propinas_pagos WHERE anulado = 0"
    args: list = []
    if mesero:
        sql += " AND lower(mesero) = lower(?)"
        args.append(mesero)
    r = conn.execute(sql, args).fetchone()
    return {"pagos": r["c"], "usd": round(r["u"], 2), "bs": round(r["b"], 2)}


# ===========================================================================
# Ventana «Pagar propinas»
# ===========================================================================
def _leer_tasa(txt) -> float:
    t = str(txt or "").strip().replace("Bs", "").replace(" ", "")
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        raise PagoError("Escribe la tasa de pago (Bs por dólar), por ejemplo 919.82")
    if not v > 0:
        raise PagoError("La tasa de pago debe ser mayor que 0.")
    return round(v, 4)


def pedir_pago(master, conn, mesero: str, usuario: str, hoy: str) -> Optional[int]:
    """Muestra el resumen y pide confirmar. Devuelve el id del pago hecho, o None si cancelan."""
    import tkinter as tk
    from tkinter import ttk

    from v4_common import PALETTE, fmt_bs, fmt_money
    from v4_interaccion import ajustar_y_mostrar

    FUENTE = "Segoe UI"
    es_fondo = mesero == FONDO   # 🚀 v17f: el fondo del servicio 10 %
    filas = pendientes_servicio(conn, hoy) if es_fondo else pendientes(conn, mesero, hoy)
    t = _sumar(filas)
    dlg = tk.Toplevel(master)
    dlg.configure(bg=PALETTE["bg"])
    dlg.title("Pagar propinas")
    dlg.transient(master.winfo_toplevel())
    dlg.resizable(False, False)
    resultado: dict = {"id": None}

    tk.Label(dlg, text=("💵  Pagar el fondo del Servicio 10%" if es_fondo else f"💵  Pagar propinas a {mesero}"), bg=PALETTE["bg"], fg=PALETTE["cream"],
             font=(FUENTE, 14, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
    rango = t["desde"] if t["desde"] == t["hasta"] else f"{t['desde']} → {t['hasta']}"
    tk.Label(dlg, text=(f"{t['n']} propina(s)  ·  {rango}" if t["n"] else "No tiene propinas pendientes."),
             bg=PALETTE["bg"], fg=PALETTE["muted"], font=(FUENTE, 10)).pack(anchor="w", padx=20)

    caja = tk.Frame(dlg, bg=PALETTE["card"], highlightthickness=1, highlightbackground=PALETTE["hairline"])
    caja.pack(fill="x", padx=20, pady=(12, 4))
    inte = tk.Frame(caja, bg=PALETTE["card"], padx=16, pady=12)
    inte.pack(fill="both")
    tk.Label(inte, text="SE LE PAGA", bg=PALETTE["card"], fg=PALETTE["muted"], font=(FUENTE, 8, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    for col, (rot, val) in enumerate((("En dólares", fmt_money(t["usd"])), ("En bolívares", fmt_bs(t["bs"])))):
        b = tk.Frame(inte, bg=PALETTE["card"])
        b.grid(row=1, column=col, sticky="w", padx=(0, 36), pady=(2, 0))
        tk.Label(b, text=rot, bg=PALETTE["card"], fg=PALETTE["muted"], font=(FUENTE, 9)).pack(anchor="w")
        tk.Label(b, text=val, bg=PALETTE["card"], fg=PALETTE["felt"], font=(FUENTE, 20, "bold")).pack(anchor="w")
    tk.Label(inte, text=("Así lo dejaron los clientes. Abajo eliges la tasa para pagarlo todo en una sola moneda. "
                          "Es solo un registro: no cambia el cierre de caja.") if es_fondo else
             "Cada moneda se paga como la dejó el cliente. Es solo un registro: no cambia el cierre de caja.",
             bg=PALETTE["card"], fg=PALETTE["muted"], font=(FUENTE, 9), wraplength=440, justify="left"
             ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
    tk.Label(inte, text="NOTA (opcional)", bg=PALETTE["card"], fg=PALETTE["muted"], font=(FUENTE, 8, "bold")
             ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
    nota_var = tk.StringVar()
    ent = ttk.Entry(inte, textvariable=nota_var, width=48)
    ent.grid(row=4, column=0, columnspan=2, sticky="w")
    tasa_var = tk.StringVar()
    if es_fondo:   # 🚀 v17h: tasa a la que se paga el fondo
        caja_t = tk.Frame(dlg, bg=PALETTE["blue_bg"], highlightthickness=1, highlightbackground=PALETTE["hairline"])
        caja_t.pack(fill="x", padx=20, pady=(8, 4))
        it = tk.Frame(caja_t, bg=PALETTE["blue_bg"], padx=16, pady=12)
        it.pack(fill="both")
        fila_t = tk.Frame(it, bg=PALETTE["blue_bg"])
        fila_t.pack(fill="x")
        tk.Label(fila_t, text="💱  ¿A QUÉ TASA LO PAGAS?", bg=PALETTE["blue_bg"], fg=PALETTE["blue"], font=(FUENTE, 9, "bold")).pack(side="left")
        td = tasa_del_dia(conn)
        tasa_var.set(f"{td:g}" if td else "")
        ent_tasa = tk.Entry(fila_t, textvariable=tasa_var, width=10, font=(FUENTE, 15, "bold"), justify="center", relief="flat",
                            bg=PALETTE["card"], fg=PALETTE["cream"], highlightthickness=2, highlightbackground=PALETTE["hairline"],
                            highlightcolor=PALETTE["blue"], insertbackground=PALETTE["cream"])
        ent_tasa.pack(side="right", ipady=3)
        tk.Label(fila_t, text="Bs por $", bg=PALETTE["blue_bg"], fg=PALETTE["muted"], font=(FUENTE, 9)).pack(side="right", padx=(0, 8))
        tiles = tk.Frame(it, bg=PALETTE["blue_bg"])
        tiles.pack(fill="x", pady=(10, 0))
        vals = {}
        for i, (clave, rot) in enumerate((("bs", "TODO EN BOLÍVARES"), ("usd", "TODO EN DÓLARES"))):
            tl = tk.Frame(tiles, bg=PALETTE["card"], padx=12, pady=8)
            tl.pack(side="left", fill="x", expand=True, padx=(0, 8) if i == 0 else 0)
            tk.Label(tl, text=rot, bg=PALETTE["card"], fg=PALETTE["muted"], font=(FUENTE, 8, "bold")).pack(anchor="w")
            vals[clave] = tk.Label(tl, text="—", bg=PALETTE["card"], fg=PALETTE["blue"], font=(FUENTE, 16, "bold"))
            vals[clave].pack(anchor="w")
        conv = tk.Label(it, text="", bg=PALETTE["blue_bg"], fg=PALETTE["muted"], font=(FUENTE, 9))
        conv.pack(anchor="w", pady=(6, 0))

        def _recalcular(*_):
            try:
                v = _leer_tasa(tasa_var.get())
            except PagoError:
                vals["bs"].configure(text="—")
                vals["usd"].configure(text="—")
                conv.configure(text="Escribe la tasa (por ejemplo 919.82)")
                return
            a = a_tasa(t["usd"], t["bs"], v)
            vals["bs"].configure(text=fmt_bs(a["total_bs"]))
            vals["usd"].configure(text=fmt_money(a["total_usd"]))
            conv.configure(text="La tasa queda guardada en el pago (se ve en «Pagos de propinas»).")
        tasa_var.trace_add("write", _recalcular)
        _recalcular()
        dlg._tasa_var = tasa_var   # para las pruebas

    err = tk.Label(dlg, text="", bg=PALETTE["bg"], fg=PALETTE["danger"], font=(FUENTE, 9, "bold"))
    err.pack(anchor="w", padx=20)

    def aceptar():
        try:
            resultado["id"] = (pagar_servicio(conn, usuario, hoy, nota_var.get(), _leer_tasa(tasa_var.get())) if es_fondo
                               else pagar(conn, mesero, usuario, hoy, nota_var.get()))
        except (PagoError, sqlite3.Error) as e:
            err.configure(text=str(e))
            return
        dlg.destroy()

    pie = ttk.Frame(dlg)
    pie.pack(pady=(4, 16))
    btn = ttk.Button(pie, text="✅ Confirmar pago", style="Accent.TButton", command=aceptar)
    btn.pack(side="left", padx=4)
    if not t["n"]:
        btn.state(["disabled"])
    ttk.Button(pie, text="Cancelar", command=dlg.destroy).pack(side="left", padx=4)
    dlg.bind("<Escape>", lambda e: dlg.destroy())
    ajustar_y_mostrar(dlg, master, 540, 520 if es_fondo else 330)
    try:
        dlg.grab_set()
    except tk.TclError:
        pass
    ent.focus_set()
    dlg.wait_window()
    return resultado["id"]
