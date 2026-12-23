"""Copia de la parte de DATOS de v17h_auditoria.py (auditoria de conteos fisicos: esperado / contado / ventas), sin pantallas."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Optional

import models
import v4_inv_datos as inv

SCHEMA = """
CREATE TABLE IF NOT EXISTS inv_conteos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha       TEXT NOT NULL,
    usuario     TEXT NOT NULL DEFAULT '',
    product_id  INTEGER NOT NULL,
    ubicacion   TEXT NOT NULL,
    inicial     REAL NOT NULL DEFAULT 0,
    entradas    REAL NOT NULL DEFAULT 0,
    vendido     REAL NOT NULL DEFAULT 0,
    mermas      REAL NOT NULL DEFAULT 0,
    salidas     REAL NOT NULL DEFAULT 0,
    esperado    REAL NOT NULL DEFAULT 0,
    contado     REAL NOT NULL DEFAULT 0,
    mov_hasta   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_inv_conteos_prod ON inv_conteos(product_id, ubicacion, id);
"""
MOTIVO_CONTEO = models.MOTIVO_CONTEO_FISICO
NOMBRE_UBIC = {inv.BARRA: "Barra", inv.ALMACEN: "Almacén"}


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _r(x: float) -> float:
    return round(float(x or 0), 4)


def _precio(conn, pid: int) -> float:
    try:
        return float(models.get_current_price(conn, pid) or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _punto_de_partida(conn, pid: int, ubic: str, desde_id: int) -> tuple[int, Optional[str]]:
    """(id del último movimiento ya cubierto por el conteo anterior, fecha de ese conteo)."""
    r = conn.execute("SELECT mov_hasta, fecha FROM inv_conteos WHERE product_id=? AND ubicacion=? AND mov_hasta<=? "
                     "ORDER BY id DESC LIMIT 1", (pid, ubic, desde_id)).fetchone()
    if r:
        return int(r[0]), r[1]
    r = conn.execute("SELECT id, created_at, the_date FROM inventory_movements WHERE product_id=? AND location=? AND reason=? "
                     "AND id<=? ORDER BY id DESC LIMIT 1", (pid, ubic, MOTIVO_CONTEO, desde_id)).fetchone()
    if r:
        return int(r[0]), (r[1] or r[2])
    return 0, None


def registrar(conn, conteos, desde_id: int, usuario: str = "") -> dict:
    """Llamar JUSTO DESPUÉS de models.aplicar_conteo_fisico(conn, conteos), con `desde_id` = último movimiento ANTES de
    aplicarlo. Guarda el conteo y devuelve el informe {fecha, usuario, filas[...], totales}."""
    ensure(conn)
    hasta = inv.ultimo_movimiento_id(conn)
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M")
    filas = []
    for pid, barra, alm in conteos:
        p = conn.execute("SELECT name, category, 0, stock, stock_almacen FROM products WHERE id=?", (pid,)).fetchone()
        if p is None:
            continue
        for ubic, contado in ((inv.BARRA, barra), (inv.ALMACEN, alm)):
            if contado is None:
                continue
            ajuste = conn.execute("SELECT COALESCE(SUM(delta),0) FROM inventory_movements WHERE product_id=? AND location=? "
                                  "AND reason=? AND id>? AND id<=?", (pid, ubic, MOTIVO_CONTEO, desde_id, hasta)).fetchone()[0]
            ahora = float(p[3] if ubic == inv.BARRA else p[4] or 0)
            if abs(ahora - float(contado)) > 1e-6:   # el conteo no se pudo aplicar a este producto: no se audita
                continue
            esperado = float(contado) - float(ajuste)
            ini_id, fecha_ant = _punto_de_partida(conn, pid, ubic, desde_id)
            entradas = vendido = mermas = salidas = 0.0
            for m in conn.execute("SELECT delta, reason, order_id FROM inventory_movements WHERE product_id=? AND location=? "
                                  "AND id>? AND id<=?", (pid, ubic, ini_id, desde_id)):
                d = float(m[0] or 0)
                if m[1] == "STOCK INICIAL":
                    continue   # queda dentro del «inicial»
                if m[2] is not None or m[1] == "VENTA":
                    vendido -= d                       # una venta resta; si se quitó de la cuenta, devuelve
                elif d > 0:
                    entradas += d
                elif m[1] in inv.MOTIVOS_PERDIDA:   # merma, rotura, vencimiento, cortesía, consumo interno...
                    mermas -= d
                else:                               # despacho a Barra, botellas abiertas para tragos, reversiones
                    salidas -= d
            inicial = esperado - entradas + vendido + mermas + salidas
            precio = _precio(conn, pid)
            dif = float(contado) - esperado
            fila = {"id": pid, "producto": p[0], "categoria": p[1], "ubicacion": ubic, "desde": fecha_ant or "inicio",
                    "inicial": _r(inicial), "entradas": _r(entradas), "vendido": _r(vendido), "mermas": _r(mermas), "salidas": _r(salidas),
                    "esperado": _r(esperado), "contado": _r(contado), "diferencia": _r(dif), "precio": precio,
                    "valor": round(dif * precio, 2)}
            filas.append(fila)
            conn.execute("INSERT INTO inv_conteos(fecha, usuario, product_id, ubicacion, inicial, entradas, vendido, mermas, salidas, esperado, "
                         "contado, mov_hasta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (fecha, usuario or "", pid, ubic, fila["inicial"], fila["entradas"], fila["vendido"], fila["mermas"], fila["salidas"],
                          fila["esperado"], fila["contado"], hasta))
    conn.commit()
    filas.sort(key=lambda f: (-abs(f["valor"]), -abs(f["diferencia"]), f["producto"]))
    return {"fecha": fecha, "usuario": usuario, "filas": filas, "totales": totales(filas)}


def totales(filas) -> dict:
    faltan = [f for f in filas if f["diferencia"] < -1e-6]
    sobran = [f for f in filas if f["diferencia"] > 1e-6]
    return {"n": len(filas), "iguales": len(filas) - len(faltan) - len(sobran), "faltan": len(faltan), "sobran": len(sobran),
            "valor_faltante": round(sum(f["valor"] for f in faltan), 2), "valor_sobrante": round(sum(f["valor"] for f in sobran), 2),
            "valor_neto": round(sum(f["valor"] for f in filas), 2)}


def historial(conn, limite: int = 30) -> list[dict]:
    """Conteos guardados (uno por fecha/usuario), el más reciente primero."""
    ensure(conn)
    return [dict(zip(("fecha", "usuario", "n"), r)) for r in conn.execute(
        "SELECT fecha, usuario, COUNT(*) FROM inv_conteos GROUP BY fecha, usuario ORDER BY MAX(id) DESC LIMIT ?", (limite,))]


def informe_guardado(conn, fecha: str, usuario: str) -> dict:
    ensure(conn)
    filas = []
    cur = conn.execute("SELECT c.*, p.name, p.category FROM inv_conteos c JOIN products p ON p.id=c.product_id "
                       "WHERE c.fecha=? AND c.usuario=? ORDER BY c.id", (fecha, usuario))
    cols = [d[0] for d in cur.description]
    for r in cur.fetchall():
        r = dict(zip(cols, r))
        dif = r["contado"] - r["esperado"]
        filas.append({"id": r["product_id"], "producto": r["name"], "categoria": r["category"], "ubicacion": r["ubicacion"],
                      "desde": "", "inicial": r["inicial"], "entradas": r["entradas"], "vendido": r["vendido"],
                      "mermas": r["mermas"], "salidas": r["salidas"], "esperado": r["esperado"], "contado": r["contado"], "diferencia": _r(dif),
                      "precio": _precio(conn, r["product_id"]), "valor": round(dif * _precio(conn, r["product_id"]), 2)})
    filas.sort(key=lambda f: (-abs(f["valor"]), -abs(f["diferencia"]), f["producto"]))
    return {"fecha": fecha, "usuario": usuario, "filas": filas, "totales": totales(filas)}


