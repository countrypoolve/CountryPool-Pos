"""
CountryPoolPOS - Servidor web (Fase 1: backend + sincronizacion en vivo)
=========================================================================
Expone la MISMA base de datos SQLite que usa la app de escritorio
(mismo esquema: users, products, days, orders, order_items, payments...)
a traves de una API HTTP + WebSocket, para que varios dispositivos
(barra, remoto) vean y actualicen el mismo estado en tiempo real desde
un navegador, sin depender de escritorio remoto.

No reescribe la logica de negocio de cobro/servicio/propinas todavia
(eso es Fase 2/3) - esta primera fase prueba el punto mas riesgoso del
proyecto: que el esquema existente se pueda servir por red con
actualizaciones en vivo a todos los clientes conectados.

Ejecutar:
    pip install -r requirements.txt
    COUNTRYPOOL_DB=/ruta/a/country_pool_pos.db uvicorn main:app --host 0.0.0.0 --port 8000

Si no se da COUNTRYPOOL_DB, usa la misma ruta que usa la app de
escritorio (models.DB_PATH), para poder apuntar directo a la base real.
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

import sys

try:
    import models  # reutiliza el modulo ya probado de la app de escritorio (models.pyc)
except ImportError as e:
    raise RuntimeError(
        f"No se pudo cargar models.pyc con Python {sys.version_info.major}.{sys.version_info.minor}. "
        "models.pyc esta compilado para Python 3.12: arranque el servidor con  py -3.12 -m uvicorn main:app ..."
    ) from e
import runtime_release  # MISMAS activaciones que la edicion RELEASE del escritorio (ver ese modulo)
import v13_cobro    # servicio 10%: pct_de_cuenta / base_servicio / fijar_pct
import v4_propinas  # registra el servicio 10% como fondo aparte, trazado al mesero
import models_ext   # motivo de cancelacion de cuentas
import control_ops  # auditoria de operaciones delicadas (parte de datos de v12_control)

DEFAULT_DB_PATH = models.DB_PATH

DB_PATH = os.environ.get("COUNTRYPOOL_DB") or DEFAULT_DB_PATH
if not DB_PATH:
    raise RuntimeError(
        "No se encontro la base de datos. Defina COUNTRYPOOL_DB=/ruta/a/country_pool_pos.db"
    )

app = FastAPI(title="CountryPoolPOS Web API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # en produccion: restringir al dominio/IP real
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sirve la pagina (web/index.html) desde el mismo servidor, para no tener que
# levantar un segundo servidor aparte: http://<ip-del-servidor>:8000/ ya abre
# la app directamente.
_WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@app.get("/")
def pagina_principal():
    index = _WEB_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="No se encontro web/index.html junto a server/")
    return FileResponse(index)


@app.on_event("startup")
def _startup():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        runtime_release.ensure_tablas(conn)
    finally:
        conn.close()


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# WebSocket: notifica a todos los dispositivos conectados cuando algo cambia
# ---------------------------------------------------------------------------
class ConnectionManager:
    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, event: str, payload: dict):
        dead = []
        message = json.dumps({"event": event, "data": payload})
        for ws in self.active:
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await manager.connect(ws)
    try:
        while True:
            # no esperamos nada del cliente; esto solo mantiene viva la conexion
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


# ---------------------------------------------------------------------------
# Login por PIN (igual que la app de escritorio)
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    pin: str


@app.post("/api/login")
def login(req: LoginRequest):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, nombre, role FROM users WHERE pin = ? AND active = 1", (req.pin,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="PIN invalido")
    return {"id": row["id"], "nombre": row["nombre"], "role": row["role"]}


# ---------------------------------------------------------------------------
# Productos
# ---------------------------------------------------------------------------
@app.get("/api/productos")
def listar_productos():
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, category, name, stock, multiplier, sort_order
               FROM products WHERE active = 1 ORDER BY category, sort_order, name"""
        ).fetchall()
        dia = _dia_abierto(conn)
        as_of = dia["the_date"] if dia else None
        productos = []
        for r in rows:
            p = dict(r)
            p["precio"] = models.get_current_price(conn, r["id"], as_of)
            productos.append(p)
    return productos


@app.get("/api/usuarios")
def listar_usuarios():
    """Nombres y roles de los usuarios activos (para elegir mesero). Nunca devuelve el PIN."""
    with get_conn() as conn:
        rows = conn.execute("SELECT id, nombre, role FROM users WHERE active = 1 ORDER BY nombre").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Dia de negocio abierto
# ---------------------------------------------------------------------------
def _dia_abierto(conn) -> Optional[sqlite3.Row]:
    """El dia de negocio de HOY (models.fecha_negocio respeta la hora de corte), si existe y no esta cerrado.
    Igual que el escritorio: se trabaja siempre sobre la fecha de negocio de hoy, no sobre el ultimo dia sin cerrar."""
    return conn.execute(
        "SELECT id, the_date, exchange_rate FROM days WHERE the_date = ? AND closed = 0",
        (models.fecha_negocio(conn),),
    ).fetchone()


