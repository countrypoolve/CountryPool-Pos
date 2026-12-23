"""Extensiones de datos de CountryPoolPOS (v3) -- código NUEVO, separado de
`models` a propósito: `models` se conserva tal cual lo entregó la versión
anterior, y todo lo agregado después vive acá, usando solo su API pública.

Contenido:
  * Reabrir una cuenta ya PAGADA (porque se equivocaron en el pago o en los
    productos): se anulan sus pagos dejando constancia en un historial, y la
    cuenta vuelve a ABIERTA para corregirla y volver a cobrarla.
  * Resumen de Cuentas por Cobrar agrupado por CLIENTE, con montos en $ y en
    bolívares (tasa BCV y tasa EUR).
"""
from __future__ import annotations

import sqlite3
from typing import Optional

import models

SCHEMA_EXT = """
CREATE TABLE IF NOT EXISTS cuentas_reaperturas (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id          INTEGER NOT NULL REFERENCES orders(id),
    reabierta_en      TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    reabierta_por     TEXT NOT NULL DEFAULT '',
    motivo            TEXT NOT NULL DEFAULT '',
    cerrada_en_previa TEXT,
    total_usd_previo  REAL NOT NULL DEFAULT 0,
    pagado_usd_previo REAL NOT NULL DEFAULT 0,
    dia_fecha         TEXT NOT NULL DEFAULT '',
    dia_estaba_cerrado INTEGER NOT NULL DEFAULT 0,
    dia_reabierto     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pagos_anulados (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    reapertura_id INTEGER NOT NULL REFERENCES cuentas_reaperturas(id),
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    payment_id    INTEGER,
    method        TEXT NOT NULL,
    amount        REAL NOT NULL,
    created_at    TEXT,
    anulado_en    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    anulado_por   TEXT NOT NULL DEFAULT ''
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Crea (si no existen) las tablas del historial de reaperturas.
    Es idempotente: se puede llamar en cada arranque."""
    conn.executescript(SCHEMA_EXT)
    conn.commit()


# ---------------------------------------------------------------------------
# Tasas
# ---------------------------------------------------------------------------

def tasas_vigentes(conn: sqlite3.Connection) -> tuple[float, float]:
    """(tasa BCV, tasa EUR) de HOY (fecha de negocio). Si hoy todavía no se
    cargó ninguna, usa la última que se haya registrado en cualquier día
    anterior (nunca inventa una tasa: si no existe ninguna, devuelve 0)."""
    hoy = models.fecha_negocio(conn)
    row = conn.execute(
        "SELECT exchange_rate AS bcv, exchange_rate_eur AS eur FROM days WHERE the_date = ?", (hoy,)
    ).fetchone()
    bcv = float(row["bcv"] or 0) if row else 0.0
    eur = float(row["eur"] or 0) if row else 0.0
    if bcv <= 0:
        r = conn.execute(
            "SELECT exchange_rate FROM days WHERE exchange_rate > 0 ORDER BY the_date DESC LIMIT 1"
        ).fetchone()
        bcv = float(r["exchange_rate"]) if r else 0.0
    if eur <= 0:
        r = conn.execute(
            "SELECT exchange_rate_eur FROM days WHERE exchange_rate_eur > 0 ORDER BY the_date DESC LIMIT 1"
        ).fetchone()
        eur = float(r["exchange_rate_eur"]) if r else 0.0
    return bcv, eur


def _tasas_de_fecha(conn: sqlite3.Connection, fecha: str, defecto: tuple[float, float]) -> tuple[float, float]:
    """Tasas guardadas para `fecha` ('YYYY-MM-DD'); lo que falte se completa
    con `defecto` (las vigentes)."""
    row = conn.execute(
        "SELECT exchange_rate AS bcv, exchange_rate_eur AS eur FROM days WHERE the_date = ?", ((fecha or "")[:10],)
    ).fetchone()
    bcv = float(row["bcv"] or 0) if row else 0.0
    eur = float(row["eur"] or 0) if row else 0.0
    return (bcv if bcv > 0 else defecto[0], eur if eur > 0 else defecto[1])


# ---------------------------------------------------------------------------
# Cuentas por Cobrar agrupadas por CLIENTE
# ---------------------------------------------------------------------------

