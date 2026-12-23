"""Propinas por mesero -- v5, edición PRUEBA (capa de datos, sin interfaz).

Cuando una cuenta se cobra con SOBRANTE (el cliente pagó más que el total), el cajero puede decir a qué se
debe: PROPINA, REDONDEO u OTRO. Cada propina queda ligada a la cuenta y al mesero, en Bs o en $ (la moneda
en que se dejó), y cada mesero tiene así su "cuenta de propinas": lista por cuenta + totales por día,
semana y mes (Bs y $ por separado).

  * Tabla auxiliar `propinas` (no toca ninguna tabla existente).
  * Si se reabre una cuenta, sus propinas se ANULAN (quedan en el historial, no se borran).
  * El sobrante explicado NO obliga a declarar una "Diferencia de caja" al cerrar el día:
    `instalar_cierre()` ajusta, solo en memoria, lo que `models.close_day` considera declarado.

No importa `app` ni tkinter.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

import models

PROPINA, REDONDEO, OTRO = "PROPINA", "REDONDEO", "OTRO"
MOTIVOS = [PROPINA, REDONDEO, OTRO]
# 🧪 v9 (solo PRUEBA en la pantalla): el sobrante que sale al cobrar con otra tasa (p. ej. promociones a tasa euro).
DIFERENCIAL = "DIFERENCIAL"
# 🧪 v12: el sobrante que se le devolvió al cliente como vuelto (no es propina ni queda en la caja).
VUELTO = "VUELTO"
# 🚀 v17f: el SERVICIO 10 % es un fondo APARTE (no se mezcla con la propina individual del mesero; el mesero queda solo
# como traza de quién lo cobró).
SERVICIO = "SERVICIO 10%"
MOTIVOS_VALIDOS = MOTIVOS + [DIFERENCIAL, VUELTO, SERVICIO]
ETIQUETAS = {PROPINA: "Propina", REDONDEO: "Redondeo", OTRO: "Otro", DIFERENCIAL: "Diferencial cambiario",
             VUELTO: "Vuelto entregado al cliente", SERVICIO: "Servicio 10%"}
USD, BS = "USD", "BS"

SCHEMA = """
CREATE TABLE IF NOT EXISTS propinas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    fecha         TEXT NOT NULL,
    mesero        TEXT NOT NULL DEFAULT '',
    motivo        TEXT NOT NULL DEFAULT 'PROPINA',
    moneda        TEXT NOT NULL DEFAULT 'USD',
    monto         REAL NOT NULL,
    monto_usd     REAL NOT NULL,
    monto_bs      REAL NOT NULL,
    tasa          REAL NOT NULL DEFAULT 0,
    nota          TEXT NOT NULL DEFAULT '',
    registrado_por TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    anulada       INTEGER NOT NULL DEFAULT 0,
    anulada_por   TEXT NOT NULL DEFAULT '',
    anulada_en    TEXT
);
CREATE INDEX IF NOT EXISTS idx_propinas_fecha ON propinas(fecha);
CREATE INDEX IF NOT EXISTS idx_propinas_order ON propinas(order_id);
"""


class PropinaError(ValueError):
    """Error de validación mostrable al usuario."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# ---------------------------------------------------------------------------
# Registro
# ---------------------------------------------------------------------------
def registrar(conn: sqlite3.Connection, order_id: int, motivo: str, monto: float, moneda: str, tasa: float,
              mesero: str, usuario: str = "", nota: str = "", maximo_usd: Optional[float] = None) -> int:
    motivo = (motivo or "").strip().upper()
    moneda = (moneda or "").strip().upper()
    mesero = (mesero or "").strip()
    if motivo not in MOTIVOS_VALIDOS:
        raise PropinaError("Motivo no válido.")
    if moneda not in (USD, BS):
        raise PropinaError("La moneda debe ser $ o Bs.")
    monto = round(float(monto or 0), 2)
    if monto <= 0:
        raise PropinaError("El monto debe ser mayor que cero.")
    tasa = float(tasa or 0)
    if moneda == BS and tasa <= 0:
        raise PropinaError("Para registrar en Bs hace falta la tasa del día.")
    if motivo == PROPINA and not mesero:
        raise PropinaError("Elige el mesero que recibe la propina.")
    usd = monto if moneda == USD else monto / tasa
    bs = monto * tasa if moneda == USD else monto
    if maximo_usd is not None and usd > maximo_usd + 0.02:
        raise PropinaError("El monto es mayor que el sobrante de la cuenta.")
    fila = conn.execute(
        "SELECT o.id, d.the_date FROM orders o JOIN days d ON d.id = o.day_id WHERE o.id = ?", (order_id,)
    ).fetchone()
    if fila is None:
        raise PropinaError("La cuenta no existe.")
    cur = conn.execute(
        "INSERT INTO propinas (order_id, fecha, mesero, motivo, moneda, monto, monto_usd, monto_bs, tasa, nota, registrado_por) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (order_id, fila["the_date"], mesero, motivo, moneda, monto, round(usd, 4), round(bs, 2), tasa,
         (nota or "").strip(), (usuario or "").strip()),
    )
    conn.commit()
    return cur.lastrowid


