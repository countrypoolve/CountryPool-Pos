"""v17b -- Leer la «Plantilla de inventario diario» ya llena y aplicar el conteo (pedido de COUNTRY POOL, 19/11/2026).

La plantilla (herramientas/gen_plantilla_conteo.py) tiene:
* hoja «Barra»: desde la fila 6, columna A = producto, D = Contado Barra, G = Contado Almacén.
* hoja «Cocina»: desde la fila 6, columna A = producto, D = Contado (stock de cocina, que el programa guarda como «Barra»).
Lo que se deja en blanco NO se cuenta (no es cero). Los nombres tienen que ser los del programa.

`leer()` no cambia nada: arma la vista previa (qué cambia, qué no se encontró). `aplicar()` usa el MISMO mecanismo que la
ventana «Conteo» (`models.aplicar_conteo_fisico`: deja el stock exactamente en lo contado y lo anota como CONTEO FÍSICO).
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Optional

import models
import v4_inv_datos as inv
from cupo_datos import normalizar   # (copia de v4_interaccion.normalizar)

FILA_INICIO = 6
HOJAS = {"Barra": (("D", inv.BARRA), ("G", inv.ALMACEN)), "Cocina": (("D", inv.BARRA),)}


class PlantillaError(ValueError):
    pass


def _num(v) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        raise PlantillaError(f"«{v}» no es un número")


def _fecha(v) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v or "").strip()


def leer(conn, archivo) -> dict:
    """Vista previa del conteo. {'fecha', 'contado_por', 'cambios': [...], 'iguales': n, 'no_encontrados': [...],
    'errores': [...], 'conteos': [(product_id, barra|None, almacen|None)]}."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(Path(archivo), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        raise PlantillaError(f"No se pudo abrir el archivo: {e}")
    faltan = [h for h in HOJAS if h not in wb.sheetnames]
    if len(faltan) == len(HOJAS):
        raise PlantillaError("El archivo no tiene las hojas «Barra» ni «Cocina»: no parece la plantilla de inventario diario.")
    productos = {normalizar(f["nombre"]): f for f in inv.snapshot(conn)}
    por_id: dict[int, dict] = {}
    no_encontrados, errores = [], []
    fecha = contado_por = ""
    for hoja, columnas in HOJAS.items():
        if hoja not in wb.sheetnames:
            continue
        ws = wb[hoja]
        if not fecha:
            fecha = _fecha(ws["B2"].value)
        if not contado_por:
            contado_por = str(ws["B3"].value or "").strip()
        letras = {"A": 0, "D": 3, "G": 6}
        for i, fila in enumerate(ws.iter_rows(min_row=FILA_INICIO, max_col=7, values_only=True), start=FILA_INICIO):
            nombre = fila[0] if fila else None
            if nombre is None or not str(nombre).strip():
                continue
            valores = {}
            for col, ubic in columnas:
                try:
                    n = _num(fila[letras[col]] if len(fila) > letras[col] else None)
                except PlantillaError as e:
                    errores.append(f"{hoja}, fila {i} ({nombre}): {e}")
                    continue
                if n is None:
                    continue
                if n < 0:
                    errores.append(f"{hoja}, fila {i} ({nombre}): el conteo no puede ser negativo")
                    continue
                valores[ubic] = n
            if not valores:
                continue      # fila de categoría o producto no contado
            p = productos.get(normalizar(str(nombre)))
            if p is None:
                no_encontrados.append(f"{hoja}, fila {i}: «{str(nombre).strip()}»")
                continue
            d = por_id.setdefault(p["id"], {"p": p, inv.BARRA: None, inv.ALMACEN: None})
            for ubic, n in valores.items():
                if d[ubic] is not None and abs(d[ubic] - n) > 1e-9:
                    errores.append(f"{p['nombre']}: aparece dos veces con conteos distintos ({d[ubic]:g} y {n:g})")
                d[ubic] = n
    wb.close()
    cambios, iguales, conteos = [], 0, []
    for pid, d in por_id.items():
        p = d["p"]
        conteos.append((pid, d[inv.BARRA], d[inv.ALMACEN]))
        for ubic, sistema in ((inv.BARRA, p["barra"]), (inv.ALMACEN, p["almacen"])):
            if d[ubic] is None:
                continue
            dif = round(d[ubic] - sistema, 3)
            if abs(dif) < 1e-9:
                iguales += 1
            else:
                cambios.append({"id": pid, "producto": p["nombre"], "grupo": p.get("grupo", p["categoria"]),
                                "ubicacion": "Barra" if ubic == inv.BARRA else "Almacén", "sistema": sistema,
                                "contado": d[ubic], "diferencia": dif})
    cambios.sort(key=lambda c: (c["grupo"], c["producto"], c["ubicacion"]))
    return {"fecha": fecha, "contado_por": contado_por, "cambios": cambios, "iguales": iguales,
            "no_encontrados": no_encontrados, "errores": errores, "conteos": conteos}


def aplicar(conn, vista: dict, usuario: str) -> dict:
    """Deja el stock en lo contado (solo lo que se contó), con el mismo mecanismo de la ventana «Conteo»."""
    if vista.get("errores"):
        raise PlantillaError("Corrige primero los errores de la plantilla.")
    if not vista.get("conteos"):
        raise PlantillaError("La plantilla no tiene ningún producto contado.")
    desde = inv.ultimo_movimiento_id(conn)
    r = models.aplicar_conteo_fisico(conn, vista["conteos"])
    nota = "Conteo desde plantilla de inventario diario" + (f" del {vista['fecha']}" if vista.get("fecha") else "") + \
           (f" · contado por {vista['contado_por']}" if vista.get("contado_por") else "")
    inv.registrar_autoria(conn, desde, usuario, nota)
    try:   # v17h: auditoría esperado / contado / ventas
        import auditoria_conteo_datos as aud   # (servidor: parte de datos de v17h_auditoria)
        r = dict(r) if isinstance(r, dict) else {"resultado": r}
        r["auditoria"] = aud.registrar(conn, vista["conteos"], desde, usuario)
    except Exception:  # noqa: BLE001 -- el conteo ya quedó aplicado; el informe nunca lo debe tumbar
        pass
    return r
