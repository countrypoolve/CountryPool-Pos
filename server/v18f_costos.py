"""🧪 v18f (2026-12-22): costo real por unidad de cada producto, para poder calcular la valoración de
inventario (venta - costo = margen) sin tener que pedirle los datos a mano cada vez.

`CATEGORIAS_SIN_SERVICIO` ya existía para el servicio 10% (ver v13_cobro); esto es algo distinto: el
COSTO de compra de cada producto, que hasta ahora no se guardaba en ningún lado -- `products` no tenía
ninguna columna para eso.

Cómo se llenó la columna:
  1. Se armó "valoracion_inventario.xlsx" con lo que ya se tenía (precio de venta, stock) pero el costo
     en $ venía en la unidad de COMPRA (la caja, la botella), no por unidad vendida.
  2. Eric llenó una plantilla con cuántas unidades vendibles rinde cada presentación (ej: 24 cervezas
     por caja, 13 tragos por botella de Buchanan's).
  3. `COSTOS_CONFIRMADOS_2026_12_22` de abajo es el resultado de esa conversión (costo de la
     presentación ÷ unidades por presentación; para NACHO (INSUMO), que se pesa en KG, se pasó de
     costo/gramo a costo/kg). Es el costo real por unidad tal como se vende/consume en el POS.

Esto es un cargue INICIAL, de un momento dado -- no se vuelve a tocar solo. Cuando aparezca un costo
real nuevo o más exacto para un producto, se actualiza a mano (`UPDATE products SET costo_usd = ...`,
o desde una pantalla si en algún momento se hace una). `cargar_costos_confirmados()` nunca pisa un
costo que ya esté cargado -- por eso es seguro llamarla en cada arranque, igual que `ensure_schema`.
"""
from __future__ import annotations

import sqlite3

# producto (nombre EXACTO, tal como está en `products.name`) -> costo real en USD por unidad vendida/consumida.
# Fuente: Eric Yepez, plantilla "unidades por presentación" del 2026-12-22, sobre el costo de compra que ya
# traía "valoracion_inventario.xlsx".
COSTOS_CONFIRMADOS_2026_12_22: dict[str, float] = {
    "POLAR NEGRA": 1.0625,
    "POLAR LIGHT": 0.7083,
    "ZULIA": 0.7083,
    "SOLERA AZUL": 0.7083,
    "SOLERA AZUL LATA": 1.0646,
    "CAROREÑA VERANO TINTO": 1.2667,
    "PEPSI LATA": 0.8754,
    "7UP LATA": 0.9171,
    "KOLITA LATA": 0.6613,
    "AGUA 355ML": 0.8392,
    "SODA LATA": 1.0833,
    "ROCKSTAR LATA": 0.8833,
    "LIPTON DURAZNO": 1.6483,
    "GATORADE": 1.77,
    "AGUA SPARKLING ORIGINAL": 1.1167,
    "AGUA SPARKLING JENGIBRE": 0.5583,
    "PEPSI 1.5 LTS": 0.9967,
    "SPARKLING LIMON": 2.1667,
    "CONSUL": 1.415,
    "BELMONT": 2.63,
    "CAPI": 0.62,
    "LUCKY NOVA": 3.0,
    "LUCKY ECLIPSE": 3.0,
    "BOHEM MANGO": 1.46,
    "TRAGOS BUCHANAN'S": 29.9723,
    "SERVICIO RON CACIQUE": 7.6,
    "SERVICIO CACIQUE 500": 12.27,
    "TRAGOS RON STA TERESA AÑEJO": 0.5838,
    "SERVICIO DE STA TERESA LINAJE": 15.64,
    "TEQUEÑOS": 2.6875,
    "PAN DE HAMBURGUESA": 6.96,
    "PAN DE PEPITO": 2.38,
    "RACION DE PAPAS": 30.0,
    "NACHO (INSUMO)": 45.3333,
}


