"""v14 -- Productos compuestos (recetas): carga desde la plantilla «Plantilla_recetas_cocina.xlsx» llena por el negocio.

Un plato compuesto (hamburguesa, pepitos, parrilla...) descuenta de inventario sus ingredientes cada vez que se vende.
El motor ya existía (`models.set_product_components`: es el mismo que usa el tobo mixto); aquí solo se LEE la plantilla,
se muestra qué se va a hacer (vista previa) y, si todo está bien, se aplica.

Reglas:
* Nada se inventa: las cantidades salen de la plantilla. Si falta algo, no se aplica y se explica qué falta.
* Los ingredientes son productos de categoría COCINA (no se venden; se controlan en Inventario). Los nuevos se crean y
  su «Stock contado hoy» se carga como STOCK INICIAL; en los que ya existen solo se cambia si ese casillero trae un número.
* Un plato con receta deja de usar su stock propio (se pone en 0): lo que se puede vender sale de los ingredientes.
* Se saca una copia de seguridad de la base antes de aplicar.
* Si se crean los tres pepitos, el «PEPITO» viejo se retira (se desactiva; las ventas viejas siguen en los reportes).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

import models

CAT_COCINA = "COCINA"
CAT_PLATOS = "COMIDA"
UNIDADES = ("UNID", "KG", "LT")
PEPITOS_NUEVOS = ("PEPITO DE LOMITO", "PEPITO DE POLLO", "PEPITO MIXTO")
PEPITO_VIEJO = "PEPITO"
FILA_1 = 5          # primera fila de datos en las tres hojas de la plantilla


class RecetasError(ValueError):
    pass


def _t(v) -> str:
    return "" if v is None else str(v).strip()


def _num(v) -> Optional[float]:
    if v is None or _t(v) == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = _t(v).replace("$", "").replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return float("nan")


# ------------------------------------------------------------------------------------------------- lectura
def leer(ruta) -> dict:
    """Lee las tres hojas de la plantilla (solo las celdas de entrada). Devuelve {'ingredientes', 'platos', 'recetas'}."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(str(ruta), data_only=True)
    except Exception as e:  # noqa: BLE001
        raise RecetasError(f"No se pudo abrir el archivo: {e}")
    for hoja in ("Ingredientes", "Platos", "Recetas"):
        if hoja not in wb.sheetnames:
            raise RecetasError(f"Este no es la plantilla de recetas: falta la hoja «{hoja}».")
    ing, pla, rec = [], [], []
    for fila, r in enumerate(wb["Ingredientes"].iter_rows(min_row=FILA_1, max_col=5, values_only=True), start=FILA_1):
        if _t(r[0]):
            ing.append({"fila": fila, "nombre": _t(r[0]), "unidad": _t(r[1]).upper(), "stock_hoy": _num(r[3]), "costo": _num(r[4])})
    for fila, r in enumerate(wb["Platos"].iter_rows(min_row=FILA_1, max_col=3, values_only=True), start=FILA_1):
        if _t(r[0]):
            pla.append({"fila": fila, "nombre": _t(r[0]), "precio": _num(r[1]), "compuesto": _t(r[2]).lower() in ("sí", "si", "s", "x", "1")})
    for fila, r in enumerate(wb["Recetas"].iter_rows(min_row=FILA_1, max_col=3, values_only=True), start=FILA_1):
        if _t(r[1]) or _t(r[2]):     # las líneas reservadas traen solo el nombre del plato: sin ingrediente ni cantidad no cuentan
            rec.append({"fila": fila, "plato": _t(r[0]), "ingrediente": _t(r[1]), "cantidad": _num(r[2])})
    return {"ingredientes": ing, "platos": pla, "recetas": rec}


# ------------------------------------------------------------------------------------------------- plan
def _activo(conn, categoria: Optional[str], nombre: str):
    sql = "SELECT * FROM products WHERE active=1 AND UPPER(TRIM(name))=?"
    args: list = [nombre.upper()]
    if categoria:
        sql += " AND category=?"
        args.append(categoria)
    return conn.execute(sql + " ORDER BY id", args).fetchone()


