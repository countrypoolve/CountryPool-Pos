"""Arranque del servidor web con las MISMAS activaciones que la edicion RELEASE de la app de escritorio.

La app de escritorio, al iniciar (app.py, v17h), cambia en memoria el comportamiento de varias funciones de `models`:
cada pago en Bs se convierte con SU tasa (v12_tasa), existe el metodo «Tarjeta de Credito (Bs)» con su comision y el
cierre la muestra aparte (v13_cobro), el sobrante explicado como propina cuenta como declarado al cerrar el dia
(v4_propinas), los licores llevan stock (v12_ajustes), etc. Si el servidor usara `models` "de fabrica", calcularia
distinto que el escritorio. Este modulo repite esas activaciones, en el mismo orden que app.py.

Importarlo UNA vez, antes de usar `models` (main.py lo hace al cargar).
"""
from __future__ import annotations

import sqlite3

import models
import models_ext
import v4_inv_datos
import v12_ajustes
import v12_tasa
import v13_cobro
import v4_propinas
import v9_referencias
import control_ops
import movimientos_datos
import cupo_datos
import auditoria_conteo_datos
import v4_promos

# --- igual que app.py (V12 / V17 / V13 = True en RELEASE) -------------------------------------------------------------
v12_ajustes.activar_stock_licores()                           # los licores llevan stock; el descorche sigue sin stock
v4_inv_datos.TRAGOS_POR_BOTELLA = v12_ajustes.TRAGOS_POR_BOTELLA
v4_inv_datos.VINCULAR_SERVICIO = True                         # v17b
v4_inv_datos.SEPARAR_TRAGOS = True                            # v17b
v12_tasa.ACTIVO = True
v12_tasa.instalar()                                           # cada pago guarda / usa su propia tasa
v13_cobro.ACTIVO = True
v13_cobro.activar()                                           # va DESPUES de v12_tasa.instalar(), como en app.py
v4_propinas.instalar_cierre()                                 # sobrante explicado = declarado al cerrar el dia
v4_promos.instalar_cancelacion()                              # cancelar una cuenta devuelve el stock de sus promos


def ensure_tablas(conn: sqlite3.Connection) -> None:
    """Las mismas tablas auxiliares que crea el escritorio al iniciar (solo CREATE TABLE IF NOT EXISTS).
    OJO: NO se llama v12_ajustes.ensure(): ademas de crear su tabla hace migraciones de DATOS (mover productos de
    categoria, receta del tobo mixto, inventario inicial). Esas son de la app de escritorio, que ya las aplico."""
    models_ext.ensure_schema(conn)
    control_ops.ensure(conn)
    v12_tasa.ensure(conn)
    v4_inv_datos.ensure_schema(conn)
    v4_propinas.ensure_schema(conn)
    v13_cobro.ensure(conn)
    v9_referencias.ensure(conn)
    movimientos_datos.ensure(conn)
    auditoria_conteo_datos.ensure(conn)
    v4_promos.ensure_schema(conn)   # igual que PromocionesTab al iniciar (migrar_legadas solo corre una vez)
