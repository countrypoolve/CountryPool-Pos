"""Copia de la parte de DATOS de v9_factura.py (factura: IVA, IGTF, retencion, clientes por RIF, numeracion, texto), sin pantallas."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Callable, Optional

import models
import v9_ticket


def fmt_money(v: float) -> str:   # (v4_common)
    return f"${v:,.2f}"


def fmt_bs(v: float) -> str:      # (v4_common)
    return f"Bs {v:,.2f}"


FUENTE = "Segoe UI"
IVA_NOMBRE = v9_ticket.NOMBRE_IVA
IVA_CATEGORIA = "IMPUESTOS"
PCT_RETENCION = 75.0
METODOS_DIVISA = ("EFECTIVO_USD", "USDT_ZELLE_USD")
TELEFONO_POR_DEFECTO = "0424-5240136"

SCHEMA = """
CREATE TABLE IF NOT EXISTS clientes_fiscales (
    rif TEXT PRIMARY KEY, nombre TEXT NOT NULL, domicilio TEXT DEFAULT '', telefono TEXT DEFAULT '',
    agente_retencion INTEGER DEFAULT 0, actualizado TEXT
);
CREATE TABLE IF NOT EXISTS facturas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, numero INTEGER UNIQUE, order_id INTEGER, fecha TEXT,
    cliente_rif TEXT, cliente_nombre TEXT, cliente_domicilio TEXT, cliente_telefono TEXT,
    base_usd REAL, alicuota REAL, iva_usd REAL, igtf_usd REAL, total_usd REAL, retencion_usd REAL,
    tasa REAL, usuario TEXT, numero_control TEXT DEFAULT '', estado TEXT DEFAULT 'EMITIDA', texto TEXT
);
"""

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------
_DEFECTOS = {"factura_iva_alicuota": "16", "factura_igtf_activo": "0", "factura_igtf_alicuota": "3",
             "factura_telefono": TELEFONO_POR_DEFECTO, "factura_mostrar_iva_ticket": "1"}


def ensure(conn: sqlite3.Connection) -> None:
    """Crea las tablas, el renglón «IVA» (invisible como producto normal: stock infinito, no descuenta nada) y los
    valores por defecto. Idempotente."""
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(clientes_fiscales)")}
    if "exento_iva" not in cols:   # 🧪 v18: «Cliente exento de IVA» (no cambia el cobro, solo el desglose mostrado)
        conn.execute("ALTER TABLE clientes_fiscales ADD COLUMN exento_iva INTEGER DEFAULT 0")
    r = conn.execute("SELECT id FROM products WHERE name = ?", (IVA_NOMBRE,)).fetchone()
    if r is None:
        conn.execute(
            "INSERT INTO products (category, name, stock, multiplier, active, sort_order, stock_almacen) "
            "VALUES (?, ?, 1000000000, 0, 1, 9999, 0)", (IVA_CATEGORIA, IVA_NOMBRE))
    for k, v in _DEFECTOS.items():
        if models.get_setting(conn, k) is None:
            models.set_setting(conn, k, v)
    conn.commit()


def iva_product_id(conn: sqlite3.Connection) -> Optional[int]:
    r = conn.execute("SELECT id FROM products WHERE name = ?", (IVA_NOMBRE,)).fetchone()
    return r["id"] if r else None


def _num(valor, defecto: float) -> float:
    try:
        return float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return defecto


def configuracion(conn: sqlite3.Connection) -> dict:
    g = lambda k: models.get_setting(conn, k, _DEFECTOS[k])
    return {
        "alicuota": _num(g("factura_iva_alicuota"), 16.0),
        "igtf_activo": str(g("factura_igtf_activo")) == "1",
        "igtf_alicuota": _num(g("factura_igtf_alicuota"), 3.0),
        "telefono": g("factura_telefono") or "",
        "mostrar_iva_ticket": str(g("factura_mostrar_iva_ticket")) == "1",
    }


def guardar_configuracion(conn: sqlite3.Connection, alicuota: float, igtf_activo: bool, igtf_alicuota: float,
                          telefono: str, mostrar_iva_ticket: bool = True) -> None:
    if not (0 <= alicuota <= 100) or not (0 <= igtf_alicuota <= 100):
        raise ValueError("Los porcentajes deben estar entre 0 y 100.")
    models.set_setting(conn, "factura_iva_alicuota", f"{alicuota:g}")
    models.set_setting(conn, "factura_igtf_activo", "1" if igtf_activo else "0")
    models.set_setting(conn, "factura_igtf_alicuota", f"{igtf_alicuota:g}")
    models.set_setting(conn, "factura_telefono", telefono.strip())
    models.set_setting(conn, "factura_mostrar_iva_ticket", "1" if mostrar_iva_ticket else "0")


# ---------------------------------------------------------------------------
# Cálculos
# ---------------------------------------------------------------------------
def desglosar_iva(monto_con_iva: float, alicuota: float) -> tuple[float, float]:
    """El precio cargado en el POS YA INCLUYE el IVA: separa (base_imponible, iva) sin cambiar el monto.
    Base imponible = precio / (1 + alicuota/100); IVA = precio - base."""
    monto_con_iva = round(float(monto_con_iva), 2)
    if monto_con_iva <= 0 or alicuota <= 0:
        return monto_con_iva, 0.0
    base = round(monto_con_iva / (1 + alicuota / 100), 2)
    iva = round(monto_con_iva - base, 2)
    return base, iva


def calcular(monto_con_iva: float, alicuota: float, igtf_activo: bool = False, igtf_alicuota: float = 3.0,
             pagado_divisas: float = 0.0, agente_retencion: bool = False, exento_iva: bool = False) -> dict:
    """El precio cargado en el POS (y por lo tanto el total de la cuenta) YA INCLUYE el IVA: aquí se DESGLOSA, no se
    suma nada encima ni cambia lo que paga el cliente. Base imponible = precio / (1 + alicuota/100); IVA = precio -
    base. IGTF solo sobre lo pagado en divisas y solo si está encendido. Retención: el 75 % del IVA, si el cliente es
    agente de retención (informativo: no cambia el cobro). 🧪 v18: si el cliente es «exento de IVA», el desglose se
    muestra todo como base imponible y el IVA en Bs/USD sale en $0 -- el total que paga el cliente NO cambia."""
    monto_con_iva = round(monto_con_iva, 2)
    if exento_iva:
        base, iva = monto_con_iva, 0.0
    else:
        base, iva = desglosar_iva(monto_con_iva, alicuota)
    return {
        "base": base, "alicuota": 0.0 if exento_iva else alicuota, "iva": iva, "total": monto_con_iva,
        "exento_iva": exento_iva,
        "igtf": round(pagado_divisas * igtf_alicuota / 100, 2) if igtf_activo else 0.0, "igtf_alicuota": igtf_alicuota,
        "retencion": round(iva * PCT_RETENCION / 100, 2) if agente_retencion else 0.0,
    }


_VALOR_LETRA = {"V": 1, "E": 2, "J": 3, "P": 4, "G": 5, "C": 3}
_PESOS = (3, 2, 7, 6, 5, 4, 3, 2)


def _digito_rif(letra: str, ocho: str) -> int:
    s = _VALOR_LETRA[letra] * 4 + sum(int(d) * p for d, p in zip(ocho, _PESOS))
    r = 11 - (s % 11)
    return 0 if r >= 10 else r


def validar_rif(texto: str) -> str:
    """Devuelve el RIF o cédula normalizado («J-50766079-6», «V-12345678»). ValueError con un mensaje claro si no vale."""
    t = re.sub(r"[\s.\-]", "", (texto or "").upper())
    m = re.fullmatch(r"([VEJPGC])(\d{5,9})", t)
    if not m:
        raise ValueError("Escribe el RIF o la cédula así: J-12345678-9 o V-12345678.")
    letra, nums = m.groups()
    if letra in "JGC":
        if len(nums) != 9:
            raise ValueError("El RIF de una empresa lleva 9 números (8 y un dígito final).")
    elif len(nums) == 9:
        pass
    if len(nums) == 9:
        if _digito_rif(letra, nums[:8]) != int(nums[8]):
            raise ValueError("El dígito final del RIF no coincide: revisa los números.")
        return f"{letra}-{nums[:8]}-{nums[8]}"
    return f"{letra}-{nums}"


# ---------------------------------------------------------------------------
# Clientes y facturas guardados
# ---------------------------------------------------------------------------
def buscar_cliente(conn: sqlite3.Connection, rif: str) -> Optional[dict]:
    try:
        r = conn.execute("SELECT * FROM clientes_fiscales WHERE rif = ?", (validar_rif(rif),)).fetchone()
    except ValueError:
        return None
    return dict(r) if r else None


def clientes_por_nombre(conn: sqlite3.Connection, texto: str, limite: int = 8) -> list[dict]:
    t = (texto or "").strip()
    if len(t) < 2:
        return []
    return [dict(r) for r in conn.execute(
        "SELECT * FROM clientes_fiscales WHERE nombre LIKE ? ORDER BY nombre LIMIT ?", (f"%{t}%", limite))]


def guardar_cliente(conn: sqlite3.Connection, rif: str, nombre: str, domicilio: str = "", telefono: str = "",
                    agente_retencion: bool = False, exento_iva: bool = False) -> None:
    conn.execute(
        "INSERT INTO clientes_fiscales (rif, nombre, domicilio, telefono, agente_retencion, exento_iva, actualizado) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(rif) DO UPDATE SET nombre=excluded.nombre, domicilio=excluded.domicilio, telefono=excluded.telefono, "
        "agente_retencion=excluded.agente_retencion, exento_iva=excluded.exento_iva, actualizado=excluded.actualizado",
        (rif, nombre.strip(), domicilio.strip(), telefono.strip(), 1 if agente_retencion else 0,
         1 if exento_iva else 0, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()


def factura_de_cuenta(conn: sqlite3.Connection, order_id: int) -> Optional[dict]:
    r = conn.execute("SELECT * FROM facturas WHERE order_id = ? AND estado = 'EMITIDA' ORDER BY id DESC LIMIT 1",
                     (order_id,)).fetchone()
    return dict(r) if r else None


def siguiente_numero(conn: sqlite3.Connection) -> int:
    r = conn.execute("SELECT COALESCE(MAX(numero), 0) + 1 AS n FROM facturas").fetchone()
    return int(r["n"])


def pagado_en_divisas(conn: sqlite3.Connection, order_id: Optional[int]) -> float:
    if not order_id:
        return 0.0
    try:
        return sum(float(p["amount"]) for p in models.list_payments(conn, order_id) if p["method"] in METODOS_DIVISA)
    except Exception:
        return 0.0


def registrar_factura(conn: sqlite3.Connection, order_id: Optional[int], cliente: dict, calc: dict, tasa: float,
                      usuario: str, texto: str, numero: int) -> int:
    cur = conn.execute(
        "INSERT INTO facturas (numero, order_id, fecha, cliente_rif, cliente_nombre, cliente_domicilio, cliente_telefono, "
        "base_usd, alicuota, iva_usd, igtf_usd, total_usd, retencion_usd, tasa, usuario, texto) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (numero, order_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), cliente.get("rif", ""), cliente["nombre"],
         cliente.get("domicilio", ""), cliente.get("telefono", ""), calc["base"], calc["alicuota"], calc["iva"],
         calc["igtf"], calc["total"], calc["retencion"], tasa, usuario, texto))
    conn.commit()
    return int(cur.lastrowid)


def texto_factura(conn: sqlite3.Connection, items: list[tuple[str, float, float]], cliente: dict, calc: dict,
                  numero: int, order_id: Optional[int], mesa: str, mesero: str, tasa: float, tasa_eur: float) -> str:
    """El texto de la factura (32 columnas). `items` son los renglones reales de la cuenta (el IVA ya NO se agrega
    como renglón: v9_ticket lo desglosa del total con `calc['alicuota']`).

    La factura SOLO sale en bolívares (Base imponible, IVA y Total incluidos): nunca debe aparecer un monto en $ ni
    una referencia a la tasa EUR -- por eso `moneda="bs"` (nunca "ambos") y `tasa_eur` se ignora a propósito, sin
    importar lo que traiga el llamador (pedido explícito: "en el ticket o factura no debe salir nada en referencia
    a $ o euros")."""
    datos = {"numero": f"{numero:08d}", "control": "", "cliente": cliente, "alicuota": calc["alicuota"],
             "igtf": calc["igtf"], "igtf_alicuota": calc["igtf_alicuota"], "retencion": calc["retencion"]}
    return v9_ticket.texto_ticket(
        conn, items, cliente=cliente.get("nombre", ""), mesa=mesa, mesero=mesero, order_id=order_id, tasa=tasa,
        tasa_eur=0, moneda="bs", telefono=configuracion(conn)["telefono"], factura=datos)


# ---------------------------------------------------------------------------
# Configuración (panel) y ventana
