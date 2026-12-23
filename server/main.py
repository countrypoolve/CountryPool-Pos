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

import secrets

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import HTTPConnection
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
import movimientos_datos  # registro de movimientos de mesas (parte de datos de v9_extras)
import v4_inv_datos as inv          # inventario (barra / almacen), la misma capa de datos del escritorio
import auditoria_conteo_datos       # auditoria de conteos fisicos (parte de datos de v17h_auditoria)
import v9_propinas_pago as propinas_pago   # pago de propinas por mesero y del fondo del servicio 10%
import v4_promos     # promociones configurables (capa de datos del escritorio, sin pantallas)
import reportes_datos         # Centro de Reportes (datos y exportacion de v4_reportes)
import valoracion_datos       # valoracion de inventario y costos (datos de v12_valoracion)
import reporte_general_datos  # «Reporte general» de inventario (datos de v12_reportes)
import v9_ticket              # texto del ticket / pre-cuenta (opcion E)
import factura_datos          # factura con IVA / IGTF / retencion (datos de v9_factura)
import v14_recetas            # carga de recetas desde la plantilla (Excel)
import v17_plantilla_conteo   # conteo desde la plantilla de inventario diario (Excel)
import nomina_datos           # nomina (datos de v12_nomina)
import gastos_datos  # reporte de Cuentas por Pagar por categoria (calculo de v4_gastos)
import cupo_datos   # cupo semanal de credito (parte de datos de v12_cupo)
import cobro_datos  # funciones puras de v4_cobro (registrar_pago con comision de tarjeta, tasa propia, referencia)

DEFAULT_DB_PATH = models.DB_PATH

DB_PATH = os.environ.get("COUNTRYPOOL_DB") or DEFAULT_DB_PATH
if not DB_PATH:
    raise RuntimeError(
        "No se encontro la base de datos. Defina COUNTRYPOOL_DB=/ruta/a/country_pool_pos.db"
    )

# ---------------------------------------------------------------------------
# Sesiones: el login por PIN entrega un token; TODA llamada a /api (salvo login y salud) lo exige, y el usuario sale
# del token (nunca de lo que mande el navegador). Los tokens viven en memoria: reiniciar el servidor cierra las sesiones.
# ---------------------------------------------------------------------------
SESIONES: dict[str, dict] = {}
_SIN_SESION = {"/api/login", "/api/salud"}


def _exigir_sesion(request: HTTPConnection):   # HTTPConnection: sirve para HTTP y para el WebSocket
    ruta = request.url.path
    if not ruta.startswith("/api") or ruta in _SIN_SESION:
        return
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    usuario = SESIONES.get(token)
    if not usuario:
        raise HTTPException(status_code=401, detail="Sesion vencida: vuelva a entrar con su PIN")
    request.state.usuario = usuario
    # v12 del escritorio: el MESERO solo atiende SUS cuentas (las que abrio); ADMIN y CAJERO, todas.
    oid = request.path_params.get("order_id") if hasattr(request, "path_params") else None
    if oid is not None and not opera_todo(usuario):
        conn = sqlite3.connect(DB_PATH)
        try:
            fila = conn.execute("SELECT user_id FROM orders WHERE id = ?", (int(oid),)).fetchone()
        finally:
            conn.close()
        if fila is not None and fila[0] != usuario["id"]:
            raise HTTPException(status_code=403, detail="Esa cuenta es de otro mesero")


def opera_todo(usuario: dict) -> bool:
    """(v4_common.opera_todo) ADMIN y CAJERO atienden TODAS las cuentas y eligen el mesero; el mesero solo las suyas."""
    return usuario is not None and usuario["role"] in ("ADMIN", "CAJERO")


def usuario_de(request: Request) -> dict:
    return request.state.usuario