# 🧪 v18f (2026-12-23): segunda tanda -- de los 70 que faltaban, Eric dio el precio real de "AGUA 355ML"
# (comprado por botella suelta, Bs 706.73 a la tasa de ese día -> USD/botella).
COSTOS_CONFIRMADOS_2026_12_23: dict[str, float] = {
    "AGUA 355ML": 0.7519,
}

# Correcciones a un costo que YA estaba cargado, porque llegó un dato más fresco/confiable que el que
# traía el "Costo USD" original del archivo de valoración. A diferencia de `cargar_costos_confirmados`,
# esto SÍ pisa el valor anterior -- es a propósito, documentado acá con el porqué.
CORRECCIONES: list[tuple[str, float, str]] = [
    # (nombre, costo_usd_nuevo, motivo)
    ("PAN DE PEPITO", 1.7273,
     "2026-12-23: Eric dio el precio real de una compra (bolsa de 4 x Bs 6494 -> USD 1.7273/unidad). "
     "Reemplaza el 2.38 que traía el \"Costo USD\" original del archivo de valoración (de origen/fecha desconocidos)."),
]


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Agrega `products.costo_usd` si no existe. Idempotente: se puede llamar en cada arranque."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    if "costo_usd" not in cols:
        conn.execute("ALTER TABLE products ADD COLUMN costo_usd REAL")
        conn.commit()


def _todos_los_costos_confirmados() -> dict[str, float]:
    """Une todas las tandas de costos confirmados cargadas hasta ahora."""
    out: dict[str, float] = {}
    out.update(COSTOS_CONFIRMADOS_2026_12_22)
    out.update(COSTOS_CONFIRMADOS_2026_12_23)
    return out


def cargar_costos_confirmados(conn: sqlite3.Connection) -> int:
    """Carga todos los costos confirmados (todas las tandas) en `products.costo_usd`, SOLO en productos
    activos que todavía no tengan costo cargado (nunca pisa un costo ya puesto, a mano o de una carga
    anterior -- para pisar uno ya cargado, ver `aplicar_correcciones`). Si el nombre existe más de una
    vez entre los productos activos (no debería, pero por si acaso) no toca ese producto -- mejor no
    adivinar cuál es. Devuelve cuántos productos quedaron actualizados."""
    actualizados = 0
    for nombre, costo in _todos_los_costos_confirmados().items():
        filas = conn.execute(
            "SELECT id FROM products WHERE name = ? AND active = 1", (nombre,)
        ).fetchall()
        if len(filas) != 1:
            continue
        (product_id,) = filas[0]
        actual = conn.execute(
            "SELECT costo_usd FROM products WHERE id = ?", (product_id,)
        ).fetchone()[0]
        if actual is not None:
            continue
        conn.execute("UPDATE products SET costo_usd = ? WHERE id = ?", (costo, product_id))
        actualizados += 1
    conn.commit()
    return actualizados


def aplicar_correcciones(conn: sqlite3.Connection) -> int:
    """Aplica `CORRECCIONES`: a diferencia de `cargar_costos_confirmados`, SÍ reemplaza un costo que ya
    estaba cargado. Solo toca productos activos sin ambigüedad de nombre. Es idempotente (si ya quedó en
    el valor nuevo, no hace nada), así que es seguro llamarla en cada arranque igual que las demás."""
    aplicadas = 0
    for nombre, costo_nuevo, _motivo in CORRECCIONES:
        filas = conn.execute(
            "SELECT id, costo_usd FROM products WHERE name = ? AND active = 1", (nombre,)
        ).fetchall()
        if len(filas) != 1:
            continue
        product_id, actual = filas[0]
        if actual == costo_nuevo:
            continue
        conn.execute("UPDATE products SET costo_usd = ? WHERE id = ?", (costo_nuevo, product_id))
        aplicadas += 1
    conn.commit()
    return aplicadas
