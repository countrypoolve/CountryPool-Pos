"""v12 -- tasa propia de un pago (🧪 solo PRUEBA por ahora).

Pedido de COUNTRY POOL: al cobrar una cuenta por cobrar, poder editar la tasa con que se toma el pago en bolívares.
Hasta ahora un pago en Bs siempre se convertía con la tasa BCV del día en que se ABRIÓ la cuenta, aunque se pagara
días después con otra tasa.

Cómo queda:
* Cada pago en Bs puede guardar SU tasa (`pagos_tasa`). Ese pago abona `monto / su tasa` dólares.
* Un pago sin tasa propia sigue igual que siempre (tasa BCV del día de la cuenta).
* `instalar()` envuelve `models.total_pagado_usd` EN MEMORIA: como todo el programa (cuentas por cobrar, Punto de
  Venta, cierre, diarios, ticket) calcula lo pagado con esa función, todas las pantallas dan el mismo número.
  No se cambia ningún dato viejo ni el archivo de `models`.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

import models

ACTIVO = False          # app.py lo enciende (ES_PRUEBA) y llama a instalar()
_original = None        # models.total_pagado_usd de fábrica

SCHEMA = """
CREATE TABLE IF NOT EXISTS pagos_tasa (
    payment_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, tasa REAL NOT NULL, tasa_cuenta REAL NOT NULL DEFAULT 0,
    usuario TEXT NOT NULL DEFAULT '', creado_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime')));
CREATE INDEX IF NOT EXISTS idx_pagos_tasa_order ON pagos_tasa(order_id);
"""


class TasaError(ValueError):
    pass


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def leer_tasa(txt) -> float:
    """Texto de la casilla -> tasa (Bs por dólar). Acepta coma o punto. TasaError si no sirve."""
    t = str(txt if txt is not None else "").strip().replace("Bs", "").replace(" ", "")
    if "," in t and "." in t:          # 1.006,03 -> 1006.03
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        raise TasaError("La tasa debe ser un número, por ejemplo 904.44")
    if not (v > 0) or v != v or v in (float("inf"),):
        raise TasaError("La tasa debe ser mayor que 0.")
    return round(v, 4)


def guardar(conn, payment_id: int, order_id: int, tasa: float, tasa_cuenta: float = 0.0, usuario: str = "") -> None:
    tasa = float(tasa)
    if not (tasa > 0):
        raise TasaError("La tasa debe ser mayor que 0.")
    ensure(conn)
    conn.execute("INSERT OR REPLACE INTO pagos_tasa(payment_id, order_id, tasa, tasa_cuenta, usuario) VALUES (?,?,?,?,?)",
                 (payment_id, order_id, round(tasa, 4), float(tasa_cuenta or 0), usuario or ""))
    conn.commit()


def de_cuenta(conn, order_id: int) -> dict[int, float]:
    """{payment_id: tasa propia} de los pagos VIGENTES de la cuenta (vacío si ninguno tiene, o si la tabla no existe)."""
    try:
        return {r[0]: float(r[1]) for r in conn.execute(
            "SELECT t.payment_id, t.tasa FROM pagos_tasa t JOIN payments p ON p.id = t.payment_id WHERE p.order_id = ?", (order_id,))}
    except sqlite3.OperationalError:
        return {}


def tasa_de_pago(conn, payment_id: int) -> Optional[float]:
    try:
        r = conn.execute("SELECT tasa FROM pagos_tasa WHERE payment_id = ?", (payment_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return float(r[0]) if r else None


def total_pagado_usd(conn, order_id: int, exchange_rate: float) -> float:
    """Igual que el de `models`, pero cada pago en Bs con tasa propia se convierte con SU tasa."""
    propias = de_cuenta(conn, order_id)
    if not propias:
        return _original(conn, order_id, exchange_rate)
    total = 0.0
    for p in models.list_payments(conn, order_id):
        if models.PAYMENT_CURRENCY.get(p["method"], "USD") == "USD":
            total += float(p["amount"])
            continue
        tasa = propias.get(p["id"]) or exchange_rate
        if tasa and tasa > 0:
            total += float(p["amount"]) / tasa
    return total


def instalar() -> None:
    """Hace que todo el programa use la tasa propia de cada pago (solo en memoria; se puede llamar varias veces)."""
    global _original
    if _original is None:
        _original = models.total_pagado_usd
        models.total_pagado_usd = total_pagado_usd


def desinstalar() -> None:
    global _original
    if _original is not None:
        models.total_pagado_usd = _original
        _original = None