def solo_admin(request: Request) -> dict:
    """Las pestanas que en el escritorio solo ve el ADMIN (Cierre del Dia, Cuentas por Pagar, Productos, Usuarios,
    Nomina, Reportes...)."""
    u = request.state.usuario
    if u["role"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Solo un administrador puede hacer esto")
    return u


def admin_o_cajero(request: Request) -> dict:
    """Inventario (operativo) y ver Propinas: ADMIN y CAJERO, como en el escritorio."""
    u = request.state.usuario
    if u["role"] not in ("ADMIN", "CAJERO"):
        raise HTTPException(status_code=403, detail="No tiene permiso para esto")
    return u


app = FastAPI(title="CountryPoolPOS Web API", dependencies=[Depends(_exigir_sesion)])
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


# estilos y scripts de la pantalla (web/*.css, web/*.js)
if _WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")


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
    if ws.query_params.get("token", "") not in SESIONES:   # solo dispositivos con sesion reciben los cambios en vivo
        await ws.close(code=4401)
        return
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
    usuario = {"id": row["id"], "nombre": row["nombre"], "role": row["role"]}
    token = secrets.token_urlsafe(32)
    SESIONES[token] = usuario
    return {**usuario, "token": token}


@app.post("/api/logout")
def logout(request: Request):
    auth = request.headers.get("authorization", "")
    SESIONES.pop(auth[7:].strip(), None)
    return {"ok": True}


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
async def abrir_dia(req: AbrirDiaRequest, u: dict = Depends(usuario_de)):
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
def resumen_dia(day_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        day = conn.execute("SELECT * FROM days WHERE id = ?", (day_id,)).fetchone()
        if not day:
            raise HTTPException(status_code=404, detail="Dia no encontrado")
        r = _json(models.cierre_del_dia(conn, day))   # con las envolturas del escritorio (v13: servicio 10% y comision aparte)
        return {**r, "id": day_id, "cerrado": bool(r["cerrado"]),
                "diferencia_por_declarar": _diferencia_caja(conn, day),
                "pendientes": _pendientes_cierre(conn, day_id, day["the_date"])}


def _json(x):
    """sqlite3.Row / tuplas / fechas dentro de los resultados de `models` -> algo que FastAPI pueda devolver."""
    if isinstance(x, sqlite3.Row):
        return {k: _json(x[k]) for k in x.keys()}
    if isinstance(x, dict):
        return {str(k): _json(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_json(v) for v in x]
    if isinstance(x, (str, int, float, bool)) or x is None:
        return x
    return str(x)


class CerrarDiaRequest(BaseModel):
    usuario: str = ""
    confirmar_pendientes: bool = False   # seguir aunque haya cuentas abiertas o billares corriendo
    declarar_diferencia: bool = False    # registrar el sobrante/faltante como gasto "Diferencia de Caja"
    forzar: bool = False                 # cerrar sin declararlo (queda solo como dato informativo)


@app.post("/api/dia/{day_id}/cerrar")
async def cerrar_dia(day_id: int, req: CerrarDiaRequest, u: dict = Depends(solo_admin)):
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
                    dif["monto"], day["the_date"], creado_por=u["nombre"],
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
        "es_credito": bool(order_row["es_credito"]),
        "responsable_credito": order_row["responsable_credito"] or "",
        "items": [dict(r) for r in items],
        "total": round(total, 2),
    }


@app.get("/api/mesas")
def listar_mesas_abiertas(u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        dia = _dia_abierto(conn)
        if not dia:
            return {"dia_abierto": False, "mesas": []}
        _sincronizar_cargos_billar(conn)
        rows = conn.execute(
            "SELECT * FROM orders WHERE day_id = ? AND status = 'ABIERTA' ORDER BY mesa",
            (dia["id"],),
        ).fetchall()
        if not opera_todo(u):
            rows = [r for r in rows if r["user_id"] == u["id"]]
        mesas = [_serializar_orden(conn, r) for r in rows]
    return {"dia_abierto": True, "mesas": mesas}


class AbrirMesaRequest(BaseModel):
    mesa: str
    cliente: str = ""
    mesero: str = ""
    user_id: Optional[int] = None   # ignorado: el usuario sale de la sesion
    es_credito: bool = False          # cuenta a credito (no hace falta cobrarla hoy; va a Cuentas por Cobrar)
    responsable_credito: str = ""     # trabajador o familiar responsable (obligatorio si es a credito)


@app.post("/api/mesas")
async def abrir_mesa(req: AbrirMesaRequest, u: dict = Depends(usuario_de)):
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
        mesero = req.mesero.strip() if opera_todo(u) else u["nombre"]   # el mesero no elige: queda el mismo
        if req.es_credito and not req.responsable_credito.strip():
            raise HTTPException(status_code=400, detail="Cuenta a credito: indica el nombre del trabajador o familiar responsable")
        order_id = models.create_open_order(
            conn, dia["id"], u["id"], req.cliente.strip(), req.mesa.strip(), mesero, [], dia["the_date"],
            es_credito=req.es_credito, responsable_credito=req.responsable_credito.strip())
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
    admin_pin: str = ""   # solo si la cuenta es a credito y con esto pasa el cupo semanal del responsable


def _verificar_cupo(conn, order_id: Optional[int], responsable: str, total: float, admin_pin: str) -> tuple[Optional[dict], str]:
    """Igual que v12_cupo.autorizar_guardado: si la cuenta a credito pasa el cupo semanal del responsable y la cuenta
    CRECE, hace falta el PIN de un administrador. Devuelve (evaluacion, autorizado_por) o HTTP 403 con el detalle."""
    ev = cupo_datos.evaluar(conn, responsable, total, None, order_id)
    if ev is None or not ev["excede"] or not ev["aumenta"]:
        return ev, ""
    admin = conn.execute("SELECT nombre FROM users WHERE pin = ? AND role = 'ADMIN' AND active = 1",
                         ((admin_pin or "").strip(),)).fetchone() if (admin_pin or "").strip() else None
    if not admin:
        raise HTTPException(status_code=403, detail={
            "codigo": "CUPO", "mensaje": f"Esta cuenta pasa el cupo semanal de {ev['nombre']}: hace falta el PIN de un administrador",
            "nombre": ev["nombre"], "cupo": ev["cupo"], "consumido": round(ev["consumido"], 2),
            "disponible": round(max(0.0, ev["disponible"]), 2), "esta_cuenta": round(ev["esta_cuenta"], 2)})
    return ev, admin["nombre"]


class EditarMesaRequest(BaseModel):
    cliente: str = ""
    mesero: Optional[str] = None   # solo ADMIN/CAJERO pueden cambiarlo


@app.put("/api/mesas/{order_id}")
async def editar_mesa(order_id: int, req: EditarMesaRequest, u: dict = Depends(usuario_de)):
    """Cambia el cliente (y el mesero, si quien lo pide opera todo) de una cuenta abierta, sin tocar los productos."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        mesero = orden["mesero"] or ""
        if req.mesero is not None and opera_todo(u):
            mesero = req.mesero.strip()
        items = _items_actuales(conn, order_id)
        try:
            models.update_open_order(conn, order_id, req.cliente.strip(), orden["mesa"] or "", mesero,
                                     [(pid, c, p) for _r, pid, c, p in items], es_credito=bool(orden["es_credito"]),
                                     responsable_credito=orden["responsable_credito"] or "")
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        resultado = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", resultado)
    return resultado


@app.post("/api/mesas/{order_id}/items")
async def agregar_item(order_id: int, req: AgregarItemRequest, u: dict = Depends(usuario_de)):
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
        ev, autorizado_cupo = (None, "")
        if orden["es_credito"]:
            ev, autorizado_cupo = _verificar_cupo(conn, order_id, orden["responsable_credito"] or "",
                                                  sum(c * pr for _r, _p, c, pr in items), req.admin_pin)
        _guardar_items(conn, orden, items)
        if autorizado_cupo:
            cupo_datos.anotar_exceso(conn, ev, order_id, autorizado_cupo)
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


# ---------------------------------------------------------------------------
# Operaciones delicadas: igual que la edicion RELEASE del escritorio (v12_control),
# piden MOTIVO y, si quien lo pide no es administrador, el PIN de un administrador;
# y quedan anotadas en `auditoria_operaciones` (la misma tabla de la pestana Auditoria).
# ---------------------------------------------------------------------------
class OperacionControlada(BaseModel):
    user_id: Optional[int] = None   # ignorado: el usuario sale de la sesion
    motivo: str
    admin_pin: str = ""


def _autorizar(conn, u: dict, req: "OperacionControlada") -> tuple[sqlite3.Row, str]:
    """(usuario_solicitante, nombre_de_quien_autoriza) o HTTP 403."""
    if not (req.motivo or "").strip():
        raise HTTPException(status_code=400, detail="Falta el motivo")
    usuario = conn.execute("SELECT id, nombre, role FROM users WHERE id = ? AND active = 1", (u["id"],)).fetchone()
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
async def quitar_item(order_id: int, item_id: int, req: OperacionControlada, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        items = _items_actuales(conn, order_id)
        renglon = next((it for it in items if it[0] == item_id), None)
        if not renglon:
            raise HTTPException(status_code=404, detail="Ese renglon no existe en esta cuenta")
        usuario, autorizado_por = _autorizar(conn, u, req)
        nuevos = [it for it in items if it[0] != item_id]
        quitados = control_ops.productos_quitados(conn, order_id, [(pid, c, p) for _r, pid, c, p in nuevos])
        _guardar_items(conn, orden, nuevos)
        control_ops.registrar(conn, control_ops.QUITAR_PRODUCTOS, usuario, autorizado_por, req.motivo, order_id,
                              control_ops.texto_quitados(quitados))
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


@app.post("/api/mesas/{order_id}/cancelar")
async def cancelar_cuenta(order_id: int, req: OperacionControlada, u: dict = Depends(usuario_de)):
    """Cancela la cuenta (no cuenta como venta y se repone el stock), igual que el escritorio."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        usuario, autorizado_por = _autorizar(conn, u, req)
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
    # Cuentas a credito: lo pendiente se paga al cambio de HOY (models_ext: "las PENDIENTES se convierten con la tasa de
    # HOY"); el pago en Bs guarda esa tasa propia (v12_tasa). Para las demas, la tasa del dia de la cuenta.
    tasa_cobro = models_ext.tasas_vigentes(conn)[0] if orden_row["es_credito"] else tasa
    tasa_cobro = tasa_cobro or tasa
    # models.total_pagado_usd ya viene con las envolturas del escritorio (v12_tasa + v13_cobro): los pagos en Bs se
    # convierten con la tasa de cada pago (o la del dia) y se descuenta la comision de tarjeta.
    pagado = float(models.total_pagado_usd(conn, order_id, tasa))
    falta = round(max(0.0, total_con_servicio - pagado), 2)
    pagos = []
    for p in models.list_payments(conn, order_id):
        moneda = models.PAYMENT_CURRENCY.get(p["method"], "USD")
        pagos.append({"id": p["id"], "method": p["method"], "etiqueta": models.PAYMENT_LABELS.get(p["method"], p["method"]),
                      "moneda": moneda, "amount": float(p["amount"]), "created_at": p["created_at"],
                      "comision_bs": v13_cobro.comision_de_pago(conn, p["id"])})
    # monto sugerido por metodo (la "calculadora" del cobro del escritorio): $ exacto, Bs redondeado hacia arriba al
    # centimo, y con tarjeta se suma la comision SOLO sobre la parte de consumo (no sobre el servicio).
    saldo = cobro_datos.calcular_saldo(conn, order_id)
    consumo = min(falta, max(saldo["falta_usd"], 0.0))
    servicio_falta = max(falta - consumo, 0.0)
    sugeridos = {}
    for m in _METODOS_WEB:
        if m == v13_cobro.METODO:
            sugeridos[m] = v13_cobro.monto_tarjeta_bs(consumo, servicio_falta, tasa_cobro, v13_cobro.PCT_COMISION)
        else:
            sugeridos[m] = cobro_datos.monto_para_pagar_resto(falta, m, tasa_cobro)
    return {
        "order_id": order_id, "mesero": mesero, "pct_servicio": pct, "tasa": tasa, "sugeridos": sugeridos,
        "total_usd": round(total_usd, 2), "servicio_usd": servicio_usd,
        "total_con_servicio": total_con_servicio, "pagado_usd": round(pagado, 2),
        "falta_usd": falta, "falta_bs": round(falta * tasa_cobro, 2), "tasa_cobro": tasa_cobro,
        "es_credito": bool(orden_row["es_credito"]), "responsable_credito": orden_row["responsable_credito"] or "",
        "sobra_usd": round(max(0.0, pagado - total_con_servicio), 2),
        "pagos": pagos,
    }


# Los mismos metodos del escritorio RELEASE (la tarjeta de credito la da de alta v13_cobro.activar()).
_METODOS_WEB = ("PAGO_MOVIL_BS", "PUNTO_VENTA_BS", "EFECTIVO_BS", "EFECTIVO_USD", "USDT_ZELLE_USD", "TARJETA_CREDITO_BS")


@app.get("/api/metodos-pago")
def metodos_pago():
    import v9_referencias
    return [{"code": m, "etiqueta": models.PAYMENT_LABELS[m], "moneda": models.PAYMENT_CURRENCY[m],
             "lleva_referencia": m in v9_referencias.METODOS_CON_REFERENCIA,
             "comision_pct": v13_cobro.PCT_COMISION if m == v13_cobro.METODO else 0.0}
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
async def fijar_servicio(order_id: int, req: ServicioRequest, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        v13_cobro.fijar_pct(conn, order_id, req.pct, u["nombre"])
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


class PagoRequest(BaseModel):
    method: str
    amount: float                    # en la moneda del metodo (Bs para *_BS, $ para *_USD)
    referencia: str = ""             # pago movil / punto / Zelle / tarjeta (v9_referencias)
    tasa_propia: Optional[float] = None   # v12: tasa con que se toma ESTE pago en Bs (cuentas por cobrar)
    usuario: str = ""


@app.post("/api/mesas/{order_id}/pagos")
async def registrar_pago(order_id: int, req: PagoRequest, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        if req.amount <= 0:
            raise HTTPException(status_code=400, detail="El monto del pago debe ser mayor que cero")
        if req.method not in _METODOS_WEB:
            raise HTTPException(status_code=400, detail=f"Metodo de pago no valido: {req.method}")
        tasa_propia = req.tasa_propia
        if tasa_propia is None and orden["es_credito"] and models.PAYMENT_CURRENCY.get(req.method) == "BS":
            tasa_propia = models_ext.tasas_vigentes(conn)[0] or None   # cuenta por cobrar: al cambio de hoy
        try:   # la misma funcion del escritorio: comision de tarjeta, tasa propia y referencia incluidas
            cobro_datos.registrar_pago(conn, order_id, req.method, round(req.amount, 2), req.referencia.strip(),
                                       tasa_propia, u["nombre"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


class CerrarCuentaRequest(BaseModel):
    usuario: str = ""
    sobrante_motivo: str = ""   # si el cliente pago de mas: PROPINA / REDONDEO / VUELTO / OTRO
    sobrante_mesero: str = ""   # quien recibe la propina (si no, el mesero de la cuenta)


_MOTIVOS_SOBRANTE = (v4_propinas.PROPINA, v4_propinas.REDONDEO, v4_propinas.VUELTO, v4_propinas.OTRO)


@app.post("/api/mesas/{order_id}/cerrar")
async def cerrar_cuenta(order_id: int, req: CerrarCuentaRequest, u: dict = Depends(usuario_de)):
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
                tasa, detalle["mesero"], usuario=u["nombre"],
                nota=f"Servicio {detalle['pct_servicio']:g}% al cobrar",
            )
        if sobra > TOLERANCIA:
            v4_propinas.registrar(
                conn, order_id, motivo_sobra, sobra, v4_propinas.USD, tasa,
                (req.sobrante_mesero or detalle["mesero"] or "").strip(), usuario=u["nombre"], maximo_usd=sobra,
            )
        conn.commit()
        resultado = {**detalle, "cerrada": True}
    await manager.broadcast("mesa_cerrada", resultado)
    return resultado


@app.post("/api/mesas/{order_id}/pagos/{payment_id}/anular")
async def anular_pago(order_id: int, payment_id: int, req: OperacionControlada, u: dict = Depends(usuario_de)):
    """Quita un pago de una cuenta ABIERTA (v12_control ANULAR_PAGO): motivo + PIN de admin + auditoria."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        fila = conn.execute("SELECT method, amount FROM payments WHERE id = ? AND order_id = ?", (payment_id, order_id)).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Ese pago no existe en esta cuenta")
        usuario, autorizado_por = _autorizar(conn, u, req)
        texto = f"{models.PAYMENT_LABELS.get(fila['method'], fila['method'])} {fila['amount']:,.2f}"
        try:
            models.remove_payment(conn, payment_id)
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        control_ops.registrar(conn, control_ops.ANULAR_PAGO, usuario, autorizado_por, req.motivo, order_id, f"Pago anulado: {texto}")
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


@app.get("/api/cuentas/{order_id}/reabrir")
def vista_previa_reabrir(order_id: int):
    with get_conn() as conn:
        try:
            info = models_ext.vista_previa_reapertura(conn, order_id)
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
    return {**info, "pagos": [{**p, "etiqueta": models.PAYMENT_LABELS.get(p["method"], p["method"])} for p in info["pagos"]]}


@app.post("/api/cuentas/{order_id}/reabrir")
async def reabrir_cuenta(order_id: int, req: OperacionControlada, u: dict = Depends(usuario_de)):
    """Vuelve a ABIERTA una cuenta PAGADA (models_ext.reabrir_cuenta_pagada, la misma del escritorio): los pagos se
    anulan (quedan en el historial), las propinas de la cuenta se anulan, y si el dia ya estaba cerrado se reabre."""
    with get_conn() as conn:
        usuario, autorizado_por = _autorizar(conn, u, req)
        detalle = control_ops.detalle_cuenta(conn, order_id)
        try:
            res = models_ext.reabrir_cuenta_pagada(conn, order_id, usuario["nombre"], req.motivo)
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        control_ops.registrar(conn, control_ops.REABRIR, usuario, autorizado_por, req.motivo, order_id, detalle)
        v4_propinas.anular_por_cuenta(conn, order_id, usuario["nombre"])
        resultado = {"order_id": order_id, "pagos_anulados": len(res["pagos"]), "dia_fecha": res["dia_fecha"],
                     "dia_reabierto": res["dia_reabierto"], "dia_cerrado": res["dia_cerrado"]}
    await manager.broadcast("mesa_abierta", resultado)
    return resultado


@app.get("/api/cuentas")
def listar_cuentas(fecha: Optional[str] = None, estado: Optional[str] = None, u: dict = Depends(usuario_de)):
    """Cuentas de un dia (por defecto el de hoy), con su estado: para buscar una cuenta pagada y reabrirla, etc."""
    with get_conn() as conn:
        fecha = fecha or models.fecha_negocio(conn)
        sql = ("SELECT o.* FROM orders o JOIN days d ON d.id = o.day_id WHERE d.the_date = ?")
        args = [fecha]
        if estado:
            sql += " AND o.status = ?"
            args.append(estado.upper())
        if not opera_todo(u):
            sql += " AND o.user_id = ?"
            args.append(u["id"])
        filas = conn.execute(sql + " ORDER BY o.id DESC", args).fetchall()
        return {"fecha": fecha, "cuentas": [{
            "id": r["id"], "mesa": r["mesa"], "cliente": r["cliente"], "mesero": r["mesero"], "status": r["status"],
            "es_credito": bool(r["es_credito"]), "created_at": r["created_at"], "closed_at": r["closed_at"],
            "total": round(float(models.order_total_usd(conn, r["id"])), 2)} for r in filas]}


class CreditoRequest(BaseModel):
    es_credito: bool
    responsable_credito: str = ""
    admin_pin: str = ""


@app.post("/api/mesas/{order_id}/credito")
async def marcar_credito(order_id: int, req: CreditoRequest, u: dict = Depends(usuario_de)):
    """Pasa una cuenta abierta a credito (o la devuelve a normal), con el control de cupo semanal del escritorio."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        resp = req.responsable_credito.strip()
        if req.es_credito and not resp:
            raise HTTPException(status_code=400, detail="Cuenta a credito: indica el nombre del trabajador o familiar responsable")
        items = _items_actuales(conn, order_id)
        ev, autorizado = (None, "")
        if req.es_credito:
            ev, autorizado = _verificar_cupo(conn, order_id, resp, sum(c * p for _r, _pid, c, p in items), req.admin_pin)
        try:
            models.update_open_order(conn, order_id, orden["cliente"] or "", orden["mesa"] or "", orden["mesero"] or "",
                                     [(pid, c, p) for _r, pid, c, p in items], es_credito=req.es_credito,
                                     responsable_credito=resp if req.es_credito else "")
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        if autorizado:
            cupo_datos.anotar_exceso(conn, ev, order_id, autorizado)
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


@app.get("/api/cuentas-por-cobrar")
def cuentas_por_cobrar(incluir_pagadas: bool = False):
    """Cuentas a credito agrupadas por cliente (models_ext.resumen_cuentas_por_cobrar_por_cliente, como el escritorio):
    lo pendiente se valora a la tasa de HOY."""
    with get_conn() as conn:
        return models_ext.resumen_cuentas_por_cobrar_por_cliente(conn, incluir_pagadas)


@app.get("/api/cupos")
def cupos_credito():
    """Cupo semanal de credito por persona y lo consumido esta semana."""
    with get_conn() as conn:
        return [cupo_datos.consumo(conn, c) for c in cupo_datos.cupos(conn)]


@app.get("/api/responsables-credito")
def responsables_credito():
    with get_conn() as conn:
        return models.list_responsables_credito(conn)


# ---------------------------------------------------------------------------
# Mover, unir y dividir cuentas (mismas funciones del escritorio)
# ---------------------------------------------------------------------------
_BILLAR_LIBRE = ("Disponible", "COBRADO")


class MoverRequest(BaseModel):
    destino: str
    usuario: str = ""


@app.post("/api/mesas/{order_id}/mover")
async def mover_cuenta(order_id: int, req: MoverRequest, u: dict = Depends(usuario_de)):
    """Traslada la cuenta a otra mesa LIBRE, con las reglas del Control de Mesas del escritorio:
    - billar con cronometro -> otro billar libre: se mueven la cuenta Y el cronometro (sigue corriendo);
    - billar con cronometro -> mesa normal: el cronometro se DETIENE y el tiempo jugado queda cobrado en la cuenta;
    - cualquier otro caso: solo se mueve la cuenta."""
    destino = req.destino.strip()
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        origen = (orden["mesa"] or "").strip()
        if not destino or destino == origen:
            raise HTTPException(status_code=400, detail="Elige una mesa destino distinta")
        ocupada = conn.execute("SELECT id FROM orders WHERE day_id = ? AND TRIM(mesa) = ? AND status = 'ABIERTA'",
                               (orden["day_id"], destino)).fetchone()
        if ocupada:
            raise HTTPException(status_code=409, detail=f"'{destino}' no esta libre")
        billares = models.MESAS_CON_CRONOMETRO
        if destino in billares and _cargar_estado_billar(conn, destino).get("estado") not in _BILLAR_LIBRE:
            raise HTTPException(status_code=409, detail=f"El cronometro de '{destino}' esta en uso")
        activo = origen in billares and _cargar_estado_billar(conn, origen).get("estado") in _ESTADOS_ACTIVOS
        pids = _ensure_billar_products(conn)
        cliente = orden["cliente"] or ""
        aviso = f"La cuenta paso a {destino}."
        try:
            if activo and destino in billares:
                models.mover_cuenta_a_mesa(conn, order_id, destino)
                pid_o, pid_d = pids.get(origen), pids.get(destino)
                if pid_o and pid_d and pid_o != pid_d:   # el cargo de tiempo es un renglon propio de cada billar
                    items = [(pid_d if pid == pid_o else pid, c, p) for _r, pid, c, p in _items_actuales(conn, order_id)]
                    models.update_open_order(conn, order_id, cliente, destino, orden["mesero"] or "", items)
                _guardar_estado_billar(conn, destino, _cargar_estado_billar(conn, origen))
                _guardar_estado_billar(conn, origen, _estado_billar_libre())
                movimientos_datos.registrar(conn, "TRASLADO+CRONOMETRO", order_id, cliente, origen, destino, usuario=u["nombre"])
                aviso = f"La cuenta y el cronometro pasaron a {destino}."
            elif activo:
                estado = _cargar_estado_billar(conn, origen)
                monto, horas = _calcular_monto_actual(conn, estado)
                if pids.get(origen):
                    models.actualizar_cargo_billar(conn, order_id, pids[origen], monto)   # cargo de tiempo definitivo
                models.mover_cuenta_a_mesa(conn, order_id, destino)
                _guardar_estado_billar(conn, origen, _estado_billar_libre())
                movimientos_datos.registrar(conn, "CRONOMETRO_DETENIDO", order_id, cliente, origen, destino, usuario=u["nombre"])
                aviso = (f"La cuenta paso a {destino}. El cronometro de {origen} se detuvo: ${monto:,.2f} de tiempo "
                         f"({horas:.2f} h) quedaron en la cuenta.")
            else:
                models.mover_cuenta_a_mesa(conn, order_id, destino)
                movimientos_datos.registrar(conn, "TRASLADO", order_id, cliente, origen, destino, usuario=u["nombre"])
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        resultado = {**_serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()),
                     "aviso": aviso}
    await manager.broadcast("mesa_actualizada", resultado)
    await manager.broadcast("billar_actualizado", {"mesa": origen})
    return resultado


class UnirRequest(BaseModel):
    order_ids: list[int]


@app.post("/api/mesas/{order_id}/unir")
async def unir_cuentas(order_id: int, req: UnirRequest, u: dict = Depends(usuario_de)):
    """Junta otras cuentas abiertas del mismo dia dentro de esta (models.unir_cuentas): las demas quedan UNIDAS."""
    if not req.order_ids:
        raise HTTPException(status_code=400, detail="Elige al menos una cuenta para unir")
    with get_conn() as conn:
        try:
            models.unir_cuentas(conn, order_id, req.order_ids)
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        resultado = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", resultado)
    return resultado


class Particion(BaseModel):
    mesa: str
    cliente: str = ""
    items: list[tuple[int, float]]   # (id del renglon de la cuenta original, cantidad que pasa a esta cuenta nueva)


class DividirRequest(BaseModel):
    particiones: list[Particion]


@app.post("/api/mesas/{order_id}/dividir")
async def dividir_cuenta(order_id: int, req: DividirRequest, u: dict = Depends(usuario_de)):
    """Reparte renglones de la cuenta en una o mas cuentas nuevas (models.dividir_cuenta): cada quien paga lo suyo.
    Lo que no se reparte se queda en la cuenta original."""
    if not req.particiones:
        raise HTTPException(status_code=400, detail="Agrega al menos una particion")
    payload = []
    for p in req.particiones:
        items = [(iid, float(c)) for iid, c in p.items if float(c) > 0]
        if not p.mesa.strip() or not items:
            raise HTTPException(status_code=400, detail="Cada particion necesita una mesa destino y al menos un producto")
        payload.append({"mesa": p.mesa.strip(), "cliente": p.cliente.strip(), "items": items})
    with get_conn() as conn:
        try:
            nuevas = models.dividir_cuenta(conn, order_id, payload)
        except models.EstadoInvalidoError as e:
            raise HTTPException(status_code=409, detail=str(e))
    await manager.broadcast("mesa_actualizada", {"order_id": order_id, "nuevas": nuevas})
    return {"order_id": order_id, "nuevas": nuevas}


@app.get("/api/movimientos")
def movimientos(desde: Optional[str] = None):
    with get_conn() as conn:
        return movimientos_datos.listar(conn, desde or models.fecha_negocio(conn))


# ---------------------------------------------------------------------------
# Cuentas por Pagar (gastos) -- solo ADMIN, como la pestana del escritorio
# ---------------------------------------------------------------------------
def _gasto_dict(g) -> dict:
    d = dict(g)
    tasa = models_ext.tasa_bs_gasto(g)   # alquiler automatico (USDT): tasa Binance; el resto: la BCV fija del gasto
    d["monto_bs"] = round(float(d["monto_usd"]) * tasa, 2) if tasa > 0 else None
    d["categoria_label"] = models.GASTO_CATEGORIA_LABELS.get(d["categoria"], d["categoria"])
    return d


@app.get("/api/gastos")
def listar_gastos(desde: Optional[str] = None, hasta: Optional[str] = None, preset: str = "mes", u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if not (desde and hasta):
            desde, hasta = gastos_datos.rango_preset(preset, models.fecha_negocio(conn))
        gastos = models.list_gastos(conn, desde, hasta)
        return {"desde": desde, "hasta": hasta,
                "categorias": [{"code": c, "etiqueta": l} for c, l in models.GASTO_CATEGORIAS],
                "resumen": gastos_datos.resumir(gastos, models.GASTO_CATEGORIAS),
                "gastos": [_gasto_dict(g) for g in gastos]}


class GastoRequest(BaseModel):
    categoria: str
    descripcion: str = ""
    monto: float
    moneda: str = "BS"     # el escritorio carga el gasto en Bs (asi viene la factura) y calcula el $ con la BCV de esa fecha
    fecha: str


@app.post("/api/gastos")
def crear_gasto(req: GastoRequest, u: dict = Depends(solo_admin)):
    if req.monto <= 0:
        raise HTTPException(status_code=400, detail="El monto debe ser mayor a cero")
    if req.categoria not in models.GASTO_CATEGORIA_LABELS:
        raise HTTPException(status_code=400, detail="Categoria no valida")
    with get_conn() as conn:
        tasa = models.obtener_tasa_bcv_para_fecha(conn, req.fecha)
        if not tasa:
            raise HTTPException(status_code=409, detail="Todavia no hay tasa BCV para esa fecha: abra el dia con su tasa y vuelva a intentar")
        monto_usd = req.monto / tasa if req.moneda.upper() == "BS" else req.monto
        gid = models.crear_gasto(conn, req.categoria, req.descripcion.strip(), monto_usd, req.fecha,
                                 creado_por=u["nombre"], tasa_bcv=tasa)
        return _gasto_dict(conn.execute("SELECT * FROM payables WHERE id = ?", (gid,)).fetchone())


@app.put("/api/gastos/{gasto_id}")
def editar_gasto(gasto_id: int, req: GastoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        g = conn.execute("SELECT * FROM payables WHERE id = ?", (gasto_id,)).fetchone()
        if not g:
            raise HTTPException(status_code=404, detail="Gasto no encontrado")
        if req.moneda.upper() == "BS":   # igual que el escritorio: si cambia la fecha, se recalcula con la BCV de la fecha nueva
            tasa = models.obtener_tasa_bcv_para_fecha(conn, req.fecha) if req.fecha != g["fecha"] else g["tasa_bcv"]
            if not tasa:
                raise HTTPException(status_code=409, detail="La fecha nueva no tiene tasa BCV disponible")
            r = models.editar_gasto(conn, gasto_id, req.categoria, req.descripcion.strip(), req.monto / tasa, req.fecha,
                                    editado_por=u["nombre"], tasa_bcv=tasa)
        else:
            r = models.editar_gasto(conn, gasto_id, req.categoria, req.descripcion.strip(), req.monto, req.fecha,
                                    editado_por=u["nombre"])
        if not r["ok"]:
            raise HTTPException(status_code=409, detail=r["motivo"])
        return _gasto_dict(conn.execute("SELECT * FROM payables WHERE id = ?", (gasto_id,)).fetchone())


class PagarGastoRequest(BaseModel):
    metodo: str


@app.post("/api/gastos/{gasto_id}/pagar")
def pagar_gasto(gasto_id: int, req: PagarGastoRequest, u: dict = Depends(solo_admin)):
    if req.metodo not in models.PAYMENT_LABELS or req.metodo == v13_cobro.METODO:   # un gasto no se paga con la tarjeta del cliente
        raise HTTPException(status_code=400, detail="Metodo de pago no valido para un gasto")
    with get_conn() as conn:
        r = models.marcar_gasto_pagado(conn, gasto_id, req.metodo, pagado_por=u["nombre"])
        if not r["ok"]:
            raise HTTPException(status_code=409, detail=r["motivo"])
        return _gasto_dict(conn.execute("SELECT * FROM payables WHERE id = ?", (gasto_id,)).fetchone())


# ---------------------------------------------------------------------------
# Productos, precios, recetas y usuarios -- solo ADMIN (pestanas Productos y Usuarios del escritorio)
# ---------------------------------------------------------------------------
@app.get("/api/admin/productos")
def admin_productos(incluir_inactivos: bool = False, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        prods = models.list_products(conn, only_active=not incluir_inactivos, as_of=models.fecha_negocio(conn))
        for p in prods:
            p["componentes"] = [dict(c) for c in models.get_product_components(conn, p["id"])]
        return {"categorias": models.list_categories(conn), "productos": prods}


class ProductoRequest(BaseModel):
    category: str
    name: str
    price: float
    multiplier: int = 1
    stock_inicial: float = 0
    parent_product_id: Optional[int] = None
    precio_desde: Optional[str] = None   # al editar: desde que fecha aplica el precio nuevo (AAAA-MM-DD)


@app.post("/api/admin/productos")
async def crear_producto(req: ProductoRequest, u: dict = Depends(solo_admin)):
    if not req.category.strip() or not req.name.strip():
        raise HTTPException(status_code=400, detail="Ingresa categoria y nombre del producto")
    with get_conn() as conn:
        pid = models.add_product(conn, req.category.strip(), req.name.strip(), req.price, req.multiplier or 1,
                                 req.stock_inicial, parent_product_id=req.parent_product_id)
    await manager.broadcast("productos_cambiaron", {"id": pid})
    return {"id": pid}


@app.put("/api/admin/productos/{pid}")
async def editar_producto(pid: int, req: ProductoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if not models.get_product(conn, pid):
            raise HTTPException(status_code=404, detail="Producto no encontrado")
        models.update_product(conn, pid, req.category.strip(), req.name.strip(), req.multiplier or 1,
                              parent_product_id=req.parent_product_id)
        actual = models.get_current_price(conn, pid, models.fecha_negocio(conn))
        if abs(actual - req.price) > 1e-9:   # el precio nuevo queda con fecha de vigencia (historial de precios)
            desde = (req.precio_desde or models.fecha_negocio(conn)).strip()
            try:
                datetime.strptime(desde, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(status_code=400, detail="Fecha de vigencia invalida (AAAA-MM-DD)")
            models.set_price(conn, pid, req.price, desde)
    await manager.broadcast("productos_cambiaron", {"id": pid})
    return {"id": pid}


@app.delete("/api/admin/productos/{pid}")
async def eliminar_producto(pid: int, u: dict = Depends(solo_admin)):
    """Soft-delete (active=0), como el escritorio: las cuentas historicas que lo incluyen no se afectan."""
    with get_conn() as conn:
        models.delete_product(conn, pid)
    await manager.broadcast("productos_cambiaron", {"id": pid})
    return {"ok": True}


@app.get("/api/admin/productos/{pid}/precios")
def historial_precios(pid: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return [dict(r) for r in models.price_history(conn, pid)]


class RecetaRequest(BaseModel):
    componentes: list[tuple[int, float]]   # (product_id del insumo, cantidad por unidad vendida)


@app.put("/api/admin/productos/{pid}/receta")
async def guardar_receta(pid: int, req: RecetaRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        models.set_product_components(conn, pid, [(c, float(q)) for c, q in req.componentes if float(q) > 0])
    await manager.broadcast("productos_cambiaron", {"id": pid})
    return {"ok": True}


@app.get("/api/admin/usuarios")
def admin_usuarios(u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return [dict(r) for r in models.list_users(conn)]


class UsuarioRequest(BaseModel):
    nombre: str
    pin: str
    role: str = "MESERO"
    active: bool = True


def _validar_usuario(req: UsuarioRequest):
    if not req.nombre.strip() or not req.pin.strip():
        raise HTTPException(status_code=400, detail="Ingresa nombre y PIN")
    if req.role not in ("MESERO", "CAJERO", "ADMIN"):
        raise HTTPException(status_code=400, detail="Rol no valido")


@app.post("/api/admin/usuarios")
def crear_usuario(req: UsuarioRequest, u: dict = Depends(solo_admin)):
    _validar_usuario(req)
    with get_conn() as conn:
        try:
            return {"id": models.add_user(conn, req.nombre.strip(), req.pin.strip(), req.role)}
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Ya existe un usuario con ese PIN")


@app.put("/api/admin/usuarios/{uid}")
def editar_usuario(uid: int, req: UsuarioRequest, u: dict = Depends(solo_admin)):
    _validar_usuario(req)
    with get_conn() as conn:
        try:
            models.update_user(conn, uid, req.nombre.strip(), req.pin.strip(), req.role, req.active)
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Ya existe otro usuario con ese PIN")
    for token, sesion in list(SESIONES.items()):   # si se cambia o desactiva un usuario, sus sesiones abiertas se cierran
        if sesion["id"] == uid:
            SESIONES.pop(token, None)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Inventario (Barra / Almacen) -- ADMIN completo, CAJERO operativo, igual que el escritorio:
# compras y despachos libres; ajustes, conteo fisico y deshacer piden el PIN de un administrador
# (siempre para el cajero; para el admin, segun la casilla "Pedir PIN" del escritorio: setting inv_pedir_pin).
# ---------------------------------------------------------------------------
_SETTING_PIN_INV = "inv_pedir_pin"


def _quien_inventario(conn, u: dict, admin_pin: str) -> str:
    pide = u["role"] != "ADMIN" or (_get_setting(conn, _SETTING_PIN_INV, "1") or "1") == "1"
    if not pide:
        return u["nombre"]
    admin = inv.autorizar(conn, admin_pin)
    if admin is None:
        raise HTTPException(status_code=403, detail={"codigo": "PIN_ADMIN", "mensaje": "Hace falta el PIN de un administrador"})
    return admin["nombre"]


@app.get("/api/inventario")
def inventario(u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        filas = inv.snapshot(conn)
        return {"filas": filas, "resumen": inv.resumen(filas),
                "motivos_barra": inv.MOTIVOS_BARRA, "motivos_almacen": inv.MOTIVOS_ALMACEN,
                "pide_pin": u["role"] != "ADMIN" or (_get_setting(conn, _SETTING_PIN_INV, "1") or "1") == "1"}


class LoteRequest(BaseModel):
    items: list[tuple[int, float]]   # (product_id, cantidad)
    nota: str = ""


def _lote(accion: str, req: LoteRequest, u: dict):
    items = [(pid, float(c)) for pid, c in req.items if float(c) > 0]
    if not items:
        raise HTTPException(status_code=400, detail="No hay productos con cantidad")
    with get_conn() as conn:
        problemas = inv.validar_lote(conn, items, accion)
        if problemas:
            raise HTTPException(status_code=409, detail="; ".join(problemas))
        try:
            fn = inv.despachar_lote if accion == "despacho" else inv.compra_lote
            return fn(conn, items, u["nombre"], req.nota.strip())
        except inv.InventarioError as e:
            raise HTTPException(status_code=409, detail=str(e))


@app.post("/api/inventario/despacho")
async def inventario_despacho(req: LoteRequest, u: dict = Depends(admin_o_cajero)):
    """Pasa mercancia del Almacen a la Barra (lote)."""
    r = _lote("despacho", req, u)
    await manager.broadcast("inventario_cambio", {})
    return r


@app.post("/api/inventario/compra")
async def inventario_compra(req: LoteRequest, u: dict = Depends(admin_o_cajero)):
    """Entrada por compra (lote): al Almacen, o directo a Barra para COCINA (v17h)."""
    r = _lote("compra", req, u)
    await manager.broadcast("inventario_cambio", {})
    return r


class AjusteRequest(BaseModel):
    product_id: int
    ubicacion: str                 # BARRA | ALMACEN
    cantidad: float
    motivo: str
    entra: bool = False            # solo para AJUSTE MANUAL: True = suma, False = resta
    nota: str = ""
    admin_pin: str = ""


@app.post("/api/inventario/ajuste")
async def inventario_ajuste(req: AjusteRequest, u: dict = Depends(admin_o_cajero)):
    if req.cantidad <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor que cero")
    motivos = inv.MOTIVOS_BARRA if req.ubicacion == inv.BARRA else inv.MOTIVOS_ALMACEN
    if req.ubicacion not in (inv.BARRA, inv.ALMACEN) or req.motivo not in motivos:
        raise HTTPException(status_code=400, detail="Ubicacion o motivo no valido")
    if req.motivo in inv.MOTIVOS_CON_NOTA and not req.nota.strip():
        raise HTTPException(status_code=400, detail=f"Para {req.motivo} escribe una nota explicando que paso")
    with get_conn() as conn:
        quien = _quien_inventario(conn, u, req.admin_pin)
        delta = req.cantidad if (req.motivo == "AJUSTE MANUAL" and req.entra) else -req.cantidad
        try:
            mid = inv.ajustar(conn, req.product_id, req.ubicacion, delta, req.motivo, quien, req.nota.strip())
        except inv.InventarioError as e:
            raise HTTPException(status_code=409, detail=str(e))
    await manager.broadcast("inventario_cambio", {})
    return {"movimiento_id": mid, "autorizado_por": quien}


class MinimosRequest(BaseModel):
    min_barra: float
    min_almacen: float


@app.put("/api/inventario/{pid}/minimos")
def inventario_minimos(pid: int, req: MinimosRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        inv.set_minimos(conn, pid, req.min_barra, req.min_almacen)
    return {"ok": True}


class ConteoRequest(BaseModel):
    conteos: list[tuple[int, Optional[float], Optional[float]]]   # (product_id, contado en barra | null, contado en almacen | null)
    admin_pin: str = ""


@app.post("/api/inventario/conteo")
async def inventario_conteo(req: ConteoRequest, u: dict = Depends(admin_o_cajero)):
    """Conteo fisico: ajusta el stock del sistema a lo contado (models.aplicar_conteo_fisico) y deja la auditoria
    esperado / contado / ventas (v17h) y la autoria en los movimientos."""
    conteos = [(pid, b, a) for pid, b, a in req.conteos if b is not None or a is not None]
    if not conteos:
        raise HTTPException(status_code=400, detail="No escribiste ningun conteo")
    if any((b is not None and b < 0) or (a is not None and a < 0) for _p, b, a in conteos):
        raise HTTPException(status_code=400, detail="El conteo no puede ser negativo")
    with get_conn() as conn:
        quien = _quien_inventario(conn, u, req.admin_pin)
        desde = inv.ultimo_movimiento_id(conn)
        resumen = models.aplicar_conteo_fisico(conn, conteos)
        informe = None
        try:
            informe = auditoria_conteo_datos.registrar(conn, conteos, desde, quien)
        except Exception:   # el conteo ya quedo aplicado (igual que el escritorio)
            informe = None
        inv.registrar_autoria(conn, desde, quien, "Conteo fisico")
    await manager.broadcast("inventario_cambio", {})
    return {"resumen": resumen, "informe": informe, "autorizado_por": quien}


@app.get("/api/inventario/conteos")
def inventario_conteos(u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        return auditoria_conteo_datos.historial(conn)


@app.get("/api/inventario/conteos/informe")
def inventario_conteo_informe(fecha: str, usuario: str, u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        return auditoria_conteo_datos.informe_guardado(conn, fecha, usuario)


@app.get("/api/inventario/historial")
def inventario_historial(desde: Optional[str] = None, hasta: Optional[str] = None, product_id: Optional[int] = None,
                         u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        return inv.historial(conn, desde, hasta, product_id)


class DeshacerRequest(BaseModel):
    admin_pin: str = ""


@app.post("/api/inventario/movimientos/{mid}/deshacer")
async def inventario_deshacer(mid: int, req: DeshacerRequest, u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        ok, porque = inv.puede_revertir(conn, mid)
        if not ok:
            raise HTTPException(status_code=409, detail=porque)
        quien = _quien_inventario(conn, u, req.admin_pin)
        try:
            r = inv.revertir(conn, mid, quien, "Deshecho desde Historial")
        except inv.InventarioError as e:
            raise HTTPException(status_code=409, detail=str(e))
    await manager.broadcast("inventario_cambio", {})
    return r


@app.get("/api/inventario/reportes")
def inventario_reportes(tipo: str = "consumo", preset: str = "7d", dias_objetivo: int = 7, u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        desde, hasta = inv.rango_preset(preset, models.fecha_negocio(conn))
        if tipo == "mermas":
            return {"desde": desde, "hasta": hasta, **inv.mermas(conn, desde, hasta)}
        return {"desde": desde, "hasta": hasta, **inv.consumo(conn, desde, hasta, dias_objetivo)}


# ---------------------------------------------------------------------------
# Propinas: cada mesero tiene su cuenta de propinas; el SERVICIO 10% es un fondo aparte (v17f). Pagar y deshacer
# pagos: solo ADMIN; el CAJERO solo ve (igual que la pestana Propinas del escritorio).
# ---------------------------------------------------------------------------
@app.get("/api/propinas")
def propinas(preset: str = "semana", mesero: Optional[str] = None, u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        propinas_pago.ensure(conn)
        desde, hasta = v4_propinas.rango_preset(preset, models.fecha_negocio(conn))
        nombres = v4_propinas.meseros(conn)
        tasa = propinas_pago.tasa_del_dia(conn)
        servicio = propinas_pago.resumen_servicio(conn)
        return {
            "desde": desde, "hasta": hasta, "meseros": nombres, "tasa_del_dia": tasa,
            "cuentas": v4_propinas.cuentas(conn, desde, hasta, mesero),
            "pendiente_por_mesero": {m: propinas_pago.resumen(conn, m) for m in nombres},
            "servicio": {**servicio, "a_tasa_del_dia": propinas_pago.a_tasa(servicio["usd"], servicio["bs"], tasa) if tasa else None,
                         "ultimo_pago": propinas_pago.ultimo_pago_vigente(conn, propinas_pago.FONDO)},
            "historial_pagos": propinas_pago.historial(conn, mesero, 30),
            "puede_pagar": u["role"] == "ADMIN",
        }


class PagarPropinasRequest(BaseModel):
    mesero: str
    nota: str = ""


@app.post("/api/propinas/pagar")
def pagar_propinas(req: PagarPropinasRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            pid = propinas_pago.pagar(conn, req.mesero, u["nombre"], None, req.nota.strip())
        except propinas_pago.PagoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"pago_id": pid}


class PagarServicioRequest(BaseModel):
    tasa: Optional[float] = None   # Bs por $ a la que se paga el fondo (queda guardada con el pago)
    nota: str = ""


@app.post("/api/propinas/servicio/pagar")
def pagar_servicio(req: PagarServicioRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            pid = propinas_pago.pagar_servicio(conn, u["nombre"], None, req.nota.strip(), req.tasa)
        except propinas_pago.PagoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"pago_id": pid}


@app.post("/api/propinas/pagos/{pago_id}/deshacer")
def deshacer_pago_propinas(pago_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            propinas_pago.deshacer(conn, pago_id, u["nombre"])
        except propinas_pago.PagoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True}


@app.get("/api/propinas/servicio/historial")
def historial_servicio(desde: Optional[str] = None, hasta: Optional[str] = None, u: dict = Depends(admin_o_cajero)):
    with get_conn() as conn:
        return propinas_pago.historial_servicio_dias(conn, desde, hasta)


@app.get("/api/propinas/diferencial")
def diferencial(preset: str = "mes", u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        desde, hasta = v4_propinas.rango_preset(preset, models.fecha_negocio(conn))
        return {"desde": desde, "hasta": hasta, **v4_propinas.diferencial_cambiario(conn, desde, hasta)}


# ---------------------------------------------------------------------------
# Promociones -- aplicar: todos (como la pestana Promociones del escritorio); crear/editar/eliminar y reporte: ADMIN
# ---------------------------------------------------------------------------
@app.get("/api/promos")
def promos(todas: bool = False, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        return v4_promos.listar(conn, models.fecha_negocio(conn), solo_vigentes=not (todas and u["role"] == "ADMIN"))


class AplicarPromoRequest(BaseModel):
    order_id: Optional[int] = None          # cuenta destino (promos sin billar)
    mesa: str = ""                          # billar destino (promos con minutos) o mesa para abrir una cuenta nueva
    elecciones: dict[int, int] = {}         # {grupo_id: opcion_id} para los grupos "A ELEGIR UNO"


@app.post("/api/promos/{promo_id}/aplicar")
async def aplicar_promo(promo_id: int, req: AplicarPromoRequest, u: dict = Depends(usuario_de)):
    """Igual que AplicarDialog del escritorio: valida elecciones y stock ANTES de tocar nada; si la promo trae billar,
    carga los minutos ya pagados en el cronometro (aplicar_promo_tiempo) y luego agrega UN renglon con el precio
    de la promo y descuenta el stock de lo que lleva (v4_promos.aplicar)."""
    with get_conn() as conn:
        hoy = models.fecha_negocio(conn)
        try:
            promo = v4_promos.obtener(conn, promo_id, hoy)
            r = v4_promos.resolver(conn, promo, req.elecciones)
            v4_promos.verificar_stock(conn, r)
        except v4_promos.PromoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except models.StockInsuficiente as e:
            raise HTTPException(status_code=409, detail=str(e))
        mesa = req.mesa.strip()
        if promo["minutos"] > 0:
            order_id = aplicar_promo_tiempo(conn, mesa, promo["minutos"], u)
        elif req.order_id:
            orden = conn.execute("SELECT user_id FROM orders WHERE id = ? AND status = 'ABIERTA'", (req.order_id,)).fetchone()
            if not orden:
                raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
            if not opera_todo(u) and orden["user_id"] != u["id"]:
                raise HTTPException(status_code=403, detail="Esa cuenta es de otro mesero")
            order_id, mesa = req.order_id, ""
        elif mesa:
            dia = _dia_abierto(conn)
            if not dia:
                raise HTTPException(status_code=409, detail="No hay un dia de negocio abierto")
            if conn.execute("SELECT id FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'", (dia["id"], mesa)).fetchone():
                raise HTTPException(status_code=409, detail=f"La mesa {mesa} ya tiene una cuenta abierta: elija esa cuenta")
            order_id = models.create_open_order(conn, dia["id"], u["id"], "", mesa, "" if opera_todo(u) else u["nombre"], [], hoy)
        else:
            raise HTTPException(status_code=400, detail="Elija la cuenta (o la mesa) donde va la promo")
        try:
            res = v4_promos.aplicar(conn, promo_id, req.elecciones, order_id, mesa, usuario=u["nombre"], hoy=hoy)
        except v4_promos.PromoError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except models.StockInsuficiente as e:
            raise HTTPException(status_code=409, detail=str(e))
        resultado = {"order_id": order_id, "promo": promo["nombre"], "detalle": res["detalle"],
                     "descontado": [{"producto": n, "unidades": q} for _i, n, q in res["base"]]}
    await manager.broadcast("mesa_actualizada", {"order_id": order_id})
    await manager.broadcast("billar_actualizado", {"mesa": mesa})
    return resultado


@app.get("/api/admin/promos/elegibles")
def promos_elegibles(u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return v4_promos.productos_elegibles(conn)


class PromoRequest(BaseModel):
    nombre: str
    precio: float
    minutos: float = 0
    grupos: list[dict]            # [{etiqueta, opciones: [{product_id, cantidad}]}]
    descripcion: str = ""
    dias: list[int] = []          # 0 = lunes ... 6 = domingo (vacio = todos)
    desde: Optional[str] = None
    hasta: Optional[str] = None
    activa: bool = True


@app.post("/api/admin/promos")
def crear_promo(req: PromoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            return {"id": v4_promos.crear(conn, req.nombre, req.precio, req.minutos, req.grupos, req.descripcion,
                                          req.dias, req.desde, req.hasta, req.activa)}
        except v4_promos.PromoError as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/admin/promos/{promo_id}")
def editar_promo(promo_id: int, req: PromoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            v4_promos.actualizar(conn, promo_id, req.nombre, req.precio, req.minutos, req.grupos, req.descripcion,
                                 req.dias, req.desde, req.hasta, req.activa)
        except v4_promos.PromoError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}


@app.delete("/api/admin/promos/{promo_id}")
def eliminar_promo(promo_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            return {"resultado": v4_promos.eliminar(conn, promo_id)}
        except v4_promos.PromoError as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/admin/promos/reporte")
def reporte_promos(desde: Optional[str] = None, hasta: Optional[str] = None, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        hoy = models.fecha_negocio(conn)
        return v4_promos.reporte(conn, desde or hoy[:8] + "01", hasta or hoy)


# ---------------------------------------------------------------------------
# Reportes -- solo ADMIN (Centro de Reportes, Consolidado, Dashboard, Diarios Contables, Valoracion, Reporte general)
# ---------------------------------------------------------------------------
import tempfile as _tempfile


def _archivo(nombre: str, generar) -> FileResponse:
    ruta = os.path.join(_tempfile.mkdtemp(prefix="cp_rep_"), nombre)
    generar(ruta)
    return FileResponse(ruta, filename=nombre)


def _rango(conn, desde: Optional[str], hasta: Optional[str], atajo: str) -> tuple[str, str]:
    if desde and hasta:
        return desde, hasta
    return reportes_datos.rango_atajo(atajo, models.fecha_negocio(conn))


@app.get("/api/reportes/centro")
def centro_reportes(desde: Optional[str] = None, hasta: Optional[str] = None, atajo: str = "mes",
                    mesero: Optional[str] = None, categoria: Optional[str] = None, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        d, h = _rango(conn, desde, hasta, atajo)
        return {"filtros": _json(reportes_datos.opciones_filtros(conn, d, h)),
                **_json(reportes_datos.datos_reporte(conn, d, h, mesero or None, categoria or None))}


@app.get("/api/reportes/centro/excel")
def centro_reportes_excel(desde: Optional[str] = None, hasta: Optional[str] = None, atajo: str = "mes",
                          mesero: Optional[str] = None, categoria: Optional[str] = None, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        d, h = _rango(conn, desde, hasta, atajo)
        datos = reportes_datos.datos_reporte(conn, d, h, mesero or None, categoria or None)
    return _archivo(f"reporte_{d}_{h}.xlsx", lambda ruta: reportes_datos.exportar_excel_reporte(datos, ruta))


@app.get("/api/reportes/centro/pdf")
def centro_reportes_pdf(desde: Optional[str] = None, hasta: Optional[str] = None, atajo: str = "mes",
                        mesero: Optional[str] = None, categoria: Optional[str] = None, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        d, h = _rango(conn, desde, hasta, atajo)
        datos = reportes_datos.datos_reporte(conn, d, h, mesero or None, categoria or None)
    return _archivo(f"reporte_{d}_{h}.pdf", lambda ruta: reportes_datos.generar_pdf_reporte(datos, ruta))


@app.get("/api/reportes/estado-cuenta/pdf")
def estado_cuenta_pdf(cliente: str, u: dict = Depends(solo_admin)):
    """Estado de cuenta de un cliente con cuentas por cobrar (PDF), como el Centro de Reportes del escritorio."""
    with get_conn() as conn:
        datos = reportes_datos.datos_por_cobrar(conn)
        tasa = models_ext.tasas_vigentes(conn)[0]
    c = next((x for x in datos.get("clientes", []) if x.get("cliente", "").strip().upper() == cliente.strip().upper()), None)
    if c is None:
        raise HTTPException(status_code=404, detail="Ese cliente no tiene cuentas por cobrar")
    return _archivo(f"estado_cuenta_{cliente.strip().replace(' ', '_')}.pdf",
                    lambda ruta: reportes_datos.generar_pdf_estado_cuenta(c, ruta, tasa))


@app.get("/api/reportes/rango")
def resumen_rango(desde: str, hasta: str, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(models.resumen_rango(conn, desde, hasta))


@app.get("/api/reportes/dia/{day_id}/detalle")
def detalle_ventas_dia(day_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        day = conn.execute("SELECT * FROM days WHERE id = ?", (day_id,)).fetchone()
        if not day:
            raise HTTPException(status_code=404, detail="Dia no encontrado")
        return _json(models.detalle_ventas_dia(conn, day))


@app.get("/api/reportes/dias")
def dias_del_mes(year: int, month: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(models.list_days_in_month(conn, year, month))


@app.get("/api/reportes/dashboard")
def dashboard(year: int, month: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return {"dashboard": _json(models.month_dashboard(conn, year, month)),
                "consolidado": [r for r in _json(models.consolidado_por_producto(conn, year, month))
                                if float(r.get("unidades") or 0) > 0 or float(r.get("total_usd") or r.get("total") or 0) > 0]}


@app.get("/api/reportes/diarios")
def diarios_contables(desde: str, hasta: str, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(models.diarios_contables(conn, desde, hasta))


@app.get("/api/reportes/diarios/{formato}")
def diarios_contables_archivo(formato: str, desde: str, hasta: str, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        rep = models.diarios_contables(conn, desde, hasta)
    if formato == "excel":
        return _archivo(f"diarios_{desde}_{hasta}.xlsx", lambda ruta: models.exportar_excel_diarios(rep, ruta))
    if formato == "pdf":
        return _archivo(f"diarios_{desde}_{hasta}.pdf", lambda ruta: models.generar_pdf_diarios(rep, ruta))
    raise HTTPException(status_code=404, detail="Formato no valido")


@app.get("/api/valoracion")
def valoracion(estimar: bool = False, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(valoracion_datos.valoracion(conn, None, estimar))


@app.get("/api/valoracion/excel")
def valoracion_excel(estimar: bool = False, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        val = valoracion_datos.valoracion(conn, None, estimar)
    return _archivo("valoracion_inventario.xlsx", lambda ruta: valoracion_datos.exportar_excel(ruta, val))


class CostosRequest(BaseModel):
    cambios: dict[int, Optional[float]]   # {product_id: costo en $ por unidad, o null para borrarlo}


@app.put("/api/valoracion/costos")
def guardar_costos(req: CostosRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            return {"guardados": valoracion_datos.guardar_costos(conn, req.cambios, u["nombre"])}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/reportes/inventario-general")
def reporte_general(desde: Optional[str] = None, hasta: Optional[str] = None, dias_objetivo: int = 7,
                    u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        d, h = _rango(conn, desde, hasta, "mes")
        return _json(reporte_general_datos.generar(conn, d, h, dias_objetivo))


@app.get("/api/reportes/inventario-general/excel")
def reporte_general_excel(desde: Optional[str] = None, hasta: Optional[str] = None, dias_objetivo: int = 7,
                          u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        d, h = _rango(conn, desde, hasta, "mes")
        rep = reporte_general_datos.generar(conn, d, h, dias_objetivo)
    return _archivo(f"reporte_general_{d}_{h}.xlsx", lambda ruta: reporte_general_datos.exportar_excel(ruta, rep))


@app.get("/api/auditoria")
def auditoria(desde: Optional[str] = None, hasta: Optional[str] = None, operacion: Optional[str] = None,
              u: dict = Depends(solo_admin)):
    """Pestana Auditoria: operaciones delicadas (cancelar, reabrir, anular pago, quitar productos)."""
    with get_conn() as conn:
        return control_ops.historial(conn, desde, hasta, operacion)


# ---------------------------------------------------------------------------
# Nomina -- solo ADMIN (pestana Nomina del escritorio): empleados, vales, creditos (cuentas a credito del
# empleado), propinas pendientes, pagos (uno o todos), abonos parciales, anular y recibo PDF.
# ---------------------------------------------------------------------------
def _nomina(fn, *a, **k):
    try:
        return fn(*a, **k)
    except nomina_datos.NominaError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/api/nomina/empleados")
def nomina_empleados(solo_activos: bool = True, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        nomina_datos.ensure(conn)
        return {"areas": nomina_datos.AREAS, "empleados": _json(nomina_datos.empleados(conn, solo_activos))}


class EmpleadoRequest(BaseModel):
    nombre: str
    sueldo_usd: float
    alias: str = ""
    area: str = ""
    activo: bool = True


@app.post("/api/nomina/empleados")
def nomina_crear_empleado(req: EmpleadoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        nomina_datos.ensure(conn)
        return {"id": _nomina(nomina_datos.agregar_empleado, conn, req.nombre, req.sueldo_usd, req.alias, req.area)}


@app.put("/api/nomina/empleados/{emp_id}")
def nomina_editar_empleado(emp_id: int, req: EmpleadoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        _nomina(nomina_datos.editar_empleado, conn, emp_id, req.nombre, req.sueldo_usd, req.alias, req.activo, req.area)
        return {"ok": True}


@app.get("/api/nomina/empleados/{emp_id}/pendientes")
def nomina_pendientes(emp_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        emp = _nomina(nomina_datos.empleado, conn, emp_id)
        return _json({"empleado": emp, "propinas": nomina_datos.propinas_pendientes(conn, emp),
                      "creditos": nomina_datos.creditos_pendientes(conn, emp),
                      "vales": nomina_datos.vales_pendientes(conn, emp_id),
                      "sueldo_pendiente": nomina_datos.pendientes_sueldo(conn, emp_id)})


class ValeRequest(BaseModel):
    monto: float
    nota: str = ""
    fecha: Optional[str] = None


@app.post("/api/nomina/empleados/{emp_id}/vales")
def nomina_vale(emp_id: int, req: ValeRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return {"id": _nomina(nomina_datos.registrar_vale, conn, emp_id, req.monto, req.nota, req.fecha, u["nombre"])}


@app.post("/api/nomina/vales/{vale_id}/anular")
def nomina_anular_vale(vale_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        _nomina(nomina_datos.anular_vale, conn, vale_id)
        return {"ok": True}


class CalculoNominaRequest(BaseModel):
    desde: str
    hasta: str
    creditos_ids: Optional[list[int]] = None       # None = todos los pendientes
    vales_ids: Optional[list[int]] = None
    montos_creditos: Optional[dict[int, float]] = None   # descontar solo una parte de una cuenta a credito
    tasa: Optional[float] = None                  # Bs por $ de la nomina (no cambia la de ventas)
    monto: Optional[float] = None                 # abono parcial del sueldo
    nota: str = ""


@app.post("/api/nomina/empleados/{emp_id}/calcular")
def nomina_calcular(emp_id: int, req: CalculoNominaRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(_nomina(nomina_datos.calcular, conn, emp_id, req.desde, req.hasta, req.creditos_ids, req.vales_ids,
                             req.tasa, req.montos_creditos))


@app.post("/api/nomina/empleados/{emp_id}/pagar")
def nomina_pagar(emp_id: int, req: CalculoNominaRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if nomina_datos.ya_pagado(conn, emp_id, req.desde, req.hasta):
            raise HTTPException(status_code=409, detail="Ese empleado ya tiene un pago para ese periodo")
        return {"pago_id": _nomina(nomina_datos.pagar, conn, emp_id, req.desde, req.hasta, req.creditos_ids, req.vales_ids,
                                   u["nombre"], req.nota, req.tasa, req.monto, req.montos_creditos)}


class PeriodoRequest(BaseModel):
    desde: str
    hasta: str
    tasa: Optional[float] = None
    nota: str = ""
    montos: Optional[dict[int, float]] = None


@app.post("/api/nomina/resumen")
def nomina_resumen(req: PeriodoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(_nomina(nomina_datos.resumen_masivo, conn, req.desde, req.hasta, req.tasa))


@app.post("/api/nomina/pagar-todos")
def nomina_pagar_todos(req: PeriodoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return _json(_nomina(nomina_datos.pagar_todos, conn, req.desde, req.hasta, u["nombre"], req.nota, req.tasa, req.montos))


class AbonoRequest(BaseModel):
    monto: float
    nota: str = ""


@app.post("/api/nomina/pagos/{pago_id}/abonar")
def nomina_abonar(pago_id: int, req: AbonoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return {"abono_id": _nomina(nomina_datos.abonar, conn, pago_id, req.monto, u["nombre"], req.nota)}


@app.post("/api/nomina/abonos/{abono_id}/anular")
def nomina_anular_abono(abono_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        _nomina(nomina_datos.anular_abono, conn, abono_id, u["nombre"])
        return {"ok": True}


@app.post("/api/nomina/pagos/{pago_id}/anular")
def nomina_anular(pago_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        _nomina(nomina_datos.anular, conn, pago_id, u["nombre"])
        return {"ok": True}


@app.get("/api/nomina/historial")
def nomina_historial(emp_id: Optional[int] = None, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        nomina_datos.ensure(conn)
        return _json(nomina_datos.historial(conn, emp_id))


@app.get("/api/nomina/pagos/{pago_id}/recibo")
def nomina_recibo(pago_id: int, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM nomina_pagos WHERE id = ?", (pago_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Pago de nomina no encontrado")
        nombre = nomina_datos.nombre_recibo(conn, pago_id)
    def generar(ruta):
        with get_conn() as c2:
            nomina_datos.generar_pdf(c2, pago_id, ruta)
    return _archivo(nombre if nombre.endswith(".pdf") else f"{nombre}.pdf", generar)


# ---------------------------------------------------------------------------
# Pre-cuenta, recibo y factura (texto de ticket de 32 columnas, igual que el escritorio)
# ---------------------------------------------------------------------------
def _items_texto(conn, order_id: int, sin_iva: bool = False) -> list[tuple[str, float, float]]:
    pid_iva = factura_datos.iva_product_id(conn) if sin_iva else None
    return [(r["name"], float(r["quantity"]), float(r["unit_price"])) for r in conn.execute(
        "SELECT p.name, oi.quantity, oi.unit_price, oi.product_id FROM order_items oi JOIN products p ON p.id = oi.product_id "
        "WHERE oi.order_id = ? ORDER BY oi.id", (order_id,)) if not (pid_iva and r["product_id"] == pid_iva)]


def _ticket(conn, order_id: int, precuenta: bool, moneda: str) -> str:
    orden = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not orden:
        raise HTTPException(status_code=404, detail="Cuenta no encontrada")
    tasa = _tasa_de_la_cuenta(conn, orden)
    day = conn.execute("SELECT exchange_rate_eur FROM days WHERE id = ?", (orden["day_id"],)).fetchone()
    return v9_ticket.texto_ticket(
        conn, _items_texto(conn, order_id), cliente=orden["cliente"] or "", mesa=orden["mesa"] or "", mesero=orden["mesero"] or "",
        order_id=order_id, tasa=tasa, tasa_eur=float(day[0] or 0) if day else 0.0, moneda=moneda, precuenta=precuenta,
        propina_pct=v13_cobro.pct_de_cuenta(conn, order_id) if precuenta else None, fiscal=True,
        telefono=factura_datos.configuracion(conn)["telefono"])


@app.get("/api/mesas/{order_id}/precuenta")
def precuenta(order_id: int, moneda: str = "ambos", u: dict = Depends(usuario_de)):
    """El «corte» de lo que lleva el cliente, SIN cobrar ni cerrar nada. Queda en el registro de movimientos."""
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not orden or not _items_texto(conn, order_id):
            raise HTTPException(status_code=409, detail="Todavia no hay productos en esta cuenta para imprimir")
        movimientos_datos.registrar(conn, "PRE-CUENTA", order_id, orden["cliente"] or "", orden["mesa"] or "", "",
                                    f"{len(_items_texto(conn, order_id))} renglon(es)", usuario=u["nombre"])
        return {"texto": _ticket(conn, order_id, True, moneda)}


@app.get("/api/mesas/{order_id}/recibo")
def recibo(order_id: int, moneda: str = "ambos", u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        return {"texto": _ticket(conn, order_id, False, moneda)}


@app.get("/api/factura/config")
def factura_config(u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        factura_datos.ensure(conn)
        return factura_datos.configuracion(conn)


class FacturaConfigRequest(BaseModel):
    alicuota: float = 16.0
    igtf_activo: bool = False
    igtf_alicuota: float = 3.0
    telefono: str = ""
    mostrar_iva_ticket: bool = True


@app.put("/api/factura/config")
def guardar_factura_config(req: FacturaConfigRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        import inspect
        params = list(inspect.signature(factura_datos.guardar_configuracion).parameters)[1:]
        valores = {"alicuota": req.alicuota, "igtf_activo": req.igtf_activo, "igtf_alicuota": req.igtf_alicuota,
                   "telefono": req.telefono, "mostrar_iva_ticket": req.mostrar_iva_ticket}
        factura_datos.guardar_configuracion(conn, **{k: valores[k] for k in params if k in valores})
        return factura_datos.configuracion(conn)


@app.get("/api/clientes-fiscales")
def clientes_fiscales(rif: Optional[str] = None, nombre: Optional[str] = None, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        factura_datos.ensure(conn)
        if rif:
            try:
                return factura_datos.buscar_cliente(conn, factura_datos.validar_rif(rif))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        return factura_datos.clientes_por_nombre(conn, nombre or "")


class FacturaRequest(BaseModel):
    rif: str = ""
    nombre: str
    domicilio: str = ""
    telefono: str = ""
    agente_retencion: bool = False
    exento_iva: bool = False


@app.post("/api/mesas/{order_id}/factura")
def emitir_factura(order_id: int, req: FacturaRequest, u: dict = Depends(usuario_de)):
    """Igual que FacturaWindow._emitir: valida cliente y tasa, una sola factura por cuenta (si ya tiene, la devuelve para
    reimprimir), guarda el cliente por RIF, numero consecutivo y texto de la factura."""
    with get_conn() as conn:
        factura_datos.ensure(conn)
        orden = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada")
        ya = factura_datos.factura_de_cuenta(conn, order_id)
        if ya:
            return {"numero": ya["numero"], "texto": ya["texto"], "ya_existia": True}
        if orden["status"] != "ABIERTA":
            raise HTTPException(status_code=409, detail="Esta cuenta ya esta cobrada sin factura. Para facturarla, reabrala primero.")
        tasa = _tasa_de_la_cuenta(conn, orden)
        if tasa <= 0:
            raise HTTPException(status_code=409, detail="No se puede emitir la factura sin la tasa BCV del dia")
        nombre = req.nombre.strip()
        if not nombre:
            raise HTTPException(status_code=400, detail="Escribe el nombre o la razon social del cliente")
        rif = ""
        if req.rif.strip():
            try:
                rif = factura_datos.validar_rif(req.rif)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        elif nombre.upper() != "CONSUMIDOR FINAL":
            raise HTTPException(status_code=400, detail="Escribe el RIF o la cedula, o usa «Consumidor final»")
        items = _items_texto(conn, order_id, sin_iva=True)
        base = round(sum(q * p for _n, q, p in items), 2)
        cfg = factura_datos.configuracion(conn)
        calc = factura_datos.calcular(base, cfg["alicuota"], cfg["igtf_activo"], cfg["igtf_alicuota"],
                                      factura_datos.pagado_en_divisas(conn, order_id), req.agente_retencion, req.exento_iva)
        if calc["base"] <= 0:
            raise HTTPException(status_code=409, detail="La cuenta no tiene productos para facturar")
        cliente = {"rif": rif, "nombre": nombre, "domicilio": req.domicilio.strip(), "telefono": req.telefono.strip()}
        if rif:
            factura_datos.guardar_cliente(conn, rif, nombre, cliente["domicilio"], cliente["telefono"], req.agente_retencion, req.exento_iva)
        numero = factura_datos.siguiente_numero(conn)
        day = conn.execute("SELECT exchange_rate_eur FROM days WHERE id = ?", (orden["day_id"],)).fetchone()
        texto = factura_datos.texto_factura(conn, items, cliente, calc, numero, order_id, orden["mesa"] or "", orden["mesero"] or "",
                                            tasa, float(day[0] or 0) if day else 0.0)
        factura_datos.registrar_factura(conn, order_id, cliente, calc, tasa, u["nombre"], texto, numero)
        return {"numero": numero, "texto": texto, "calculo": calc, "ya_existia": False}


# ---------------------------------------------------------------------------
# Configuracion (ADMIN) e importaciones / exportaciones de Excel
# ---------------------------------------------------------------------------
@app.get("/api/admin/config")
def config(u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        return {"billar_tarifa_hora": float(_get_setting(conn, "billar_tarifa_hora", "10.00")),
                "hora_corte": models.hora_corte_dia_negocio(conn),
                "inv_pedir_pin": (_get_setting(conn, _SETTING_PIN_INV, "1") or "1") == "1",
                "carpeta_respaldo": _get_setting(conn, "carpeta_respaldo", ""),
                "cupos": [cupo_datos.consumo(conn, c) for c in cupo_datos.cupos(conn)]}


class ConfigRequest(BaseModel):
    billar_tarifa_hora: Optional[float] = None
    hora_corte: Optional[str] = None        # HH:MM
    inv_pedir_pin: Optional[bool] = None
    carpeta_respaldo: Optional[str] = None   # donde se copia la base al cerrar el dia (vacio = no respaldar)


@app.put("/api/admin/config")
async def guardar_config(req: ConfigRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if req.billar_tarifa_hora is not None:
            if req.billar_tarifa_hora < 0:
                raise HTTPException(status_code=400, detail="La tarifa no puede ser negativa")
            # igual que el escritorio: el cambio aplica de inmediato tambien a las mesas en juego (se recalculan)
            _set_setting(conn, "billar_tarifa_hora", f"{req.billar_tarifa_hora:.2f}")
            _sincronizar_cargos_billar(conn)
        if req.hora_corte is not None:
            try:
                models.set_hora_corte_dia_negocio(conn, req.hora_corte.strip())
            except (ValueError, models.EstadoInvalidoError) as e:
                raise HTTPException(status_code=400, detail=str(e))
        if req.inv_pedir_pin is not None:
            _set_setting(conn, _SETTING_PIN_INV, "1" if req.inv_pedir_pin else "0")
        if req.carpeta_respaldo is not None:
            _set_setting(conn, "carpeta_respaldo", req.carpeta_respaldo.strip())
    await manager.broadcast("billar_actualizado", {})
    return config(u)


class CupoRequest(BaseModel):
    cupo_usd: float


@app.put("/api/admin/cupos/{clave}")
def guardar_cupo(clave: str, req: CupoRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        try:
            cupo_datos.set_cupo(conn, clave, req.cupo_usd, u["nombre"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}


async def _subido(archivo: UploadFile) -> str:
    """Guarda el Excel subido en una carpeta temporal propia y devuelve su ruta."""
    nombre = os.path.basename(archivo.filename or "archivo.xlsx")
    if not nombre.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="El archivo debe ser un Excel (.xlsx)")
    ruta = os.path.join(_tempfile.mkdtemp(prefix="cp_up_"), nombre)
    with open(ruta, "wb") as f:
        f.write(await archivo.read())
    return ruta


@app.get("/api/admin/productos/plantilla")
def exportar_plantilla(u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        def generar(ruta):
            models.exportar_plantilla_productos(conn, ruta)
        return _archivo("plantilla_productos.xlsx", generar)


@app.post("/api/admin/productos/plantilla")
async def importar_plantilla(archivo: UploadFile = File(...), u: dict = Depends(solo_admin)):
    ruta = await _subido(archivo)
    with get_conn() as conn:
        try:
            r = models.importar_plantilla_productos(conn, ruta)
        except (ValueError, models.EstadoInvalidoError) as e:
            raise HTTPException(status_code=400, detail=str(e))
    await manager.broadcast("productos_cambiaron", {})
    return _json(r)


@app.post("/api/admin/recetas/plantilla")
async def importar_recetas(archivo: UploadFile = File(...), aplicar: bool = False, u: dict = Depends(solo_admin)):
    """Primero sin `aplicar` para ver el plan (que se crea, que cambia, errores); luego con aplicar=true."""
    ruta = await _subido(archivo)
    with get_conn() as conn:
        try:
            plan = v14_recetas.planificar(conn, v14_recetas.leer(ruta))
        except Exception as e:   # plantilla mal armada
            raise HTTPException(status_code=400, detail=str(e))
        if not aplicar:
            return {"plan": _json(plan), "resumen": v14_recetas.resumen(plan)}
        return {"resultado": _json(v14_recetas.aplicar(conn, plan, u["nombre"]))}


@app.post("/api/inventario/conteo/plantilla")
async def conteo_desde_plantilla(archivo: UploadFile = File(...), aplicar: bool = False, admin_pin: str = "",
                                 u: dict = Depends(admin_o_cajero)):
    """Conteo desde la plantilla de inventario diario: primero se revisa (vista previa), y con aplicar=true se deja el
    stock en lo contado (pide el PIN de admin igual que el conteo manual)."""
    ruta = await _subido(archivo)
    with get_conn() as conn:
        try:
            vista = v17_plantilla_conteo.leer(conn, ruta)
        except v17_plantilla_conteo.PlantillaError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not aplicar:
            return _json(vista)
        quien = _quien_inventario(conn, u, admin_pin)
        try:
            r = v17_plantilla_conteo.aplicar(conn, vista, quien)
        except v17_plantilla_conteo.PlantillaError as e:
            raise HTTPException(status_code=409, detail=str(e))
    await manager.broadcast("inventario_cambio", {})
    return _json(r)


# ---------------------------------------------------------------------------
# Impresion directa en la termica de la PC del servidor (mismo metodo GDI del escritorio)
# ---------------------------------------------------------------------------
import impresion_datos


@app.get("/api/impresion")
def estado_impresion(u: dict = Depends(usuario_de)):
    ok, motivo = impresion_datos.disponible()
    with get_conn() as conn:
        return {"disponible": ok, "motivo": motivo, "impresora": impresion_datos.impresora_configurada(conn),
                "impresoras": impresion_datos.impresoras(), "auto_al_cerrar": impresion_datos.auto_al_cerrar(conn)}


class ImprimirRequest(BaseModel):
    texto: str


@app.post("/api/imprimir")
def imprimir_ticket(req: ImprimirRequest, u: dict = Depends(usuario_de)):
    if not req.texto.strip():
        raise HTTPException(status_code=400, detail="No hay nada que imprimir")
    with get_conn() as conn:
        try:
            nombre = impresion_datos.imprimir(conn, req.texto)
        except impresion_datos.ImpresionError as e:
            raise HTTPException(status_code=503, detail=str(e))
    return {"ok": True, "impresora": nombre}


class ConfigImpresionRequest(BaseModel):
    impresora: Optional[str] = None       # vacio = la predeterminada de Windows
    auto_al_cerrar: Optional[bool] = None


@app.put("/api/impresion")
def guardar_impresion(req: ConfigImpresionRequest, u: dict = Depends(solo_admin)):
    with get_conn() as conn:
        if req.impresora is not None:
            _set_setting(conn, impresion_datos.SETTING_IMPRESORA, req.impresora.strip())
        if req.auto_al_cerrar is not None:
            _set_setting(conn, impresion_datos.SETTING_AUTO, "1" if req.auto_al_cerrar else "0")
        conn.commit()
    return estado_impresion(u)


@app.get("/api/catalogo-mesas")
def catalogo_mesas(u: dict = Depends(usuario_de)):
    """Las mesas del local (models.MESAS, las mismas del escritorio), cuales son billar y cuales estan ocupadas hoy."""
    with get_conn() as conn:
        dia = _dia_abierto(conn)
        ocupadas = [r[0] for r in conn.execute(
            "SELECT TRIM(mesa) FROM orders WHERE day_id = ? AND status = 'ABIERTA'", (dia["id"],))] if dia else []
    return {"mesas": list(models.MESAS), "billares": list(models.MESAS_CON_CRONOMETRO), "ocupadas": ocupadas}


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
# Dos modos, igual que el escritorio (ControlMesasTab):
#  - "abierto": cuenta hacia arriba; se cobra por bloques de 30 min (minimo 1 bloque al arrancar).
#  - "bloque":  prepago de N minutos (30, 60 ... 180); cuenta hacia abajo y pasa a "TIEMPO AGOTADO" al llegar a 0;
#               se cobra minutos contratados x tarifa, menos los minutos ya cubiertos por una Promo.
_ESTADOS_ACTIVOS = ("En Juego", "PAUSADO", "TIEMPO AGOTADO")
DURACIONES_BLOQUE = [30, 60, 90, 120, 150, 180]   # las del desplegable del escritorio (DURACIONES_V4)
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


def _estado_billar_libre() -> dict:
    return {"estado": "Disponible", "cliente": "", "minutos": 0.0, "inicio": None,
            "acumulado_seg": 0.0, "modo": "abierto", "promo_minutos_cubiertos": 0.0}


def _guardar_estado_billar(conn, mesa: str, estado: dict):
    _set_setting(conn, f"billar_estado_{mesa}", json.dumps(estado))


def _elapsed_seg(estado: dict) -> float:
    """Igual que ControlMesasTab._elapsed_seg: lo acumulado en tramos anteriores mas el tramo en curso si hay
    'inicio' (en pausa 'inicio' es None y queda congelado)."""
    acumulado = float(estado.get("acumulado_seg") or 0.0)
    if estado.get("inicio"):
        try:
            acumulado += max(0.0, (datetime.now() - datetime.fromisoformat(estado["inicio"])).total_seconds())
        except ValueError:
            pass
    return acumulado


def _al_dia(conn, mesa: str, estado: dict) -> dict:
    """Bloque fijo que ya se consumio -> TIEMPO AGOTADO (lo que en el escritorio hace el _tick de cada segundo)."""
    if estado.get("estado") == "En Juego" and estado.get("modo", "bloque") != "abierto" and estado.get("inicio") \
            and _elapsed_seg(estado) >= float(estado.get("minutos") or 0) * 60:
        estado["estado"] = "TIEMPO AGOTADO"
        _guardar_estado_billar(conn, mesa, estado)
    return estado


def _calcular_monto_actual(conn, estado: dict) -> tuple[float, float]:
    """(monto, horas) -- copia de ControlMesasTab._calcular_monto_actual:
      abierto: bloques de 30 min hacia ARRIBA en minutos enteros (con $10/h: $5 hasta el min 30, $10 del 31 al 60...),
               nunca menos de UN bloque desde que arranca;
      bloque:  minutos CONTRATADOS x tarifa (prepago), menos los minutos ya cubiertos por una Promo."""
    tarifa = float(_get_setting(conn, "billar_tarifa_hora", "10.00"))
    if estado.get("modo", "bloque") == "abierto":
        transcurrido_seg = _elapsed_seg(estado)
        minutos_enteros = int(transcurrido_seg // 60)
        bloques = 1 if minutos_enteros <= 0 else (minutos_enteros - 1) // 30 + 1
        return round(bloques * (tarifa / 2.0), 2), transcurrido_seg / 3600.0
    minutos = float(estado.get("minutos") or 0.0)
    cubiertos = float(estado.get("promo_minutos_cubiertos") or 0.0)
    return round((max(0.0, minutos - cubiertos) / 60.0) * tarifa, 2), minutos / 60.0


def _serializar_billar(conn, mesa: str) -> dict:
    estado = _al_dia(conn, mesa, _cargar_estado_billar(conn, mesa))
    monto, horas = _calcular_monto_actual(conn, estado)
    tarifa = float(_get_setting(conn, "billar_tarifa_hora", "10.00"))
    return {
        "mesa": mesa, "estado": estado.get("estado", "Disponible"),
        "cliente": estado.get("cliente", ""), "horas": round(horas, 4),
        "monto_actual": monto if estado.get("estado") in _ESTADOS_ACTIVOS else 0.0,
        # datos crudos para que la pantalla calcule el conteo en vivo sin golpear el servidor cada segundo
        "inicio": estado.get("inicio"), "acumulado_seg": float(estado.get("acumulado_seg") or 0.0),
        "tarifa_hora": tarifa, "modo": estado.get("modo", "abierto"),
        "minutos": float(estado.get("minutos") or 0.0),
        "promo_minutos_cubiertos": float(estado.get("promo_minutos_cubiertos") or 0.0),
        "duraciones": DURACIONES_BLOQUE,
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
    minutos: float = 0            # 0 = tiempo abierto; 30/60/.../180 = bloque fijo prepago
    user_id: Optional[int] = None   # ignorado: el usuario sale de la sesion


def _cuenta_de_billar(conn, dia, mesa: str, u: dict, cliente: str) -> int:
    orden = conn.execute(
        "SELECT * FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'", (dia["id"], mesa)).fetchone()
    if orden:
        return orden["id"]
    mesero = "" if opera_todo(u) else u["nombre"]   # igual que el escritorio al presionar Iniciar
    return models.create_open_order(conn, dia["id"], u["id"], cliente.strip(), mesa, mesero, [], dia["the_date"])


def _escribir_cargo(conn, mesa: str, order_id: int, estado: dict):
    pid = _ensure_billar_products(conn).get(mesa)
    if pid:
        models.actualizar_cargo_billar(conn, order_id, pid, _calcular_monto_actual(conn, estado)[0])


@app.post("/api/billar/{mesa}/iniciar")
async def iniciar_billar(mesa: str, req: IniciarBillarRequest, u: dict = Depends(usuario_de)):
    if mesa not in models.MESAS_CON_CRONOMETRO:
        raise HTTPException(status_code=404, detail="Esa mesa no tiene cronometro")
    if req.minutos and req.minutos not in DURACIONES_BLOQUE:
        raise HTTPException(status_code=400, detail=f"Duracion no valida: {req.minutos:g} min")
    with get_conn() as conn:
        estado = _cargar_estado_billar(conn, mesa)
        if estado.get("estado") in _ESTADOS_ACTIVOS:
            raise HTTPException(status_code=409, detail=f"{mesa} ya tiene el cronometro corriendo")
        dia = _dia_abierto(conn)
        if not dia:
            raise HTTPException(status_code=409, detail="No hay un dia de negocio abierto")
        # v15 del escritorio (_resolver_mesa_ocupada): nunca se mezcla un cliente nuevo con la cuenta (sin pagar) del
        # anterior. Se reutiliza la cuenta solo si esta vacia o si es el mismo cliente sin tiempo pendiente.
        previa = conn.execute("SELECT * FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'",
                              (dia["id"], mesa)).fetchone()
        if previa is not None:
            pid = _ensure_billar_products(conn).get(mesa) or -1
            n_prod = conn.execute("SELECT COUNT(*) FROM order_items WHERE order_id = ? AND product_id != ? AND quantity > 0",
                                  (previa["id"], pid)).fetchone()[0]
            cargo = conn.execute("SELECT COALESCE(SUM(quantity * unit_price), 0) FROM order_items WHERE order_id = ? AND product_id = ?",
                                 (previa["id"], pid)).fetchone()[0]
            a, b = cupo_datos.normalizar(req.cliente), cupo_datos.normalizar(previa["cliente"] or "")
            mismo = bool(a) and bool(b) and (a == b or a in b or b in a)
            if (n_prod or cargo > 0) and not (mismo and cargo <= 0):
                raise HTTPException(status_code=409, detail={
                    "codigo": "MESA_OCUPADA", "order_id": previa["id"],
                    "mensaje": f"{mesa} tiene la cuenta de {previa['cliente'] or 'otro cliente'} sin pagar "
                               f"(${float(models.order_total_usd(conn, previa['id'])):,.2f}). Cobrela o muevala a otra mesa antes de iniciar."})
        order_id = _cuenta_de_billar(conn, dia, mesa, u, req.cliente)
        modo = "bloque" if req.minutos else "abierto"
        estado = {"estado": "En Juego", "cliente": req.cliente, "minutos": float(req.minutos or 0),
                  "inicio": datetime.now().isoformat(timespec="seconds"),
                  "acumulado_seg": 0.0, "modo": modo, "promo_minutos_cubiertos": 0.0}
        _guardar_estado_billar(conn, mesa, estado)
        # la mesa cobra el minimo desde que se ocupa: medio bloque en tiempo abierto, o el bloque contratado
        _escribir_cargo(conn, mesa, order_id, estado)
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


class SumarTiempoRequest(BaseModel):
    minutos: float   # +30 / -30 (bloque fijo)


@app.post("/api/billar/{mesa}/tiempo")
async def sumar_tiempo_billar(mesa: str, req: SumarTiempoRequest, u: dict = Depends(usuario_de)):
    """➕/➖ en un bloque fijo (ControlMesasTab._sumar_tiempo): no resta si no hay al menos ese bloque; si estaba
    TIEMPO AGOTADO y se suma, vuelve a En Juego; el cargo de la cuenta se actualiza."""
    with get_conn() as conn:
        estado = _al_dia(conn, mesa, _cargar_estado_billar(conn, mesa))
        dia = _dia_abierto(conn)
        orden = conn.execute("SELECT id FROM orders WHERE day_id = ? AND mesa = ? AND status = 'ABIERTA'",
                             (dia["id"], mesa)).fetchone() if dia else None
        if estado.get("estado") == "COBRADO" and req.minutos > 0 and estado.get("modo") != "abierto" and orden:
            # v15: ya se habia "cobrado" el tiempo (cuenta aun sin pagar) y piden mas: se reanuda con el extra
            estado.update({"estado": "En Juego", "acumulado_seg": float(estado.get("minutos") or 0) * 60.0,
                           "inicio": datetime.now().isoformat(timespec="seconds")})
        if estado.get("estado") not in _ESTADOS_ACTIVOS:
            raise HTTPException(status_code=409, detail=f"{mesa} no tiene el cronometro corriendo")
        if estado.get("modo") == "abierto":
            raise HTTPException(status_code=409, detail="En tiempo abierto no hay bloque que ajustar")
        if req.minutos < 0 and float(estado.get("minutos") or 0) < abs(req.minutos):
            raise HTTPException(status_code=409, detail="No hay ese tiempo contratado para restar")
        if not orden:
            raise HTTPException(status_code=409, detail="La cuenta de esa mesa ya se pago: reabrala o inicie una nueva para cobrar el tiempo extra")
        estado["minutos"] = max(0.0, float(estado.get("minutos") or 0) + req.minutos)
        if req.minutos > 0 and estado["estado"] == "TIEMPO AGOTADO":
            estado["estado"] = "En Juego"
        _guardar_estado_billar(conn, mesa, estado)
        _escribir_cargo(conn, mesa, orden["id"], estado)
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


def aplicar_promo_tiempo(conn, mesa: str, minutos_promo: float, u: dict) -> int:
    """Copia de ControlMesasTab.aplicar_promo_tiempo: carga minutos YA PAGADOS por una Promo en un billar.
    Disponible -> arranca en bloque con esos minutos; en juego en bloque -> se suman como extension ya pagada;
    en tiempo abierto -> se rechaza. Devuelve el id de la cuenta de la mesa."""
    if mesa not in models.MESAS_CON_CRONOMETRO:
        raise HTTPException(status_code=400, detail=f"'{mesa}' no es una mesa de billar con cronometro")
    dia = _dia_abierto(conn)
    if not dia:
        raise HTTPException(status_code=409, detail="No hay un dia de negocio abierto")
    estado = _al_dia(conn, mesa, _cargar_estado_billar(conn, mesa))
    actual = estado.get("estado", "Disponible")
    if actual in ("Disponible", "COBRADO"):
        order_id = _cuenta_de_billar(conn, dia, mesa, u, "")
        estado = {"estado": "En Juego", "cliente": estado.get("cliente", ""), "minutos": float(minutos_promo),
                  "inicio": datetime.now().isoformat(timespec="seconds"), "acumulado_seg": 0.0, "modo": "bloque",
                  "promo_minutos_cubiertos": float(minutos_promo)}
    elif actual in _ESTADOS_ACTIVOS:
        if estado.get("modo", "bloque") == "abierto":
            raise HTTPException(status_code=409, detail=f"'{mesa}' esta en modo Tiempo abierto. Las Promos solo se aplican a mesas en Bloque fijo.")
        estado["minutos"] = float(estado.get("minutos") or 0) + minutos_promo
        estado["promo_minutos_cubiertos"] = float(estado.get("promo_minutos_cubiertos") or 0) + minutos_promo
        if actual == "TIEMPO AGOTADO":
            estado["estado"] = "En Juego"
        order_id = _cuenta_de_billar(conn, dia, mesa, u, "")
    else:
        raise HTTPException(status_code=409, detail=f"'{mesa}' no esta disponible para aplicar la promo (estado: {actual})")
    _guardar_estado_billar(conn, mesa, estado)
    _escribir_cargo(conn, mesa, order_id, estado)
    return order_id


def _cambiar_estado_billar(conn, mesa: str, nuevo_estado_fn):
    estado = _cargar_estado_billar(conn, mesa)
    if estado.get("estado") not in _ESTADOS_ACTIVOS:
        raise HTTPException(status_code=409, detail=f"{mesa} no tiene el cronometro corriendo")
    estado = nuevo_estado_fn(estado)
    _guardar_estado_billar(conn, mesa, estado)
    return estado


@app.post("/api/billar/{mesa}/pausar")
async def pausar_billar(mesa: str, u: dict = Depends(usuario_de)):
    with get_conn() as conn:
        def pausar(estado):
            if estado["estado"] == "PAUSADO":
                return estado
            estado["acumulado_seg"] = _elapsed_seg(estado)   # congela lo transcurrido (En Juego o TIEMPO AGOTADO)
            estado["inicio"] = None
            estado["estado"] = "PAUSADO"
            return estado
        _cambiar_estado_billar(conn, mesa, pausar)
        resultado = _serializar_billar(conn, mesa)
    await manager.broadcast("billar_actualizado", resultado)
    return resultado


@app.post("/api/billar/{mesa}/reanudar")
async def reanudar_billar(mesa: str, u: dict = Depends(usuario_de)):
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
async def cobrar_billar(mesa: str, u: dict = Depends(usuario_de)):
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
        # como el escritorio (_cobrar): la mesa queda COBRADO conservando su modo y minutos (v15: si piden mas
        # tiempo antes de pagar la cuenta, se reanuda desde ahi)
        estado.update({"estado": "COBRADO", "acumulado_seg": _elapsed_seg(estado), "inicio": None,
                       "ultimas_horas": horas, "ultimo_monto": monto})
        _guardar_estado_billar(conn, mesa, estado)
        resultado = _serializar_billar(conn, mesa)
        resultado["horas_jugadas"] = round(horas, 2)
        resultado["monto_cobrado"] = monto
        resultado["order_id"] = orden["id"] if orden else None
    await manager.broadcast("billar_actualizado", resultado)
    return resultado
