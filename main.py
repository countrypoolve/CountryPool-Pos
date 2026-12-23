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
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

try:
    import models  # reutiliza el modulo ya probado de la app de escritorio (models.pyc)
    import v13_cobro    # servicio 10%: pct_de_cuenta / base_servicio / fijar_pct
    import v4_propinas  # registra el servicio 10% como fondo aparte, trazado al mesero
    DEFAULT_DB_PATH = models.DB_PATH
except Exception:
    DEFAULT_DB_PATH = None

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


@app.on_event("startup")
def _startup():
    conn = sqlite3.connect(DB_PATH)
    try:
        v4_propinas.ensure_schema(conn)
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
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Dia de negocio abierto
# ---------------------------------------------------------------------------
def _dia_abierto(conn) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT id, the_date, exchange_rate FROM days WHERE closed = 0 ORDER BY id DESC LIMIT 1"
    ).fetchone()


@app.get("/api/dia-actual")
def dia_actual():
    with get_conn() as conn:
        dia = _dia_abierto(conn)
    if not dia:
        return {"abierto": False}
    return {"abierto": True, "id": dia["id"], "fecha": dia["the_date"], "tasa": dia["exchange_rate"]}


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
        cur = conn.execute(
            """INSERT INTO orders (day_id, user_id, cliente, mesa, mesero, status, created_at, es_credito)
               VALUES (?, ?, ?, ?, ?, 'ABIERTA', ?, 0)""",
            (dia["id"], req.user_id, req.cliente, req.mesa, req.mesero, datetime.now().isoformat(timespec="seconds")),
        )
        order_id = cur.lastrowid
        orden = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_abierta", orden)
    return orden


class AgregarItemRequest(BaseModel):
    product_id: int
    quantity: float


@app.post("/api/mesas/{order_id}/items")
async def agregar_item(order_id: int, req: AgregarItemRequest):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        producto = conn.execute("SELECT * FROM products WHERE id = ? AND active = 1", (req.product_id,)).fetchone()
        if not producto:
            raise HTTPException(status_code=404, detail="Producto no encontrado")
        dia = _dia_abierto(conn)
        as_of = dia["the_date"] if dia else None
        precio_unitario = models.get_current_price(conn, req.product_id, as_of)
        conn.execute(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?, ?, ?, ?)",
            (order_id, req.product_id, req.quantity, precio_unitario),
        )
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


@app.delete("/api/mesas/{order_id}/items/{item_id}")
async def quitar_item(order_id: int, item_id: int):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        item = conn.execute("SELECT id FROM order_items WHERE id = ? AND order_id = ?", (item_id, order_id)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Ese renglon no existe en esta cuenta")
        conn.execute("DELETE FROM order_items WHERE id = ?", (item_id,))
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


# ---------------------------------------------------------------------------
# Cobro: servicio 10%, pagos, cierre de cuenta
# ---------------------------------------------------------------------------
# Reutiliza la misma logica ya probada de la app de escritorio:
# v13_cobro.pct_de_cuenta / base_servicio (que mesa paga servicio y cuanto),
# v4_propinas.registrar (deja el 10% como "SERVICIO" aparte, trazado al mesero,
# tal como se definio con el negocio: el billar SI paga servicio igual que el
# resto), models.add_payment / models.cerrar_cuenta.
TOLERANCIA = 0.01


def _detalle_cobro(conn, order_id: int, orden_row) -> dict:
    total_usd = sum(r["quantity"] * r["unit_price"] for r in conn.execute(
        "SELECT quantity, unit_price FROM order_items WHERE order_id = ?", (order_id,)))
    mesero = (orden_row["mesero"] or "").strip()
    pct = v13_cobro.pct_de_cuenta(conn, order_id) if mesero else 0
    base = v13_cobro.base_servicio(conn, order_id, total_usd)
    servicio_usd = round(base * pct / 100.0, 2) if pct else 0.0
    total_con_servicio = round(total_usd + servicio_usd, 2)
    pagado = sum(r["amount"] for r in conn.execute(
        "SELECT amount FROM payments WHERE order_id = ?", (order_id,)))
    return {
        "order_id": order_id, "mesero": mesero, "pct_servicio": pct,
        "total_usd": round(total_usd, 2), "servicio_usd": servicio_usd,
        "total_con_servicio": total_con_servicio, "pagado_usd": round(pagado, 2),
        "falta_usd": round(max(0.0, total_con_servicio - pagado), 2),
        "pagos": [dict(r) for r in conn.execute(
            "SELECT id, method, amount, created_at FROM payments WHERE order_id = ?", (order_id,))],
    }


@app.get("/api/mesas/{order_id}/cobro")
def ver_cobro(order_id: int):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada")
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
        models.add_payment(conn, order_id, req.method, req.amount)
        detalle = _detalle_cobro(conn, order_id, orden)
    await manager.broadcast("cobro_actualizado", detalle)
    return detalle


class CerrarCuentaRequest(BaseModel):
    usuario: str = ""


@app.post("/api/mesas/{order_id}/cerrar")
async def cerrar_cuenta(order_id: int, req: CerrarCuentaRequest):
    with get_conn() as conn:
        orden = conn.execute("SELECT * FROM orders WHERE id = ? AND status='ABIERTA'", (order_id,)).fetchone()
        if not orden:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada o ya cerrada")
        detalle = _detalle_cobro(conn, order_id, orden)
        if detalle["falta_usd"] > TOLERANCIA:
            raise HTTPException(
                status_code=409,
                detail=f"Faltan {detalle['falta_usd']:.2f} por pagar antes de cerrar la cuenta",
            )
        dia = _dia_abierto(conn)
        try:
            models.cerrar_cuenta(conn, order_id)
        except (models.EstadoInvalidoError, models.DiaCerradoError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        if detalle["servicio_usd"] > TOLERANCIA and detalle["mesero"]:
            v4_propinas.registrar(
                conn, order_id, v4_propinas.SERVICIO, detalle["servicio_usd"], v4_propinas.USD,
                dia["exchange_rate"] if dia else 0.0, detalle["mesero"], usuario=req.usuario,
                nota=f"Servicio {detalle['pct_servicio']:g}% al cobrar",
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
            cur = conn.execute(
                """INSERT INTO orders (day_id, user_id, cliente, mesa, mesero, status, created_at, es_credito)
                   VALUES (?, ?, ?, ?, '', 'ABIERTA', ?, 0)""",
                (dia["id"], req.user_id, req.cliente, mesa, datetime.now().isoformat(timespec="seconds")),
            )
            order_id = cur.lastrowid
        else:
            order_id = orden["id"]
        estado = {"estado": "En Juego", "cliente": req.cliente, "minutos": 0.0,
                  "inicio": datetime.now().isoformat(timespec="seconds"),
                  "acumulado_seg": 0.0, "modo": "abierto", "promo_minutos_cubiertos": 0.0}
        _guardar_estado_billar(conn, mesa, estado)
        if pid:
            models.actualizar_cargo_billar(conn, order_id, pid, 0.0)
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
