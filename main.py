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
        precio_unitario = 0.0  # Fase 1: precio de venta se conecta en Fase 2 (reusa logica de v4_cobro)
        conn.execute(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?, ?, ?, ?)",
            (order_id, req.product_id, req.quantity, precio_unitario),
        )
        orden_actualizada = _serializar_orden(conn, conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    await manager.broadcast("mesa_actualizada", orden_actualizada)
    return orden_actualizada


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
