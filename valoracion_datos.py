"""Copia de la parte de DATOS de v12_valoracion.py (valoracion de inventario y costos), sin pantallas."""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Optional

import v4_inv_datos as inv
from cupo_datos import normalizar   # (copia de v4_interaccion.normalizar)



SENTINELA = 1e8


# ============================================================================ datos
def ensure(conn: sqlite3.Connection) -> None:
    inv.ensure_schema(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS producto_costos (product_id INTEGER PRIMARY KEY, costo_usd REAL NOT NULL, "
                 "actualizado TEXT, usuario TEXT)")
    conn.commit()


def costos(conn) -> dict[int, float]:
    ensure(conn)
    return {r[0]: float(r[1]) for r in conn.execute("SELECT product_id, costo_usd FROM producto_costos")}


def set_costo(conn, product_id: int, costo: Optional[float], usuario: str = "") -> None:
    """Guarda el costo en USD (0 es válido). `None` borra el costo."""
    ensure(conn)
    if costo is None:
        conn.execute("DELETE FROM producto_costos WHERE product_id=?", (product_id,))
    else:
        if not math.isfinite(costo) or costo < 0:
            raise ValueError("El costo debe ser un número igual o mayor que 0.")
        conn.execute("INSERT INTO producto_costos(product_id, costo_usd, actualizado, usuario) VALUES (?,?,?,?) "
                     "ON CONFLICT(product_id) DO UPDATE SET costo_usd=excluded.costo_usd, actualizado=excluded.actualizado, "
                     "usuario=excluded.usuario", (product_id, round(float(costo), 6), datetime.now().isoformat(timespec="seconds"), usuario))
    conn.commit()


EDITOR_ABIERTO = False   # 🧪 PRUEBA: costos con campos ABIERTOS (ventana «Editar costos» y casilla en el panel de Existencias)


def leer_costo(txt) -> Optional[float]:
    """Texto de una casilla de costo -> número (o None si está vacía = «sin costo»). Acepta coma o punto. ValueError si no sirve."""
    t = str(txt if txt is not None else "").strip().replace("$", "").replace(" ", "").replace(",", ".")
    if t == "":
        return None
    try:
        v = float(t)
    except ValueError:
        raise ValueError("no es un número")
    if not math.isfinite(v) or v < 0:
        raise ValueError("debe ser 0 o más")
    return v


def guardar_costos(conn, cambios: dict, usuario: str = "") -> int:
    """Guarda varios costos de una vez: {product_id: costo o None (= borrar)}. Si alguno no es válido, no guarda ninguno."""
    limpios = {}
    for pid, c in cambios.items():
        if c is not None and (not math.isfinite(float(c)) or float(c) < 0):
            raise ValueError("El costo debe ser un número igual o mayor que 0.")
        limpios[int(pid)] = None if c is None else float(c)
    for pid, c in limpios.items():
        set_costo(conn, pid, c, usuario)
    return len(limpios)


def tasa_bcv(conn) -> float:
    r = conn.execute("SELECT exchange_rate FROM days WHERE exchange_rate > 0 ORDER BY the_date DESC, id DESC LIMIT 1").fetchone()
    return float(r[0]) if r else 0.0


def porcentaje_promedio(propios: dict, precios: dict, unidades: dict) -> Optional[float]:
    """% costo/venta promedio de los productos que SÍ tienen costo, ponderado por cantidad en stock
    (si ninguno tiene stock, promedio simple). None si todavía no hay ningún costo real."""
    num = den = 0.0
    ratios = []
    for pid, c in propios.items():
        pr = precios.get(pid) or 0.0
        if pr <= 0 or c <= 0:
            continue
        w = unidades.get(pid, 0.0)
        num += w * c
        den += w * pr
        ratios.append(c / pr)
    if den > 0:
        pct = num / den
    elif ratios:
        pct = sum(ratios) / len(ratios)
    else:
        return None
    return min(max(pct, 0.0), 1.0)


class CostoCalc:
    """Costo por unidad de cada producto: REAL (el que se escribió), DERIVADO (TOBO = base × multiplicador; combo = suma de
    componentes) o ESTIMADO (precio de venta × % de costo promedio). `costo(pid)` -> (valor | None, origen)."""

    def __init__(self, conn, estimar: bool = True):
        ensure(conn)
        self.conn = conn
        self.propios = costos(conn)
        cat = inv.catalogo(conn)
        self.precios = {f["id"]: f["precio"] for f in cat}
        unid = {f["id"]: max(0.0, f["barra"]) + max(0.0, f["almacen"]) for f in cat
                if f["tipo"] == "stock" and max(f["barra"], f["almacen"]) < SENTINELA}
        self.pct = porcentaje_promedio(self.propios, self.precios, unid) if estimar else None
        self._cache: dict[int, tuple[Optional[float], str]] = {}

    def costo(self, pid: int, _prof: int = 0) -> tuple[Optional[float], str]:
        if pid in self.propios:
            return self.propios[pid], "real"
        if pid in self._cache:
            return self._cache[pid]
        res: tuple[Optional[float], str] = (None, "")
        if _prof <= 3:
            import models
            p = self.conn.execute("SELECT parent_product_id, multiplier FROM products WHERE id=?", (pid,)).fetchone()
            if p is not None and p[0]:
                base, o = self.costo(p[0], _prof + 1)
                if base is not None:
                    res = (base * float(p[1] or 1), o)
            else:
                comps = models.get_product_components(self.conn, pid)
                if comps:
                    total, orig = 0.0, "real"
                    for c in comps:
                        cc, o = self.costo(c["component_product_id"], _prof + 1)
                        if cc is None:
                            total = None
                            break
                        total += cc * float(c["quantity"])
                        if o == "estimado":
                            orig = "estimado"
                    if total is not None:
                        res = (total, orig)
            if res[0] is None and self.pct is not None and (self.precios.get(pid) or 0) > 0:
                res = (self.precios[pid] * self.pct, "estimado")
        self._cache[pid] = res
        return res


def valoracion(conn, tasa: Optional[float] = None, estimar: bool = False) -> dict:
    """Filas por producto con stock propio y totales en USD y Bs. Con `estimar`, los productos sin costo usan el costo estimado."""
    ensure(conn)
    tasa = tasa_bcv(conn) if tasa is None else tasa
    cs = costos(conn)
    calc = CostoCalc(conn, estimar=True) if estimar else None
    filas, t = [], {"costo": 0.0, "venta": 0.0, "sin_costo": 0, "n": 0, "unidades": 0.0, "estimados": 0,
                    "pct": calc.pct if calc else None}
    for f in inv.catalogo(conn):
        if f["tipo"] != "stock" or max(f["barra"], f["almacen"]) >= SENTINELA:   # 1e9 = «sin límite» (p. ej. el renglón IVA)
            continue
        unid = max(0.0, f["barra"]) + max(0.0, f["almacen"])
        costo, venta = cs.get(f["id"]), f["precio"]
        origen = "real" if costo is not None else ""
        if costo is None and calc is not None:
            costo, origen = calc.costo(f["id"])
        vc = unid * (costo or 0.0)
        vv = unid * venta
        filas.append({"id": f["id"], "categoria": f["categoria"], "nombre": f["nombre"], "barra": f["barra"], "almacen": f["almacen"],
                      "unidades": unid, "costo": costo, "costo_origen": origen, "precio": venta, "valor_costo": vc, "valor_venta": vv,
                      "margen": ((venta - costo) / venta) if (costo is not None and venta > 0) else None})
        t["costo"] += vc
        t["venta"] += vv
        t["unidades"] += unid
        t["n"] += 1
        t["sin_costo"] += costo is None
        t["estimados"] += origen == "estimado"
    t["ganancia"] = t["venta"] - t["costo"]
    t["margen"] = (t["ganancia"] / t["venta"]) if t["venta"] > 0 else None
    t["tasa"] = tasa
    for k in ("costo", "venta", "ganancia"):
        t[k + "_bs"] = t[k] * tasa
    return {"filas": filas, "totales": t}


def exportar_excel(path: str, val: dict) -> None:
    """Hoja con costo (editable, para volver a importar), venta y valores en USD y Bs, más una fila de totales."""
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Valoración"
    t = val["totales"]
    ws.append(["Valoración del inventario", None, None, None, None, None, None, f"Tasa BCV: {t['tasa']:.4f} Bs/USD"])
    ws.append(["Categoría", "Producto", "Stock Barra", "Stock Almacén", "Unidades", "Costo USD", "Precio venta USD",
               "Valor costo USD", "Valor venta USD", "Valor costo Bs", "Valor venta Bs", "Margen %", "Costo estimado USD"])
    for c in ws[2]:
        c.font = Font(bold=True)
    tasa = t["tasa"]
    for f in val["filas"]:
        real = f["costo"] if f.get("costo_origen", "real" if f["costo"] is not None else "") == "real" else None   # solo el costo REAL se puede re-importar
        est = f["costo"] if real is None else None
        ws.append([f["categoria"], f["nombre"], f["barra"], f["almacen"], f["unidades"], real, f["precio"],
                   round(f["valor_costo"], 2), round(f["valor_venta"], 2), round(f["valor_costo"] * tasa, 2),
                   round(f["valor_venta"] * tasa, 2), None if f["margen"] is None else round(f["margen"] * 100, 1),
                   None if est is None else round(est, 4)])
    ws.append([])
    ws.append(["TOTAL", None, None, None, t["unidades"], None, None, round(t["costo"], 2), round(t["venta"], 2),
               round(t["costo_bs"], 2), round(t["venta_bs"], 2), None if t["margen"] is None else round(t["margen"] * 100, 1)])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for i, w in enumerate([26, 34, 12, 14, 10, 11, 16, 15, 15, 15, 15, 10, 16]):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = "A3"
    wb.save(path)


_ALIAS_COSTO = {"costo usd", "costo ($)", "costo $", "costo", "costo unitario"}


def _es_col_costo(c) -> bool:
    return normalizar(str(c or "")) in _ALIAS_COSTO


def importar_excel(conn, path: str, usuario: str = "") -> dict:
    """Lee la columna «Costo USD» de un Excel exportado y guarda los costos. Devuelve conteos y los nombres no encontrados."""
    import openpyxl

    ws = openpyxl.load_workbook(path, data_only=True).active
    filas = list(ws.iter_rows(values_only=True))
    ini = next((i for i, r in enumerate(filas) if r and any(_es_col_costo(c) for c in r)), None)
    if ini is None:
        raise ValueError("No encontré la columna de costo («Costo ($)» o «Costo USD»). Usa la plantilla o el Excel que se exporta desde el programa.")
    enc = [normalizar(str(c or "")) for c in filas[ini]]
    if "producto" not in enc:
        raise ValueError("No encontré la columna «Producto» en el archivo.")
    ic, ip = enc.index("categoria") if "categoria" in enc else None, enc.index("producto")
    ik = next(i for i, c in enumerate(filas[ini]) if _es_col_costo(c))
    por_clave, por_nombre = {}, {}
    for f in inv.catalogo(conn):
        por_clave[(normalizar(f["categoria"]), normalizar(f["nombre"]))] = f["id"]
        por_nombre.setdefault(normalizar(f["nombre"]), []).append(f["id"])
    r = {"actualizados": 0, "sin_costo": 0, "no_encontrados": [], "invalidos": []}
    for fila in filas[ini + 1:]:
        if not fila or not fila[ip] or str(fila[ip]).strip().upper() == "TOTAL":
            continue
        nom = normalizar(str(fila[ip]))
        pid = por_clave.get((normalizar(str(fila[ic] or "")), nom)) if ic is not None else None
        if pid is None and len(por_nombre.get(nom, [])) == 1:
            pid = por_nombre[nom][0]
        if pid is None:
            r["no_encontrados"].append(str(fila[ip]))
            continue
        v = fila[ik]
        if v is None or str(v).strip() == "":
            r["sin_costo"] += 1
            continue
        try:
            set_costo(conn, pid, float(str(v).replace(",", ".")), usuario)
            r["actualizados"] += 1
        except (ValueError, TypeError):
            r["invalidos"].append(str(fila[ip]))
    return r


# ============================================================================ edición en la misma línea
