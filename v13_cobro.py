"""v13 -- Tarjeta de crédito con 5 % de comisión y 10 % de propina al cobrar (RELEASE y PRUEBA).

Pedido de COUNTRY POOL (14/11/2026):

* Método de pago nuevo «Tarjeta de Crédito (Bs)». Se cobra en bolívares a la tasa BCV y lleva una COMISIÓN del 5 %
  calculada solo sobre el consumo (no sobre el 10 %).
* Al cobrar, el 10 % de propina sale calculado de una vez en TODAS las cuentas (total y, debajo, la línea «+10 %»).
  El cajero lo puede quitar en una cuenta (botón «Sin»); la elección queda guardada con la cuenta.
* En el Cierre del Día, aparte de las ventas: el total del 10 % del día y cuánto le toca a cada mesero, y la comisión
  de tarjeta cobrada.

Cómo se lleva la cuenta (sin tocar el archivo de `models`):

* El pago con tarjeta se guarda con el monto COMPLETO que pasó por el punto (consumo + comisión + propina). La
  comisión de cada pago queda en `pagos_comision`. `instalar()` envuelve `models.total_pagado_usd` EN MEMORIA para que
  la comisión NO cuente como abono a la cuenta: así no aparece como sobrante en ninguna pantalla ni en el cierre.
* El 10 % es lo que se paga por encima del consumo: al cerrar la cuenta se anota solo como PROPINA del mesero (el
  mismo registro de propinas de siempre), sin preguntar.

La parte de datos no usa pantallas ni importa `app`.
"""
from __future__ import annotations

import math
import sqlite3
from typing import Optional

import models

ACTIVO = False                       # app.py lo enciende y llama a activar()
METODO = "TARJETA_CREDITO_BS"
ETIQUETA = "Tarjeta de Crédito (Bs)"
PCT_COMISION = 5.0                   # % sobre el consumo que se paga con tarjeta
PCT_PROPINA = 10.0                   # % de propina que sale ya calculado al cobrar
TOL = 0.01

SCHEMA = """
CREATE TABLE IF NOT EXISTS pagos_comision (
    payment_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, pct REAL NOT NULL, base_bs REAL NOT NULL,
    comision_bs REAL NOT NULL, tasa REAL NOT NULL DEFAULT 0, creado_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime')));
CREATE INDEX IF NOT EXISTS idx_pagos_comision_order ON pagos_comision(order_id);
CREATE TABLE IF NOT EXISTS cuentas_propina_pct (
    order_id INTEGER PRIMARY KEY, pct REAL NOT NULL, usuario TEXT NOT NULL DEFAULT '',
    cambiado_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime')));
"""

_previo = None            # el models.total_pagado_usd que había antes de instalar (el de fábrica o el de v12_tasa)
_envueltos: dict = {}     # funciones de resumen de `models` de fábrica


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# ------------------------------------------------------------------ método de pago
def registrar_metodo() -> None:
    """Da de alta «Tarjeta de Crédito (Bs)» en las listas de métodos de pago (en memoria; se puede llamar varias veces)."""
    if not any(m[0] == METODO for m in models.PAYMENT_METHODS):
        models.PAYMENT_METHODS.append((METODO, ETIQUETA, "BS"))
    models.PAYMENT_CURRENCY[METODO] = "BS"
    models.PAYMENT_LABELS[METODO] = ETIQUETA
    try:
        models._NOMBRES_DIARIO_PAGO[METODO] = "Diario de Banco — Tarjeta de Crédito (Bs)"
    except AttributeError:
        pass
    try:   # la tarjeta también lleva referencia / lote, como el punto
        import v9_referencias as rf
        if METODO not in rf.METODOS_CON_REFERENCIA:
            rf.METODOS_CON_REFERENCIA = tuple(rf.METODOS_CON_REFERENCIA) + (METODO,)
        rf.ETIQUETA_REFERENCIA[METODO] = "Referencia / lote de la tarjeta"
    except Exception:
        pass
    try:
        import v4_cobro
        v4_cobro.ICONOS_METODO.setdefault(METODO, "💳")
    except Exception:
        pass


