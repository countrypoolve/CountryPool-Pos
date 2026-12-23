"""Copia de la parte de CALCULO de v4_gastos.py (reporte de Cuentas por Pagar por categoria), sin el panel de Tkinter."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Iterable, Optional

import models_ext

ESTADO_PAGADA = "PAGADA"
NOMBRES_DIA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

# --------------------------------------------------------------------------- períodos
def rango_preset(preset: str, hoy: str) -> tuple[str, str]:
    """(desde, hasta) ISO para 'hoy' | 'semana' | 'mes' | 'mes_anterior' tomando `hoy` (YYYY-MM-DD).
    La semana va de lunes a hoy (el alquiler se genera los lunes)."""
    d = datetime.strptime(hoy, "%Y-%m-%d").date()
    if preset == "hoy":
        return hoy, hoy
    if preset == "semana":
        return (d - timedelta(days=d.weekday())).isoformat(), hoy
    if preset == "mes":
        return d.replace(day=1).isoformat(), hoy
    if preset == "mes_anterior":
        ultimo = d.replace(day=1) - timedelta(days=1)
        return ultimo.replace(day=1).isoformat(), ultimo.isoformat()
    raise ValueError(preset)


def _val(g, k, default=None):
    try:
        v = g[k]
    except (KeyError, IndexError):
        return default
    return default if v is None else v


# --------------------------------------------------------------------------- cálculo
def resumir(gastos: Iterable, categorias: list[tuple[str, str]]) -> dict:
    """Agrupa `gastos` (filas de models.list_gastos) por categoría y por día.

    Devuelve un dict con:
      categorias: [{clave, label, n, pagado_usd, pendiente_usd, total_usd, pagado_bs, pendiente_bs, total_bs, pct}]
      dias: [{fecha, por_cat:{clave:{usd,bs}}, total_usd, total_bs, n}]  (ordenados por fecha)
      totales: {n, pagado_usd, pendiente_usd, total_usd, pagado_bs, pendiente_bs, total_bs}
      sin_tasa: cantidad de gastos sin tasa BCV (no suman en Bs)
    """
    cats: "OrderedDict[str, dict]" = OrderedDict()

    def nueva(clave: str, label: str) -> dict:
        return {"clave": clave, "label": label, "n": 0, "pagado_usd": 0.0, "pendiente_usd": 0.0,
                "total_usd": 0.0, "pagado_bs": 0.0, "pendiente_bs": 0.0, "total_bs": 0.0, "pct": 0.0}

    for clave, label in categorias:
        cats[clave] = nueva(clave, label)
    dias: "OrderedDict[str, dict]" = OrderedDict()
    tot = {"n": 0, "pagado_usd": 0.0, "pendiente_usd": 0.0, "total_usd": 0.0,
           "pagado_bs": 0.0, "pendiente_bs": 0.0, "total_bs": 0.0}
    sin_tasa = 0

    for g in sorted(gastos, key=lambda x: (str(_val(x, "fecha", "")), int(_val(x, "id", 0) or 0))):
        clave = _val(g, "categoria", "OTROS") or "OTROS"
        if clave not in cats:
            cats[clave] = nueva(clave, clave.replace("_", " ").capitalize())
        usd = float(_val(g, "monto_usd", 0.0) or 0.0)
        tasa = models_ext.tasa_bs_gasto(g)  # alquiler automático (USDT): tasa Binance; resto: BCV
        if tasa > 0:
            bs = usd * tasa
        else:
            bs, sin_tasa = 0.0, sin_tasa + 1
        pagado = _val(g, "estado", "") == ESTADO_PAGADA
        c = cats[clave]
        c["n"] += 1
        c["total_usd"] += usd
        c["total_bs"] += bs
        c["pagado_usd" if pagado else "pendiente_usd"] += usd
        c["pagado_bs" if pagado else "pendiente_bs"] += bs
        tot["n"] += 1
        tot["total_usd"] += usd
        tot["total_bs"] += bs
        tot["pagado_usd" if pagado else "pendiente_usd"] += usd
        tot["pagado_bs" if pagado else "pendiente_bs"] += bs
        fecha = str(_val(g, "fecha", ""))
        d = dias.setdefault(fecha, {"fecha": fecha, "por_cat": {}, "total_usd": 0.0, "total_bs": 0.0, "n": 0})
        pc = d["por_cat"].setdefault(clave, {"usd": 0.0, "bs": 0.0, "sin_tasa": 0})
        pc["usd"] += usd
        pc["bs"] += bs
        if tasa <= 0:
            pc["sin_tasa"] += 1
        d["total_usd"] += usd
        d["total_bs"] += bs
        d["n"] += 1

    for c in cats.values():
        c["pct"] = (c["total_usd"] / tot["total_usd"]) if tot["total_usd"] > 0 else 0.0
    return {"categorias": list(cats.values()), "dias": list(dias.values()), "totales": tot, "sin_tasa": sin_tasa}


def etiqueta_dia(fecha: str) -> str:
    try:
        d = datetime.strptime(fecha, "%Y-%m-%d").date()
        return f"{NOMBRES_DIA[d.weekday()]} {d.strftime('%d/%m')}"
    except ValueError:
        return fecha


