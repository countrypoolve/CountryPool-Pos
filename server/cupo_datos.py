"""Copia de la PARTE DE DATOS de v12_cupo.py (cupo semanal de credito) de la app de escritorio, sin pantallas.
Mismas tablas (cupos_credito, cupos_excesos) y mismas reglas."""
from __future__ import annotations

import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from typing import Optional

import models


def normalizar(texto: str) -> str:
    """(copia de v4_interaccion.normalizar) Minusculas y sin acentos, para comparar nombres."""
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()



PERSONA_INICIAL = ("juan ponce", "Juan Ponce", 500.0, "JUAN PONCE|JUAN CARLOS PONCE")
# 🚀 v17 (pedido 19/11/2026): Eric Yepez con $20 por semana. Se agrega UNA sola vez: si después se cambia o se desactiva
# en la pantalla de cupos, no se vuelve a poner.
PERSONAS_EXTRA = [("eric yepez", "Eric Yepez", 20.0, "ERIC YEPEZ|ERIC")]


# ============================================================================ datos
def ensure(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS cupos_credito (clave TEXT PRIMARY KEY, nombre TEXT NOT NULL, cupo_usd REAL NOT NULL, "
                 "alias TEXT NOT NULL DEFAULT '', activo INTEGER NOT NULL DEFAULT 1, actualizado TEXT, usuario TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS cupos_excesos (id INTEGER PRIMARY KEY AUTOINCREMENT, fecha TEXT NOT NULL, clave TEXT NOT NULL, "
                 "order_id INTEGER, monto_cuenta REAL NOT NULL, consumido_antes REAL NOT NULL, cupo_usd REAL NOT NULL, autorizado_por TEXT)")
    if conn.execute("SELECT COUNT(*) FROM cupos_credito").fetchone()[0] == 0:
        clave, nombre, cupo, alias = PERSONA_INICIAL
        conn.execute("INSERT INTO cupos_credito(clave, nombre, cupo_usd, alias, actualizado, usuario) VALUES (?,?,?,?,?,?)",
                     (clave, nombre, cupo, alias, datetime.now().isoformat(timespec="seconds"), "sistema"))
    for clave, nombre, cupo, alias in PERSONAS_EXTRA:
        conn.execute("INSERT OR IGNORE INTO cupos_credito(clave, nombre, cupo_usd, alias, actualizado, usuario) VALUES (?,?,?,?,?,?)",
                     (clave, nombre, cupo, alias, datetime.now().isoformat(timespec="seconds"), "sistema"))
    conn.commit()


def cupos(conn) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM cupos_credito WHERE activo=1 ORDER BY nombre")]


def _nombres(c: dict) -> set[str]:
    return {normalizar(c["nombre"]), normalizar(c["clave"])} | {normalizar(a) for a in (c["alias"] or "").split("|") if a.strip()}


def cupo_de(conn, responsable: str) -> Optional[dict]:
    """El cupo que corresponde a ese responsable (nombre o variante), o None si no tiene cupo asignado."""
    r = normalizar(responsable or "")
    if not r:
        return None
    return next((c for c in cupos(conn) if r in _nombres(c)), None)


def set_cupo(conn, clave: str, monto: float, usuario: str = "") -> None:
    if not (monto >= 0) or monto != monto or monto == float("inf"):
        raise ValueError("El cupo debe ser un número igual o mayor que 0.")
    cur = conn.execute("UPDATE cupos_credito SET cupo_usd=?, actualizado=?, usuario=? WHERE clave=?",
                       (round(float(monto), 2), datetime.now().isoformat(timespec="seconds"), usuario, clave))
    if not cur.rowcount:
        raise ValueError("Esa persona no tiene cupo asignado.")
    conn.commit()


def semana_de(fecha: str) -> tuple[str, str]:
    """Lunes y domingo de la semana de `fecha` (AAAA-MM-DD)."""
    d = datetime.strptime(fecha, "%Y-%m-%d").date()
    lunes = d - timedelta(days=d.weekday())
    return lunes.isoformat(), (lunes + timedelta(days=6)).isoformat()


def consumo(conn, cupo: dict, fecha: Optional[str] = None, excluir_order_id: Optional[int] = None) -> dict:
    """Lo consumido en la semana de `fecha` (por defecto la de hoy) por las cuentas a crédito de esa persona."""
    fecha = fecha or models.fecha_negocio(conn)
    try:
        desde, hasta = semana_de(fecha)
    except ValueError:
        desde, hasta = semana_de(models.fecha_negocio(conn))
    nombres = _nombres(cupo)
    filas, total = [], 0.0
    for r in conn.execute(
            "SELECT o.id, o.cliente, o.mesa, o.status, o.responsable_credito, d.the_date FROM orders o JOIN days d ON d.id = o.day_id "
            "WHERE o.es_credito = 1 AND o.status IN ('ABIERTA', 'PAGADA') AND d.the_date >= ? AND d.the_date <= ? "
            "ORDER BY d.the_date, o.id", (desde, hasta)):
        if r["id"] == excluir_order_id or normalizar(r["responsable_credito"] or "") not in nombres:
            continue
        m = float(models.order_total_usd(conn, r["id"]) or 0)
        total += m
        filas.append({"id": r["id"], "fecha": r["the_date"], "cliente": r["cliente"] or "", "mesa": r["mesa"] or "",
                      "estado": r["status"], "total": m})
    cupo_usd = float(cupo["cupo_usd"])
    return {"nombre": cupo["nombre"], "clave": cupo["clave"], "cupo": cupo_usd, "consumido": total, "disponible": cupo_usd - total,
            "desde": desde, "hasta": hasta, "cuentas": filas}


def evaluar(conn, responsable: str, total_cuenta: float, fecha: Optional[str] = None, order_id: Optional[int] = None) -> Optional[dict]:
    """Estado del cupo contando la cuenta que se está armando (`total_cuenta`). None si el responsable no tiene cupo.
    `excede` = con esta cuenta se pasa del cupo. `aumenta` = la cuenta ya guardada crece (así no se pide PIN al re-guardar sin cambios)."""
    c = cupo_de(conn, responsable)
    if c is None:
        return None
    base = consumo(conn, c, fecha, excluir_order_id=order_id)
    previo = 0.0
    if order_id is not None:
        o = conn.execute("SELECT es_credito, responsable_credito FROM orders WHERE id=?", (order_id,)).fetchone()
        if o is not None and o["es_credito"] and normalizar(o["responsable_credito"] or "") in _nombres(c):
            previo = float(models.order_total_usd(conn, order_id) or 0)
    con_esta = base["consumido"] + float(total_cuenta or 0)
    return {**base, "esta_cuenta": float(total_cuenta or 0), "con_esta": con_esta, "disponible_despues": base["cupo"] - con_esta,
            "excede": con_esta > base["cupo"] + 1e-9, "aumenta": float(total_cuenta or 0) > previo + 1e-9}


def anotar_exceso(conn, ev: dict, order_id: Optional[int], autorizado_por: str, fecha: Optional[str] = None) -> None:
    ensure(conn)
    conn.execute("INSERT INTO cupos_excesos(fecha, clave, order_id, monto_cuenta, consumido_antes, cupo_usd, autorizado_por) VALUES (?,?,?,?,?,?,?)",
                 (fecha or models.fecha_negocio(conn), ev["clave"], order_id, ev["esta_cuenta"], ev["consumido"], ev["cupo"], autorizado_por))
    conn.commit()


