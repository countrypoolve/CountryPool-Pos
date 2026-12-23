"""Copia de la parte de DATOS de v12_nomina.py (nomina: empleados, vales, creditos, propinas, pagos, abonos, recibo PDF), sin pantallas."""
from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

import models
import models_ext
import v9_propinas_pago as pp
import v9_referencias
from cupo_datos import normalizar   # (copia de v4_interaccion.normalizar)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nomina_empleados (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE COLLATE NOCASE, sueldo_usd REAL NOT NULL DEFAULT 0,
    alias TEXT NOT NULL DEFAULT '', activo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS nomina_pagos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, empleado_id INTEGER NOT NULL, empleado TEXT NOT NULL,
    desde TEXT NOT NULL, hasta TEXT NOT NULL, sueldo_usd REAL NOT NULL, propinas_usd REAL NOT NULL DEFAULT 0,
    creditos_usd REAL NOT NULL DEFAULT 0, vales_usd REAL NOT NULL DEFAULT 0, total_usd REAL NOT NULL,
    tasa_bcv REAL NOT NULL DEFAULT 0, total_bs REAL NOT NULL DEFAULT 0, propina_pago_id INTEGER,
    usuario TEXT NOT NULL DEFAULT '', nota TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    anulado INTEGER NOT NULL DEFAULT 0, anulado_por TEXT NOT NULL DEFAULT '', anulado_en TEXT);
CREATE TABLE IF NOT EXISTS nomina_vales (
    id INTEGER PRIMARY KEY AUTOINCREMENT, empleado_id INTEGER NOT NULL, fecha TEXT NOT NULL, monto_usd REAL NOT NULL,
    nota TEXT NOT NULL DEFAULT '', usuario TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    anulado INTEGER NOT NULL DEFAULT 0, pago_id INTEGER);
CREATE TABLE IF NOT EXISTS nomina_creditos (
    pago_id INTEGER NOT NULL, order_id INTEGER NOT NULL, monto_usd REAL NOT NULL, detalle TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (pago_id, order_id));
CREATE TABLE IF NOT EXISTS nomina_abonos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, pago_id INTEGER NOT NULL, monto_usd REAL NOT NULL, gasto_id INTEGER,
    usuario TEXT NOT NULL DEFAULT '', nota TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    anulado INTEGER NOT NULL DEFAULT 0);
