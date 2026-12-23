"""Datos de Inventario (Productos + Almacén) -- v5, edición PRUEBA.

Capa nueva y separada: usa solo la API pública de `models` (la tabla inventory_movements y las
columnas products.stock / products.stock_almacen que ya existen). Agrega tablas AUXILIARES:

  * inv_config     -> stock mínimo por producto (Barra y Almacén) para las alertas.
  * inv_mov_meta   -> quién hizo cada movimiento, con qué nota, a qué lote pertenece y si fue
                      revertido (así se puede "deshacer" dejando constancia, sin borrar nada).

Nunca borra movimientos: deshacer = registrar el movimiento contrario y marcar el original.
No importa `app` (app.py corre como script principal).
"""
from __future__ import annotations

import math
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Iterable, Optional

import models

BARRA, ALMACEN = "BARRA", "ALMACEN"

MOTIVOS_BARRA = ["MERMA", "ROTURA", "CONSUMO INTERNO", "CORTESÍA", "VENCIMIENTO", "AJUSTE MANUAL"]
MOTIVOS_ALMACEN = ["MERMA", "ROTURA", "VENCIMIENTO", "DEVOLUCIÓN A PROVEEDOR", "CONSUMO INTERNO", "AJUSTE MANUAL"]
# Salidas que NO son venta: cuentan como pérdida/merma en el reporte.
MOTIVOS_PERDIDA = {"MERMA", "ROTURA", "CONSUMO INTERNO", "CORTESÍA", "VENCIMIENTO",
                   "DEVOLUCIÓN A PROVEEDOR", "AJUSTE MANUAL"}
