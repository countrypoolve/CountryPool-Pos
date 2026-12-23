"""Copia de las FUNCIONES PURAS de v4_cobro.py de la app de escritorio (sin la ventana de Tkinter):
calcular_saldo, tasas_de_cuenta, monto_para_pagar_resto, previsualizar, registrar_pago...
Asi el servidor web registra los pagos exactamente igual (comision de tarjeta v13, tasa propia v12, referencia v9).
"""
from __future__ import annotations

import math
from typing import Optional

import models
import models_ext

TOLERANCIA = 0.01  # misma tolerancia del POS (diff > 0.01 = sobra/falta)



# ---------------------------------------------------------------------------
# Funciones puras
# ---------------------------------------------------------------------------

def sanear_monto(texto: str) -> str:
    """Deja solo un numero valido de captura: digitos y un unico separador
    decimal ('.', la ',' se acepta y se convierte), maximo 2 decimales y sin
    ceros a la izquierda ('007' -> '7', '0.5' se conserva)."""
    t = (texto or "").replace(",", ".")
    salida, punto = [], False
    for ch in t:
        if ch.isdigit():
            salida.append(ch)
        elif ch == "." and not punto:
            punto = True
            salida.append(ch)
    t = "".join(salida)
    ent, sep, dec = t.partition(".")
    if len(ent) > 1:
        ent = ent.lstrip("0") or "0"
    return ent + sep + dec[:2]


def parse_monto(texto: str) -> Optional[float]:
    """Texto de captura -> float, o None si esta vacio / no es numero ('.' solo)."""
    t = (texto or "").strip().replace(",", ".")
    if not t or t == ".":
        return None
    try:
        return float(t)
    except ValueError:
        return None


def moneda_de_metodo(metodo: str) -> str:
    """'BS' o 'USD' segun models.PAYMENT_CURRENCY."""
    return models.PAYMENT_CURRENCY.get(metodo, "USD")


def tasas_de_cuenta(conn, order_id: int) -> tuple[float, float]:
    """(BCV, EUR) de la cuenta: las de SU dia (days.exchange_rate*); lo que el dia
    no tenga se completa con las vigentes de hoy (igual que el POS)."""
    order = models.get_order(conn, order_id)
    bcv = eur = 0.0
    if order is not None:
        day = conn.execute("SELECT * FROM days WHERE id = ?", (order["day_id"],)).fetchone()
        if day is not None:
            bcv = float(day["exchange_rate"] or 0)
            eur = float(day["exchange_rate_eur"] or 0)
    if bcv <= 0 or eur <= 0:
        v_bcv, v_eur = models_ext.tasas_vigentes(conn)
        bcv = bcv if bcv > 0 else v_bcv
        eur = eur if eur > 0 else v_eur
    return bcv, eur


def calcular_saldo(conn, order_id: int) -> dict:
    """Estado de cobro de la cuenta.

    {total_usd, pagado_usd, falta_usd, sobra_usd, bcv, eur, cuadrada, estado}
    * pagado_usd: models.total_pagado_usd con la tasa BCV del dia de la cuenta.
    * falta_usd / sobra_usd: >0 solo si la diferencia supera la tolerancia (0.01).
    * estado: 'FALTA' | 'CUADRADA' | 'SOBRA'.
    """
    bcv, eur = tasas_de_cuenta(conn, order_id)
    total = float(models.order_total_usd(conn, order_id))
    pagado = float(models.total_pagado_usd(conn, order_id, bcv))
    dif = total - pagado
    falta = dif if dif > TOLERANCIA else 0.0
    sobra = -dif if dif < -TOLERANCIA else 0.0
    estado = "FALTA" if falta > 0 else ("SOBRA" if sobra > 0 else "CUADRADA")
    return {
        "total_usd": total, "pagado_usd": pagado, "falta_usd": falta, "sobra_usd": sobra,
        "bcv": bcv, "eur": eur, "cuadrada": estado == "CUADRADA", "estado": estado,
    }


def convertir_monto(monto: float, de: str, a: str, tasa: float) -> Optional[float]:
    """Convierte entre 'USD' y 'BS' con `tasa` (Bs por $). None si hace falta tasa."""
    if de == a:
        return monto
    if tasa <= 0:
        return None
    return monto * tasa if (de == "USD" and a == "BS") else monto / tasa


def equivalente_usd(monto: float, moneda: str, bcv: float) -> Optional[float]:
    """Cuantos $ abona un pago de `monto` en `moneda` (los Bs a tasa BCV, como el POS)."""
    return convertir_monto(monto, moneda, "USD", bcv)