"""


class NominaError(Exception):
    pass


# Área de trabajo del empleado. Es solo una etiqueta de la nómina: NO lo convierte en mesero ni en usuario del sistema.
AREAS = ["Sala", "Barra", "Cocina", "Caja", "Administración", "Otro"]


def _columna(conn, tabla: str, columna: str, tipo: str) -> None:
    if columna not in [r[1] for r in conn.execute(f"PRAGMA table_info({tabla})")]:
        conn.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}")


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _columna(conn, "nomina_pagos", "gasto_id", "INTEGER")
    _columna(conn, "nomina_creditos", "pago_cuenta_id", "INTEGER")
    _columna(conn, "nomina_empleados", "area", "TEXT NOT NULL DEFAULT ''")   # Sala, Cocina, Barra... (solo informativo)
    _columna(conn, "nomina_pagos", "area", "TEXT NOT NULL DEFAULT ''")
    # 🧪 v15f: abonos parciales del sueldo (solo ADMIN, ver NominaTab) -- lo demás (propinas, créditos, vales) se
    # sigue descontando completo en el momento de pagar(), sin cambios.
    _columna(conn, "nomina_pagos", "monto_pagado_usd", "REAL NOT NULL DEFAULT 0")
    _columna(conn, "nomina_pagos", "saldo_pendiente_usd", "REAL NOT NULL DEFAULT 0")
    # 🚀 v17c: una cuenta por cobrar se puede descontar solo en PARTE (abono): sigue abierta con su saldo
    _columna(conn, "nomina_creditos", "parcial", "INTEGER NOT NULL DEFAULT 0")
    pp.ensure(conn)
    v9_referencias.ensure(conn)
    models_ext.ensure_schema(conn)
    conn.commit()


def _hoy(conn) -> str:
    return models.fecha_negocio(conn)


def _usd(v) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise NominaError("Escribe un monto válido.")
    if not math.isfinite(x) or x < 0:
        raise NominaError("El monto no puede ser negativo.")
    return round(x, 2)


def _fecha(txt: str) -> str:
    try:
        return datetime.strptime((txt or "").strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise NominaError("La fecha debe verse así: 2026-11-30.")


def semana_de(fecha: str) -> tuple[str, str]:
    """Lunes y domingo de la semana que contiene `fecha`."""
    d = datetime.strptime(fecha, "%Y-%m-%d").date()
    lun = d - timedelta(days=d.weekday())
    return lun.isoformat(), (lun + timedelta(days=6)).isoformat()


# ------------------------------------------------------------------ empleados
def agregar_empleado(conn, nombre: str, sueldo_usd, alias: str = "", area: str = "") -> int:
    ensure(conn)
    nombre = (nombre or "").strip()
    if not nombre:
        raise NominaError("Escribe el nombre del empleado.")
    try:
        cur = conn.execute("INSERT INTO nomina_empleados(nombre, sueldo_usd, alias, area) VALUES (?,?,?,?)",
                           (nombre, _usd(sueldo_usd), (alias or "").strip(), (area or "").strip()))
    except sqlite3.IntegrityError:
        raise NominaError("Ya hay un empleado con ese nombre.")
    conn.commit()
    return cur.lastrowid


def editar_empleado(conn, emp_id: int, nombre: str, sueldo_usd, alias: str, activo: bool = True, area: Optional[str] = None) -> None:
    nombre = (nombre or "").strip()
    if not nombre:
        raise NominaError("Escribe el nombre del empleado.")
    try:
        conn.execute("UPDATE nomina_empleados SET nombre=?, sueldo_usd=?, alias=?, activo=? WHERE id=?",
                     (nombre, _usd(sueldo_usd), (alias or "").strip(), int(bool(activo)), emp_id))
        if area is not None:
            conn.execute("UPDATE nomina_empleados SET area=? WHERE id=?", (area.strip(), emp_id))
    except sqlite3.IntegrityError:
        raise NominaError("Ya hay un empleado con ese nombre.")
    conn.commit()


def empleados(conn, solo_activos: bool = True) -> list[dict]:
    ensure(conn)
    sql = "SELECT * FROM nomina_empleados" + (" WHERE activo=1" if solo_activos else "") + " ORDER BY nombre COLLATE NOCASE"
    return [dict(r) for r in conn.execute(sql)]


def empleado(conn, emp_id: int) -> dict:
    r = conn.execute("SELECT * FROM nomina_empleados WHERE id=?", (emp_id,)).fetchone()
    if r is None:
        raise NominaError("No existe ese empleado.")
    return dict(r)


def nombres(emp: dict) -> list[str]:
    """Nombre del empleado + sus alias (sin repetir, sin importar mayúsculas ni acentos)."""
    vistos, out = set(), []
    for n in [emp["nombre"]] + [a for a in (emp.get("alias") or "").split(",")]:
        n = n.strip()
        if n and normalizar(n) not in vistos:
            vistos.add(normalizar(n))
            out.append(n)
    return out


# ------------------------------------------------------------------ pendientes
def propinas_pendientes(conn, emp: dict, hasta: Optional[str] = None) -> dict:
    ids, filas = set(), []
    for n in nombres(emp):
        for f in pp.pendientes(conn, n, hasta):
            if f["id"] not in ids:
                ids.add(f["id"])
                filas.append(f)
    return {"n": len(filas), "usd": round(sum(float(f["monto_usd"] or 0) for f in filas), 2), "filas": filas}


def _creditos_en_nomina(conn) -> set[int]:
    """Cuentas ya descontadas COMPLETAS en una nómina vigente (las descontadas en parte siguen disponibles: v17c)."""
    return {r[0] for r in conn.execute(
        "SELECT c.order_id FROM nomina_creditos c JOIN nomina_pagos p ON p.id=c.pago_id WHERE p.anulado=0 AND c.parcial=0")}


def repartir_monto(creditos: list, monto) -> dict:
    """🚀 v17e: reparte un MONTO GENERAL entre varias cuentas por cobrar, de la más vieja a la más nueva: las que alcanza
    se cubren completas, la siguiente recibe lo que sobre (abono) y las demás quedan en 0 (no se descuentan).
    Devuelve {order_id: $ a descontar} (incluye los 0)."""
    m = _usd(monto)
    if m <= 0:
        raise NominaError("El monto general debe ser mayor que 0.")
    total = round(sum(float(c["saldo_usd"]) for c in creditos), 2)
    if m > total + 0.004:
        raise NominaError(f"El monto (${m:,.2f}) es mayor que lo que deben esas cuentas (${total:,.2f}).")
    out, resto = {}, m
    for c in sorted(creditos, key=lambda c: (c.get("fecha") or "", c["id"])):
        saldo = round(float(c["saldo_usd"]), 2)
        tomar = round(min(saldo, resto), 2)
        out[c["id"]] = tomar
        resto = round(resto - tomar, 2)
    return out


def _montos(montos_creditos) -> dict:
    """{order_id: monto $} -- las claves pueden venir como texto (órdenes remotas en JSON)."""
    out = {}
    for k, v in (montos_creditos or {}).items():
        if v is None:
            continue
        out[int(k)] = _usd(v)
    return out


def creditos_pendientes(conn, emp: dict) -> list[dict]:
    """Cuentas a crédito abiertas cuyo responsable o cliente es el empleado (por nombre, alias o primer nombre) y que no se han descontado aún."""
    mios = {normalizar(n) for n in nombres(emp)}
    palabras = [set(normalizar(n).split()) for n in nombres(emp)]
    ya = _creditos_en_nomina(conn)

    def es_mio(resp: str) -> bool:
        r = normalizar(resp or "")
        if not r:
            return False
        if r in mios:
            return True
        # Tolerante: "eric" cuenta como "ERIC YEPEZ" (todas las palabras escritas están en el nombre o alias).
        w = set(r.split())
        return any(w and w <= p for p in palabras)

    return [dict(c) for c in models.list_cuentas_credito_abiertas(conn)
            if (es_mio(c["responsable_credito"]) or es_mio(c.get("cliente")))   # el empleado puede estar como responsable O como cliente de la cuenta
            and c["id"] not in ya and float(c["saldo_usd"] or 0) > 0]


def vales_pendientes(conn, emp_id: int, hasta: Optional[str] = None) -> list[dict]:
    sql = "SELECT * FROM nomina_vales WHERE empleado_id=? AND anulado=0 AND pago_id IS NULL"
    args: list = [emp_id]
    if hasta:
        sql += " AND fecha <= ?"
        args.append(hasta)
    return [dict(r) for r in conn.execute(sql + " ORDER BY fecha, id", args)]


def registrar_vale(conn, emp_id: int, monto, nota: str = "", fecha: Optional[str] = None, usuario: str = "") -> int:
    empleado(conn, emp_id)
    monto = _usd(monto)
    if monto <= 0:
        raise NominaError("El vale debe ser mayor que 0.")
    cur = conn.execute("INSERT INTO nomina_vales(empleado_id, fecha, monto_usd, nota, usuario, created_at) VALUES (?,?,?,?,?,?)",
                       (emp_id, _fecha(fecha) if fecha else _hoy(conn), monto, (nota or "").strip(), usuario,
                        datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    return cur.lastrowid


def anular_vale(conn, vale_id: int) -> None:
    r = conn.execute("SELECT pago_id FROM nomina_vales WHERE id=?", (vale_id,)).fetchone()
    if r is None:
        raise NominaError("No existe ese vale.")
    if r[0] is not None:
        raise NominaError("Ese vale ya se descontó en una nómina; anula primero ese pago.")
    conn.execute("UPDATE nomina_vales SET anulado=1 WHERE id=?", (vale_id,))
    conn.commit()


# ------------------------------------------------------------------ cálculo y pago
def calcular(conn, emp_id: int, desde: str, hasta: str, creditos_ids=None, vales_ids=None, tasa: Optional[float] = None,
             montos_creditos=None) -> dict:
    """Arma el cálculo sin guardar nada. `creditos_ids`/`vales_ids`: cuáles descontar (None = todos los pendientes).
    `tasa`: tasa $ de la nómina (Bs por dólar). Es PARALELA a la de las ventas: no la cambia. Si no se da, usa la última tasa BCV."""
    emp = empleado(conn, emp_id)
    desde, hasta = _fecha(desde), _fecha(hasta)
    if desde > hasta:
        raise NominaError("La fecha «desde» no puede ser después de «hasta».")
    prop = propinas_pendientes(conn, emp, hasta)
    cred = creditos_pendientes(conn, emp)
    val = vales_pendientes(conn, emp_id, hasta)
    if creditos_ids is not None:
        cred = [c for c in cred if c["id"] in set(creditos_ids)]
    if vales_ids is not None:
        val = [v for v in val if v["id"] in set(vales_ids)]
    # 🚀 v17c: `montos_creditos` = {order_id: $ a descontar} para descontar solo una PARTE de una cuenta (abono);
    # las que no aparecen se descuentan completas, como siempre.
    montos = _montos(montos_creditos)
    for c in cred:
        saldo = round(float(c["saldo_usd"]), 2)
        m = montos.get(c["id"])
        if m is not None and m <= 0:
            raise NominaError(f"El monto a descontar de la cuenta #{c['id']} debe ser mayor que 0.")
        if m is not None and m > saldo + 0.004:
            raise NominaError(f"No se puede descontar ${m:,.2f} de la cuenta #{c['id']}: su saldo es ${saldo:,.2f}.")
        c["descontar_usd"] = saldo if m is None else round(m, 2)
        c["parcial"] = c["descontar_usd"] < saldo - 0.004
    sueldo = round(float(emp["sueldo_usd"]), 2)
    c_usd = round(sum(float(c["descontar_usd"]) for c in cred), 2)
    v_usd = round(sum(float(v["monto_usd"]) for v in val), 2)
    total = round(sueldo + prop["usd"] - c_usd - v_usd, 2)
    tasa = _tasa_valida(tasa) if tasa else _tasa(conn)
    return {"empleado": emp, "desde": desde, "hasta": hasta, "sueldo": sueldo, "propinas": prop["usd"], "n_propinas": prop["n"],
            "creditos": c_usd, "vales": v_usd, "total": total, "tasa": tasa, "total_bs": round(total * tasa, 2),
            "detalle_creditos": cred, "detalle_vales": val}


def _tasa_valida(x) -> float:
    try:
        t = float(str(x).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise NominaError("La tasa debe ser un número, por ejemplo 896.12.")
    if not math.isfinite(t) or t <= 0:
        raise NominaError("La tasa debe ser mayor que 0.")
    return round(t, 4)


def _tasa(conn) -> float:
    r = conn.execute("SELECT exchange_rate FROM days WHERE exchange_rate > 0 ORDER BY the_date DESC, id DESC LIMIT 1").fetchone()
    return float(r[0]) if r else 0.0


def pagar(conn, emp_id: int, desde: str, hasta: str, creditos_ids=None, vales_ids=None, usuario: str = "", nota: str = "",
          tasa: Optional[float] = None, monto: Optional[float] = None, montos_creditos=None) -> int:
    """Registra el pago de nómina y devuelve su id. Si el total sale negativo, no se paga.

    `monto` (🧪 v15f, ADMIN): cuánto del SUELDO se paga en efectivo ahora mismo -- para un abono parcial. Si se
    omite (de siempre), se paga el sueldo completo. Lo que quede sin pagar queda como `saldo_pendiente_usd` en el
    pago (se puede seguir abonando después con `abonar()`, puede haber varios abonos). Propinas, créditos y vales
    se descuentan del total COMPLETO siempre, sin cambios -- el abono parcial es solo sobre el efectivo del sueldo."""
    ensure(conn)
    c = calcular(conn, emp_id, desde, hasta, creditos_ids, vales_ids, tasa, montos_creditos)
    if c["total"] < 0:
        raise NominaError(f"Los descuentos superan lo que se le debe pagar (${-c['total']:,.2f} de más). Desmarca créditos o vales.")
    if c["total"] == 0 and not (c["sueldo"] or c["propinas"] or c["creditos"] or c["vales"]):
        raise NominaError("No hay nada que pagar: el sueldo es 0 y no hay propinas, créditos ni vales.")
    sueldo = c["sueldo"]
    if monto is None:
        monto_ahora = sueldo
    else:
        monto_ahora = _usd(monto)
        if monto_ahora > sueldo + 0.004:
            raise NominaError(f"El monto a pagar (${monto_ahora:,.2f}) no puede ser mayor que el sueldo semanal (${sueldo:,.2f}).")
    pendiente = round(sueldo - monto_ahora, 2)
    if pendiente < 0:
        pendiente = 0.0
    try:
        cur = conn.execute(
            "INSERT INTO nomina_pagos(empleado_id, empleado, desde, hasta, sueldo_usd, propinas_usd, creditos_usd, vales_usd, total_usd, "
            "tasa_bcv, total_bs, usuario, nota, created_at, monto_pagado_usd, saldo_pendiente_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (emp_id, c["empleado"]["nombre"], c["desde"], c["hasta"], c["sueldo"], c["propinas"], c["creditos"], c["vales"], c["total"],
             c["tasa"], c["total_bs"], usuario, (nota or "").strip(), datetime.now().isoformat(timespec="seconds"), monto_ahora, pendiente))
        pago_id = cur.lastrowid
        conn.execute("UPDATE nomina_pagos SET area=? WHERE id=?", (c["empleado"].get("area") or "", pago_id))
        for cr in c["detalle_creditos"]:
            conn.execute("INSERT INTO nomina_creditos(pago_id, order_id, monto_usd, detalle, parcial) VALUES (?,?,?,?,?)",
                         (pago_id, cr["id"], float(cr["descontar_usd"]),
                          f"{cr['cliente']} · {cr['fecha']}" + (f" · abono (saldo ${float(cr['saldo_usd']):,.2f})" if cr["parcial"] else ""),
                          1 if cr["parcial"] else 0))
        for v in c["detalle_vales"]:
            conn.execute("UPDATE nomina_vales SET pago_id=? WHERE id=?", (pago_id, v["id"]))
        if c["n_propinas"]:
            # paga las propinas de cada nombre/alias con el mecanismo de siempre (hace el commit de todo lo anterior)
            ids = []
            for n in nombres(c["empleado"]):
                if pp.pendientes(conn, n, c["hasta"]):
                    ids.append(pp.pagar(conn, n, usuario, c["hasta"], f"Nómina #{pago_id}"))
            conn.execute("UPDATE nomina_pagos SET propina_pago_id=? WHERE id=?", (ids[0] if ids else None, pago_id))
            conn.execute("UPDATE nomina_pagos SET nota = TRIM(nota || ' [propinas: pagos ' || ? || ']') WHERE id=?",
                         (",".join(map(str, ids)), pago_id))
        conn.commit()
        _aplicar_efectos(conn, pago_id, c, usuario, monto_ahora)
    except Exception:
        conn.rollback()
        try:
            _revertir_efectos(conn, pago_id, usuario, "Error al registrar la nómina")
            conn.execute("DELETE FROM nomina_creditos WHERE pago_id=?", (pago_id,))
            conn.execute("UPDATE nomina_vales SET pago_id=NULL WHERE pago_id=?", (pago_id,))
            conn.execute("DELETE FROM nomina_abonos WHERE pago_id=?", (pago_id,))
            conn.execute("DELETE FROM nomina_pagos WHERE id=?", (pago_id,))
            conn.commit()
        except Exception:
            pass
        raise
    return pago_id


# ------------------------------------------------------------------ abonos (pagos parciales del sueldo)
def abonar(conn, pago_id: int, monto, usuario: str = "", nota: str = "") -> int:
    """🧪 v15f (ADMIN): registra un abono adicional sobre el saldo pendiente del SUELDO de un pago ya registrado.
    Puede haber varios abonos hasta completar el saldo. Cada uno queda trazado en `nomina_abonos` (quién, cuánto,
    cuándo) y genera su propio gasto «Pago Nómina» en Efectivo $, igual que el pago inicial. Devuelve el id del abono."""
    ensure(conn)
    p = conn.execute("SELECT * FROM nomina_pagos WHERE id=?", (pago_id,)).fetchone()
    if p is None:
        raise NominaError("No existe ese pago.")
    if p["anulado"]:
        raise NominaError("Ese pago está anulado.")
    monto = _usd(monto)
    if monto <= 0:
        raise NominaError("El abono debe ser mayor que 0.")
    pendiente = round(float(p["saldo_pendiente_usd"] or 0), 2)
    if pendiente <= 0:
        raise NominaError("Ese pago ya no tiene saldo pendiente.")
    if monto > pendiente + 0.004:
        raise NominaError(f"El abono (${monto:,.2f}) no puede superar el saldo pendiente (${pendiente:,.2f}).")
    gid = models.crear_gasto(conn, "NOMINA",
                             f"Abono nómina {p['empleado']} · recibo #{pago_id:05d}" + (f" · {nota.strip()}" if (nota or "").strip() else ""),
                             monto, _hoy(conn), tasa_bcv=_tasa(conn) or None, creado_por=usuario)
    models.marcar_gasto_pagado(conn, gid, METODO_CRUCE, usuario)
    cur = conn.execute("INSERT INTO nomina_abonos(pago_id, monto_usd, gasto_id, usuario, nota, created_at) VALUES (?,?,?,?,?,?)",
                       (pago_id, monto, gid, usuario, (nota or "").strip(), datetime.now().isoformat(timespec="seconds")))
    abono_id = cur.lastrowid
    nuevo_pagado = round(float(p["monto_pagado_usd"] or 0) + monto, 2)
    nuevo_pendiente = round(float(p["sueldo_usd"]) - nuevo_pagado, 2)
    if nuevo_pendiente < 0:
        nuevo_pendiente = 0.0
    conn.execute("UPDATE nomina_pagos SET monto_pagado_usd=?, saldo_pendiente_usd=? WHERE id=?", (nuevo_pagado, nuevo_pendiente, pago_id))
    conn.commit()
    return abono_id


def anular_abono(conn, abono_id: int, usuario: str = "") -> None:
    """Deshace un abono puntual (no todo el pago): quita su gasto y devuelve ese monto al saldo pendiente."""
    a = conn.execute("SELECT * FROM nomina_abonos WHERE id=?", (abono_id,)).fetchone()
    if a is None:
        raise NominaError("No existe ese abono.")
    if a["anulado"]:
        raise NominaError("Ese abono ya estaba anulado.")
    p = conn.execute("SELECT * FROM nomina_pagos WHERE id=?", (a["pago_id"],)).fetchone()
    if p is None or p["anulado"]:
        raise NominaError("El pago de ese abono ya está anulado.")
    if a["gasto_id"]:
        conn.execute("DELETE FROM payables WHERE id=?", (a["gasto_id"],))
    nuevo_pagado = round(float(p["monto_pagado_usd"] or 0) - float(a["monto_usd"]), 2)
    if nuevo_pagado < 0:
        nuevo_pagado = 0.0
    nuevo_pendiente = round(float(p["sueldo_usd"]) - nuevo_pagado, 2)
    if nuevo_pendiente < 0:
        nuevo_pendiente = 0.0
    conn.execute("UPDATE nomina_pagos SET monto_pagado_usd=?, saldo_pendiente_usd=? WHERE id=?", (nuevo_pagado, nuevo_pendiente, a["pago_id"]))
    conn.execute("UPDATE nomina_abonos SET anulado=1, gasto_id=NULL WHERE id=?", (abono_id,))
    conn.commit()


def abonos_de(conn, pago_id: int) -> list[dict]:
    """Historial de abonos (pagos parciales del sueldo) de un pago, para trazabilidad -- incluye el pago inicial."""
    return [dict(r) for r in conn.execute("SELECT * FROM nomina_abonos WHERE pago_id=? ORDER BY id", (pago_id,))]


def pendientes_sueldo(conn, emp_id: int) -> list[dict]:
    """🧪 v15i: pagos vigentes de un empleado a los que todavía les falta parte del SUELDO (abonos parciales),
    del más viejo al más nuevo, con cuántos abonos lleva cada uno -- para mostrarlos EN PANTALLA."""
    ensure(conn)
    filas = []
    for r in conn.execute("SELECT * FROM nomina_pagos WHERE empleado_id=? AND anulado=0 AND saldo_pendiente_usd>0.004 "
                          "ORDER BY desde, id", (emp_id,)):
        d = dict(r)
        d["n_abonos"] = conn.execute("SELECT COUNT(*) FROM nomina_abonos WHERE pago_id=? AND anulado=0", (d["id"],)).fetchone()[0]
        filas.append(d)
    return filas


# ------------------------------------------------------------------ pago de toda la nómina de una vez
def ya_pagado(conn, emp_id: int, desde: str, hasta: str) -> Optional[int]:
    """Id de un pago vigente (no anulado) de ese empleado que se cruza con el período, o None."""
    r = conn.execute("SELECT id FROM nomina_pagos WHERE empleado_id=? AND anulado=0 AND desde<=? AND hasta>=? ORDER BY id DESC LIMIT 1",
                     (emp_id, _fecha(hasta), _fecha(desde))).fetchone()
    return r[0] if r else None


def resumen_masivo(conn, desde: str, hasta: str, tasa: Optional[float] = None) -> list[dict]:
    """Qué pasaría al pagar a TODOS los empleados activos (no guarda nada). Cada fila trae `estado`:
    'pagar' | 'ya_pagado' (ya tiene un pago en ese período) | 'negativo' (los descuentos superan el pago) | 'nada'."""
    filas = []
    for e in empleados(conn):
        c = calcular(conn, e["id"], desde, hasta, tasa=tasa)
        previo = ya_pagado(conn, e["id"], desde, hasta)
        if previo:
            estado, motivo = "ya_pagado", f"ya tiene el pago #{previo:05d} en esta semana"
        elif c["total"] < 0:
            estado, motivo = "negativo", "debe más de lo que gana"
        elif c["total"] == 0 and not (c["sueldo"] or c["propinas"] or c["creditos"] or c["vales"]):
            estado, motivo = "nada", "no tiene nada que pagar"
        else:
            estado, motivo = "pagar", ""
        filas.append({**c, "id": e["id"], "nombre": e["nombre"], "area": e.get("area") or "", "estado": estado, "motivo": motivo})
    return filas


def pagar_todos(conn, desde: str, hasta: str, usuario: str = "", nota: str = "", tasa: Optional[float] = None,
                montos: Optional[dict] = None) -> dict:
    """Paga a cada empleado activo que esté en estado 'pagar' (con TODOS sus créditos y vales pendientes). Cada pago es
    independiente: si uno falla, se anota en `omitidos` y se sigue con los demás.

    `montos` (🧪 v15f, ADMIN): {empleado_id: monto} para pagarle un abono parcial del sueldo a ese empleado en
    este «pagar a todos»; el que no aparece se le paga el sueldo completo, igual que siempre."""
    montos = montos or {}
    pagados, omitidos = [], []
    for f in resumen_masivo(conn, desde, hasta, tasa):
        if f["estado"] != "pagar":
            omitidos.append((f["nombre"], f["motivo"]))
            continue
        try:
            pagados.append(pagar(conn, f["id"], desde, hasta, None, None, usuario, nota, tasa, montos.get(f["id"])))
        except Exception as e:   # NominaError, PagoError...: no se detiene la nómina de los demás
            omitidos.append((f["nombre"], str(e) or type(e).__name__))
    return {"pagados": pagados, "omitidos": omitidos}


def nombre_recibo(conn, pago_id: int) -> str:
    r = conn.execute("SELECT empleado, hasta FROM nomina_pagos WHERE id=?", (pago_id,)).fetchone()
    return f"recibo_nomina_{pago_id:05d}_{normalizar(r['empleado']).replace(' ', '_')}_{r['hasta']}.pdf"


METODO_CRUCE = "EFECTIVO_USD"


def _aplicar_efectos(conn, pago_id: int, c: dict, usuario: str, monto_sueldo: Optional[float] = None) -> None:
    """Cobra y cierra cada cuenta a crédito descontada y registra lo que se paga de sueldo AHORA como gasto
    «Pago Nómina» (pagado en Efectivo $) -- `monto_sueldo` puede ser menor que `c["sueldo"]` si es un abono parcial
    (lo demás queda en `saldo_pendiente_usd`, ver `pagar()`/`abonar()`). Si se omite, se usa el sueldo completo."""
    ref = f"RESTADO DE NÓMINA #{pago_id:05d}"
    for cr in c["detalle_creditos"]:
        o = conn.execute("SELECT status FROM orders WHERE id=?", (cr["id"],)).fetchone()
        if o is None or o["status"] != models.STATUS_ABIERTA:
            raise NominaError(f"La cuenta #{cr['id']} ya no está abierta; actualiza la pantalla.")
        monto_cr = float(cr.get("descontar_usd", cr["saldo_usd"]))
        pid = v9_referencias.registrar_pago_con_referencia(conn, cr["id"], METODO_CRUCE, monto_cr,
                                                          ref + (" (abono)" if cr.get("parcial") else ""))
        if not cr.get("parcial"):   # 🚀 v17c: descontada solo en parte -> la cuenta sigue abierta con lo que falta
            models.cerrar_cuenta(conn, cr["id"])
        conn.execute("UPDATE nomina_creditos SET pago_cuenta_id=? WHERE pago_id=? AND order_id=?", (pid, pago_id, cr["id"]))
        conn.commit()
    monto_sueldo = c["sueldo"] if monto_sueldo is None else monto_sueldo
    if monto_sueldo > 0:
        parcial = monto_sueldo < c["sueldo"] - 0.004
        desc = f"Nómina {c['empleado']['nombre']} · {c['desde']} al {c['hasta']} · recibo #{pago_id:05d}" + (" · abono inicial" if parcial else "")
        gid = models.crear_gasto(conn, "NOMINA", desc, monto_sueldo, _hoy(conn), tasa_bcv=_tasa(conn) or None, creado_por=usuario)
        models.marcar_gasto_pagado(conn, gid, METODO_CRUCE, usuario)
        conn.execute("UPDATE nomina_pagos SET gasto_id=? WHERE id=?", (gid, pago_id))
        conn.execute("INSERT INTO nomina_abonos(pago_id, monto_usd, gasto_id, usuario, nota, created_at) VALUES (?,?,?,?,?,?)",
                     (pago_id, monto_sueldo, gid, usuario, "Pago inicial", datetime.now().isoformat(timespec="seconds")))
        conn.commit()


def _revertir_efectos(conn, pago_id: int, usuario: str, motivo: str) -> None:
    """Reabre las cuentas cobradas con la nómina (quita su pago y su referencia) y borra TODOS los gastos de
    sueldo ya generados para este pago -- el inicial y cualquier abono posterior."""
    for r in conn.execute("SELECT order_id, pago_cuenta_id FROM nomina_creditos WHERE pago_id=? AND pago_cuenta_id IS NOT NULL", (pago_id,)).fetchall():
        conn.execute("DELETE FROM pagos_referencia WHERE payment_id=?", (r["pago_cuenta_id"],))
        conn.commit()
        st = conn.execute("SELECT status FROM orders WHERE id=?", (r["order_id"],)).fetchone()
        if st is not None and st["status"] != models.STATUS_ABIERTA:
            models_ext.reabrir_cuenta_pagada(conn, r["order_id"], usuario or "Nómina", f"{motivo} (nómina #{pago_id:05d})")
        else:
            conn.execute("DELETE FROM payments WHERE id=?", (r["pago_cuenta_id"],))
        conn.execute("UPDATE nomina_creditos SET pago_cuenta_id=NULL WHERE pago_id=? AND order_id=?", (pago_id, r["order_id"]))
        conn.commit()
    gastos = {r[0] for r in conn.execute("SELECT gasto_id FROM nomina_abonos WHERE pago_id=? AND gasto_id IS NOT NULL", (pago_id,)).fetchall()}
    g = conn.execute("SELECT gasto_id FROM nomina_pagos WHERE id=?", (pago_id,)).fetchone()
    if g is not None and g["gasto_id"]:
        gastos.add(g["gasto_id"])
    for gid in gastos:
        conn.execute("DELETE FROM payables WHERE id=?", (gid,))
    conn.execute("UPDATE nomina_pagos SET gasto_id=NULL, monto_pagado_usd=0, saldo_pendiente_usd=0 WHERE id=?", (pago_id,))
    conn.execute("UPDATE nomina_abonos SET anulado=1, gasto_id=NULL WHERE pago_id=? AND anulado=0", (pago_id,))
    conn.commit()


def anular(conn, pago_id: int, usuario: str = "") -> None:
    """Anula el pago: los vales, créditos y propinas vuelven a estar pendientes. El registro queda en el historial."""
    r = conn.execute("SELECT * FROM nomina_pagos WHERE id=?", (pago_id,)).fetchone()
    if r is None:
        raise NominaError("No existe ese pago.")
    if r["anulado"]:
        raise NominaError("Ese pago ya estaba anulado.")
    import re
    for pid in re.findall(r"\d+", (r["nota"] or "").partition("[propinas: pagos ")[2]):
        try:
            pp.deshacer(conn, int(pid), usuario)
        except Exception:
            pass
    _revertir_efectos(conn, pago_id, usuario, "Anulación")
    conn.execute("UPDATE nomina_vales SET pago_id=NULL WHERE pago_id=?", (pago_id,))
    conn.execute("UPDATE nomina_pagos SET anulado=1, anulado_por=?, anulado_en=? WHERE id=?",
                 (usuario, datetime.now().isoformat(timespec="seconds"), pago_id))
    conn.commit()


def historial(conn, emp_id: Optional[int] = None, limite: int = 100) -> list[dict]:
    ensure(conn)
    sql, args = "SELECT * FROM nomina_pagos", []
    if emp_id:
        sql += " WHERE empleado_id=?"
        args.append(emp_id)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limite])]


# ------------------------------------------------------------------ recibo PDF
def generar_pdf(conn, pago_id: int, path: str) -> None:
    """Recibo interno de pago de nómina (A5 vertical)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    p = conn.execute("SELECT * FROM nomina_pagos WHERE id=?", (pago_id,)).fetchone()
    if p is None:
        raise NominaError("No existe ese pago.")
    creditos = conn.execute("SELECT * FROM nomina_creditos WHERE pago_id=? ORDER BY order_id", (pago_id,)).fetchall()
    vales = conn.execute("SELECT * FROM nomina_vales WHERE pago_id=? ORDER BY fecha, id", (pago_id,)).fetchall()
    abonos = [a for a in conn.execute("SELECT * FROM nomina_abonos WHERE pago_id=? ORDER BY id", (pago_id,)).fetchall() if not a["anulado"]]
    pendiente = float(p["saldo_pendiente_usd"] or 0)
    oro, tinta, gris = colors.HexColor("#8A6A1F"), colors.HexColor("#1B1B1B"), colors.HexColor("#6B6B6B")
    st = lambda n, **k: ParagraphStyle(n, fontName=k.pop("f", "Helvetica"), textColor=k.pop("c", tinta), **k)
    h1, h2 = st("h1", f="Helvetica-Bold", fontSize=14, leading=17, alignment=1, c=oro), st("h2", f="Helvetica-Bold", fontSize=11, leading=14, alignment=1)
    chico, normal = st("s", fontSize=7.5, leading=10, c=gris, alignment=1), st("n", fontSize=8.5, leading=11)
    der = st("d", fontSize=8.5, leading=11, alignment=2)
    fmt = lambda x: f"{x:,.2f}"
    d = lambda s: datetime.strptime(s, "%Y-%m-%d").strftime("%d/%m/%Y")

    tasa = float(p["tasa_bcv"] or 0)
    bs = lambda x: fmt(x * tasa)
    filas = [[Paragraph("<b>Concepto</b>", normal), Paragraph("<b>Detalle</b>", normal), Paragraph("<b>USD</b>", der), Paragraph("<b>Bs</b>", der)],
             [Paragraph("Sueldo semanal", normal), Paragraph(f"{d(p['desde'])} al {d(p['hasta'])}", normal), Paragraph(fmt(p["sueldo_usd"]), der), Paragraph(bs(p["sueldo_usd"]), der)]]
    if p["propinas_usd"]:
        filas.append([Paragraph("(+) Propinas", normal), Paragraph("Propinas pendientes hasta " + d(p["hasta"]), normal), Paragraph(fmt(p["propinas_usd"]), der), Paragraph(bs(p["propinas_usd"]), der)])
    for c in creditos:
        filas.append([Paragraph("(-) Cuenta por cobrar<br/><font size=6.5 color='#6B6B6B'>cobrada: restado de nómina</font>", normal), Paragraph(f"Cuenta #{c['order_id']} · {c['detalle']}", normal), Paragraph("-" + fmt(c["monto_usd"]), der), Paragraph("-" + bs(c["monto_usd"]), der)])
    for v in vales:
        filas.append([Paragraph("(-) Vale", normal), Paragraph(f"{d(v['fecha'])}" + (f" · {v['nota']}" if v["nota"] else ""), normal), Paragraph("-" + fmt(v["monto_usd"]), der), Paragraph("-" + bs(v["monto_usd"]), der)])
    if len(abonos) > 1 or pendiente > 0.004:
        # 🧪 v15f: hubo abono(s) parcial(es) del sueldo -- se detalla cada uno para que quede trazado en el recibo
        for a in abonos:
            detalle_ab = datetime.fromisoformat(a["created_at"]).strftime("%d/%m/%Y %H:%M") + (f" · {a['usuario']}" if a["usuario"] else "") + \
                (f" · {a['nota']}" if a["nota"] and a["nota"] != "Pago inicial" else "")
            filas.append([Paragraph("Abono del sueldo", normal), Paragraph(detalle_ab, normal), Paragraph(fmt(a["monto_usd"]), der), Paragraph(bs(a["monto_usd"]), der)])
    t = Table(filas, colWidths=[27 * mm, 47 * mm, 20 * mm, 26 * mm])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, oro), ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#D8D2C4")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    tot = Table([[Paragraph("<b>TOTAL A PAGAR (USD)</b>", normal), Paragraph(f"<b>{fmt(p['total_usd'])}</b>", st("t", f="Helvetica-Bold", fontSize=13, leading=16, alignment=2))],
                 [Paragraph(f"Tasa de nómina {p['tasa_bcv']:,.2f} Bs/USD", st("t2", fontSize=8, leading=10, c=gris)),
                  Paragraph(f"<b>Bs {fmt(p['total_bs'])}</b>", st("t3", f="Helvetica-Bold", fontSize=11, leading=14, alignment=2))]],
                colWidths=[70 * mm, 50 * mm])
    tot.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 1, oro), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FBF6E9")),
                             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    firmas = Table([["_" * 30, "_" * 30], ["Recibí conforme", "Administración"], [p["empleado"], p["usuario"] or ""]], colWidths=[60 * mm, 60 * mm])
    firmas.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("FONTSIZE", (0, 0), (-1, -1), 8), ("TEXTCOLOR", (0, 1), (-1, -1), gris)]))
    anulado = [Paragraph("<font color='#B3261E'><b>PAGO ANULADO</b></font>", h2), Spacer(1, 3)] if p["anulado"] else []
    aviso_pendiente = ([Paragraph(f"<font color='#B3261E'><b>ABONO PARCIAL -- queda pendiente del sueldo: $ {fmt(pendiente)}</b></font>", chico),
                        Spacer(1, 4)] if (not p["anulado"] and pendiente > 0.004) else [])
    doc = SimpleDocTemplate(path, pagesize=A5, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=10 * mm,
                            title=f"Recibo de nómina #{pago_id}", author="Country Pool")
    doc.build([Paragraph("COUNTRY POOL SPORT BAR, C.A.", h1), Paragraph("RECIBO DE PAGO DE NÓMINA", h2),
               Paragraph("Documento interno · no es un comprobante fiscal", chico), Spacer(1, 6), *anulado, *aviso_pendiente,
               Paragraph(f"<b>Recibo Nº {pago_id:05d}</b> &nbsp;&nbsp; Fecha de pago: {datetime.fromisoformat(p['created_at']).strftime('%d/%m/%Y %H:%M')}", normal),
               Paragraph(f"<b>Empleado:</b> {p['empleado']}" + (f" &nbsp;&nbsp; <b>Área:</b> {p['area']}" if p["area"] else ""), normal),
               Paragraph(f"<b>Período:</b> {d(p['desde'])} al {d(p['hasta'])}", normal), Spacer(1, 7), t, Spacer(1, 8), tot, Spacer(1, 26), firmas])