MOTIVOS_CON_NOTA = {"AJUSTE MANUAL"}          # la nota es obligatoria
MOTIVO_DESPACHO, MOTIVO_REPOSICION = "DESPACHO A BARRA", "REPOSICIÓN DE ALMACÉN"
MOTIVO_COMPRA, MOTIVO_CONTEO = "COMPRA", "CONTEO FÍSICO"
PREFIJO_REVERSION = "REVERSIÓN · "
NO_REVERTIBLES = {"STOCK INICIAL", "VENTA"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS inv_config (
    product_id  INTEGER PRIMARY KEY REFERENCES products(id),
    min_barra   REAL NOT NULL DEFAULT 0,
    min_almacen REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trago_servicio (
    trago_id    INTEGER PRIMARY KEY REFERENCES products(id),
    servicio_id INTEGER NOT NULL DEFAULT 0,          -- 0 = esa botella no sale de ningún «Servicio» (no se descuenta)
    actualizado TEXT,
    usuario     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS inv_mov_meta (
    movement_id   INTEGER PRIMARY KEY REFERENCES inventory_movements(id),
    usuario       TEXT NOT NULL DEFAULT '',
    nota          TEXT NOT NULL DEFAULT '',
    grupo         TEXT,
    revertido_por INTEGER,
    revierte_a    INTEGER
);
"""


class InventarioError(ValueError):
    """Error de validación mostrable al usuario."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# ---------------------------------------------------------------------------
# Autorización
# ---------------------------------------------------------------------------
def autorizar(conn: sqlite3.Connection, pin: str):
    """Usuario ADMIN activo cuyo PIN coincide (o None). Sirve para confirmar ajustes y reversiones."""
    pin = (pin or "").strip()
    if not pin:
        return None
    return conn.execute(
        "SELECT * FROM users WHERE pin = ? AND role = 'ADMIN' AND active = 1", (pin,)
    ).fetchone()


# ---------------------------------------------------------------------------
# Productos y mínimos
# ---------------------------------------------------------------------------
def _ids_base(conn) -> set[int]:
    return {p["id"] for p in models.list_products_base(conn)}


def minimos(conn) -> dict[int, tuple[float, float]]:
    return {r["product_id"]: (float(r["min_barra"]), float(r["min_almacen"]))
            for r in conn.execute("SELECT * FROM inv_config")}


def set_minimos(conn, product_id: int, min_barra: float, min_almacen: float) -> None:
    if min_barra < 0 or min_almacen < 0:
        raise InventarioError("Los mínimos no pueden ser negativos.")
    conn.execute(
        "INSERT INTO inv_config(product_id, min_barra, min_almacen) VALUES (?,?,?) "
        "ON CONFLICT(product_id) DO UPDATE SET min_barra=excluded.min_barra, min_almacen=excluded.min_almacen",
        (product_id, float(min_barra), float(min_almacen)))
    conn.commit()


def estado(barra: float, almacen: float, min_barra: float = 0, min_almacen: float = 0) -> str:
    """AGOTADO | SIN_BARRA | BAJO | OK."""
    if barra <= 0 and almacen <= 0:
        return "AGOTADO"
    if barra <= 0:
        return "SIN_BARRA"
    if (min_barra > 0 and barra <= min_barra) or (min_almacen > 0 and almacen <= min_almacen):
        return "BAJO"
    return "OK"


def snapshot(conn) -> list[dict]:
    """Un dict por producto con stock propio, en el orden del Punto de Venta."""
    mins = minimos(conn)
    filas = []
    for p in models.list_products_base_orden_pos(conn):
        mb, ma = mins.get(p["id"], (0.0, 0.0))
        b, a = float(p["stock"] or 0), float(p["stock_almacen"] or 0)
        filas.append({
            "id": p["id"], "categoria": p["category"], "nombre": p["name"], "barra": b, "almacen": a,
            "min_barra": mb, "min_almacen": ma, "estado": estado(b, a, mb, ma),
            "grupo": grupo_vista(p["category"], p["name"]),
        })
    return ordenar_por_grupo(filas)


def resumen(filas: Iterable[dict]) -> dict:
    filas = list(filas)
    c = {"AGOTADO": 0, "SIN_BARRA": 0, "BAJO": 0, "OK": 0}
    for f in filas:
        c[f["estado"]] += 1
    return {"n": len(filas), "agotados": c["AGOTADO"], "sin_barra": c["SIN_BARRA"], "bajos": c["BAJO"], "ok": c["OK"],
            "unid_barra": sum(f["barra"] for f in filas), "unid_almacen": sum(f["almacen"] for f in filas)}


# ---------------------------------------------------------------------------
# Movimientos
# ---------------------------------------------------------------------------
def _producto(conn, product_id: int):
    if product_id not in _ids_base(conn):
        raise InventarioError("Ese producto no maneja stock propio (es un combo/TOBO o un servicio).")
    return conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()


def _stock(conn, product_id: int, ubicacion: str) -> float:
    col = "stock" if ubicacion == BARRA else "stock_almacen"
    return float(conn.execute(f"SELECT {col} FROM products WHERE id = ?", (product_id,)).fetchone()[0] or 0)


def _mover(conn, product_id: int, ubicacion: str, delta: float, motivo: str, usuario: str, nota: str = "",
           grupo: Optional[str] = None, revierte_a: Optional[int] = None, permitir_negativo: bool = False) -> int:
    """Aplica el movimiento SIN commit. Devuelve el id del movimiento."""
    if not delta or not math.isfinite(delta):
        raise InventarioError("La cantidad debe ser un número distinto de cero.")
    actual = _stock(conn, product_id, ubicacion)
    if not permitir_negativo and actual + delta < -1e-9:
        nombre = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()[0]
        donde = "Barra" if ubicacion == BARRA else "Almacén"
        raise InventarioError(f"{nombre}: hay {actual:g} en {donde}; no se pueden sacar {abs(delta):g}.")
    col = "stock" if ubicacion == BARRA else "stock_almacen"
    conn.execute(f"UPDATE products SET {col} = {col} + ? WHERE id = ?", (float(delta), product_id))
    cur = conn.execute(
        "INSERT INTO inventory_movements(product_id, delta, reason, order_id, the_date, created_at, location) "
        "VALUES (?,?,?,?,?,?,?)",
        (product_id, float(delta), motivo, None, models.fecha_negocio(conn),
         datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ubicacion))
    mid = cur.lastrowid
    conn.execute(
        "INSERT INTO inv_mov_meta(movement_id, usuario, nota, grupo, revierte_a) VALUES (?,?,?,?,?)",
        (mid, usuario or "", (nota or "").strip(), grupo, revierte_a))
    return mid


def _transaccion(conn, fn):
    try:
        r = fn()
        conn.commit()
        return r
    except Exception:
        conn.rollback()
        raise


def ajustar(conn, product_id: int, ubicacion: str, delta: float, motivo: str, usuario: str, nota: str = "") -> int:
    """Ajuste/pérdida manual con MOTIVO obligatorio. `delta` negativo = sale, positivo = entra."""
    motivo = (motivo or "").strip()
    permitidos = MOTIVOS_BARRA if ubicacion == BARRA else MOTIVOS_ALMACEN
    if motivo not in permitidos:
        raise InventarioError("Elige el motivo del ajuste.")
    if motivo in MOTIVOS_CON_NOTA and not (nota or "").strip():
        raise InventarioError(f"Para «{motivo}» escribe una nota explicando qué pasó.")
    _producto(conn, product_id)
    return _transaccion(conn, lambda: _mover(conn, product_id, ubicacion, delta, motivo, usuario, nota))


# --- v12: los «TRAGO…» de licores se reponen por BOTELLA: 1 botella = N tragos, que entran directo a Barra ---
TRAGOS_POR_BOTELLA = 0            # 0 = desactivado; app.py lo fija (13) con V12
CAT_TRAGOS = "SERVICIOS DE WHISKY Y RON"
MOTIVO_BOTELLA = "REPOSICIÓN DE BOTELLA"
MOTIVO_BOTELLA_A_TRAGOS = "BOTELLA PASADA A TRAGOS"   # 🚀 v17b: la botella del «Servicio» que se abrió para tragos
VINCULAR_SERVICIO = False         # 🚀 v17b: app.py lo enciende: reponer tragos descuenta una botella del «Servicio»
SEPARAR_TRAGOS = False            # 🚀 v17b: app.py lo enciende: servicios / tragos / botellas separados en su categoría

# --- v17b: dentro de «Servicios de whisky y ron», Servicios / Tragos / Botellas / Otros (pedido 19/11/2026) ---
SUBGRUPOS = (("SERVICIO", "Servicios"), ("TRAGO", "Tragos"), ("BOTELLA", "Botellas"))


def subgrupo(categoria: str, nombre: str) -> str:
    """'Servicios' | 'Tragos' | 'Botellas' | 'Otros' para la categoría de whisky y ron; '' para las demás."""
    if not SEPARAR_TRAGOS or (categoria or "").strip().upper() != CAT_TRAGOS:
        return ""
    n = (nombre or "").strip().upper()
    for prefijo, etiqueta in SUBGRUPOS:
        if n.startswith(prefijo):
            return etiqueta
    return "Otros"


def grupo_vista(categoria: str, nombre: str) -> str:
    """Encabezado con que se muestra el producto: la categoría, y dentro de whisky y ron su subgrupo."""
    s = subgrupo(categoria, nombre)
    return f"{categoria} · {s}" if s else categoria


def ordenar_por_grupo(filas: list) -> list:
    """Deja juntos los productos de cada subgrupo sin cambiar el orden de las categorías ni dentro del subgrupo."""
    if not SEPARAR_TRAGOS:
        return filas
    orden_cat: dict = {}
    for f in filas:
        orden_cat.setdefault(f["categoria"], len(orden_cat))
    rango = {e: i for i, (_, e) in enumerate(SUBGRUPOS)}
    return sorted(filas, key=lambda f: (orden_cat[f["categoria"]], rango.get(subgrupo(f["categoria"], f["nombre"]), 9)))


def _base_licor(nombre: str) -> str:
    n = " ".join((nombre or "").upper().replace("’", "'").split())
    for prefijo in ("TRAGOS ", "TRAGO ", "SERVICIO ", "BOTELLA "):
        if n.startswith(prefijo):
            n = n[len(prefijo):]
            break
    return "".join(ch for ch in n if ch.isalnum())


def candidatos_servicio(conn) -> list:
    """Productos de whisky y ron de los que puede salir la botella de un trago (servicios y botellas con stock propio)."""
    base = _ids_base(conn)
    return [dict(r) for r in conn.execute(
        "SELECT id, name FROM products WHERE category = ? AND active = 1 ORDER BY name", (CAT_TRAGOS,))
        if r["id"] in base and not str(r["name"]).strip().upper().startswith(("TRAGO", "DESCORCHE"))]


def servicio_sugerido(conn, trago_id: int) -> Optional[int]:
    """El «Servicio» con el mismo nombre que el trago (TRAGO BUCHANAN'S -> SERVICIO BUCHANAN'S), solo si es uno y claro."""
    r = conn.execute("SELECT name FROM products WHERE id = ?", (trago_id,)).fetchone()
    if r is None:
        return None
    b = _base_licor(r[0])
    iguales = [c["id"] for c in candidatos_servicio(conn) if _base_licor(c["name"]) == b and str(c["name"]).upper().startswith("SERVICIO")]
    return iguales[0] if len(iguales) == 1 else None


def servicio_de(conn, trago_id: int) -> Optional[int]:
    """De qué producto sale la botella de este trago: su id, 0 si se dijo que de ninguno, None si falta decirlo."""
    r = conn.execute("SELECT servicio_id FROM trago_servicio WHERE trago_id = ?", (trago_id,)).fetchone()
    if r is not None:
        return int(r[0])
    return servicio_sugerido(conn, trago_id)


def fijar_servicio(conn, trago_id: int, servicio_id: Optional[int], usuario: str = "") -> None:
    conn.execute("INSERT INTO trago_servicio(trago_id, servicio_id, actualizado, usuario) VALUES (?,?,?,?) "
                 "ON CONFLICT(trago_id) DO UPDATE SET servicio_id=excluded.servicio_id, actualizado=excluded.actualizado, "
                 "usuario=excluded.usuario", (trago_id, int(servicio_id or 0), datetime.now().isoformat(timespec="seconds"), usuario or ""))
    conn.commit()


def _sacar_botellas(conn, servicio_id: int, botellas: float, usuario: str, nota: str, grupo: str) -> None:
    """Saca del «Servicio» las botellas que se abrieron para tragos: primero de Almacén, lo que falte de Barra."""
    del_alm = min(botellas, max(_stock(conn, servicio_id, ALMACEN), 0.0))
    resto = round(botellas - del_alm, 6)
    if resto > _stock(conn, servicio_id, BARRA) + 1e-9:
        nombre = conn.execute("SELECT name FROM products WHERE id = ?", (servicio_id,)).fetchone()[0]
        disp = _stock(conn, servicio_id, ALMACEN) + _stock(conn, servicio_id, BARRA)
        raise InventarioError(f"{nombre}: hay {disp:g} botella(s) entre Almacén y Barra y se quieren pasar {botellas:g} a tragos. "
                              "Registra primero la compra de esas botellas.")
    if del_alm > 1e-9:
        _mover(conn, servicio_id, ALMACEN, -del_alm, MOTIVO_BOTELLA_A_TRAGOS, usuario, nota, grupo)
    if resto > 1e-9:
        _mover(conn, servicio_id, BARRA, -resto, MOTIVO_BOTELLA_A_TRAGOS, usuario, nota, grupo)


def es_trago(conn, product_id: int) -> bool:
    """True si el producto se vende por trago (licores cuyo nombre empieza por «TRAGO»)."""
    if TRAGOS_POR_BOTELLA <= 0:
        return False
    r = conn.execute("SELECT category, name FROM products WHERE id = ?", (product_id,)).fetchone()
    return bool(r) and r[0] == CAT_TRAGOS and str(r[1] or "").strip().upper().startswith("TRAGO")


def _nota_botellas(botellas: float, nota: str = "") -> str:
    base = f"{botellas:g} botella(s) × {TRAGOS_POR_BOTELLA:g} tragos"
    return f"{base} · {nota.strip()}" if (nota or "").strip() else base


def _entrada(conn, product_id: int, cantidad: float, usuario: str, nota: str = "", grupo: Optional[str] = None) -> int:
    """Entrada por compra SIN commit. Un trago entra por botellas (× N tragos, a Barra); cocina, a Barra; lo demás, a Almacén."""
    if es_trago(conn, product_id):
        sid = None
        if VINCULAR_SERVICIO:
            sid = servicio_de(conn, product_id)
            if sid is None:
                nombre = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()[0]
                raise InventarioError(f"Falta indicar de qué «Servicio» sale la botella de {nombre} "
                                      "(Inventario → elige el trago y usa «Compra / reponer»: el programa lo pregunta).")
            grupo = grupo or (uuid.uuid4().hex[:10] if sid else None)   # así «Deshacer» revierte las dos cosas juntas
        mid = _mover(conn, product_id, BARRA, cantidad * TRAGOS_POR_BOTELLA, MOTIVO_BOTELLA, usuario,
                     _nota_botellas(cantidad, nota), grupo)
        if sid:
            tr = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()[0]
            _sacar_botellas(conn, sid, cantidad, usuario, f"para {tr}" + (f" · {nota.strip()}" if (nota or "").strip() else ""), grupo)
        return mid
    return _mover(conn, product_id, ubicacion_compra(conn, product_id), cantidad, MOTIVO_COMPRA, usuario, nota, grupo)


# --- v17h: los ingredientes de cocina no pasan por Almacén: la compra entra directo a Barra (donde los descuentan los platos) ---
CATS_DIRECTO_BARRA = {"COCINA"}


def ubicacion_compra(conn, product_id: int) -> str:
    r = conn.execute("SELECT category FROM products WHERE id = ?", (product_id,)).fetchone()
    return BARRA if r and str(r[0] or "").strip().upper() in CATS_DIRECTO_BARRA else ALMACEN


def compra(conn, product_id: int, cantidad: float, usuario: str, nota: str = "") -> int:
    """Compra / reposición. Para un «TRAGO…», `cantidad` son BOTELLAS: cada una suma TRAGOS_POR_BOTELLA tragos en Barra."""
    if cantidad <= 0:
        raise InventarioError("La cantidad de la compra debe ser mayor que cero.")
    _producto(conn, product_id)
    return _transaccion(conn, lambda: _entrada(conn, product_id, cantidad, usuario, nota))


def despachar(conn, product_id: int, cantidad: float, usuario: str, nota: str = "") -> str:
    return despachar_lote(conn, [(product_id, cantidad)], usuario, nota)["lote"]


def validar_lote(conn, items: list[tuple[int, float]], accion: str) -> list[str]:
    """Problemas que impedirían el lote completo (vacío = todo bien). `accion`: 'despacho' | 'compra'."""
    problemas, base, usados = [], _ids_base(conn), {}
    for pid, cant in items:
        if pid not in base:
            problemas.append(f"Producto #{pid}: no maneja stock propio.")
            continue
        if cant <= 0 or not math.isfinite(cant):
            problemas.append(f"Producto #{pid}: cantidad inválida.")
            continue
        usados[pid] = usados.get(pid, 0) + cant
    if accion == "despacho":
        for pid, total in usados.items():
            disp = _stock(conn, pid, ALMACEN)
            if total > disp + 1e-9:
                nombre = conn.execute("SELECT name FROM products WHERE id = ?", (pid,)).fetchone()[0]
                problemas.append(f"{nombre}: en Almacén hay {disp:g} y quieres despachar {total:g}.")
    if not items:
        problemas.append("No hay productos en la lista.")
    return problemas


def despachar_lote(conn, items: list[tuple[int, float]], usuario: str, nota: str = "") -> dict:
    """Despacha varios productos de Almacén a Barra de una vez: o se aplican todos o ninguno."""
    problemas = validar_lote(conn, items, "despacho")
    if problemas:
        raise InventarioError("\n".join(problemas))
    lote = uuid.uuid4().hex[:10]

    def aplicar():
        for pid, cant in items:
            _mover(conn, pid, ALMACEN, -cant, MOTIVO_DESPACHO, usuario, nota, lote)
            _mover(conn, pid, BARRA, cant, MOTIVO_REPOSICION, usuario, nota, lote)

    _transaccion(conn, aplicar)
    return {"lote": lote, "n": len(items), "unidades": sum(c for _, c in items)}


def compra_lote(conn, items: list[tuple[int, float]], usuario: str, nota: str = "") -> dict:
    problemas = validar_lote(conn, items, "compra")
    if problemas:
        raise InventarioError("\n".join(problemas))
    lote = uuid.uuid4().hex[:10]
    _transaccion(conn, lambda: [_entrada(conn, pid, cant, usuario, nota, lote) for pid, cant in items])
    return {"lote": lote, "n": len(items), "unidades": sum(c for _, c in items)}


def registrar_autoria(conn, desde_id: int, usuario: str, nota: str = "") -> int:
    """Marca como hechos por `usuario` los movimientos creados después de `desde_id` que no tengan
    meta (p. ej. los del conteo físico, que genera models.aplicar_conteo_fisico). Devuelve cuántos."""
    ids = [r[0] for r in conn.execute(
        "SELECT m.id FROM inventory_movements m LEFT JOIN inv_mov_meta x ON x.movement_id = m.id "
        "WHERE m.id > ? AND x.movement_id IS NULL AND m.order_id IS NULL", (desde_id,))]
    grupo = uuid.uuid4().hex[:10] if ids else None
    for i in ids:
        conn.execute("INSERT INTO inv_mov_meta(movement_id, usuario, nota, grupo) VALUES (?,?,?,?)",
                     (i, usuario or "", nota, grupo))
    conn.commit()
    return len(ids)


def ultimo_movimiento_id(conn) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM inventory_movements").fetchone()[0])


# ---------------------------------------------------------------------------
# Deshacer
# ---------------------------------------------------------------------------
def _fila_mov(conn, mid: int):
    return conn.execute(
        "SELECT m.*, x.usuario, x.nota, x.grupo, x.revertido_por, x.revierte_a "
        "FROM inventory_movements m LEFT JOIN inv_mov_meta x ON x.movement_id = m.id WHERE m.id = ?", (mid,)).fetchone()


def _grupo(conn, m) -> list:
    """Filas que se revierten juntas: el lote, o el par Almacén/Barra de un despacho antiguo."""
    if m["grupo"]:
        return conn.execute(
            "SELECT m.*, x.usuario, x.nota, x.grupo, x.revertido_por, x.revierte_a FROM inventory_movements m "
            "JOIN inv_mov_meta x ON x.movement_id = m.id WHERE x.grupo = ? ORDER BY m.id", (m["grupo"],)).fetchall()
    if m["reason"] in (MOTIVO_DESPACHO, MOTIVO_REPOSICION):
        otro = MOTIVO_REPOSICION if m["reason"] == MOTIVO_DESPACHO else MOTIVO_DESPACHO
        par = conn.execute(
            "SELECT m.*, x.usuario, x.nota, x.grupo, x.revertido_por, x.revierte_a FROM inventory_movements m "
            "LEFT JOIN inv_mov_meta x ON x.movement_id = m.id "
            "WHERE m.product_id = ? AND m.reason = ? AND m.created_at = ? AND ABS(m.delta) = ABS(?) "
            "AND x.revertido_por IS NULL ORDER BY ABS(m.id - ?) LIMIT 1",
            (m["product_id"], otro, m["created_at"], m["delta"], m["id"])).fetchone()
        if par is not None:
            return sorted([m, par], key=lambda r: r["id"])
    return [m]


def puede_revertir(conn, mid: int) -> tuple[bool, str]:
    m = _fila_mov(conn, mid)
    if m is None:
        return False, "No existe ese movimiento."
    if m["order_id"] is not None or m["reason"] in NO_REVERTIBLES:
        return False, "Las ventas y el stock inicial no se deshacen desde aquí (cancela o reabre la cuenta)."
    if m["revierte_a"] is not None or str(m["reason"]).startswith(PREFIJO_REVERSION):
        return False, "Eso ya es una reversión."
    filas = _grupo(conn, m)
    if any(f["revertido_por"] is not None for f in filas):
        return False, "Ya fue revertido."
    return True, ""


def revertir(conn, mid: int, usuario: str, nota: str = "") -> dict:
    """Deshace el movimiento (y todo su lote): registra el contrario y marca el original."""
    ok, porque = puede_revertir(conn, mid)
    if not ok:
        raise InventarioError(porque)
    filas = _grupo(conn, _fila_mov(conn, mid))
    lote = uuid.uuid4().hex[:10]

    def aplicar():
        for f in filas:
            nuevo = _mover(conn, f["product_id"], f["location"], -float(f["delta"]),
                           PREFIJO_REVERSION + f["reason"], usuario, nota, lote, revierte_a=f["id"])
            conn.execute("INSERT INTO inv_mov_meta(movement_id, usuario, nota, revertido_por) VALUES (?,?,?,?) "
                         "ON CONFLICT(movement_id) DO UPDATE SET revertido_por=excluded.revertido_por",
                         (f["id"], f["usuario"] or "", f["nota"] or "", nuevo))

    _transaccion(conn, aplicar)
    return {"n": len(filas), "lote": lote}


# ---------------------------------------------------------------------------
# Consultas para historial / reportes
# ---------------------------------------------------------------------------
def historial(conn, desde: Optional[str] = None, hasta: Optional[str] = None, product_id: Optional[int] = None,
              categoria: Optional[str] = None, incluir_ventas: bool = False, limite: int = 500) -> list[dict]:
    sql = ("SELECT m.id, m.product_id, m.delta, m.reason, m.the_date, m.created_at, m.location, m.order_id, "
           "p.name AS producto, p.category AS categoria, COALESCE(x.usuario,'') AS usuario, COALESCE(x.nota,'') AS nota, "
           "x.revertido_por, x.revierte_a "
           "FROM inventory_movements m JOIN products p ON p.id = m.product_id "
           "LEFT JOIN inv_mov_meta x ON x.movement_id = m.id WHERE 1=1")
    par: list = []
    if not incluir_ventas:
        sql += " AND m.order_id IS NULL AND m.reason <> 'STOCK INICIAL'"
    if desde:
        sql += " AND m.the_date >= ?"; par.append(desde)
    if hasta:
        sql += " AND m.the_date <= ?"; par.append(hasta)
    if product_id:
        sql += " AND m.product_id = ?"; par.append(product_id)
    if categoria:
        sql += " AND p.category = ?"; par.append(categoria)
    sql += " ORDER BY m.id DESC LIMIT ?"; par.append(limite)
    return [dict(r) for r in conn.execute(sql, par)]


def consumo(conn, desde: str, hasta: str, dias_objetivo: int = 7) -> dict:
    """Ventas (unidades de Barra descontadas por cuentas) por producto en el periodo, contra el stock actual.

    Usa los movimientos con order_id (incluye el efecto de TOBO/promos sobre su producto base y descuenta las
    cuentas canceladas, que reponen stock). Devuelve filas + resumen."""
    d1, d2 = datetime.strptime(desde, "%Y-%m-%d").date(), datetime.strptime(hasta, "%Y-%m-%d").date()
    dias = max(1, (d2 - d1).days + 1)
    vendido = {r["product_id"]: float(r["u"] or 0) for r in conn.execute(
        "SELECT product_id, -SUM(delta) AS u FROM inventory_movements "
        "WHERE order_id IS NOT NULL AND the_date >= ? AND the_date <= ? GROUP BY product_id", (desde, hasta))}
    filas = []
    for f in snapshot(conn):
        v = max(0.0, vendido.get(f["id"], 0.0))
        prom = v / dias
        total = f["barra"] + f["almacen"]
        cobertura = (total / prom) if prom > 0 else None
        sugerido = max(0, math.ceil(prom * dias_objetivo - total - 1e-9)) if prom > 0 else 0
        filas.append({**f, "vendido": v, "prom_dia": prom, "total": total, "cobertura_dias": cobertura,
                      "sugerido": sugerido})
    filas.sort(key=lambda r: (-r["vendido"], r["nombre"]))
    con_ventas = [f for f in filas if f["vendido"] > 0]
    return {
        "desde": desde, "hasta": hasta, "dias": dias, "dias_objetivo": dias_objetivo, "filas": filas,
        "resumen": {
            "unidades": sum(f["vendido"] for f in filas), "con_ventas": len(con_ventas),
            "sin_ventas": len(filas) - len(con_ventas),
            "a_reponer": sum(1 for f in filas if f["sugerido"] > 0),
            "criticos": sum(1 for f in con_ventas if f["cobertura_dias"] is not None and f["cobertura_dias"] < 2),
        },
    }


def mermas(conn, desde: str, hasta: str) -> dict:
    """Pérdidas y diferencias de conteo del periodo (excluye lo que fue revertido y sus reversiones)."""
    movs = [m for m in historial(conn, desde, hasta, limite=100000) if m["revertido_por"] is None and m["revierte_a"] is None]
    perdidas = [m for m in movs if m["delta"] < 0 and m["reason"] in MOTIVOS_PERDIDA]
    conteos = [m for m in movs if m["reason"] == MOTIVO_CONTEO]
    por_motivo: dict[str, dict] = {}
    for m in perdidas:
        d = por_motivo.setdefault(m["reason"], {"motivo": m["reason"], "n": 0, "unidades": 0.0})
        d["n"] += 1
        d["unidades"] += -m["delta"]
    por_producto: dict[int, dict] = {}
    for m in perdidas:
        d = por_producto.setdefault(m["product_id"], {"producto": m["producto"], "categoria": m["categoria"], "unidades": 0.0, "n": 0})
        d["unidades"] += -m["delta"]
        d["n"] += 1
    faltante = sum(-m["delta"] for m in conteos if m["delta"] < 0)
    sobrante = sum(m["delta"] for m in conteos if m["delta"] > 0)
    return {
        "desde": desde, "hasta": hasta, "perdidas": perdidas, "conteos": conteos,
        "por_motivo": sorted(por_motivo.values(), key=lambda d: -d["unidades"]),
        "por_producto": sorted(por_producto.values(), key=lambda d: -d["unidades"]),
        "totales": {"perdidas_unid": sum(-m["delta"] for m in perdidas), "n_perdidas": len(perdidas),
                    "conteo_faltante": faltante, "conteo_sobrante": sobrante, "n_conteos": len(conteos)},
    }


def rango_preset(preset: str, hoy: str) -> tuple[str, str]:
    d = datetime.strptime(hoy, "%Y-%m-%d").date()
    if preset == "hoy":
        return hoy, hoy
    if preset == "7d":
        return (d - timedelta(days=6)).isoformat(), hoy
    if preset == "semana":
        return (d - timedelta(days=d.weekday())).isoformat(), hoy
    if preset == "mes":
        return d.replace(day=1).isoformat(), hoy
    if preset == "30d":
        return (d - timedelta(days=29)).isoformat(), hoy
    raise ValueError(preset)


# ---------------------------------------------------------------------------
# Catálogo (pestaña Productos)
# ---------------------------------------------------------------------------
def catalogo(conn, prods: Optional[list] = None) -> list[dict]:
    """Productos del catálogo con su tipo de inventario, en el orden del Punto de Venta.

    tipo: 'stock' (maneja stock propio) | 'hijo' (TOBO: descuenta del stock de otro producto) |
          'combo' (se arma con otros productos) | 'sin' (servicio/trago/billar: sin inventario)."""
    prods = prods if prods is not None else models.list_products_orden_pos(conn)
    base_ids = _ids_base(conn)
    mins = minimos(conn)
    filas = []
    for p in prods:
        pid = p["id"]
        tipo, b, a, mb, ma, est = "sin", 0.0, 0.0, 0.0, 0.0, "OK"
        if pid in base_ids:
            tipo = "stock"
            b, a = float(p.get("stock") or 0), float(p.get("stock_almacen") or 0)
            mb, ma = mins.get(pid, (0.0, 0.0))
            est = estado(b, a, mb, ma)
        elif p.get("es_combo"):
            tipo = "combo"
        elif p.get("parent_product_name"):
            tipo = "hijo"
        filas.append({
            "id": pid, "categoria": p["category"], "nombre": p["name"], "precio": float(p.get("price") or 0), "tipo": tipo,
            "barra": b, "almacen": a, "min_barra": mb, "min_almacen": ma, "estado": est,
            "base": p.get("parent_product_name") or "", "mult": p.get("multiplier", 1) or 1,
            "grupo": grupo_vista(p["category"], p["name"]),
            "combo": p.get("combo_componentes") or "",
        })
    return filas