def anular_por_cuenta(conn: sqlite3.Connection, order_id: int, usuario: str = "") -> int:
    """Anula (no borra) las propinas vigentes de una cuenta, p. ej. cuando se reabre."""
    cur = conn.execute(
        "UPDATE propinas SET anulada = 1, anulada_por = ?, anulada_en = datetime('now', 'localtime') "
        "WHERE order_id = ? AND anulada = 0", ((usuario or "").strip(), order_id))
    conn.commit()
    return cur.rowcount


def de_cuenta(conn: sqlite3.Connection, order_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM propinas WHERE order_id = ? AND anulada = 0 ORDER BY id", (order_id,))]


# ---------------------------------------------------------------------------
# Consultas
# ---------------------------------------------------------------------------
def meseros(conn: sqlite3.Connection) -> list[str]:
    """Meseros activos + cualquier nombre que ya tenga propinas (un mesero nuevo aparece solo)."""
    nombres: dict[str, str] = {}
    for r in conn.execute("SELECT nombre FROM users WHERE active = 1 AND role = 'MESERO' ORDER BY id"):
        nombres.setdefault(r["nombre"].strip().lower(), r["nombre"].strip())
    for r in conn.execute("SELECT DISTINCT mesero FROM propinas WHERE anulada = 0 AND mesero <> ''"):
        nombres.setdefault(r["mesero"].strip().lower(), r["mesero"].strip())
    return sorted(nombres.values(), key=str.lower)


def listar(conn: sqlite3.Connection, desde: str, hasta: str, mesero: Optional[str] = None,
           motivos: tuple[str, ...] = (PROPINA,)) -> list[dict]:
    sql = ("SELECT p.*, o.cliente, o.mesa FROM propinas p JOIN orders o ON o.id = p.order_id "
           "WHERE p.anulada = 0 AND p.fecha BETWEEN ? AND ?")
    args: list = [desde, hasta]
    if motivos:
        sql += " AND p.motivo IN (%s)" % ",".join("?" * len(motivos))
        args += list(motivos)
    if mesero:
        sql += " AND lower(p.mesero) = lower(?)"
        args.append(mesero)
    sql += " ORDER BY p.fecha DESC, p.id DESC"
    return [dict(r) for r in conn.execute(sql, args)]


def _sumar(filas: list[dict]) -> dict:
    return {
        "n": len(filas),
        "bs": round(sum(f["monto"] for f in filas if f["moneda"] == BS), 2),
        "usd": round(sum(f["monto"] for f in filas if f["moneda"] == USD), 2),
        "equiv_usd": round(sum(f["monto_usd"] for f in filas), 2),
    }


def _clave(fecha: str, periodo: str) -> str:
    d = datetime.strptime(fecha, "%Y-%m-%d").date()
    if periodo == "dia":
        return d.isoformat()
    if periodo == "semana":
        lunes = d - timedelta(days=d.weekday())
        return lunes.isoformat()
    if periodo == "mes":
        return d.strftime("%Y-%m")
    raise ValueError(periodo)


def totales(filas: list[dict], periodo: str) -> list[dict]:
    """Totales por 'dia' | 'semana' (clave = lunes) | 'mes' (clave = AAAA-MM), del más reciente al más antiguo."""
    grupos: dict[str, list[dict]] = {}
    for f in filas:
        grupos.setdefault(_clave(f["fecha"], periodo), []).append(f)
    res = []
    for k in sorted(grupos, reverse=True):
        t = _sumar(grupos[k])
        t["clave"] = k
        res.append(t)
    return res


def cuentas(conn: sqlite3.Connection, desde: str, hasta: str, mesero: Optional[str] = None) -> list[dict]:
    """Una 'cuenta de propinas' por mesero: total del rango + lista por cuenta + totales día/semana/mes.

    Con `mesero` solo esa; sin él, todos los meseros (aunque no tengan propinas en el rango)."""
    filas = listar(conn, desde, hasta, None)
    nombres = [mesero] if mesero else meseros(conn)
    por_mesero: dict[str, list[dict]] = {}
    for f in filas:
        por_mesero.setdefault(f["mesero"].strip().lower(), []).append(f)
    res = []
    for n in nombres:
        mis = por_mesero.get(n.strip().lower(), [])
        res.append({"mesero": n, "total": _sumar(mis), "filas": mis,
                    "por_dia": totales(mis, "dia"), "por_semana": totales(mis, "semana"), "por_mes": totales(mis, "mes")})
    return res


def diferencial_cambiario(conn: sqlite3.Connection, desde: str, hasta: str) -> dict:
    """Total y lista del sobrante explicado como DIFERENCIAL cambiario en el rango."""
    filas = listar(conn, desde, hasta, None, (DIFERENCIAL,))
    t = _sumar(filas)
    t["filas"] = filas
    return t


def explicado_dia_usd(conn: sqlite3.Connection, fecha: str) -> float:
    """Sobrante del día ya explicado (cualquier motivo), en $."""
    r = conn.execute("SELECT COALESCE(SUM(monto_usd), 0) AS t FROM propinas WHERE anulada = 0 AND fecha = ?", (fecha,)).fetchone()
    return float(r["t"] or 0)


def rango_preset(preset: str, hoy: str) -> tuple[str, str]:
    d = datetime.strptime(hoy, "%Y-%m-%d").date()
    if preset == "hoy":
        return hoy, hoy
    if preset == "semana":
        return (d - timedelta(days=d.weekday())).isoformat(), hoy
    if preset == "mes":
        return d.replace(day=1).isoformat(), hoy
    if preset == "todo":
        return "2000-01-01", hoy
    raise ValueError(preset)


# ---------------------------------------------------------------------------
# Cierre del día: el sobrante explicado cuenta como declarado
# ---------------------------------------------------------------------------
def _neto_dia(conn: sqlite3.Connection, fecha: str) -> float:
    day = conn.execute("SELECT * FROM days WHERE the_date = ?", (fecha,)).fetchone()
    if day is None:
        return 0.0
    r = models.day_summary(conn, day)
    return float(r["sobrante_total"] or 0) - float(r["faltante_total"] or 0)


def explicado_aplicable_usd(conn: sqlite3.Connection, fecha: str) -> float:
    """Parte del sobrante neto del día que está explicada (nunca más que el sobrante neto)."""
    t = explicado_dia_usd(conn, fecha)
    if t <= 0:
        return 0.0
    return max(0.0, min(t, _neto_dia(conn, fecha)))


def pendiente_de_declarar_usd(conn: sqlite3.Connection, fecha: str) -> float:
    """Diferencia neta del día (en valor absoluto) que todavía falta declarar, sin contar lo explicado."""
    neto = _neto_dia(conn, fecha)
    return abs(neto) - explicado_aplicable_usd(conn, fecha)


_instalado = False


def instalar_cierre() -> None:
    """Hace que `models.close_day` cuente el sobrante explicado como ya declarado (solo en memoria)."""
    global _instalado
    if _instalado:
        return
    original = models.diferencia_caja_declarada

    def con_propinas(conn, fecha):
        declarada = original(conn, fecha)
        try:
            return declarada + explicado_aplicable_usd(conn, fecha)
        except sqlite3.Error:      # la tabla no existe (base vieja): comportamiento de siempre
            return declarada

    models.diferencia_caja_declarada = con_propinas
    _instalado = True