def _dias_anteriores_sin_cerrar(conn) -> list[dict]:
    return [{"id": r["id"], "fecha": r["the_date"]} for r in conn.execute(
        "SELECT id, the_date FROM days WHERE closed = 0 AND the_date < ? ORDER BY the_date",
        (models.fecha_negocio(conn),))]


@app.get("/api/dia-actual")
def dia_actual():
    with get_conn() as conn:
        dia = _dia_abierto(conn)
        fecha_negocio = models.fecha_negocio(conn)
        cerrado_hoy = conn.execute("SELECT id FROM days WHERE the_date = ? AND closed = 1", (fecha_negocio,)).fetchone()
        # dias viejos que quedaron sin cerrar: solo se informan (el escritorio tampoco obliga a cerrarlos para seguir)
        base = {"fecha_negocio": fecha_negocio, "dias_anteriores_sin_cerrar": _dias_anteriores_sin_cerrar(conn),
                "cerrado_hoy": bool(cerrado_hoy)}
    if not dia:
        return {**base, "abierto": False}
    return {**base, "abierto": True, "id": dia["id"], "fecha": dia["the_date"], "tasa": dia["exchange_rate"]}


# ---------------------------------------------------------------------------
# Abrir / cerrar el dia de negocio
# ---------------------------------------------------------------------------
# Igual que la app de escritorio: la fecha del dia sale de models.fecha_negocio
# (respeta la hora de corte, p. ej. 4:00 am), el dia se crea con
# models.get_or_create_day y se cierra con models.close_day, que rechaza el
# cierre si hay un sobrante/faltante de caja sin declarar.
@app.get("/api/tasa-bcv")
def tasa_bcv_sugerida():
    """Tasa BCV del dia consultada en linea (la misma fuente que usa el escritorio). Solo sugerencia."""
    try:
        tasa, fuente = models.fetch_tasa_bcv_online()
        return {"ok": True, "tasa": tasa, "fuente": fuente}
    except Exception as e:  # sin internet, la pagina cambio, etc.: el cajero la escribe a mano
        return {"ok": False, "motivo": str(e)}


class AbrirDiaRequest(BaseModel):
    tasa: float
    tasa_eur: Optional[float] = None


@app.post("/api/dia/abrir")
async def abrir_dia(req: AbrirDiaRequest):
    if req.tasa <= 0:
        raise HTTPException(status_code=400, detail="La tasa BCV debe ser mayor que cero")
    with get_conn() as conn:
        fecha = models.fecha_negocio(conn)
        dia = models.get_or_create_day(conn, fecha, req.tasa, req.tasa_eur if req.tasa_eur else None)
        if models.is_day_closed(conn, dia["id"]):
            raise HTTPException(status_code=409, detail=f"El dia {fecha} ya fue cerrado.")
        resultado = {"id": dia["id"], "fecha": dia["the_date"], "tasa": dia["exchange_rate"]}
    await manager.broadcast("dia_abierto", resultado)
    return resultado


def _pendientes_cierre(conn, day_id: int, fecha: str) -> dict:
    """Misma revision que hace la app de escritorio antes de cerrar (v9_extras.pendientes_cierre):
    cuentas abiertas que no son a credito y mesas de billar con el cronometro corriendo."""
    cuentas = []
    for r in conn.execute(
        "SELECT id, mesa, cliente FROM orders WHERE day_id = ? AND status = 'ABIERTA' AND es_credito = 0 ORDER BY id",
        (day_id,),
    ).fetchall():
        total = conn.execute(
            "SELECT COALESCE(SUM(quantity * unit_price), 0) FROM order_items WHERE order_id = ?", (r["id"],)
        ).fetchone()[0]
        cuentas.append({"id": r["id"], "mesa": r["mesa"], "cliente": r["cliente"] or "", "total": round(total, 2)})
    billares = []
    if fecha == models.fecha_negocio(conn):
        for mesa in models.MESAS_CON_CRONOMETRO:
            est = _cargar_estado_billar(conn, mesa)
            if est.get("estado") in _ESTADOS_ACTIVOS:
                billares.append({"mesa": mesa, "cliente": est.get("cliente", ""), "estado": est.get("estado")})
    return {"cuentas": cuentas, "billares": billares}


def _diferencia_caja(conn, day_row) -> dict:
    resumen = models.day_summary(conn, day_row)
    neta = resumen["sobrante_total"] - resumen["faltante_total"]
    tipo = "SOBRANTE" if neta > 0 else "FALTANTE"
    monto = abs(neta)
    if neta > 0:  # lo ya explicado como propina/redondeo cuenta como declarado (igual que el escritorio)
        monto = max(0.0, monto - v4_propinas.explicado_aplicable_usd(conn, day_row["the_date"]))
    return {"tipo": tipo, "monto": round(monto, 2)}