def planificar(conn, datos: dict) -> dict:
    """Qué se va a hacer, sin tocar nada. Devuelve:
    problemas (impiden aplicar), avisos, ingredientes (crear/stock/costo), platos (crear/receta), retirar_pepito."""
    problemas: list[str] = []
    avisos: list[str] = []
    ings: dict[str, dict] = {}
    for i in datos["ingredientes"]:
        k = i["nombre"].upper()
        if k in ings:
            problemas.append(f"Hoja Ingredientes, fila {i['fila']}: «{i['nombre']}» está repetido.")
            continue
        fila = _activo(conn, CAT_COCINA, i["nombre"])
        if fila is None:   # v17h: un plato que ya se vende también puede ser ingrediente (tequeños, costilla en el Country Mixto)
            fila = _activo(conn, None, i["nombre"])
        nuevo = fila is None
        if i["unidad"] and i["unidad"] not in UNIDADES:
            problemas.append(f"Hoja Ingredientes, fila {i['fila']}: la unidad de «{i['nombre']}» debe ser UNID, KG o LT.")
        if nuevo and not i["unidad"]:
            problemas.append(f"Hoja Ingredientes, fila {i['fila']}: falta la unidad de «{i['nombre']}» (UNID, KG o LT).")
        if i["stock_hoy"] is not None and (i["stock_hoy"] != i["stock_hoy"] or i["stock_hoy"] < 0):
            problemas.append(f"Hoja Ingredientes, fila {i['fila']}: el stock de «{i['nombre']}» no es un número válido.")
        if i["costo"] is not None and (i["costo"] != i["costo"] or i["costo"] < 0):
            problemas.append(f"Hoja Ingredientes, fila {i['fila']}: el costo de «{i['nombre']}» no es un número válido.")
        if nuevo and i["stock_hoy"] is None:
            avisos.append(f"«{i['nombre']}» es nuevo y no trae «Stock contado hoy»: queda en 0 y los platos que lo usan no se podrán vender hasta que lo cargues.")
        ings[k] = {**i, "nuevo": nuevo, "id": None if nuevo else fila["id"],
                   "stock_actual": None if nuevo else float(fila["stock"] or 0)}

    # recetas agrupadas por plato
    recetas: dict[str, list] = {}
    for r in datos["recetas"]:
        if not r["plato"] or not r["ingrediente"]:
            problemas.append(f"Hoja Recetas, fila {r['fila']}: falta el plato o el ingrediente.")
            continue
        if r["cantidad"] is None or r["cantidad"] != r["cantidad"] or r["cantidad"] <= 0:
            problemas.append(f"Hoja Recetas, fila {r['fila']}: falta la cantidad (o no es mayor que 0) de «{r['ingrediente']}» en «{r['plato']}».")
            continue
        if r["ingrediente"].upper() not in ings:
            problemas.append(f"Hoja Recetas, fila {r['fila']}: «{r['ingrediente']}» no está en la hoja Ingredientes.")
            continue
        lista = recetas.setdefault(r["plato"].upper(), [])
        if any(x["ingrediente"].upper() == r["ingrediente"].upper() for x in lista):
            problemas.append(f"Hoja Recetas, fila {r['fila']}: «{r['ingrediente']}» está dos veces en «{r['plato']}».")
            continue
        lista.append(r)

    platos = []
    for p in datos["platos"]:
        lineas = recetas.get(p["nombre"].upper(), [])
        if not p["compuesto"]:
            if lineas:
                avisos.append(f"«{p['nombre']}» tiene receta pero no está marcado «Sí» en «¿Descuenta por receta?»: se ignora su receta.")
            continue
        if not lineas:
            problemas.append(f"«{p['nombre']}» está marcado «Sí» pero no tiene ninguna línea de receta.")
            continue
        fila = _activo(conn, CAT_PLATOS, p["nombre"])
        if fila is None:
            if p["precio"] is None or p["precio"] != p["precio"] or p["precio"] <= 0:
                problemas.append(f"«{p['nombre']}» es un plato nuevo y necesita precio de venta.")
        platos.append({"nombre": p["nombre"], "precio": p["precio"], "nuevo": fila is None, "id": None if fila is None else fila["id"],
                       "stock_propio": 0.0 if fila is None else float(fila["stock"] or 0), "lineas": lineas})
    nombres_platos = {p["nombre"].upper() for p in datos["platos"]}
    for k in recetas:
        if k not in nombres_platos:
            problemas.append(f"Hay una receta para «{k}», que no está en la hoja Platos.")

    retirar = False
    if all(any(p["nombre"].upper() == n for p in platos) for n in PEPITOS_NUEVOS) and _activo(conn, CAT_PLATOS, PEPITO_VIEJO):
        retirar = True
    if not platos and not problemas:
        problemas.append("La plantilla no trae ningún plato compuesto con receta. Llena la hoja Recetas y marca «Sí» en la hoja Platos.")
    return {"problemas": problemas, "avisos": avisos, "ingredientes": list(ings.values()), "platos": platos, "retirar_pepito": retirar}


