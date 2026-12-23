"""Copia de la parte de DATOS de v12_reportes.py («Reporte general» de inventario: ventas, costo, stock, sugerido), sin pantallas."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Optional

import models
import v4_inv_datos as inv
import valoracion_datos as val


SENTINELA = val.SENTINELA


# ============================================================================ datos
def costo_efectivo(conn, product_id: int, costos: dict, _prof: int = 0) -> Optional[float]:
    """Costo por unidad en USD. Propio si lo tiene; si es TOBO (hijo) = costo del producto base × multiplicador;
    si es combo = suma del costo de sus componentes. None si falta algún dato."""
    if product_id in costos:
        return costos[product_id]
    if _prof > 3:
        return None
    p = conn.execute("SELECT parent_product_id, multiplier FROM products WHERE id=?", (product_id,)).fetchone()
    if p is not None and p[0]:
        base = costo_efectivo(conn, p[0], costos, _prof + 1)
        return None if base is None else base * float(p[1] or 1)
    comps = models.get_product_components(conn, product_id)
    if comps:
        total = 0.0
        for c in comps:
            cc = costo_efectivo(conn, c["component_product_id"], costos, _prof + 1)
            if cc is None:
                return None
            total += cc * float(c["quantity"])
        return total
    return None


def ventas_del_periodo(conn, desde: str, hasta: str) -> list[dict]:
    """Unidades e ingreso por producto vendido (cuentas pagadas y cuentas a crédito, sin canceladas ni unidas)."""
    rows = conn.execute(
        "SELECT oi.product_id AS pid, p.name AS nombre, p.category AS categoria, p.stock AS stock, "
        "SUM(oi.quantity) AS unidades, SUM(oi.quantity * oi.unit_price) AS ingreso "
        "FROM order_items oi JOIN orders o ON o.id = oi.order_id JOIN days d ON d.id = o.day_id "
        "JOIN products p ON p.id = oi.product_id "
        "WHERE d.the_date >= ? AND d.the_date <= ? AND (o.status = 'PAGADA' OR (o.status = 'ABIERTA' AND o.es_credito = 1)) "
        "GROUP BY oi.product_id", (desde, hasta)).fetchall()
    return [dict(r) for r in rows if float(r["stock"] or 0) < SENTINELA]   # fuera el renglón IVA (stock «sin límite»)


def generar(conn, desde: str, hasta: str, dias_objetivo: int = 7) -> dict:
    """Arma todas las secciones del reporte. No escribe nada en la base."""
    val.ensure(conn)
    tasa = val.tasa_bcv(conn)
    calc = val.CostoCalc(conn)   # costo real; si falta: derivado (TOBO/combo) o estimado (% promedio × precio)
    v = val.valoracion(conn, tasa, estimar=True)
    cons = inv.consumo(conn, desde, hasta, dias_objetivo)

    # --- por agotarse / a reponer
    orden = {"AGOTADO": 0, "SIN_BARRA": 1, "BAJO": 2, "OK": 3}
    reponer = []
    for f in cons["filas"]:
        if f["estado"] == "OK" and f["sugerido"] <= 0:
            continue
        costo, origen = calc.costo(f["id"])
        reponer.append({**f, "costo": costo, "costo_origen": origen, "costo_compra": (f["sugerido"] * costo) if costo is not None else None})
    reponer.sort(key=lambda r: (orden[r["estado"]], r["cobertura_dias"] if r["cobertura_dias"] is not None else 1e9, r["nombre"]))

    # --- ganancia por producto
    ganancia = []
    for r in ventas_del_periodo(conn, desde, hasta):
        costo, origen = calc.costo(r["pid"])
        ing = float(r["ingreso"] or 0)
        if costo is None and calc.pct is not None and float(r["unidades"] or 0) > 0 and ing > 0:   # producto ya inactivo: usa su precio promedio vendido
            costo, origen = ing / float(r["unidades"]) * calc.pct, "estimado"
        cst = None if costo is None else costo * float(r["unidades"] or 0)
        g = None if cst is None else ing - cst
        ganancia.append({"id": r["pid"], "nombre": r["nombre"], "categoria": r["categoria"], "unidades": float(r["unidades"] or 0),
                         "ingreso": ing, "costo": costo, "costo_origen": origen, "costo_total": cst, "ganancia": g,
                         "margen": (g / ing) if (g is not None and ing > 0) else None})
    ganancia.sort(key=lambda r: (r["ganancia"] is None, -(r["ganancia"] or 0), r["nombre"]))

    # --- conteo físico y pérdidas
    mer = inv.mermas(conn, desde, hasta)
    por: dict[int, dict] = {}

    def fila(pid, nombre, categoria):
        return por.setdefault(pid, {"id": pid, "nombre": nombre, "categoria": categoria, "faltante": 0.0, "sobrante": 0.0, "perdidas": 0.0})
    for m in mer["conteos"]:
        d = fila(m["product_id"], m["producto"], m["categoria"])
        if m["delta"] < 0:
            d["faltante"] += -m["delta"]
        else:
            d["sobrante"] += m["delta"]
    for m in mer["perdidas"]:
        fila(m["product_id"], m["producto"], m["categoria"])["perdidas"] += -m["delta"]
    conteo = []
    for d in por.values():
        costo, origen = calc.costo(d["id"])
        d["costo"] = costo
        d["costo_origen"] = origen
        d["valor_perdido"] = None if costo is None else (d["faltante"] + d["perdidas"]) * costo   # lo que se perdió (no se resta lo sobrante)
        d["valor_sobrante"] = None if costo is None else d["sobrante"] * costo
        conteo.append(d)
    conteo.sort(key=lambda d: (d["valor_perdido"] is None, -(d["valor_perdido"] or 0), d["nombre"]))

    # --- resumen
    ing = sum(g["ingreso"] for g in ganancia)
    con_costo = [g for g in ganancia if g["ganancia"] is not None]
    gan = sum(g["ganancia"] for g in con_costo)
    ing_cc = sum(g["ingreso"] for g in con_costo)
    comp = sum(r["costo_compra"] for r in reponer if r["costo_compra"] is not None)
    perd = sum(d["valor_perdido"] for d in conteo if d["valor_perdido"] is not None)
    sobr = sum(d["valor_sobrante"] for d in conteo if d["valor_sobrante"] is not None)
    resumen = {
        "desde": desde, "hasta": hasta, "dias": cons["dias"], "dias_objetivo": dias_objetivo, "tasa": tasa,
        "inv_costo": v["totales"]["costo"], "inv_venta": v["totales"]["venta"], "inv_sin_costo": v["totales"]["sin_costo"],
        "ventas": ing, "ganancia": gan, "margen": (gan / ing_cc) if ing_cc > 0 else None,
        "productos_sin_costo_vendidos": len(ganancia) - len(con_costo),
        "pct_estimado": calc.pct, "vendidos_estimados": sum(g["costo_origen"] == "estimado" for g in con_costo),
        "inv_estimados": v["totales"]["estimados"],
        "n_reponer": len(reponer), "n_agotados": sum(r["estado"] == "AGOTADO" for r in reponer),
        "compra_estimada": comp, "reponer_sin_costo": sum(r["costo_compra"] is None and r["sugerido"] > 0 for r in reponer),
        "perdida_valor": perd, "sobrante_valor": sobr, "generado": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    return {"resumen": resumen, "reponer": reponer, "ganancia": ganancia, "conteo": conteo}


def _origen(o: str) -> str:
    return {"real": "Real", "estimado": "Estimado (% promedio)"}.get(o, "Sin costo")


def exportar_excel(path: str, rep: dict) -> None:
    """Un Excel con una hoja por sección (con $ y Bs)."""
    import openpyxl
    from openpyxl.styles import Font

    r = rep["resumen"]
    t = r["tasa"]
    wb = openpyxl.Workbook()

    def hoja(titulo, cab, filas, primera=False):
        ws = wb.active if primera else wb.create_sheet()
        ws.title = titulo
        ws.append([f"{titulo}  ·  {r['desde']} a {r['hasta']}  ·  Tasa BCV {t:.4f} Bs/USD  ·  generado {r['generado']}"])
        ws.append(cab)
        for c in ws[2]:
            c.font = Font(bold=True)
        for f in filas:
            ws.append(f)
        for i in range(len(cab)):
            ws.column_dimensions[chr(65 + i)].width = 34 if i == 0 else 15
        ws.freeze_panes = "A3"

    def nz(x, d=2):
        return None if x is None else round(x, d)
    hoja("Resumen", ["Concepto", "USD", "Bs"], [
        ["Inventario a costo", nz(r["inv_costo"]), nz(r["inv_costo"] * t)],
        ["Inventario a precio de venta", nz(r["inv_venta"]), nz(r["inv_venta"] * t)],
        ["Ventas del periodo", nz(r["ventas"]), nz(r["ventas"] * t)],
        ["Ganancia del periodo (productos con costo)", nz(r["ganancia"]), nz(r["ganancia"] * t)],
        ["Compra estimada para reponer", nz(r["compra_estimada"]), nz(r["compra_estimada"] * t)],
        ["Valor de faltantes y pérdidas", nz(r["perdida_valor"]), nz(r["perdida_valor"] * t)],
        ["Valor de sobrantes de conteo", nz(r["sobrante_valor"]), nz(r["sobrante_valor"] * t)]], primera=True)
    hoja("Por reponer", ["Producto", "Estado", "Barra", "Almacén", "Mín. barra", "Vendido", "Días que alcanza", "Comprar", "Costo unit. USD", "Costo compra USD", "Costo compra Bs", "Origen del costo"],
         [[f["nombre"], f["estado"], f["barra"], f["almacen"], f["min_barra"] or None, f["vendido"], nz(f["cobertura_dias"], 1), f["sugerido"],
           nz(f["costo"], 4), nz(f["costo_compra"]), nz(None if f["costo_compra"] is None else f["costo_compra"] * t),
           _origen(f["costo_origen"])] for f in rep["reponer"]])
    hoja("Ganancia", ["Producto", "Categoría", "Unidades", "Ingreso USD", "Costo unit. USD", "Costo total USD", "Ganancia USD", "Ganancia Bs", "Margen %", "Origen del costo"],
         [[g["nombre"], g["categoria"], g["unidades"], nz(g["ingreso"]), nz(g["costo"], 4), nz(g["costo_total"]), nz(g["ganancia"]),
           nz(None if g["ganancia"] is None else g["ganancia"] * t), None if g["margen"] is None else round(g["margen"] * 100, 1),
           _origen(g["costo_origen"])] for g in rep["ganancia"]])
    hoja("Conteo y pérdidas", ["Producto", "Faltante (conteo)", "Sobrante (conteo)", "Pérdidas (merma, rotura…)", "Valor perdido USD", "Valor perdido Bs", "Valor sobrante USD"],
         [[d["nombre"], d["faltante"], d["sobrante"], d["perdidas"], nz(d["valor_perdido"]),
           nz(None if d["valor_perdido"] is None else d["valor_perdido"] * t), nz(d["valor_sobrante"])] for d in rep["conteo"]])
    wb.save(path)


# ============================================================================ pantalla