@app.get("/api/dia/{day_id}/resumen")
def resumen_dia(day_id: int):
    with get_conn() as conn:
        day = conn.execute("SELECT * FROM days WHERE id = ?", (day_id,)).fetchone()
        if not day:
            raise HTTPException(status_code=404, detail="Dia no encontrado")
        r = models.cierre_del_dia(conn, day)
        return {
            "id": day_id, "fecha": r["fecha"], "cerrado": bool(r["cerrado"]), "tasa_bcv": r["tasa_bcv"],
            "clientes": r["clientes"], "total_usd": r["total_usd"], "total_bs": r["total_bs"],
            "venta_neta": r["venta_neta"], "promedio_ticket": r["promedio_ticket"],
            "pago_movil_bs": r["pago_movil_bs"], "punto_venta_bs": r["punto_venta_bs"],
            "efectivo_bs": r["efectivo_bs"], "efectivo_usd": r["efectivo_usd"], "usdt_zelle_usd": r["usdt_zelle_usd"],
            "categoria_lider": r["categoria_lider"], "gastos_total": r["gastos_total"],
            "total_creditos_usd": r["total_creditos_usd"],
            "sobrante_total": r["sobrante_total"], "faltante_total": r["faltante_total"], "cuadrado": r["cuadrado"],
            "diferencia_por_declarar": _diferencia_caja(conn, day),
            "pendientes": _pendientes_cierre(conn, day_id, day["the_date"]),
        }


class CerrarDiaRequest(BaseModel):
    usuario: str = ""
    confirmar_pendientes: bool = False   # seguir aunque haya cuentas abiertas o billares corriendo
    declarar_diferencia: bool = False    # registrar el sobrante/faltante como gasto "Diferencia de Caja"
    forzar: bool = False                 # cerrar sin declararlo (queda solo como dato informativo)


@app.post("/api/dia/{day_id}/cerrar")
async def cerrar_dia(day_id: int, req: CerrarDiaRequest):
    with get_conn() as conn:
        day = conn.execute("SELECT * FROM days WHERE id = ?", (day_id,)).fetchone()
        if not day:
            raise HTTPException(status_code=404, detail="Dia no encontrado")
        if models.is_day_closed(conn, day_id):
            raise HTTPException(status_code=409, detail="Ese dia ya esta cerrado")
        pend = _pendientes_cierre(conn, day_id, day["the_date"])
        if (pend["cuentas"] or pend["billares"]) and not req.confirmar_pendientes:
            raise HTTPException(status_code=409, detail={"codigo": "PENDIENTES", **pend})
        if req.declarar_diferencia:
            dif = _diferencia_caja(conn, day)
            if dif["monto"] > TOLERANCIA:
                models.crear_gasto(
                    conn, "DIFERENCIA_CAJA",
                    f"{dif['tipo']} de caja declarado al cerrar el dia {day['the_date']}",
                    dif["monto"], day["the_date"], creado_por=req.usuario,
                )
        try:
            models.close_day(conn, day_id, forzar_diferencia_caja=req.forzar)
        except models.DiferenciaCajaNoDeclaradaError as e:
            raise HTTPException(
                status_code=409,
                detail={"codigo": "DIFERENCIA_CAJA", "mensaje": str(e), **_diferencia_caja(conn, day)},
            )
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        respaldo = None
        carpeta = _get_setting(conn, "carpeta_respaldo", "")
        # models.hacer_respaldo siempre copia la base de la app de escritorio (models.DB_PATH): solo se llama si
        # este servidor esta usando esa misma base, para no respaldar otra cosa mientras se prueba con una copia.
        if carpeta and os.path.abspath(DB_PATH) == os.path.abspath(models.DB_PATH):
            respaldo = models.hacer_respaldo(carpeta, day["the_date"])
        resultado = {"id": day_id, "fecha": day["the_date"], "cerrado": True, "respaldo": respaldo}
    await manager.broadcast("dia_cerrado", resultado)
    return resultado


# ---------------------------------------------------------------------------
# Mesas / cuentas abiertas (orders con status ABIERTA)
# ---------------------------------------------------------------------------
def _serializar_orden(conn, order_row) -> dict:
    items = conn.execute(
        """SELECT oi.id, oi.product_id, p.name as product_name, oi.quantity, oi.unit_price
           FROM order_items oi JOIN products p ON p.id = oi.product_id
           WHERE oi.order_id = ?""",
        (order_row["id"],),
    ).fetchall()
    total = sum(r["quantity"] * r["unit_price"] for r in items)
    return {
        "id": order_row["id"],
        "mesa": order_row["mesa"],
        "cliente": order_row["cliente"],
        "mesero": order_row["mesero"],
        "status": order_row["status"],
        "created_at": order_row["created_at"],
        "items": [dict(r) for r in items],
        "total": round(total, 2),
    }