# ------------------------------------------------------------------ comisión de la tarjeta
def monto_tarjeta_bs(falta_consumo_usd: float, falta_propina_usd: float, tasa: float, pct: float = PCT_COMISION) -> Optional[float]:
    """Bs que hay que pasar por el punto para cubrir lo que falta: consumo + comisión sobre el consumo + propina."""
    if not tasa or tasa <= 0:
        return None
    usd = max(falta_consumo_usd, 0.0) * (1 + pct / 100.0) + max(falta_propina_usd, 0.0)
    return math.ceil(usd * tasa * 100 - 1e-6) / 100 if usd > 0 else 0.0


def comision_de(monto_bs: float, falta_consumo_usd: float, tasa: float, pct: float = PCT_COMISION) -> tuple[float, float]:
    """(base_bs, comision_bs) de un pago con tarjeta de `monto_bs`. El pago cubre primero el consumo que falta (con su
    comisión) y lo que sobre es propina: la comisión se calcula SOLO sobre la parte de consumo."""
    if not tasa or tasa <= 0 or monto_bs <= 0:
        return 0.0, 0.0
    p = pct / 100.0
    base_usd = min(max(falta_consumo_usd, 0.0), (monto_bs / tasa) / (1 + p))
    return round(base_usd * tasa, 2), round(base_usd * p * tasa, 2)


def guardar_comision(conn, payment_id: int, order_id: int, pct: float, base_bs: float, comision_bs: float, tasa: float) -> None:
    ensure(conn)
    conn.execute("INSERT OR REPLACE INTO pagos_comision(payment_id, order_id, pct, base_bs, comision_bs, tasa) VALUES (?,?,?,?,?,?)",
                 (payment_id, order_id, float(pct), round(float(base_bs), 2), round(float(comision_bs), 2), float(tasa or 0)))
    conn.commit()


def comisiones_de_cuenta(conn, order_id: int) -> dict[int, float]:
    """{payment_id: comisión en Bs} de los pagos VIGENTES de la cuenta (vacío si no hay, o si la tabla no existe)."""
    try:
        return {r[0]: float(r[1]) for r in conn.execute(
            "SELECT c.payment_id, c.comision_bs FROM pagos_comision c JOIN payments p ON p.id = c.payment_id WHERE p.order_id = ?", (order_id,))}
    except sqlite3.OperationalError:
        return {}


def comision_de_pago(conn, payment_id: int) -> float:
    try:
        r = conn.execute("SELECT comision_bs FROM pagos_comision WHERE payment_id = ?", (payment_id,)).fetchone()
    except sqlite3.OperationalError:
        return 0.0
    return float(r[0]) if r else 0.0


def _tasa_de_pago(conn, payment_id: int, exchange_rate: float) -> float:
    try:
        import v12_tasa
        propia = v12_tasa.tasa_de_pago(conn, payment_id)
    except Exception:
        propia = None
    return float(propia or exchange_rate or 0)


def comision_usd_de_cuenta(conn, order_id: int, exchange_rate: float) -> float:
    total = 0.0
    for pid, bs in comisiones_de_cuenta(conn, order_id).items():
        t = _tasa_de_pago(conn, pid, exchange_rate)
        if t > 0:
            total += bs / t
    return total


def total_pagado_usd(conn, order_id: int, exchange_rate: float) -> float:
    """Lo abonado a la cuenta: lo de siempre MENOS la comisión de tarjeta (que no es abono a la cuenta)."""
    base = _previo(conn, order_id, exchange_rate)
    com = comision_usd_de_cuenta(conn, order_id, exchange_rate)
    return base - com if com else base


# ------------------------------------------------------------------ 10 % de propina por cuenta
# 🧪 2026-12-20: confirmado con el negocio -- el tiempo de billar / cronómetro SÍ paga servicio 10 %, igual que el
# resto del consumo de la cuenta. Se deja la tupla vacía (en vez de borrar las funciones) para no romper quien las
# llame; si el negocio decide lo contrario más adelante, basta con volver a poner las categorías aquí.
CATEGORIAS_SIN_SERVICIO: tuple[str, ...] = ()