def _nombre_cliente(c: dict) -> str:
    """Nombre bajo el que se agrupa una cuenta a crédito: el CLIENTE de la
    cuenta; si no tiene, el responsable; y si tampoco, la mesa."""
    for clave in ("cliente", "responsable_credito", "mesa"):
        valor = (c.get(clave) or "").strip()
        if valor:
            return valor
    return "(sin nombre)"


def resumen_cuentas_por_cobrar_por_cliente(conn: sqlite3.Connection, incluir_pagadas: bool = False) -> dict:
    """Cuentas a crédito agrupadas por CLIENTE (no por responsable).

    Devuelve:
      {
        "tasa_bcv": float, "tasa_eur": float,         # vigentes hoy
        "clientes": [ {cliente, responsables, n_pendientes, total_usd,
                       pagado_usd, saldo_usd, saldo_bs_bcv, saldo_bs_eur,
                       cuentas:[...]} ... ],
        "saldo_usd": float, "saldo_bs_bcv": float, "saldo_bs_eur": float,
        "n_clientes": int, "n_pendientes": int,
      }

    Cada cuenta incluye además total/pagado/saldo en Bs (BCV y EUR). Las
    PENDIENTES se convierten con la tasa de HOY (se van a pagar al cambio de
    hoy); las ya PAGADAS con la tasa del día en que se cerraron. Los totales
    del cliente y el general suman solo lo PENDIENTE."""
    bcv_hoy, eur_hoy = tasas_vigentes(conn)
    cuentas = models.list_cuentas_credito_abiertas(conn)
    if incluir_pagadas:
        cuentas = list(cuentas) + list(models.list_cuentas_credito_pagadas(conn))

    grupos: dict[str, dict] = {}
    for fila in cuentas:
        c = dict(fila)
        nombre = _nombre_cliente(c)
        clave = " ".join(nombre.upper().split())
        g = grupos.setdefault(clave, {
            "cliente": nombre, "responsables": [], "n_pendientes": 0,
            "total_usd": 0.0, "pagado_usd": 0.0, "saldo_usd": 0.0,
            "saldo_bs_bcv": 0.0, "saldo_bs_eur": 0.0, "cuentas": [],
        })
        pendiente = c["estado"] == "PENDIENTE"
        if pendiente:
            bcv, eur = bcv_hoy, eur_hoy
        else:
            fecha = c.get("fecha_cierre") or c.get("fecha") or ""
            bcv, eur = _tasas_de_fecha(conn, fecha, (bcv_hoy, eur_hoy))
        for campo in ("total", "pagado", "saldo"):
            usd = float(c.get(f"{campo}_usd") or 0)
            c[f"{campo}_bs_bcv"] = usd * bcv if bcv > 0 else None
            c[f"{campo}_bs_eur"] = usd * eur if eur > 0 else None
        resp = (c.get("responsable_credito") or "").strip()
        if resp and resp not in g["responsables"]:
            g["responsables"].append(resp)
        if pendiente:
            g["n_pendientes"] += 1
            g["total_usd"] += float(c["total_usd"] or 0)
            g["pagado_usd"] += float(c["pagado_usd"] or 0)
            g["saldo_usd"] += float(c["saldo_usd"] or 0)
        g["cuentas"].append(c)

    clientes = sorted(grupos.values(), key=lambda g: g["cliente"].upper())
    for g in clientes:
        g["saldo_bs_bcv"] = g["saldo_usd"] * bcv_hoy if bcv_hoy > 0 else None
        g["saldo_bs_eur"] = g["saldo_usd"] * eur_hoy if eur_hoy > 0 else None
        g["cuentas"].sort(key=lambda c: (c["estado"] != "PENDIENTE", c.get("fecha") or "", c["id"]))
    saldo = sum(g["saldo_usd"] for g in clientes)
    return {
        "tasa_bcv": bcv_hoy, "tasa_eur": eur_hoy, "clientes": clientes,
        "saldo_usd": saldo,
        "saldo_bs_bcv": saldo * bcv_hoy if bcv_hoy > 0 else None,
        "saldo_bs_eur": saldo * eur_hoy if eur_hoy > 0 else None,
        "n_clientes": sum(1 for g in clientes if g["n_pendientes"]),
        "n_pendientes": sum(g["n_pendientes"] for g in clientes),
    }