@app.get("/api/mesas")
def listar_mesas_abiertas():
    with get_conn() as conn:
        dia = _dia_abierto(conn)
        if not dia:
            return {"dia_abierto": False, "mesas": []}
        _sincronizar_cargos_billar(conn)
        rows = conn.execute(
            "SELECT * FROM orders WHERE day_id = ? AND status = 'ABIERTA' ORDER BY mesa",
            (dia["id"],),
        ).fetchall()
        mesas = [_serializar_orden(conn, r) for r in rows]
    return {"dia_abierto": True, "mesas": mesas}


class AbrirMesaRequest(BaseModel):
    mesa: str
    cliente: str = ""
    mesero: str = ""
    user_id: int


@app.post("/api/mesas")
async def abrir_mesa(req: AbrirMesaRequest):
    with get_conn() as conn:
        dia = _dia_abierto(conn)
        if not dia:
            raise HTTPException(status_code=409, detail="No hay un dia de negocio abierto")
        existente = conn.execute(
            "SELECT id FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'",
            (dia["id"], req.mesa),
        ).fetchone()
        if existente:
            raise HTTPException(status_code=409, detail=f"La mesa {req.mesa} ya tiene una cuenta abierta")
        # misma funcion que usa el escritorio para crear la cuenta
        order_id = models.create_open_order(
            conn, dia["id"], req.user_id, req.cliente.strip(), req.mesa.strip(), req.mesero.strip(), [], dia["the_date"])
        orden = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_abierta", orden)
    return orden


# ---------------------------------------------------------------------------
# Productos de la cuenta: SIEMPRE via models.update_open_order (la misma funcion
# del escritorio), que descuenta / repone el inventario (incluye tobos y
# micheladas contra la unidad) y rechaza si no hay stock. Nunca se escribe
# order_items a mano.
# ---------------------------------------------------------------------------
def _items_actuales(conn, order_id: int) -> list[list]:
    """[(id_renglon, product_id, cantidad, precio)] tal como estan guardados."""
    return [[r["id"], r["product_id"], float(r["quantity"]), float(r["unit_price"])]
            for r in conn.execute("SELECT id, product_id, quantity, unit_price FROM order_items WHERE order_id = ? ORDER BY id",
                                  (order_id,))]


def _guardar_items(conn, orden_row, items: list[list]):
    try:
        models.update_open_order(
            conn, orden_row["id"], orden_row["cliente"] or "", orden_row["mesa"] or "", orden_row["mesero"] or "",
            [(pid, cant, precio) for _rid, pid, cant, precio in items if cant > 0])
    except models.StockInsuficiente as e:
        raise HTTPException(status_code=409, detail=str(e))
    except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
        raise HTTPException(status_code=409, detail=str(e))


class AgregarItemRequest(BaseModel):
    product_id: int
    quantity: float


@app.post("/api/mesas/{order_id}/items")
async def agregar_item(order_id: int, req: AgregarItemRequest):
    if req.quantity <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor que cero")
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        producto = conn.execute("SELECT * FROM products WHERE id = ? AND active = 1", (req.product_id,)).fetchone()
        if not producto:
            raise HTTPException(status_code=404, detail="Producto no encontrado")
        dia = _dia_abierto(conn)
        precio = models.get_current_price(conn, req.product_id, dia["the_date"] if dia else None)
        items = _items_actuales(conn, order_id)
        mismo = next((it for it in items if it[1] == req.product_id and abs(it[3] - precio) < 1e-9), None)
        if mismo:
            mismo[2] += req.quantity          # mismo producto al mismo precio: se suma al renglon
        else:
            items.append([None, req.product_id, req.quantity, precio])
        _guardar_items(conn, orden, items)
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


# ---------------------------------------------------------------------------
# Operaciones delicadas: igual que la edicion RELEASE del escritorio (v12_control),
# piden MOTIVO y, si quien lo pide no es administrador, el PIN de un administrador;
# y quedan anotadas en `auditoria_operaciones` (la misma tabla de la pestana Auditoria).
# ---------------------------------------------------------------------------
class OperacionControlada(BaseModel):
    user_id: int
    motivo: str
    admin_pin: str = ""


def _autorizar(conn, req: OperacionControlada) -> tuple[sqlite3.Row, str]:
    """(usuario_solicitante, nombre_de_quien_autoriza) o HTTP 403."""
    if not (req.motivo or "").strip():
        raise HTTPException(status_code=400, detail="Falta el motivo")
    usuario = conn.execute("SELECT id, nombre, role FROM users WHERE id = ? AND active = 1", (req.user_id,)).fetchone()
    if not usuario:
        raise HTTPException(status_code=403, detail="Usuario no valido")
    if control_ops.es_admin(usuario):
        return usuario, usuario["nombre"]
    admin = conn.execute(
        "SELECT nombre FROM users WHERE pin = ? AND role = 'ADMIN' AND active = 1", ((req.admin_pin or "").strip(),)
    ).fetchone() if (req.admin_pin or "").strip() else None
    if not admin:
        raise HTTPException(status_code=403, detail={"codigo": "PIN_ADMIN", "mensaje": "Hace falta el PIN de un administrador"})
    return usuario, admin["nombre"]