def resumen(plan: dict) -> str:
    """Texto corto y claro de la vista previa."""
    L = []
    if plan["problemas"]:
        L.append("NO SE PUEDE APLICAR TODAVÍA. Corrige esto en la plantilla:")
        L += [f"  • {p}" for p in plan["problemas"]]
        return "\n".join(L)
    usados = {l["ingrediente"].upper() for p in plan["platos"] for l in p["lineas"]}
    nuevos = [i for i in plan["ingredientes"] if i["nuevo"]]
    L.append(f"Se van a dejar listos {len(plan['platos'])} plato(s) compuesto(s):")
    for p in plan["platos"]:
        L.append(f"  • {p['nombre']}{' (NUEVO, $%.2f)' % p['precio'] if p['nuevo'] else ''}: " +
                 ", ".join(f"{l['cantidad']:g} {l['ingrediente']}" for l in p["lineas"]))
        if not p["nuevo"] and p["stock_propio"]:
            L.append(f"      su stock propio ({p['stock_propio']:g}) pasa a 0: ahora se vende según los ingredientes.")
    if nuevos:
        L.append(f"Ingredientes nuevos que se crean en COCINA: " + ", ".join(i["nombre"] for i in nuevos))
    cambian = [i for i in plan["ingredientes"] if not i["nuevo"] and i["stock_hoy"] is not None and abs(i["stock_hoy"] - i["stock_actual"]) > 1e-9 and i["nombre"].upper() in usados]
    for i in cambian:
        L.append(f"Stock de {i['nombre']}: {i['stock_actual']:g} -> {i['stock_hoy']:g}")
    if plan["retirar_pepito"]:
        L.append("Se retira el «PEPITO» viejo (los tres pepitos nuevos lo reemplazan).")
    for a in plan["avisos"]:
        L.append(f"AVISO: {a}")
    L.append("Antes de aplicar se guarda una copia de seguridad de la base.")
    return "\n".join(L)


# ------------------------------------------------------------------------------------------------- aplicar
def _copia_de_seguridad(conn) -> Optional[str]:
    try:
        carpeta = Path(models.app_data_dir()) / "respaldos"
        carpeta.mkdir(parents=True, exist_ok=True)
        destino = carpeta / f"antes_de_recetas_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        copia = sqlite3.connect(str(destino))
        try:
            conn.commit()
            conn.backup(copia)
        finally:
            copia.close()
        return str(destino)
    except Exception:  # noqa: BLE001
        return None


def aplicar(conn, plan: dict, usuario: str = "") -> dict:
    """Aplica el plan. Todo o nada. Devuelve {'platos', 'ingredientes_nuevos', 'copia', 'retirado'}."""
    if plan["problemas"]:
        raise RecetasError("La plantilla todavía tiene errores; corrígelos y vuelve a intentar.")
    import v4_inv_datos as inv
    import v12_ajustes as aj
    import v12_valoracion as val
    inv.ensure_schema(conn)
    copia = _copia_de_seguridad(conn)
    nota = "Plantilla de recetas"
    ids: dict[str, int] = {}
    nuevos = 0
    try:
        for i in plan["ingredientes"]:
            if i["nuevo"]:
                pid = models.add_product(conn, CAT_COCINA, i["nombre"], 0, 1, stock_inicial=0)
                nuevos += 1
                aj._anotar(conn, f"receta_ingrediente:{i['nombre']}", f"{i['nombre']} ({i['unidad']}) creado")
            else:
                pid = i["id"]
            ids[i["nombre"].upper()] = pid
            if i["stock_hoy"] is not None:
                aj._fijar_stock(conn, pid, inv.BARRA, i["stock_hoy"], usuario or "RECETAS", nota)
            if i["costo"] is not None:
                val.ensure(conn)
                val.set_costo(conn, pid, i["costo"], usuario)
        for p in plan["platos"]:
            pid = p["id"]
            if pid is None:
                pid = models.add_product(conn, CAT_PLATOS, p["nombre"], p["precio"], 1, stock_inicial=0)
            models.set_product_components(conn, pid, [(ids[l["ingrediente"].upper()], float(l["cantidad"])) for l in p["lineas"]])
            antes = conn.execute("SELECT stock, stock_almacen FROM products WHERE id=?", (pid,)).fetchone()
            conn.execute("UPDATE products SET stock=0, stock_almacen=0 WHERE id=?", (pid,))
            aj._anotar(conn, f"receta:{p['nombre']}", f"{p['nombre']} (id {pid}): " +
                       ", ".join(f"{l['cantidad']:g} {l['ingrediente']}" for l in p["lineas"]) + f"; stock propio {tuple(antes)} -> 0")
        retirado = False
        if plan["retirar_pepito"]:
            viejo = _activo(conn, CAT_PLATOS, PEPITO_VIEJO)
            if viejo is not None:
                abiertas = conn.execute("SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id=oi.order_id WHERE oi.product_id=? AND o.status='ABIERTA'",
                                        (viejo["id"],)).fetchone()[0]
                if not abiertas:
                    models.delete_product(conn, viejo["id"])
                    aj._anotar(conn, "retiro:COMIDA:PEPITO", "PEPITO retirado: lo reemplazan los tres pepitos")
                    retirado = True
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"platos": len(plan["platos"]), "ingredientes_nuevos": nuevos, "copia": copia, "retirado": retirado,
            "pepito_pendiente": bool(plan["retirar_pepito"] and not retirado)}
