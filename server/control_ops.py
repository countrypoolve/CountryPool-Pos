"""Copia de la PARTE DE DATOS de v12_control.py de la app de escritorio (sin las pantallas de Tkinter), para que el
servidor web registre en la MISMA tabla `auditoria_operaciones`, con el mismo formato.

v12 -- control de operaciones delicadas (🧪 solo PRUEBA por ahora).

Eliminar o cancelar una cuenta, reabrir una cuenta ya pagada, anular un pago y quitar productos de una cuenta ya
guardada quedan BLOQUEADOS para el cajero y el mesero: hace falta la clave (PIN) de un administrador. Siempre se pide
el MOTIVO, y cada operación queda anotada en `auditoria_operaciones`: qué se hizo, sobre qué cuenta, por qué, quién lo
pidió, quién lo autorizó y cuándo. El administrador no necesita clave (ya es él), pero también deja motivo y rastro.

La parte de datos no usa pantallas ni importa `app`; los diálogos y la pestaña «Auditoría» están al final.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Optional

import models

ACTIVO = False     # app.py lo enciende (ES_PRUEBA)

CANCELAR, ELIMINAR, REABRIR, ANULAR_PAGO, QUITAR_PRODUCTOS = "CANCELAR_CUENTA", "ELIMINAR_CUENTA", "REABRIR_CUENTA", "ANULAR_PAGO", "QUITAR_PRODUCTOS"
ETIQUETAS = {CANCELAR: "Cancelar cuenta", ELIMINAR: "Eliminar cuenta", REABRIR: "Reabrir cuenta pagada",
             ANULAR_PAGO: "Anular un pago", QUITAR_PRODUCTOS: "Quitar productos de una cuenta guardada"}
MOTIVOS = {
    CANCELAR: ["Error al cargar", "Cliente se retiró", "Cuenta duplicada", "Otro"],
    ELIMINAR: ["Cuenta de prueba", "Cuenta duplicada", "Error al cargar", "Otro"],
    REABRIR: ["Error en el cobro", "Error en los productos", "Cambio de forma de pago", "Otro"],
    ANULAR_PAGO: ["Monto equivocado", "Método de pago equivocado", "Pago duplicado", "Otro"],
    QUITAR_PRODUCTOS: ["Error al cargar", "El cliente lo devolvió", "No había el producto", "Otro"],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS auditoria_operaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT, fecha TEXT NOT NULL, creado_en TEXT NOT NULL, operacion TEXT NOT NULL,
    order_id INTEGER, detalle TEXT NOT NULL DEFAULT '', motivo TEXT NOT NULL DEFAULT '',
    solicitado_por TEXT NOT NULL DEFAULT '', rol_solicitante TEXT NOT NULL DEFAULT '', autorizado_por TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_auditoria_fecha ON auditoria_operaciones(fecha);
"""


class ControlError(Exception):
    pass


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def es_admin(usuario) -> bool:
    try:
        return usuario is not None and usuario["role"] == "ADMIN"
    except (KeyError, IndexError, TypeError):
        return False


def _nombre(usuario) -> str:
    try:
        return str(usuario["nombre"] or "")
    except (KeyError, IndexError, TypeError):
        return ""


def _rol(usuario) -> str:
    try:
        return str(usuario["role"] or "")
    except (KeyError, IndexError, TypeError):
        return ""


def registrar(conn, operacion: str, solicitante, autorizado_por: str, motivo: str, order_id: Optional[int] = None, detalle: str = "") -> int:
    """Anota la operación YA HECHA. `solicitante` es la fila del usuario que la pidió (o su nombre)."""
    if operacion not in ETIQUETAS:
        raise ControlError("Operación no válida.")
    motivo = (motivo or "").strip()
    if not motivo:
        raise ControlError("Falta el motivo.")
    ensure(conn)
    nombre = solicitante if isinstance(solicitante, str) else _nombre(solicitante)
    rol = "" if isinstance(solicitante, str) else _rol(solicitante)
    try:
        fecha = models.fecha_negocio(conn)
    except Exception:
        fecha = datetime.now().strftime("%Y-%m-%d")
    cur = conn.execute(
        "INSERT INTO auditoria_operaciones(fecha, creado_en, operacion, order_id, detalle, motivo, solicitado_por, rol_solicitante, autorizado_por) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (fecha, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), operacion, order_id, (detalle or "").strip(), motivo, nombre, rol,
         (autorizado_por or "").strip()))
    conn.commit()
    return cur.lastrowid


def historial(conn, desde: Optional[str] = None, hasta: Optional[str] = None, operacion: Optional[str] = None, limite: int = 1000) -> list[dict]:
    ensure(conn)
    sql, args = "SELECT * FROM auditoria_operaciones WHERE 1=1", []
    if desde:
        sql += " AND fecha >= ?"
        args.append(desde)
    if hasta:
        sql += " AND fecha <= ?"
        args.append(hasta)
    if operacion:
        sql += " AND operacion = ?"
        args.append(operacion)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limite])]


def detalle_cuenta(conn, order_id: int) -> str:
    """Texto corto de la cuenta para el rastro (se toma ANTES de eliminarla)."""
    o = models.get_order(conn, order_id)
    if o is None:
        return f"Cuenta #{order_id}"
    try:
        total = float(models.order_total_usd(conn, order_id))
    except Exception:
        total = 0.0
    partes = [x for x in ((o["mesa"] or "").strip(), (o["cliente"] or "").strip()) if x]
    return f"Cuenta #{order_id} · " + (" · ".join(partes) or "sin nombre") + f" · ${total:,.2f} · mesero {(o['mesero'] or '—').strip() or '—'}"


def productos_quitados(conn, order_id: int, items_nuevos) -> list[tuple[str, float, float]]:
    """Productos que la cuenta guardada tenía y que ahora vienen con MENOS cantidad (o ya no vienen):
    [(nombre, cantidad antes, cantidad ahora)]. `items_nuevos`: [(product_id, cantidad, precio)]."""
    antes: dict[int, float] = {}
    nombres: dict[int, str] = {}
    for it in models.order_items(conn, order_id):
        pid = it["product_id"]
        antes[pid] = antes.get(pid, 0.0) + float(it["quantity"] or 0)
        claves = it.keys()
        nombres[pid] = it["product_name"] if "product_name" in claves else (it["name"] if "name" in claves else "")
    ahora: dict[int, float] = {}
    for fila in items_nuevos or []:
        ahora[fila[0]] = ahora.get(fila[0], 0.0) + float(fila[1] or 0)
    quitados = []
    for pid, cant in antes.items():
        nueva = ahora.get(pid, 0.0)
        if nueva < cant - 1e-9:
            nombre = nombres.get(pid) or ""
            if not nombre:
                r = conn.execute("SELECT name FROM products WHERE id = ?", (pid,)).fetchone()
                nombre = r[0] if r else f"producto #{pid}"
            quitados.append((nombre, cant, nueva))
    return quitados


def texto_quitados(quitados) -> str:
    return "; ".join(f"{n}: {a:g} → {b:g}" for n, a, b in quitados)