def monto_billar(conn, order_id) -> float:
    """USD de la cuenta que son de categorías excluidas del servicio 10 % (ver CATEGORIAS_SIN_SERVICIO).
    Con la tupla vacía esto siempre da 0: hoy nada se excluye, el billar/cronómetro paga servicio igual que el resto."""
    if not order_id or not CATEGORIAS_SIN_SERVICIO:
        return 0.0
    marcas = ",".join("?" for _ in CATEGORIAS_SIN_SERVICIO)
    r = conn.execute(
        f"SELECT COALESCE(SUM(oi.quantity * oi.unit_price), 0) FROM order_items oi JOIN products p ON p.id = oi.product_id "
        f"WHERE oi.order_id = ? AND p.category IN ({marcas})", (order_id, *CATEGORIAS_SIN_SERVICIO)).fetchone()
    return float(r[0] or 0.0)


def base_servicio(conn, order_id, total_usd: float) -> float:
    """Sobre qué monto se calcula el servicio 10 %: el total de la cuenta SIN el IVA (hoy nada más se excluye).
    🐛 2026-12-29: confirmado con Eric -- el precio del POS ya trae el IVA metido adentro (ver factura_datos.
    desglosar_iva), y el 10 % de servicio se calculaba hasta ahora sobre ese total CON IVA, cobrando de más (por
    cada $300 de venta salían $4.14 de más). El reporte manual de siempre ("venta × 10 % ÷ (1 + IVA)", ver la
    fórmula del lado de propinas) SÍ lo descontaba -- por eso se agrega acá, igual que en el programa de
    escritorio, para que el cobro en vivo quede igual a esa fórmula."""
    neto = max(0.0, float(total_usd) - monto_billar(conn, order_id))
    try:
        import factura_datos as _vf
        alicuota = float(_vf.configuracion(conn).get("alicuota") or 0.0)
    except Exception:
        alicuota = 0.0
    if alicuota > 0:
        neto = neto / (1 + alicuota / 100)
    return neto


def pct_de_cuenta(conn, order_id: int) -> float:
    """% de propina de la cuenta: 10 salvo que el cajero lo haya cambiado o quitado en esa cuenta."""
    try:
        r = conn.execute("SELECT pct FROM cuentas_propina_pct WHERE order_id = ?", (order_id,)).fetchone()
    except sqlite3.OperationalError:
        r = None
    return float(r[0]) if r else PCT_PROPINA


def fijar_pct(conn, order_id: int, pct: float, usuario: str = "") -> None:
    ensure(conn)
    conn.execute("INSERT OR REPLACE INTO cuentas_propina_pct(order_id, pct, usuario) VALUES (?,?,?)", (order_id, float(pct), usuario or ""))
    conn.commit()


# ------------------------------------------------------------------ para el Cierre del Día
def resumen(conn, desde: str, hasta: str) -> dict:
    """Lo que el cierre muestra APARTE de las ventas, para los días `desde`..`hasta` (por el día de la cuenta):
    tarjeta_credito_bs, comision_tarjeta_bs / _usd, propina_usd / propina_bs / propina_n y propinas_por_mesero."""
    r = {"tarjeta_credito_bs": 0.0, "comision_tarjeta_bs": 0.0, "comision_tarjeta_usd": 0.0,
         "propina_usd": 0.0, "propina_bs": 0.0, "propina_n": 0, "propinas_por_mesero": []}
    try:
        fila = conn.execute(
            "SELECT COALESCE(SUM(p.amount), 0) FROM payments p JOIN orders o ON o.id = p.order_id JOIN days d ON d.id = o.day_id "
            "WHERE p.method = ? AND o.status = 'PAGADA' AND d.the_date BETWEEN ? AND ?", (METODO, desde, hasta)).fetchone()
        r["tarjeta_credito_bs"] = float(fila[0] or 0)
        for c in conn.execute(
                "SELECT c.payment_id, c.comision_bs, d.exchange_rate FROM pagos_comision c JOIN payments p ON p.id = c.payment_id "
                "JOIN orders o ON o.id = p.order_id JOIN days d ON d.id = o.day_id "
                "WHERE o.status = 'PAGADA' AND d.the_date BETWEEN ? AND ?", (desde, hasta)):
            r["comision_tarjeta_bs"] += float(c[1] or 0)
            t = _tasa_de_pago(conn, c[0], float(c[2] or 0))
            if t > 0:
                r["comision_tarjeta_usd"] += float(c[1] or 0) / t
    except sqlite3.OperationalError:
        pass
    try:
        for f in conn.execute(
                "SELECT mesero, COUNT(*) AS n, COALESCE(SUM(monto_usd), 0) AS usd, COALESCE(SUM(monto_bs), 0) AS bs FROM propinas "
                "WHERE anulada = 0 AND (motivo = 'SERVICIO 10%' OR (motivo = 'PROPINA' AND nota LIKE 'Servicio %al cobrar')) "
                "AND fecha BETWEEN ? AND ? GROUP BY mesero ORDER BY usd DESC, mesero", (desde, hasta)):   # 🚀 v17f: solo el 10 %
            r["propinas_por_mesero"].append({"mesero": f[0] or "(sin mesero)", "n": int(f[1]), "usd": float(f[2]), "bs": float(f[3])})
            r["propina_n"] += int(f[1])
            r["propina_usd"] += float(f[2])
            r["propina_bs"] += float(f[3])
    except sqlite3.OperationalError:
        pass
    return r