@app.post("/api/mesas/{order_id}/items/{item_id}/quitar")
async def quitar_item(order_id: int, item_id: int, req: OperacionControlada):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        items = _items_actuales(conn, order_id)
        renglon = next((it for it in items if it[0] == item_id), None)
        if not renglon:
            raise HTTPException(status_code=404, detail="Ese renglon no existe en esta cuenta")
        usuario, autorizado_por = _autorizar(conn, req)
        nuevos = [it for it in items if it[0] != item_id]
        quitados = control_ops.productos_quitados(conn, order_id, [(pid, c, p) for _r, pid, c, p in nuevos])
        _guardar_items(conn, orden, nuevos)
        control_ops.registrar(conn, control_ops.QUITAR_PRODUCTOS, usuario, autorizado_por, req.motivo, order_id,
                              control_ops.texto_quitados(quitados))
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


@app.post("/api/mesas/{order_id}/cancelar")
async def cancelar_cuenta(order_id: int, req: OperacionControlada):
    """Cancela la cuenta (no cuenta como venta y se repone el stock), igual que el escritorio."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        usuario, autorizado_por = _autorizar(conn, req)
        detalle = control_ops.detalle_cuenta(conn, order_id)
        try:
            models.cancelar_cuenta(conn, order_id)
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        models_ext.registrar_motivo_cancelacion(conn, order_id, req.motivo, usuario["nombre"])
        control_ops.registrar(conn, control_ops.CANCELAR, usuario, autorizado_por, req.motivo, order_id, detalle)
        resultado = {"order_id": order_id, "mesa": orden["mesa"], "cancelada": True}
    await manager.broadcast("mesa_cerrada", resultado)
    return resultado


# ---------------------------------------------------------------------------
# Cobro: servicio 10%, pagos, cierre de cuenta
# ---------------------------------------------------------------------------
# Reutiliza la misma logica ya probada de la app de escritorio:
# v13_cobro.pct_de_cuenta / base_servicio (que mesa paga servicio y cuanto),
# v4_propinas.registrar (deja el 10% como "SERVICIO" aparte, trazado al mesero,
# tal como se definio con el negocio: el billar SI paga servicio igual que el
# resto), models.add_payment / models.cerrar_cuenta.
TOLERANCIA = 0.01


def _tasa_de_la_cuenta(conn, orden_row) -> float:
    r = conn.execute("SELECT exchange_rate FROM days WHERE id = ?", (orden_row["day_id"],)).fetchone()
    return float(r[0] or 0) if r else 0.0


def _detalle_cobro(conn, order_id: int, orden_row) -> dict:
    _sincronizar_cargos_billar(conn)   # el tiempo de billar que corre ya cuenta en el total
    total_usd = float(models.order_total_usd(conn, order_id))
    mesero = (orden_row["mesero"] or "").strip()
    pct = v13_cobro.pct_de_cuenta(conn, order_id) if mesero else 0   # sin mesero no hay servicio (igual que el escritorio)
    base = v13_cobro.base_servicio(conn, order_id, total_usd)
    servicio_usd = round(base * pct / 100.0, 2) if pct else 0.0
    total_con_servicio = round(total_usd + servicio_usd, 2)
    tasa = _tasa_de_la_cuenta(conn, orden_row)
    # models.total_pagado_usd ya viene con las envolturas del escritorio (v12_tasa + v13_cobro): los pagos en Bs se
    # convierten con la tasa de cada pago (o la del dia) y se descuenta la comision de tarjeta.
    pagado = float(models.total_pagado_usd(conn, order_id, tasa))
    falta = round(max(0.0, total_con_servicio - pagado), 2)
    pagos = []
    for p in models.list_payments(conn, order_id):
        moneda = models.PAYMENT_CURRENCY.get(p["method"], "USD")
        pagos.append({"id": p["id"], "method": p["method"], "etiqueta": models.PAYMENT_LABELS.get(p["method"], p["method"]),
                      "moneda": moneda, "amount": float(p["amount"]), "created_at": p["created_at"]})
    return {
        "order_id": order_id, "mesero": mesero, "pct_servicio": pct, "tasa": tasa,
        "total_usd": round(total_usd, 2), "servicio_usd": servicio_usd,
        "total_con_servicio": total_con_servicio, "pagado_usd": round(pagado, 2),
        "falta_usd": falta, "falta_bs": round(falta * tasa, 2),
        "sobra_usd": round(max(0.0, pagado - total_con_servicio), 2),
        "pagos": pagos,
    }


# Metodos que la web acepta hoy. La Tarjeta de Credito (Bs) del escritorio lleva una comision por pago
# (v13_cobro.guardar_comision) que todavia no esta portada: se deja fuera para no registrar mal la caja.
_METODOS_WEB = ("PAGO_MOVIL_BS", "PUNTO_VENTA_BS", "EFECTIVO_BS", "EFECTIVO_USD", "USDT_ZELLE_USD")


@app.get("/api/metodos-pago")
def metodos_pago():
    return [{"code": m, "etiqueta": models.PAYMENT_LABELS[m], "moneda": models.PAYMENT_CURRENCY[m]}
            for m in _METODOS_WEB if m in models.PAYMENT_LABELS]


@app.get("/api/mesas/{order_id}/cobro")
def ver_cobro(order_id: int):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada")
        _sincronizar_cargos_billar(conn)
        return _detalle_cobro(conn, order_id, orden)


class ServicioRequest(BaseModel):
    pct: float
    usuario: str = ""


@app.post("/api/mesas/{order_id}/servicio")
async def fijar_servicio(order_id: int, req: ServicioRequest):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        v13_cobro.fijar_pct(conn, order_id, req.pct, req.usuario)
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


class PagoRequest(BaseModel):
    method: str
    amount: float


@app.post("/api/mesas/{order_id}/pagos")
async def registrar_pago(order_id: int, req: PagoRequest):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        if req.amount <= 0:
            raise HTTPException(status_code=400, detail="El monto del pago debe ser mayor que cero")
        if req.method not in _METODOS_WEB:
            raise HTTPException(status_code=400, detail=f"Metodo de pago no valido: {req.method}")
        # el monto va en la moneda del metodo: Bs para *_BS, $ para *_USD (igual que lo guarda el escritorio)
        models.add_payment(conn, order_id, req.method, round(req.amount, 2))
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


class CerrarCuentaRequest(BaseModel):
    usuario: str = ""
    sobrante_motivo: str = ""   # si el cliente pago de mas: PROPINA / REDONDEO / VUELTO / OTRO
    sobrante_mesero: str = ""   # quien recibe la propina (si no, el mesero de la cuenta)


_MOTIVOS_SOBRANTE = (v4_propinas.PROPINA, v4_propinas.REDONDEO, v4_propinas.VUELTO, v4_propinas.OTRO)


@app.post("/api/mesas/{order_id}/cerrar")
async def cerrar_cuenta(order_id: int, req: CerrarCuentaRequest):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        mesa = (orden["mesa"] or "").strip()
        if mesa in models.MESAS_CON_CRONOMETRO and _cargar_estado_billar(conn, mesa).get("estado") in _ESTADOS_ACTIVOS:
            raise HTTPException(status_code=409, detail=f"El cronometro de {mesa} sigue corriendo: cobre el tiempo antes de cerrar la cuenta")
        detalle = _detalle_cobro(conn, order_id, orden)
        if detalle["falta_usd"] > TOLERANCIA:
            raise HTTPException(
                status_code=409,
                detail=f"Faltan {detalle['falta_usd']:.2f} por pagar antes de cerrar la cuenta",
            )
        # Sobrante: igual que la edicion RELEASE (v4_propinas_ui.EXIGIR_MOTIVO), no se asume propina; hay que decir
        # que es. Se valida ANTES de cerrar la cuenta para no dejarla cerrada sin explicar.
        sobra = detalle["sobra_usd"]
        motivo_sobra = (req.sobrante_motivo or "").strip().upper()
        if sobra > TOLERANCIA:
            if motivo_sobra not in _MOTIVOS_SOBRANTE:
                raise HTTPException(status_code=409, detail={
                    "codigo": "SOBRANTE", "sobra_usd": sobra,
                    "motivos": [{"code": m, "etiqueta": v4_propinas.ETIQUETAS[m]} for m in _MOTIVOS_SOBRANTE]})
            if motivo_sobra == v4_propinas.PROPINA and not (req.sobrante_mesero or detalle["mesero"]):
                raise HTTPException(status_code=400, detail="Para registrar la propina hay que elegir el mesero que la recibe")
        tasa = detalle["tasa"]
        try:
            models.cerrar_cuenta(conn, order_id)
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        if detalle["servicio_usd"] > TOLERANCIA and detalle["mesero"]:
            v4_propinas.registrar(   # el 10% como fondo aparte; el mesero solo como traza (v17f)
                conn, order_id, v4_propinas.SERVICIO, detalle["servicio_usd"], v4_propinas.USD,
                tasa, detalle["mesero"], usuario=req.usuario,
                nota=f"Servicio {detalle['pct_servicio']:g}% al cobrar",
            )
        if sobra > TOLERANCIA:
            v4_propinas.registrar(
                conn, order_id, motivo_sobra, sobra, v4_propinas.USD, tasa,
                (req.sobrante_mesero or detalle["mesero"] or "").strip(), usuario=req.usuario, maximo_usd=sobra,
            )
        conn.commit()
        resultado = {**detalle, "cerrada": True}
    await manager.broadcast("mesa_cerrada", resultado)
    return resultado


@app.get("/api/salud")
def salud():
    return {"status": "ok", "db": DB_PATH}


# ---------------------------------------------------------------------------
# Billar con cronometro
# ---------------------------------------------------------------------------
# Reutiliza EXACTAMENTE el mismo mecanismo que la app de escritorio:
# - el estado de cada mesa se guarda en la tabla `settings`, llave
#   "billar_estado_<MESA>", como JSON (mismo formato que usa app.py), asi
#   ambas apps quedan compatibles si llegan a correr en paralelo.
# - la tarifa por hora sale de settings["billar_tarifa_hora"].
# - el cargo se escribe en la cuenta real con models.actualizar_cargo_billar,
#   la misma funcion que usa la app de escritorio.
#
# Nota de alcance (Fase 2): solo se porto el modo "abierto" (tiempo corrido,
# cobrado por bloques de 30 min, el que se usa a diario). El modo "bloque"
# (prepago de minutos fijos) y los minutos cubiertos por Promo de la app de
# escritorio TODAVIA NO estan aqui - si se usan, hay que portarlos antes de
# apagar el modulo de escritorio para esas mesas.
_ESTADOS_ACTIVOS = ("En Juego", "PAUSADO")
_billar_product_ids: dict[str, int] = {}


def _ensure_billar_products(conn):
    global _billar_product_ids
    if not _billar_product_ids:
        _billar_product_ids = models.ensure_billar_cronometro_products(conn)
    return _billar_product_ids


def _get_setting(conn, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _set_setting(conn, key: str, value: str):
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


def _cargar_estado_billar(conn, mesa: str) -> dict:
    raw = _get_setting(conn, f"billar_estado_{mesa}", "")
    if raw:
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            pass
    return {"estado": "Disponible", "cliente": "", "minutos": 0.0, "inicio": None,
            "acumulado_seg": 0.0, "modo": "abierto", "promo_minutos_cubiertos": 0.0}


def _guardar_estado_billar(conn, mesa: str, estado: dict):
    _set_setting(conn, f"billar_estado_{mesa}", json.dumps(estado))


def _elapsed_seg(estado: dict) -> float:
    acumulado = float(estado.get("acumulado_seg") or 0.0)
    if estado.get("estado") == "En Juego" and estado.get("inicio"):
        inicio = datetime.fromisoformat(estado["inicio"])
        acumulado += (datetime.now() - inicio).total_seconds()
    return acumulado


def _calcular_monto_actual(conn, estado: dict) -> tuple[float, float]:
    """(monto, horas) segun el estado actual - misma regla que la app de escritorio:
    bloques de 30 min, redondeando siempre hacia arriba, minimo 1 bloque apenas arranca."""
    tarifa = float(_get_setting(conn, "billar_tarifa_hora", "10.00"))
    transcurrido_seg = _elapsed_seg(estado)
    minutos_enteros = int(transcurrido_seg // 60)
    bloques = 1 if minutos_enteros <= 0 else (minutos_enteros - 1) // 30 + 1
    monto = round(bloques * (tarifa / 2.0), 2)
    return monto, transcurrido_seg / 3600.0


def _serializar_billar(conn, mesa: str) -> dict:
    estado = _cargar_estado_billar(conn, mesa)
    monto, horas = _calcular_monto_actual(conn, estado)
    tarifa = float(_get_setting(conn, "billar_tarifa_hora", "10.00"))
    return {
        "mesa": mesa, "estado": estado.get("estado", "Disponible"),
        "cliente": estado.get("cliente", ""), "horas": round(horas, 4),
        "monto_actual": monto if estado.get("estado") in _ESTADOS_ACTIVOS else 0.0,
        # datos crudos para que la pantalla calcule el conteo en vivo sin golpear el servidor cada segundo
        "inicio": estado.get("inicio"), "acumulado_seg": float(estado.get("acumulado_seg") or 0.0),
        "tarifa_hora": tarifa,
    }


def _sincronizar_cargos_billar(conn):
    """Deja en la cuenta de cada billar con el cronometro activo el monto que lleva hasta ahora (el escritorio lo hace
    en cada tic del reloj: models.actualizar_cargo_billar en _actualizar_cargo_en_cuenta). Asi el total de la cuenta y
    el cobro siempre traen el tiempo jugado, aunque todavia no se haya presionado 'Cobrar' en el billar."""
    dia = _dia_abierto(conn)
    if not dia:
        return
    pids = _ensure_billar_products(conn)
    for mesa in models.MESAS_CON_CRONOMETRO:
        estado = _cargar_estado_billar(conn, mesa)
        if estado.get("estado") not in _ESTADOS_ACTIVOS or not pids.get(mesa):
            continue
        orden = conn.execute("SELECT id FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'",
                             (dia["id"], mesa)).fetchone()
        if orden:
            models.actualizar_cargo_billar(conn, orden["id"], pids[mesa], _calcular_monto_actual(conn, estado)[0])


@app.get("/api/billar")
def listar_billar():
    with get_conn() as conn:
        _ensure_billar_products(conn)
        mesas = [_serializar_billar(conn, m) for m in models.MESAS_CON_CRONOMETRO]
    # servidor_ahora: para que la pantalla sincronice su reloj y el conteo en vivo
    # no se desfase si el reloj del dispositivo esta mal puesto.
    return {"servidor_ahora": datetime.now().isoformat(timespec="seconds"), "mesas": mesas}


class IniciarBillarRequest(BaseModel):
    cliente: str = ""
    user_id: int


@app.post("/api/billar/{mesa}/iniciar")
async def iniciar_billar(mesa: str, req: IniciarBillarRequest):
    if mesa not in models.MESAS_CON_CRONOMETRO:
        raise HTTPException(status_code=404, detail="Esa mesa no tiene cronometro")
    with get_conn() as conn:
        pid = _ensure_billar_products(conn).get(mesa)
        estado = _cargar_estado_billar(conn, mesa)
        if estado.get("estado") in _ESTADOS_ACTIVOS:
            raise HTTPException(status_code=409, detail=f"{mesa} ya tiene el cronometro corriendo")
        dia = _dia_abierto(conn)
        if not dia:
            raise HTTPException(status_code=409, detail="No hay un dia de negocio abierto")
        orden = conn.execute(
            "SELECT * FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'", (dia["id"], mesa)
        ).fetchone()
        if not orden:
            order_id = models.create_open_order(conn, dia["id"], req.user_id, req.cliente.strip(), mesa, "", [], dia["the_date"])
        else:
            order_id = orden["id"]
        estado = {"estado": "En Juego", "cliente": req.cliente, "minutos": 0.0,
                  "inicio": datetime.now().isoformat(timespec="seconds"),
                  "acumulado_seg": 0.0, "modo": "abierto", "promo_minutos_cubiertos": 0.0}
        _guardar_estado_billar(conn, mesa, estado)
        if pid:
            # minimo un bloque desde que arranca (regla de COUNTRY POOL), igual que el escritorio
            models.actualizar_cargo_billar(conn, order_id, pid, _calcular_monto_actual(conn, estado)[0])
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


def _cambiar_estado_billar(conn, mesa: str, nuevo_estado_fn):
    estado = _cargar_estado_billar(conn, mesa)
    if estado.get("estado") not in _ESTADOS_ACTIVOS:
        raise HTTPException(status_code=409, detail=f"{mesa} no tiene el cronometro corriendo")
    estado = nuevo_estado_fn(estado)
    _guardar_estado_billar(conn, mesa, estado)
    return estado


@app.post("/api/billar/{mesa}/pausar")
async def pausar_billar(mesa: str):
    with get_conn() as conn:
        def pausar(estado):
            if estado["estado"] == "En Juego":
                estado["acumulado_seg"] = _elapsed_seg(estado)
                estado["inicio"] = None
            estado["estado"] = "PAUSADO"
            return estado
        _cambiar_estado_billar(conn, mesa, pausar)
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


@app.post("/api/billar/{mesa}/reanudar")
async def reanudar_billar(mesa: str):
    with get_conn() as conn:
        def reanudar(estado):
            estado["estado"] = "En Juego"
            estado["inicio"] = datetime.now().isoformat(timespec="seconds")
            return estado
        _cambiar_estado_billar(conn, mesa, reanudar)
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


@app.post("/api/billar/{mesa}/cobrar")
async def cobrar_billar(mesa: str):
    """Detiene el cronometro y deja el monto final cargado en la cuenta de esa mesa (no cierra la cuenta -
    eso se hace desde el cobro normal, igual que en la app de escritorio)."""
    with get_conn() as conn:
        pid = _ensure_billar_products(conn).get(mesa)
        estado = _cargar_estado_billar(conn, mesa)
        if estado.get("estado") not in _ESTADOS_ACTIVOS:
            raise HTTPException(status_code=409, detail=f"{mesa} no tiene el cronometro corriendo")
        monto, horas = _calcular_monto_actual(conn, estado)
        dia = _dia_abierto(conn)
        orden = conn.execute(
            "SELECT * FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'", (dia["id"], mesa)
        ).fetchone() if dia else None
        if orden and pid:
            models.actualizar_cargo_billar(conn, orden["id"], pid, monto)
        estado = {"estado": "COBRADO", "cliente": estado.get("cliente", ""), "minutos": 0.0, "inicio": None,
                  "acumulado_seg": 0.0, "modo": "abierto", "promo_minutos_cubiertos": 0.0,
                  "ultimas_horas": horas, "ultimo_monto": monto}
        _guardar_estado_billar(conn, mesa, estado)
        resultado = _serializar_billar(conn, mesa)
        resultado["horas_jugadas"] = round(horas, 2)
        resultado["monto_cobrado"] = monto
        resultado["order_id"] = orden["id"] if orden else None
    await manager.broadcast("billar_actualizado", resultado)
    return resultado
