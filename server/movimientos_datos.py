"""Copia de la parte de datos del «registro de movimientos de mesas» de v9_extras.py (escritorio), sin pantallas.
Misma tabla `movimientos_mesas` y mismos tipos: queda escrito quien movio una cuenta, de donde a donde y cuando."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS movimientos_mesas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    creado_en TEXT NOT NULL,
    usuario TEXT NOT NULL DEFAULT '',
    tipo TEXT NOT NULL,
    order_id INTEGER,
    cliente TEXT NOT NULL DEFAULT '',
    desde TEXT NOT NULL DEFAULT '',
    hasta TEXT NOT NULL DEFAULT '',
    detalle TEXT NOT NULL DEFAULT ''
);
"""

TIPOS = {
    "TRASLADO": "Cuenta movida",
    "TRASLADO+CRONOMETRO": "Cuenta y cronómetro movidos",
    "CRONOMETRO_DETENIDO": "Cuenta movida, cronómetro detenido",
    "CRONOMETRO": "Cronómetro movido",
    "PRE-CUENTA": "Pre-cuenta impresa",
}


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def registrar(conn: sqlite3.Connection, tipo: str, order_id=None, cliente: str = "", desde: str = "",
              hasta: str = "", detalle: str = "", usuario: str = "") -> None:
    """Anota un movimiento. NUNCA lanza excepcion: el registro no puede impedir trabajar."""
    try:
        conn.execute(
            "INSERT INTO movimientos_mesas (creado_en, usuario, tipo, order_id, cliente, desde, hasta, detalle) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), usuario or "", tipo, order_id, cliente or "", desde or "",
             hasta or "", detalle or ""),
        )
        conn.commit()
    except Exception:
        pass


def listar(conn: sqlite3.Connection, desde: Optional[str] = None, limite: int = 500) -> list[dict]:
    """Movimientos mas recientes primero, desde la fecha `desde` (AAAA-MM-DD) si se da."""
    try:
        if desde:
            filas = conn.execute("SELECT * FROM movimientos_mesas WHERE creado_en >= ? ORDER BY id DESC LIMIT ?",
                                 (desde, limite)).fetchall()
        else:
            filas = conn.execute("SELECT * FROM movimientos_mesas ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
        return [{**dict(f), "tipo_texto": TIPOS.get(f["tipo"], f["tipo"])} for f in filas]
    except Exception:
        return []