def sobrante_sin_propina(r: dict) -> float:
    """El sobrante del cierre SIN la propina (el 10 % se cobra por encima del consumo y se muestra aparte)."""
    return max(float(r.get("sobrante_total") or 0) - float(r.get("propina_usd") or 0), 0.0)


def lineas_cierre(r: dict, fmt_money, fmt_bs, ticket: bool = False) -> list[str]:
    """Renglones de texto para los reportes del cierre (se muestran aparte de las ventas). `ticket`: versión angosta."""
    if not r or "propina_usd" not in r:
        return []
    if ticket:
        L = ["APARTE DE LAS VENTAS:", f"Servicio {PCT_PROPINA:g}%: {fmt_money(r.get('propina_usd', 0.0))}"]
        L += [f"  {m['mesero'][:16]}: {fmt_money(m['usd'])}" for m in r.get("propinas_por_mesero", [])]
        L += [f"Comision tarjeta {PCT_COMISION:g}%:", f"  {fmt_bs(r.get('comision_tarjeta_bs', 0.0))}"]
        return L
    L = ["APARTE DE LAS VENTAS:",
         f"  Servicio {PCT_PROPINA:g}% del período: {fmt_money(r.get('propina_usd', 0.0))}   ({int(r.get('propina_n', 0))} cuenta(s))"]
    for m in r.get("propinas_por_mesero", []):
        L.append(f"      {m['mesero']}: {fmt_money(m['usd'])}   ({m['n']} cuenta(s))")
    L.append(f"  Comisión tarjeta de crédito ({PCT_COMISION:g}%): {fmt_bs(r.get('comision_tarjeta_bs', 0.0))}"
             f"   ({fmt_money(r.get('comision_tarjeta_usd', 0.0))})")
    L.append("-" * 46)
    return L


def _con_resumen(nombre: str, fechas):
    original = _envueltos[nombre]

    def envuelta(conn, *a, **k):
        r = original(conn, *a, **k)
        try:
            if isinstance(r, dict):
                desde, hasta = fechas(r, a, k)
                if desde and hasta:
                    r.update(resumen(conn, desde, hasta))
        except Exception:
            pass          # el cierre nunca debe dejar de abrir por esto
        return r
    envuelta.__name__ = nombre
    return envuelta


# ------------------------------------------------------------------ PDF y Excel del cierre (para el contador)
def _filas_aparte(r: dict, usd, bs) -> list[list[str]]:
    filas = [[f"Servicio {PCT_PROPINA:g}% cobrado (aparte de la venta)", usd(float(r.get("propina_usd") or 0))]]
    filas += [[f"    Servicio de {m['mesero']}", usd(float(m["usd"]))] for m in r.get("propinas_por_mesero", [])]
    filas.append([f"Comisión tarjeta de crédito {PCT_COMISION:g}% (aparte de la venta)", bs(float(r.get("comision_tarjeta_bs") or 0))])
    return filas


