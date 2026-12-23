"""Promociones configurables -- v5, edición PRUEBA (capa de datos, sin interfaz).

Una promoción tiene: nombre, precio fijo en $, minutos de billar incluidos (0 = sin billar), un contenido y,
opcionalmente, días de la semana y fechas en que está vigente.

El contenido son GRUPOS; cada grupo tiene una o más OPCIONES (producto + cantidad):
  * grupo con 1 opción  -> producto FIJO (siempre va)              ej. 1 × NACHO
  * grupo con 2+ opciones -> "A ELEGIR UNO" al aplicar la promo     ej. Cerveza: TOBO POLAR NEGRA | TOBO POLAR LIGHT

Al aplicarla, cada opción se convierte a unidades del producto base que lleva el stock:
  * TOBO / presentación (producto con `parent_product_id`) -> cantidad × multiplicador del producto base
    (1 TOBO POLAR NEGRA = 10 unidades de POLAR NEGRA)
  * combo (TOBO MIXTO...) -> sus componentes (5 POLAR NEGRA + 5 POLAR LIGHT)
  * producto con stock propio -> tal cual
  * producto sin inventario (cóctel, servicio) -> no descuenta nada

Se agrega UN solo renglón a la cuenta con el precio de la promo (no se desglosa) y se descuenta el stock de cada
componente. Cada aplicación queda en `promo_ventas` (para el reporte). Las 4 promos de siempre se migran solas.

No importa `app` ni tkinter.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from typing import Optional

import models

DIAS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
SETTING_MIGRADAS = "promos_v5_migradas"

SCHEMA = """
CREATE TABLE IF NOT EXISTS promos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre      TEXT NOT NULL UNIQUE,
    descripcion TEXT NOT NULL DEFAULT '',
    precio_usd  REAL NOT NULL,
    minutos     REAL NOT NULL DEFAULT 0,
    product_id  INTEGER REFERENCES products(id),
    activa      INTEGER NOT NULL DEFAULT 1,
    dias        TEXT NOT NULL DEFAULT '',
    desde       TEXT,
    hasta       TEXT,
    orden       INTEGER NOT NULL DEFAULT 0,
    eliminada   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS promo_grupos (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    promo_id INTEGER NOT NULL REFERENCES promos(id),
    orden    INTEGER NOT NULL DEFAULT 0,
    etiqueta TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS promo_opciones (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    grupo_id   INTEGER NOT NULL REFERENCES promo_grupos(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    cantidad   REAL NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS promo_ventas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    promo_id    INTEGER NOT NULL REFERENCES promos(id),
    promo_nombre TEXT NOT NULL,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    fecha       TEXT NOT NULL,
    precio_usd  REAL NOT NULL,
    minutos     REAL NOT NULL DEFAULT 0,
    mesa        TEXT NOT NULL DEFAULT '',
    elecciones  TEXT NOT NULL DEFAULT '',
    consumo     TEXT NOT NULL DEFAULT '[]',
    usuario     TEXT NOT NULL DEFAULT '',
    devuelta    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_promo_ventas_fecha ON promo_ventas(fecha);
"""


class PromoError(ValueError):
    """Error de validación mostrable al usuario."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
    migrar_legadas(conn)
    instalar_cancelacion()


# ---------------------------------------------------------------------------
# Productos
# ---------------------------------------------------------------------------
def _categorias_excluidas() -> set[str]:
    return {models.CATEGORIA_PROMOCIONES, "BILLAR", "CONTROL DE MESAS (CRONÓMETRO)", "IMPUESTOS"}


def productos_elegibles(conn: sqlite3.Connection) -> list[dict]:
    """Productos que pueden ir dentro de una promo, en el orden del Punto de Venta, con su tipo."""
    res = []
    excl = _categorias_excluidas()
    for p in models.list_products_orden_pos(conn):
        if p["category"] in excl:
            continue
        tipo = "combo" if p.get("es_combo") else ("hijo" if p.get("parent_product_id") else
                                                  ("sin" if p["category"] in models.CATEGORIAS_SIN_STOCK else "stock"))
        res.append({"id": p["id"], "nombre": p["name"], "categoria": p["category"], "tipo": tipo,
                    "mult": float(p["multiplier"] or 1), "parent": p.get("parent_product_name") or "",
                    "combo": p.get("combo_componentes") or ""})
    return res


def _producto(conn: sqlite3.Connection, product_id: int):
    return conn.execute("SELECT id, name, category, multiplier, parent_product_id, active FROM products WHERE id = ?",
                        (product_id,)).fetchone()


def _a_base(conn: sqlite3.Connection, product_id: int, cantidad: float) -> list[tuple[int, str, float]]:
    """(id_base, nombre_base, unidades) que descuenta `cantidad` de este producto del stock."""
    p = _producto(conn, product_id)
    if p is None:
        raise PromoError("Un producto de la promo ya no existe.")
    if models.is_combo_product(conn, product_id):
        res: list[tuple[int, str, float]] = []
        for comp in models.get_product_components(conn, product_id):
            res += _a_base(conn, comp["component_product_id"], float(comp["quantity"]) * cantidad)
        return res
    if p["parent_product_id"]:
        base = _producto(conn, p["parent_product_id"])
        return [(base["id"], base["name"], cantidad * float(p["multiplier"] or 1))]
    if p["category"] in models.CATEGORIAS_SIN_STOCK:
        return []
    return [(p["id"], p["name"], cantidad)]


# ---------------------------------------------------------------------------
# Lectura
# ---------------------------------------------------------------------------
def _txt_cant(c: float) -> str:
    return f"{c:g}"


def _armar(conn: sqlite3.Connection, fila: sqlite3.Row) -> dict:
    p = dict(fila)
    grupos = []
    for g in conn.execute("SELECT * FROM promo_grupos WHERE promo_id = ? ORDER BY orden, id", (p["id"],)):
        ops = []
        for o in conn.execute(
                "SELECT o.*, pr.name AS nombre, pr.multiplier AS mult, pr.parent_product_id AS parent "
                "FROM promo_opciones o JOIN products pr ON pr.id = o.product_id WHERE o.grupo_id = ? ORDER BY o.id", (g["id"],)):
            ops.append({"id": o["id"], "product_id": o["product_id"], "nombre": o["nombre"], "cantidad": float(o["cantidad"])})
        grupos.append({"id": g["id"], "etiqueta": g["etiqueta"], "opciones": ops, "elegir": len(ops) > 1})
    p["grupos"] = grupos
    p["dias_lista"] = [int(x) for x in p["dias"].split(",") if x.strip() != ""]
    partes = []
    for g in grupos:
        if g["elegir"]:
            partes.append((g["etiqueta"] + ": " if g["etiqueta"] else "") + " o ".join(
                f"{_txt_cant(o['cantidad'])}× {o['nombre']}" for o in g["opciones"]))
        elif g["opciones"]:
            partes.append(f"{_txt_cant(g['opciones'][0]['cantidad'])}× {g['opciones'][0]['nombre']}")
    if p["minutos"]:
        partes.append(_txt_min(p["minutos"]) + " de billar")
    p["resumen"] = " + ".join(partes)
    return p


def _txt_min(m: float) -> str:
    m = float(m)
    if m < 60:
        return f"{m:g} min"
    h, r = divmod(m, 60)
    return f"{h:g} h" if r == 0 else f"{h:g} h {r:g} min"


def vigencia(promo: dict, hoy: Optional[str] = None) -> tuple[bool, str]:
    """(vigente, motivo si no lo está)."""
    if not promo["activa"]:
        return False, "Desactivada"
    d = datetime.strptime(hoy, "%Y-%m-%d").date() if hoy else date.today()
    if promo["dias_lista"] and d.weekday() not in promo["dias_lista"]:
        return False, "Solo " + ", ".join(DIAS[i] for i in promo["dias_lista"])
    if promo.get("desde") and d.isoformat() < promo["desde"]:
        return False, f"Desde el {promo['desde']}"
    if promo.get("hasta") and d.isoformat() > promo["hasta"]:
        return False, f"Venció el {promo['hasta']}"
    return True, ""


def listar(conn: sqlite3.Connection, hoy: Optional[str] = None, solo_vigentes: bool = False) -> list[dict]:
    res = []
    for f in conn.execute("SELECT * FROM promos WHERE eliminada = 0 ORDER BY orden, id"):
        p = _armar(conn, f)
        p["vigente"], p["motivo_no_vigente"] = vigencia(p, hoy)
        if solo_vigentes and not p["vigente"]:
            continue
        res.append(p)
    return res


def obtener(conn: sqlite3.Connection, promo_id: int, hoy: Optional[str] = None) -> dict:
    f = conn.execute("SELECT * FROM promos WHERE id = ? AND eliminada = 0", (promo_id,)).fetchone()
    if f is None:
        raise PromoError("La promoción no existe.")
    p = _armar(conn, f)
    p["vigente"], p["motivo_no_vigente"] = vigencia(p, hoy)
    return p


# ---------------------------------------------------------------------------
# Escritura
# ---------------------------------------------------------------------------
def _validar(conn: sqlite3.Connection, nombre: str, precio: float, minutos: float, grupos: list[dict],
             dias: list[int], desde: Optional[str], hasta: Optional[str], promo_id: Optional[int]) -> None:
    if not nombre.strip():
        raise PromoError("Ponle un nombre a la promoción.")
    if float(precio or 0) <= 0:
        raise PromoError("El precio debe ser mayor que cero.")
    if float(minutos or 0) < 0:
        raise PromoError("Los minutos de billar no pueden ser negativos.")
    if not grupos:
        raise PromoError("La promoción no tiene productos: agrega al menos uno.")
    excl = _categorias_excluidas()
    for g in grupos:
        if not g.get("opciones"):
            raise PromoError("Hay un grupo sin opciones.")
        for o in g["opciones"]:
            if float(o["cantidad"]) <= 0:
                raise PromoError("Las cantidades deben ser mayores que cero.")
            p = _producto(conn, o["product_id"])
            if p is None or not p["active"]:
                raise PromoError("Un producto de la promo no existe o está inactivo.")
            if p["category"] in excl:
                raise PromoError(f"'{p['name']}' no puede ir dentro de una promoción.")
        ids = [o["product_id"] for o in g["opciones"]]
        if len(ids) != len(set(ids)):
            raise PromoError("Un grupo tiene el mismo producto repetido.")
    if any(d not in range(7) for d in dias):
        raise PromoError("Días no válidos.")
    for f in (desde, hasta):
        if f:
            try:
                datetime.strptime(f, "%Y-%m-%d")
            except ValueError:
                raise PromoError("Las fechas deben escribirse como AAAA-MM-DD.")
    if desde and hasta and desde > hasta:
        raise PromoError("La fecha 'desde' es posterior a 'hasta'.")
    dup = conn.execute("SELECT id FROM promos WHERE lower(nombre) = lower(?) AND eliminada = 0 AND id IS NOT ?",
                       (nombre.strip(), promo_id)).fetchone()
    if dup:
        raise PromoError("Ya existe una promoción con ese nombre.")


def _guardar_grupos(conn: sqlite3.Connection, promo_id: int, grupos: list[dict]) -> None:
    conn.execute("DELETE FROM promo_opciones WHERE grupo_id IN (SELECT id FROM promo_grupos WHERE promo_id = ?)", (promo_id,))
    conn.execute("DELETE FROM promo_grupos WHERE promo_id = ?", (promo_id,))
    for i, g in enumerate(grupos):
        cur = conn.execute("INSERT INTO promo_grupos (promo_id, orden, etiqueta) VALUES (?, ?, ?)",
                           (promo_id, i, (g.get("etiqueta") or "").strip()))
        for o in g["opciones"]:
            conn.execute("INSERT INTO promo_opciones (grupo_id, product_id, cantidad) VALUES (?, ?, ?)",
                         (cur.lastrowid, o["product_id"], float(o["cantidad"])))


def _producto_de_promo(conn: sqlite3.Connection, nombre: str, precio: float, product_id: Optional[int]) -> int:
    """Fila de `products` (categoría PROMOCIONES) que representa a la promo en la cuenta."""
    if product_id:
        p = _producto(conn, product_id)
        if p is not None:
            if p["name"] != nombre:
                models.update_product(conn, product_id, p["category"], nombre, int(p["multiplier"] or 1))
            return product_id
    fila = conn.execute("SELECT id FROM products WHERE category = ? AND name = ?", (models.CATEGORIA_PROMOCIONES, nombre)).fetchone()
    if fila:
        return fila["id"]
    return models.add_product(conn, models.CATEGORIA_PROMOCIONES, nombre, price=precio, multiplier=1,
                              stock_inicial=models._STOCK_PROMOCIONES)


def crear(conn: sqlite3.Connection, nombre: str, precio: float, minutos: float, grupos: list[dict],
          descripcion: str = "", dias: Optional[list[int]] = None, desde: Optional[str] = None,
          hasta: Optional[str] = None, activa: bool = True) -> int:
    dias = sorted(set(dias or []))
    desde, hasta = (desde or "").strip() or None, (hasta or "").strip() or None
    _validar(conn, nombre, precio, minutos, grupos, dias, desde, hasta, None)
    nombre = nombre.strip()
    pid = _producto_de_promo(conn, nombre, float(precio), None)
    orden = conn.execute("SELECT COALESCE(MAX(orden), 0) + 1 FROM promos").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO promos (nombre, descripcion, precio_usd, minutos, product_id, activa, dias, desde, hasta, orden) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (nombre, descripcion.strip(), float(precio), float(minutos or 0), pid, 1 if activa else 0,
         ",".join(map(str, dias)), desde, hasta, orden))
    _guardar_grupos(conn, cur.lastrowid, grupos)
    conn.commit()
    return cur.lastrowid


def actualizar(conn: sqlite3.Connection, promo_id: int, nombre: str, precio: float, minutos: float, grupos: list[dict],
               descripcion: str = "", dias: Optional[list[int]] = None, desde: Optional[str] = None,
               hasta: Optional[str] = None, activa: bool = True) -> None:
    actual = conn.execute("SELECT * FROM promos WHERE id = ? AND eliminada = 0", (promo_id,)).fetchone()
    if actual is None:
        raise PromoError("La promoción no existe.")
    dias = sorted(set(dias or []))
    desde, hasta = (desde or "").strip() or None, (hasta or "").strip() or None
    _validar(conn, nombre, precio, minutos, grupos, dias, desde, hasta, promo_id)
    nombre = nombre.strip()
    pid = _producto_de_promo(conn, nombre, float(precio), actual["product_id"])
    conn.execute(
        "UPDATE promos SET nombre=?, descripcion=?, precio_usd=?, minutos=?, product_id=?, activa=?, dias=?, desde=?, hasta=? WHERE id=?",
        (nombre, descripcion.strip(), float(precio), float(minutos or 0), pid, 1 if activa else 0,
         ",".join(map(str, dias)), desde, hasta, promo_id))
    _guardar_grupos(conn, promo_id, grupos)
    conn.commit()


def set_activa(conn: sqlite3.Connection, promo_id: int, activa: bool) -> None:
    conn.execute("UPDATE promos SET activa = ? WHERE id = ?", (1 if activa else 0, promo_id))
    conn.commit()


def eliminar(conn: sqlite3.Connection, promo_id: int) -> str:
    """Quita la promo de la lista. Si ya se vendió, queda en el reporte y solo se oculta ('oculta'); si nunca se
    usó se borra del todo ('borrada')."""
    usada = conn.execute("SELECT 1 FROM promo_ventas WHERE promo_id = ? LIMIT 1", (promo_id,)).fetchone()
    if usada:
        conn.execute("UPDATE promos SET eliminada = 1, activa = 0 WHERE id = ?", (promo_id,))
        conn.commit()
        return "oculta"
    conn.execute("DELETE FROM promo_opciones WHERE grupo_id IN (SELECT id FROM promo_grupos WHERE promo_id = ?)", (promo_id,))
    conn.execute("DELETE FROM promo_grupos WHERE promo_id = ?", (promo_id,))
    conn.execute("DELETE FROM promos WHERE id = ?", (promo_id,))
    conn.commit()
    return "borrada"


# ---------------------------------------------------------------------------
# Aplicar
# ---------------------------------------------------------------------------
def resolver(conn: sqlite3.Connection, promo: dict, elecciones: Optional[dict[int, int]] = None) -> dict:
    """Qué lleva y qué descuenta la promo según lo elegido.

    `elecciones`: {grupo_id: promo_opciones.id}. Los grupos con una sola opción no necesitan elección.
    Devuelve {'detalle': 'texto', 'base': [(id, nombre, unidades)], 'elegido': {grupo_id: opcion_id}}."""
    elecciones = elecciones or {}
    partes, acumulado, elegido = [], {}, {}
    for g in promo["grupos"]:
        if len(g["opciones"]) == 1:
            op = g["opciones"][0]
        else:
            oid = elecciones.get(g["id"])
            op = next((o for o in g["opciones"] if o["id"] == oid), None)
            if op is None:
                raise PromoError(f"Elige una opción de '{g['etiqueta'] or 'A elegir'}'.")
        elegido[g["id"]] = op["id"]
        partes.append(f"{_txt_cant(op['cantidad'])}× {op['nombre']}")
        for bid, bnombre, unid in _a_base(conn, op["product_id"], op["cantidad"]):
            acumulado.setdefault(bid, [bnombre, 0.0])[1] += unid
    base = [(bid, n, u) for bid, (n, u) in acumulado.items()]
    return {"detalle": ", ".join(partes), "base": base, "elegido": elegido}


def verificar_stock(conn: sqlite3.Connection, resuelto: dict) -> None:
    """Lanza models.StockInsuficiente si falta algo."""
    models.verificar_stock_para_promo(conn, [(n, u) for _, n, u in resuelto["base"]])


def aplicar(conn: sqlite3.Connection, promo_id: int, elecciones: Optional[dict[int, int]], order_id: int,
            mesa: str = "", usuario: str = "", hoy: Optional[str] = None) -> dict:
    """Agrega el renglón de la promo a la cuenta, descuenta el stock y deja constancia. (El billar lo maneja la
    pantalla ANTES de llamar aquí.)"""
    promo = obtener(conn, promo_id, hoy)
    if not promo["vigente"]:
        raise PromoError(f"'{promo['nombre']}' no está disponible: {promo['motivo_no_vigente']}.")
    orden = models.get_order(conn, order_id)
    if orden is None or orden["status"] != models.STATUS_ABIERTA:
        raise PromoError("La cuenta no está abierta.")
    r = resolver(conn, promo, elecciones)
    verificar_stock(conn, r)
    models.agregar_o_incrementar_item(conn, order_id, promo["product_id"], promo["precio_usd"])
    models.descontar_producto_de_promo(conn, [(n, u) for _, n, u in r["base"]], order_id,
                                       motivo=f"{promo['nombre']} ({r['detalle']})")
    fecha = conn.execute("SELECT d.the_date FROM orders o JOIN days d ON d.id = o.day_id WHERE o.id = ?", (order_id,)).fetchone()[0]
    conn.execute(
        "INSERT INTO promo_ventas (promo_id, promo_nombre, order_id, fecha, precio_usd, minutos, mesa, elecciones, consumo, usuario) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (promo_id, promo["nombre"], order_id, fecha, promo["precio_usd"], promo["minutos"], mesa or orden["mesa"],
         r["detalle"], json.dumps([[n, u] for _, n, u in r["base"]], ensure_ascii=False), (usuario or "").strip()))
    conn.commit()
    return {"promo": promo, "detalle": r["detalle"], "base": r["base"]}


def devolver_stock_de_cuenta(conn: sqlite3.Connection, order_id: int) -> int:
    """Al cancelar una cuenta con promos: devuelve al stock lo que esas promos descontaron (el renglón de la promo
    no lo restituye por sí solo). Devuelve cuántas promos se revirtieron."""
    n = 0
    for v in conn.execute("SELECT * FROM promo_ventas WHERE order_id = ? AND devuelta = 0", (order_id,)).fetchall():
        for nombre, unidades in json.loads(v["consumo"] or "[]"):
            fila = conn.execute("SELECT id FROM products WHERE name = ? AND active = 1", (nombre,)).fetchone()
            if fila:
                models.adjust_stock(conn, fila["id"], abs(float(unidades)), f"CANCELACIÓN {v['promo_nombre']} ({v['elecciones']})",
                                    order_id=order_id)
        conn.execute("UPDATE promo_ventas SET devuelta = 1 WHERE id = ?", (v["id"],))
        n += 1
    conn.commit()
    return n


_cancelacion_instalada = False


def instalar_cancelacion() -> None:
    """Hace que `models.cancelar_cuenta` también devuelva el stock de las promos de esa cuenta (solo en memoria)."""
    global _cancelacion_instalada
    if _cancelacion_instalada:
        return
    original = models.cancelar_cuenta

    def con_promos(conn, order_id):
        resultado = original(conn, order_id)
        try:
            devolver_stock_de_cuenta(conn, order_id)
        except sqlite3.Error:        # la tabla no existe: comportamiento de siempre
            pass
        return resultado

    models.cancelar_cuenta = con_promos
    _cancelacion_instalada = True


def cuentas_abiertas(conn: sqlite3.Connection, fecha: str) -> list[dict]:
    """Cuentas abiertas (no crédito) del día, para aplicar promos sin billar."""
    res = []
    dia = conn.execute("SELECT id FROM days WHERE the_date = ?", (fecha,)).fetchone()
    if dia is None:
        return res
    for o in models.list_orders_for_day(conn, dia["id"]):
        if o["status"] == models.STATUS_ABIERTA and not o["es_credito"]:
            res.append({"id": o["id"], "mesa": o["mesa"], "cliente": o["cliente"], "mesero": o["mesero"]})
    return res


# ---------------------------------------------------------------------------
# Reporte
# ---------------------------------------------------------------------------
def reporte(conn: sqlite3.Connection, desde: str, hasta: str) -> dict:
    """Ventas por promo en el rango (sin contar las cuentas canceladas) y el stock que consumieron."""
    filas = conn.execute(
        "SELECT v.*, o.status AS estado FROM promo_ventas v JOIN orders o ON o.id = v.order_id "
        "WHERE v.fecha BETWEEN ? AND ? AND o.status <> 'CANCELADA' ORDER BY v.fecha, v.id", (desde, hasta)).fetchall()
    por: dict[str, dict] = {}
    consumo: dict[str, float] = {}
    for f in filas:
        p = por.setdefault(f["promo_nombre"], {"promo": f["promo_nombre"], "veces": 0, "ingresos": 0.0, "minutos": 0.0,
                                               "consumo": {}, "elecciones": {}})
        p["veces"] += 1
        p["ingresos"] += f["precio_usd"]
        p["minutos"] += f["minutos"]
        p["elecciones"][f["elecciones"]] = p["elecciones"].get(f["elecciones"], 0) + 1
        for n, u in json.loads(f["consumo"] or "[]"):
            p["consumo"][n] = p["consumo"].get(n, 0.0) + u
            consumo[n] = consumo.get(n, 0.0) + u
    lista = sorted(por.values(), key=lambda x: (-x["veces"], x["promo"]))
    return {
        "desde": desde, "hasta": hasta, "promos": lista,
        "consumo": sorted(([n, u] for n, u in consumo.items()), key=lambda x: -x[1]),
        "totales": {"veces": sum(p["veces"] for p in lista), "ingresos": round(sum(p["ingresos"] for p in lista), 2),
                    "minutos": sum(p["minutos"] for p in lista)},
        "ventas": [dict(f) for f in filas],
    }


# ---------------------------------------------------------------------------
# Migración de las 4 promos de siempre
# ---------------------------------------------------------------------------
def migrar_legadas(conn: sqlite3.Connection) -> None:
    """Crea (una sola vez) las 4 promos fijas de siempre como promos editables, equivalentes a las originales."""
    if models.get_setting(conn, SETTING_MIGRADAS) == "1":
        return
    if conn.execute("SELECT 1 FROM promos LIMIT 1").fetchone():
        models.set_setting(conn, SETTING_MIGRADAS, "1")
        return
    ids = models.ensure_promo_products(conn)

    def pid(nombre: str) -> Optional[int]:
        f = conn.execute("SELECT id FROM products WHERE name = ? AND active = 1", (nombre,)).fetchone()
        return f["id"] if f else None

    for numero, info in sorted(models.PROMOCIONES.items()):
        if numero == 1:
            ops = [(pid("POLAR NEGRA TOBO"), 1), (pid("POLAR LIGHT TOBO"), 1), (pid("TOBO MIXTO POLAR"), 1)]
            ops = [(p, c) for p, c in ops if p]
            grupos = [{"etiqueta": "Cerveza", "opciones": [{"product_id": p, "cantidad": c} for p, c in ops]}] if ops else []
        else:
            p = pid(info["producto"]) if info.get("producto") else None
            grupos = [{"etiqueta": "", "opciones": [{"product_id": p, "cantidad": info["cantidad"]}]}] if p else []
        if not grupos:
            continue
        cur = conn.execute(
            "INSERT INTO promos (nombre, descripcion, precio_usd, minutos, product_id, activa, orden) VALUES (?, ?, ?, ?, ?, 1, ?)",
            (info["nombre"], info["descripcion"], models.PROMO_MONTO_USD, models.PROMO_MINUTOS_INCLUIDOS, ids[numero], numero))
        _guardar_grupos(conn, cur.lastrowid, grupos)
    models.set_setting(conn, SETTING_MIGRADAS, "1")
    conn.commit()