# ---------------------------------------------------------------------------
# Reabrir una cuenta PAGADA
# ---------------------------------------------------------------------------

def vista_previa_reapertura(conn: sqlite3.Connection, order_id: int) -> dict:
    """Lo que pasaría al reabrir `order_id` (sin tocar nada): los pagos que se
    anularían y si su día ya tiene Cierre del Día. Lanza EstadoInvalidoError
    si la cuenta no existe o no está PAGADA."""
    order = models.get_order(conn, order_id)
    if order is None:
        raise models.EstadoInvalidoError("La cuenta no existe.")
    if order["status"] != models.STATUS_PAGADA:
        raise models.EstadoInvalidoError(
            "Solo se puede reabrir una cuenta PAGADA (esta está "
            f"{order['status']})."
        )
    day = conn.execute("SELECT * FROM days WHERE id = ?", (order["day_id"],)).fetchone()
    tasa = float(day["exchange_rate"] or 0) if day else 0.0
    pagos = [dict(p) for p in models.list_payments(conn, order_id)]
    return {
        "order_id": order_id,
        "cliente": order["cliente"],
        "mesa": order["mesa"],
        "es_credito": bool(order["es_credito"]),
        "dia_fecha": day["the_date"] if day else "",
        "dia_cerrado": bool(day["closed"]) if day else False,
        "total_usd": models.order_total_usd(conn, order_id),
        "pagado_usd": models.total_pagado_usd(conn, order_id, tasa),
        "pagos": pagos,
    }