def monto_para_pagar_resto(falta_usd: float, metodo: str, bcv: float, tasa_calc: Optional[float] = None) -> Optional[float]:
    """Monto (en la moneda del METODO) que salda lo que falta.

    * Metodo en $: lo que falta, redondeado a centavos.
    * Metodo en Bs: falta * tasa de la calculadora (BCV por defecto, o la EUR si
      el cajero la eligio), redondeado HACIA ARRIBA al centimo para no dejar
      residuos. Con tasa EUR el pago queda por encima de lo que falta a tasa BCV
      (queda como sobrante: es la practica del negocio, ver POS).
    * None si no hay tasa para convertir. 0.0 si no falta nada.
    """
    if falta_usd <= TOLERANCIA:
        return 0.0
    if moneda_de_metodo(metodo) == "USD":
        return round(falta_usd + 1e-9, 2)
    tasa = tasa_calc if (tasa_calc and tasa_calc > 0) else bcv
    if not tasa or tasa <= 0:
        return None
    return math.ceil(falta_usd * tasa * 100 - 1e-6) / 100


def previsualizar(saldo: dict, monto: float, metodo: str, tasa_propia: Optional[float] = None, comision_usd: float = 0.0) -> dict:
    """Como quedaria la cuenta si se registra `monto` (moneda del metodo):
    {abono_usd, resultado: 'FALTA'|'CUADRADA'|'SOBRA', diferencia_usd} (>0 falta, <0 sobra
    en 'diferencia_usd' se devuelve siempre en positivo).
    `tasa_propia` (v12): si el pago en Bs se toma con su propia tasa, abona monto / esa tasa."""
    abono = equivalente_usd(monto, moneda_de_metodo(metodo), tasa_propia if (tasa_propia and tasa_propia > 0) else saldo["bcv"])
    if abono is None:
        return {"abono_usd": None, "resultado": "SIN_TASA", "diferencia_usd": 0.0}
    abono -= max(float(comision_usd or 0), 0.0)      # v13: la comisión de la tarjeta no abona a la cuenta
    dif = saldo["total_usd"] - (saldo["pagado_usd"] + abono)
    if dif > TOLERANCIA:
        return {"abono_usd": abono, "resultado": "FALTA", "diferencia_usd": dif}
    if dif < -TOLERANCIA:
        return {"abono_usd": abono, "resultado": "SOBRA", "diferencia_usd": -dif}
    return {"abono_usd": abono, "resultado": "CUADRADA", "diferencia_usd": 0.0}


def vuelto_info(saldo: dict) -> dict:
    """Vuelto a dar cuando sobra: {usd, bs_bcv, bs_eur} (0 / None si no sobra o no hay tasa)."""
    s = saldo["sobra_usd"]
    return {
        "usd": s,
        "bs_bcv": s * saldo["bcv"] if (s and saldo["bcv"] > 0) else None,
        "bs_eur": s * saldo["eur"] if (s and saldo["eur"] > 0) else None,
    }


def registrar_pago(conn, order_id: int, metodo: str, monto: float, referencia: str = "",
                   tasa_propia: Optional[float] = None, usuario: str = "") -> dict:
    """Valida y registra un pago (models.add_payment); devuelve el saldo nuevo.
    Lanza ValueError (datos invalidos / sin tasa), models.EstadoInvalidoError o
    models.DiaCerradoError (reglas de models).
    `tasa_propia` (v12): tasa con que se toma ESTE pago en Bs (queda guardada con el pago)."""
    if metodo not in models.PAYMENT_CURRENCY:
        raise ValueError("Selecciona un metodo de pago.")
    if monto is None or monto <= 0:
        raise ValueError("Ingresa un monto mayor a cero.")
    en_bs = moneda_de_metodo(metodo) == "BS"
    propia = float(tasa_propia) if (en_bs and tasa_propia and tasa_propia > 0) else None
    bcv = 0.0
    if en_bs:
        bcv, _ = tasas_de_cuenta(conn, order_id)
        if bcv <= 0 and propia is None:
            raise ValueError("Falta cargar la tasa BCV del dia: sin ella no se puede descontar un pago en Bs.")
    comision = None
    import v13_cobro
    if v13_cobro.ACTIVO and metodo == v13_cobro.METODO:   # v13: tarjeta de crédito -> comisión sobre el consumo que cubre este pago
        tasa_val = propia if propia is not None else bcv
        falta_consumo = calcular_saldo(conn, order_id)["falta_usd"]
        base_bs, com_bs = v13_cobro.comision_de(float(monto), falta_consumo, tasa_val, v13_cobro.PCT_COMISION)
        if com_bs > 0:
            comision = (v13_cobro.PCT_COMISION, base_bs, com_bs, tasa_val)
    pago_id = models.add_payment(conn, order_id, metodo, float(monto))
    if comision is not None:
        v13_cobro.guardar_comision(conn, pago_id, order_id, *comision)
    if propia is not None and abs(propia - bcv) > 1e-6:   # v12: este pago abona monto / su propia tasa
        import v12_tasa
        v12_tasa.guardar(conn, pago_id, order_id, propia, bcv, usuario)
    if referencia:   # v9 (PRUEBA): referencia del pago móvil / punto / Zelle
        import v9_referencias
        v9_referencias.guardar(conn, pago_id, referencia)
    return calcular_saldo(conn, order_id)