def _pdf_cierre(resumen: dict, path: str) -> None:
    """El PDF de siempre, con la tarjeta entre los métodos de pago, el sobrante sin la propina y los renglones aparte."""
    original, tabla = _envueltos["generar_pdf_cierre"], models._pdf_tabla
    if "propina_usd" not in resumen:
        return original(resumen, path)
    usd, bs = models._fmt_usd, models._fmt_bs

    def tabla_v13(filas, anchos, *a, **k):
        try:
            etiquetas = [str(f[0]) for f in filas]
            if any(e.startswith("USDT / Zelle") for e in etiquetas) and not any("Tarjeta" in e for e in etiquetas):
                filas = list(filas) + [[ETIQUETA, bs(float(resumen.get("tarjeta_credito_bs") or 0))]]
            elif etiquetas and etiquetas[0].startswith("SOBRANTE"):
                filas = [list(f) for f in filas]
                filas[0][1] = usd(sobrante_sin_propina(resumen))
                filas += _filas_aparte(resumen, usd, bs)
        except Exception:
            pass
        return tabla(filas, anchos, *a, **k)

    models._pdf_tabla = tabla_v13
    try:
        return original(resumen, path)
    finally:
        models._pdf_tabla = tabla


def _excel_cierre(resumen: dict, path: str) -> None:
    """El Excel de siempre y, después, se le agregan la tarjeta, el sobrante sin la propina y los renglones aparte."""
    _envueltos["exportar_excel_cierre"](resumen, path)
    if "propina_usd" not in resumen:
        return
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path)
        ws = wb.active
        fila_de = lambda texto: next((c.row for c in ws["A"] if isinstance(c.value, str) and c.value.startswith(texto)), None)
        f = fila_de("USDT / Zelle")
        if f:
            ws.insert_rows(f + 1)
            ws.cell(row=f + 1, column=1, value=ETIQUETA)
            ws.cell(row=f + 1, column=2, value=round(float(resumen.get("tarjeta_credito_bs") or 0), 2))
        f = fila_de("SOBRANTE total")
        if f:
            ws.cell(row=f, column=2, value=round(sobrante_sin_propina(resumen), 2))
        f = fila_de("FALTANTE total")
        if f:
            nuevas = [("Servicio %g%% cobrado ($) (aparte de la venta)" % PCT_PROPINA, round(float(resumen.get("propina_usd") or 0), 2))]
            nuevas += [(f"    Servicio de {m['mesero']} ($)", round(float(m["usd"]), 2)) for m in resumen.get("propinas_por_mesero", [])]
            nuevas.append(("Comisión tarjeta de crédito %g%% (Bs) (aparte de la venta)" % PCT_COMISION, round(float(resumen.get("comision_tarjeta_bs") or 0), 2)))
            ws.insert_rows(f + 1, amount=len(nuevas) + 1)
            for i, (t, v) in enumerate(nuevas, start=2):
                ws.cell(row=f + i, column=1, value=t)
                ws.cell(row=f + i, column=2, value=v)
        wb.save(path)
    except Exception:
        pass          # si algo falla al agregar, queda el Excel de siempre


def instalar() -> None:
    """Hace que todo el programa descuente la comisión de lo abonado y que los resúmenes del cierre traigan la
    tarjeta, la comisión y el 10 % (solo en memoria; se puede llamar varias veces)."""
    global _previo
    if _previo is None:
        _previo = models.total_pagado_usd
        models.total_pagado_usd = total_pagado_usd
    for nombre, fechas in (
            ("day_summary", lambda r, a, k: (r.get("fecha"), r.get("fecha"))),
            ("cierre_del_dia", lambda r, a, k: (r.get("fecha"), r.get("fecha"))),
            ("resumen_rango", lambda r, a, k: (r.get("fecha_inicio"), r.get("fecha_fin"))),
            ("cierre_por_rango", lambda r, a, k: (r.get("fecha_inicio"), r.get("fecha_fin")))):
        if nombre not in _envueltos and hasattr(models, nombre):
            _envueltos[nombre] = getattr(models, nombre)
            setattr(models, nombre, _con_resumen(nombre, fechas))
    for nombre, nueva in (("generar_pdf_cierre", _pdf_cierre), ("exportar_excel_cierre", _excel_cierre)):
        if nombre not in _envueltos and hasattr(models, nombre) and hasattr(models, "_pdf_tabla"):
            _envueltos[nombre] = getattr(models, nombre)
            setattr(models, nombre, nueva)


def desinstalar() -> None:
    global _previo
    if _previo is not None:
        models.total_pagado_usd = _previo
        _previo = None
    for nombre, original in list(_envueltos.items()):
        setattr(models, nombre, original)
        del _envueltos[nombre]


def activar() -> None:
    registrar_metodo()
    instalar()