def reabrir_cuenta_pagada(conn: sqlite3.Connection, order_id: int, usuario: str, motivo: str = "") -> dict:
    """Vuelve a ABIERTA una cuenta PAGADA para poder corregir sus productos o
    su cobro y volver a cobrarla.

      * Los pagos que tenía se ANULAN (se borran de `payments`, así dejan de
        contar en el Cierre del Día) pero quedan copiados en el historial
        `pagos_anulados`, junto con quién reabrió, cuándo y por qué.
      * El stock no se toca: los productos de la cuenta siguen descontados
        (si se cambian, se ajusta al guardar, como en cualquier edición).
      * Si el día de la cuenta ya tenía Cierre del Día, igual se permite: ese
        cierre queda desactualizado y hay que volver a hacerlo. Las reglas de
        `models` no dejan editar ni cobrar una cuenta NORMAL de un día
        cerrado, así que en ese caso el día se reabre (`dia_reabierto` vale
        True) y hay que repetir el Cierre del Día al terminar. Las cuentas a
        CRÉDITO sí se pueden cobrar con el día cerrado, así que ahí el día no
        se toca.

    Es atómico: o se hace todo, o no se cambia nada."""
    info = vista_previa_reapertura(conn, order_id)
    usuario = (usuario or "").strip()
    motivo = (motivo or "").strip()
    reabrir_dia = info["dia_cerrado"] and not info["es_credito"]
    try:
        cur = conn.execute(
            "INSERT INTO cuentas_reaperturas (order_id, reabierta_por, motivo, cerrada_en_previa, "
            "total_usd_previo, pagado_usd_previo, dia_fecha, dia_estaba_cerrado, dia_reabierto) "
            "VALUES (?, ?, ?, (SELECT closed_at FROM orders WHERE id = ?), ?, ?, ?, ?, ?)",
            (order_id, usuario, motivo, order_id, info["total_usd"], info["pagado_usd"],
             info["dia_fecha"], 1 if info["dia_cerrado"] else 0, 1 if reabrir_dia else 0),
        )
        reapertura_id = cur.lastrowid
        for p in info["pagos"]:
            conn.execute(
                "INSERT INTO pagos_anulados (reapertura_id, order_id, payment_id, method, amount, created_at, anulado_por) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (reapertura_id, order_id, p["id"], p["method"], p["amount"], p["created_at"], usuario),
            )
        conn.execute("DELETE FROM payments WHERE order_id = ?", (order_id,))
        conn.execute(
            "UPDATE orders SET status = ?, closed_at = NULL WHERE id = ?", (models.STATUS_ABIERTA, order_id)
        )
        if reabrir_dia:
            conn.execute("UPDATE days SET closed = 0 WHERE id = (SELECT day_id FROM orders WHERE id = ?)", (order_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {**info, "reapertura_id": reapertura_id, "dia_reabierto": reabrir_dia}


def list_reaperturas(conn: sqlite3.Connection, order_id: Optional[int] = None) -> list[dict]:
    """Historial de reaperturas (más recientes primero), cada una con los
    pagos que se anularon en ella. Si `order_id` se indica, solo esa cuenta."""
    sql = (
        "SELECT r.*, o.cliente, o.mesa FROM cuentas_reaperturas r "
        "JOIN orders o ON o.id = r.order_id"
    )
    params: tuple = ()
    if order_id is not None:
        sql += " WHERE r.order_id = ?"
        params = (order_id,)
    sql += " ORDER BY r.id DESC"
    salida = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["pagos"] = [
            dict(p) for p in conn.execute(
                "SELECT * FROM pagos_anulados WHERE reapertura_id = ? ORDER BY id", (r["id"],)
            ).fetchall()
        ]
        salida.append(d)
    return salida


# --------------------------------------------------------------------------
# v4 (edición PRUEBA): motivo de cancelación de cuentas
# --------------------------------------------------------------------------
def registrar_motivo_cancelacion(conn, order_id: int, motivo: str, usuario: str) -> None:
    """Guarda quién canceló una cuenta y por qué (tabla propia, se crea al usarla)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cuentas_cancelaciones ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL, motivo TEXT, usuario TEXT, "
        "created_at TEXT DEFAULT (datetime('now','localtime')))"
    )
    conn.execute(
        "INSERT INTO cuentas_cancelaciones (order_id, motivo, usuario) VALUES (?,?,?)",
        (order_id, (motivo or "").strip(), usuario or ""),
    )
    conn.commit()


def list_cancelaciones(conn, limite: int = 200) -> list:
    try:
        return conn.execute(
            "SELECT * FROM cuentas_cancelaciones ORDER BY id DESC LIMIT ?", (limite,)
        ).fetchall()
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Alquiler automático: equivalente en Bolívares con la tasa Binance (USDT)
# ---------------------------------------------------------------------------

def tasa_bs_gasto(g) -> float:
    """Tasa (Bs/$) para mostrar el equivalente en Bolívares de un gasto.

    El alquiler automático de $500 se maneja en USDT: su equivalente en Bs usa la tasa
    Binance/paralelo que se guarda en el propio gasto ('tasa_binance'). Todos los demás
    gastos siguen usando la tasa BCV fijada al registrarlos ('tasa_bcv'). Devuelve 0 si
    no hay ninguna tasa utilizable (nunca se inventa un número)."""
    def val(k):
        try:
            v = g[k]
        except (KeyError, IndexError):
            return None
        return v

    if val("categoria") == "ALQUILER" and val("es_automatico") and (val("tasa_binance") or 0) > 0:
        return float(val("tasa_binance"))
    return float(val("tasa_bcv") or 0)


def completar_tasa_binance_alquiler(conn: sqlite3.Connection, online: bool = False) -> int:
    """Rellena la tasa Binance de los alquileres automáticos que quedaron SIN tasa (p. ej.
    el lunes que no hubo internet). Usa la última tasa Binance conocida ('ultima_tasa_binance')
    y, solo si `online` y no hay ninguna guardada, intenta traerla de internet (nunca lanza).
    Devuelve cuántos gastos actualizó."""
    pendientes = conn.execute(
        "SELECT id FROM payables WHERE categoria='ALQUILER' AND es_automatico=1 "
        "AND (tasa_binance IS NULL OR tasa_binance <= 0)"
    ).fetchall()
    if not pendientes:
        return 0
    tasa = None
    try:
        tasa = float(models.get_setting(conn, "ultima_tasa_binance", "") or 0) or None
    except (TypeError, ValueError):
        tasa = None
    if tasa is None and online:
        try:
            t, _fuente = models.fetch_tasa_binance_online(4.0)
            tasa = float(t)
            models.set_setting(conn, "ultima_tasa_binance", str(tasa))
        except Exception:
            tasa = None
    if not tasa or tasa <= 0:
        return 0
    for r in pendientes:
        conn.execute("UPDATE payables SET tasa_binance=? WHERE id=?", (tasa, r["id"]))
    conn.commit()
    return len(pendientes)
