"""v12 -- ajustes de catálogo e inventario pedidos por COUNTRY POOL (se activan solo en PRUEBA por ahora).

* TOBO MIXTO POLAR / SOLERA: cada tobo mixto descuenta 5 + 5 cervezas (receta de combo). Si el Polar quedó como
  producto con stock propio y sin receta, `arreglar_tobo_polar` le pone la receta y deja su stock propio en 0.
* Responsable de crédito «KARELIS» -> «KARELYS» (es la misma persona).
* Licores (categoría «SERVICIOS DE WHISKY Y RON») ahora SÍ llevan stock, por unidad. El descorche es un cobro por
  servicio (no se cuenta), así que pasa a su propia categoría «DESCORCHE», que sigue sin stock.
Todo es idempotente: se puede correr en cada arranque.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import models

CAT_LICORES = "SERVICIOS DE WHISKY Y RON"
CAT_DESCORCHE = "DESCORCHE"
TRAGOS_POR_BOTELLA = 13   # confirmado por COUNTRY POOL: de toda botella salen 13 tragos
# Responsables de crédito mal escritos -> nombre correcto (confirmado por COUNTRY POOL: KARELIS es la mesera KARELYS).
CORRECCIONES_RESPONSABLE = {"KARELIS": "KARELYS"}


def activar_stock_licores() -> None:
    """Los licores dejan de estar en la lista de categorías sin stock; el descorche entra en ella."""
    sin = models.CATEGORIAS_SIN_STOCK
    if isinstance(sin, set):
        sin.discard(CAT_LICORES)
        sin.add(CAT_DESCORCHE)
    else:   # por si alguna versión la dejara inmutable
        models.CATEGORIAS_SIN_STOCK = (set(sin) - {CAT_LICORES}) | {CAT_DESCORCHE}


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ajustes_v12 (clave TEXT PRIMARY KEY, fecha TEXT NOT NULL, detalle TEXT NOT NULL DEFAULT '')")
    conn.commit()
    mover_descorche(conn)
    arreglar_tobo_polar(conn)
    corregir_responsables(conn)
    cargar_inventario_inicial(conn)
    retirar_productos(conn)


def _anotar(conn, clave: str, detalle: str) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS ajustes_v12 (clave TEXT PRIMARY KEY, fecha TEXT NOT NULL, detalle TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT OR REPLACE INTO ajustes_v12(clave, fecha, detalle) VALUES (?,?,?)",
                 (clave, datetime.now().isoformat(timespec="seconds"), detalle))


def mover_descorche(conn) -> int:
    """DESCORCHE y DESCORCHE BOT WHISKY pasan a la categoría «DESCORCHE» (sin stock). Devuelve cuántos movió."""
    cur = conn.execute("UPDATE products SET category=? WHERE category=? AND UPPER(name) LIKE 'DESCORCHE%'",
                       (CAT_DESCORCHE, CAT_LICORES))
    if cur.rowcount:
        _anotar(conn, "descorche_categoria", f"{cur.rowcount} producto(s) a la categoría {CAT_DESCORCHE}")
    conn.commit()
    return cur.rowcount


def _activo_por_nombre(conn, nombre: str):
    return conn.execute("SELECT * FROM products WHERE active=1 AND UPPER(TRIM(name))=? ORDER BY id",
                        (nombre.upper(),)).fetchone()


def arreglar_tobo_polar(conn) -> bool:
    """Si el TOBO MIXTO POLAR activo no tiene receta, le pone 5 POLAR NEGRA + 5 POLAR LIGHT y su stock propio en 0."""
    tobo = _activo_por_nombre(conn, "TOBO MIXTO POLAR")
    if tobo is None or models.get_product_components(conn, tobo["id"]):
        return False
    negra, light = _activo_por_nombre(conn, "POLAR NEGRA"), _activo_por_nombre(conn, "POLAR LIGHT")
    if negra is None or light is None:
        return False
    antes = (tobo["stock"], tobo["stock_almacen"])
    models.set_product_components(conn, tobo["id"], [(negra["id"], 5.0), (light["id"], 5.0)])
    conn.execute("UPDATE products SET stock=0, stock_almacen=0 WHERE id=?", (tobo["id"],))
    _anotar(conn, "tobo_polar_receta", f"TOBO MIXTO POLAR (id {tobo['id']}): receta 5 NEGRA + 5 LIGHT; stock propio {antes} -> 0")
    conn.commit()
    return True


def corregir_responsables(conn) -> int:
    """Corrige el nombre del responsable en las cuentas a crédito (abiertas y pagadas). Devuelve cuántas cuentas cambió."""
    total = 0
    for mal, bien in CORRECCIONES_RESPONSABLE.items():
        cur = conn.execute("UPDATE orders SET responsable_credito=? WHERE UPPER(TRIM(responsable_credito))=? AND responsable_credito<>?",
                           (bien, mal.upper(), bien))
        if cur.rowcount:
            _anotar(conn, f"responsable_{mal.lower()}", f"{cur.rowcount} cuenta(s): responsable «{mal}» -> «{bien}»")
            total += cur.rowcount
    conn.commit()
    return total


# ---------------------------------------------------------------------------------------------------------------
# Carga inicial de inventario (conteo de cocina y licores del 12/11/2026, pedido por COUNTRY POOL).
# Se hace UNA sola vez por producto (queda anotado en ajustes_v12) y deja un movimiento "STOCK INICIAL"
# por la diferencia, así que no aparece como pérdida ni sobrante en los reportes.
# ---------------------------------------------------------------------------------------------------------------
CAT_COCINA = "COCINA"
# (categoría, nombre, stock en barra/cocina, stock en almacén o None = no tocar)
CARGA_EXISTENTES = [
    # Comida que ya está en el Punto de Venta: solo se pone el stock contado.
    ("COMIDA", "TEQUEÑOS", 55, None),            # 19 + 36
    ("COMIDA", "RACION DE PAPA", 8, None),
    ("COMIDA", "ALITAS BBQ", 9, None),
    ("COMIDA", "COSTILLA DE CERDO", 18, None),
    ("COMIDA", "NACHO", 15, None),
    # Licores de la libreta (barra, almacén)
    (CAT_LICORES, "SERVICIO OLD PARR 12", 3, 3),
    (CAT_LICORES, "SERVICIO OLD PARD SILVER", 3, 8),
    (CAT_LICORES, "SERVICIO BUCHANAN'S", 4, None),
    (CAT_LICORES, "SERVICIO BUCHANAN'S", None, 6),    # almacén (en la libreta: «Bocana», confirmado = Buchanan's)
    (CAT_LICORES, "SERVICIO BLACK&WHITE", 11, None),
    (CAT_LICORES, "SANTA TERESA 1976", 1, None),
    (CAT_LICORES, "BOTELLA RON CACIQUE", 4, None),
    (CAT_LICORES, "BOTELLA CACIQUE 500", 3, None),
    # Tragos: 1 botella de cada uno = 13 tragos
    (CAT_LICORES, "TRAGOS OLD PARR", 13, None),
    (CAT_LICORES, "TRAGO BUCHANAN'S", 13, None),
    (CAT_LICORES, "TRAGO CACIQUE 500", 13, None),
    (CAT_LICORES, "TRAGO RON TEPUY", 13, None),
    # Buchanan's en almacén (la libreta decía «Bocana»; COUNTRY POOL confirmó que es Buchanan's). barra=None: no se toca la barra.
    (CAT_LICORES, "SERVICIO BUCHANAN'S", None, 6),
]
# Licores nuevos (no estaban en el catálogo): (categoría, nombre, precio de venta, stock en barra)
CARGA_NUEVOS = [
    (CAT_LICORES, "SERVICIO CHIVAS REGAL 12", 60, 1),    # 1 botella
    (CAT_LICORES, "TRAGOS OLD PARR 18", 7, 13),          # 1 botella = 13 tragos
]
# Insumos de cocina que NO se venden (no salen en el Punto de Venta) pero se controlan en Inventario.
CARGA_COCINA = [
    ("CARNE DE HAMBURGUESA (UNID)", 9), ("CARNE DE PARRILLA (KG)", 1.152), ("CARNE DE PEPITO (KG)", 0.865),
    ("POLLO (KG)", 1), ("CHORIZO (UNID)", 0), ("TOCINETA (KG)", 0.205),
]


def _fijar_stock(conn, pid: int, ubicacion: str, objetivo: float, usuario: str, nota: str) -> bool:
    import v4_inv_datos as inv
    actual = inv._stock(conn, pid, ubicacion)
    delta = round(float(objetivo) - actual, 6)
    if abs(delta) < 1e-9:
        return False
    inv._mover(conn, pid, ubicacion, delta, "STOCK INICIAL", usuario, nota, permitir_negativo=True)
    return True


def cargar_inventario_inicial(conn, usuario: str = "CARGA INICIAL") -> int:
    """Pone el stock contado en cocina/licores. Idempotente: cada producto se carga una sola vez."""
    import v4_inv_datos as inv
    inv.ensure_schema(conn)
    hechos = 0
    nota = "Conteo físico 12/11/2026"
    try:
        for cat, nombre, barra, alm in CARGA_EXISTENTES:
            clave = f"carga_inicial:{cat}:{nombre}" + (":almacen" if barra is None else "")
            if conn.execute("SELECT 1 FROM ajustes_v12 WHERE clave=?", (clave,)).fetchone():
                continue
            fila = conn.execute("SELECT id FROM products WHERE active=1 AND category=? AND UPPER(TRIM(name))=? ORDER BY id",
                                (cat, nombre.upper())).fetchone()
            if not fila:
                continue
            pid = fila[0]
            if barra is not None:
                _fijar_stock(conn, pid, inv.BARRA, barra, usuario, nota)
            if alm is not None:
                _fijar_stock(conn, pid, inv.ALMACEN, alm, usuario, nota)
            _anotar(conn, clave, f"{nombre}: barra {barra}, almacén {alm}")
            hechos += 1
        for cat, nombre, precio, barra in CARGA_NUEVOS:
            clave = f"carga_inicial:{cat}:{nombre}"
            if conn.execute("SELECT 1 FROM ajustes_v12 WHERE clave=?", (clave,)).fetchone():
                continue
            fila = conn.execute("SELECT id FROM products WHERE active=1 AND category=? AND UPPER(TRIM(name))=? ORDER BY id",
                                (cat, nombre.upper())).fetchone()
            pid = fila[0] if fila else models.add_product(conn, cat, nombre, precio, 1, stock_inicial=0)
            _fijar_stock(conn, pid, inv.BARRA, barra, usuario, nota)
            _anotar(conn, clave, f"{nombre}: precio {precio}, barra {barra}")
            hechos += 1
        for nombre, cant in CARGA_COCINA:
            clave = f"carga_inicial:{CAT_COCINA}:{nombre}"
            if conn.execute("SELECT 1 FROM ajustes_v12 WHERE clave=?", (clave,)).fetchone():
                continue
            fila = conn.execute("SELECT id FROM products WHERE category=? AND UPPER(TRIM(name))=? ORDER BY id",
                                (CAT_COCINA, nombre.upper())).fetchone()
            pid = fila[0] if fila else models.add_product(conn, CAT_COCINA, nombre, 0, 1, stock_inicial=0)
            _fijar_stock(conn, pid, inv.BARRA, cant, usuario, nota)
            _anotar(conn, clave, f"{nombre}: {cant:g}")
            hechos += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return hechos


# ---------------------------------------------------------------------------------------------------------------
# Productos que COUNTRY POOL pidió quitar del sistema (13/11/2026). Se desactivan (no se borran: las ventas viejas
# siguen en los reportes). Una sola vez por producto: si después lo vuelven a crear, no se vuelve a quitar.
# ---------------------------------------------------------------------------------------------------------------
RETIRADOS = [("COMIDA", "CONTORNO")]


def retirar_productos(conn) -> int:
    hechos = 0
    for cat, nombre in RETIRADOS:
        clave = f"retiro:{cat}:{nombre}"
        if conn.execute("SELECT 1 FROM ajustes_v12 WHERE clave=?", (clave,)).fetchone():
            continue
        fila = conn.execute("SELECT id FROM products WHERE active=1 AND category=? AND UPPER(TRIM(name))=? ORDER BY id",
                            (cat, nombre.upper())).fetchone()
        if fila:
            abiertas = conn.execute("SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id "
                                    "WHERE oi.product_id=? AND o.status='ABIERTA'", (fila[0],)).fetchone()[0]
            if abiertas:      # está en una cuenta abierta: se quita en el próximo arranque, cuando esa cuenta cierre
                continue
            models.delete_product(conn, fila[0])
            hechos += 1
        _anotar(conn, clave, f"{nombre} retirado" if fila else f"{nombre}: no estaba")
        conn.commit()
    return hechos
