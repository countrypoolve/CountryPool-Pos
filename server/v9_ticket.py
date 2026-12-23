"""v9 — Ticket «opción E»: detallado por categoría (sin logo).

Un solo constructor de texto para el recibo final y la pre-cuenta (32 columnas, negritas con `**línea**`):

    COUNTRY POOL / BAR & BILLAR
    Cuenta, cliente, mesa, mesero, hora de apertura y de cierre
    CERVEZA            (negrita)
      2 x POLAR NEGRA          $3.00
      Subtotal cerveza         $4.50
    ...
    Consumo / Tiempo billar / TOTAL (negrita) / Bs (según la moneda elegida)
    Pagos, POR PAGAR, propina (la registrada, o la sugerida del 10 %)

No importa `app`: recibe todo por parámetros (igual que v9_extras).
"""
from __future__ import annotations

import sqlite3
import textwrap
from datetime import datetime
from typing import Optional

import models
def fmt_money(v: float) -> str:   # (v4_common)
    return f"${v:,.2f}"


def fmt_bs(v: float) -> str:      # (v4_common)
    return f"Bs {v:,.2f}"

ANCHO = 32
PORCENTAJE_PROPINA = 10
# Datos fiscales del negocio (dados por el cliente el 22/10/2026). Solo se imprimen si texto_ticket(fiscal=True).
RAZON_SOCIAL = "COUNTRY POOL SPORT BAR, C.A."
RIF_NEGOCIO = "J-50766079-6"
NOMBRE_IVA = "IVA"            # nombre del renglón de impuesto en la cuenta (ver v9_factura)
DOMICILIO_FISCAL = "Cr 1 con Calle 6, CC La Segoviana, Nivel 1, Local S/N, Urb. Nueva Segovia, Barquisimeto, Lara"
_ETIQUETAS_PAGO = {
    "EFECTIVO_USD": "Efectivo $",
    "EFECTIVO_BS": "Efectivo Bs",
    "PAGO_MOVIL_BS": "Pago Móvil Bs",
    "PUNTO_VENTA_BS": "Punto de Venta Bs",
    "USDT_ZELLE_USD": "USDT / Zelle $",
    "TARJETA_CREDITO_BS": "Tarjeta Crédito Bs",
}
_PREFIJO_TIEMPO = "Control de tiempo - "


def categoria_de(conn: sqlite3.Connection, nombre: str) -> str:
    """Categoría del producto con ese nombre ('OTROS' si no se encuentra). El cronómetro se muestra como BILLAR."""
    if nombre.startswith(_PREFIJO_TIEMPO):
        return "BILLAR"
    try:
        r = conn.execute("SELECT category FROM products WHERE name = ? LIMIT 1", (nombre,)).fetchone()
        return (r["category"] if r else None) or "OTROS"
    except Exception:
        return "OTROS"


def _hhmm(valor: Optional[str]) -> str:
    try:
        return datetime.strptime(valor[:19], "%Y-%m-%d %H:%M:%S").strftime("%H:%M")
    except Exception:
        return ""


def _ddmm_hhmm(valor: Optional[str]) -> str:
    try:
        return datetime.strptime(valor[:19], "%Y-%m-%d %H:%M:%S").strftime("%d/%m %H:%M")
    except Exception:
        return ""


def _tiene_propina(conn, order_id) -> bool:
    """True si la cuenta ya tiene una propina anotada (cuenta cerrada): el «por pagar» ya no suma el 10 %."""
    try:
        import v4_propinas
        return bool(v4_propinas.de_cuenta(conn, order_id))
    except Exception:
        return False


def _desglosar_iva(monto_con_iva: float, alicuota: float) -> tuple[float, float]:
    """(base_imponible, iva) a partir de un monto que YA incluye el IVA -- no cambia el monto, solo lo desglosa
    (copia local de `v9_factura.desglosar_iva`, para no importar ese módulo desde aquí)."""
    if monto_con_iva <= 0 or alicuota <= 0:
        return monto_con_iva, 0.0
    base = round(monto_con_iva / (1 + alicuota / 100), 2)
    return base, round(monto_con_iva - base, 2)


def texto_ticket(conn: sqlite3.Connection, items: list[tuple[str, float, float]], *, cliente: str = "", mesa: str = "",
                 mesero: str = "", order_id: Optional[int] = None, tasa: float = 0.0, tasa_eur: float = 0.0,
                 moneda: str = "ambos", precuenta: bool = False, ahora: Optional[datetime] = None,
                 fiscal: bool = False, telefono: str = "", factura: Optional[dict] = None,
                 propina_pct: Optional[float] = None) -> str:
    """`items` = [(nombre, cantidad, precio unitario USD, YA CON IVA incluido)]. `moneda`: 'usd' | 'bs' | 'ambos'
    (sin tasa cargada, 'bs' cae en '$'). El IVA nunca se suma ni se guarda como renglón de la cuenta: en todo
    ticket/pre-cuenta/factura se DESGLOSA del total (Base imponible / IVA), con la alícuota de `factura['alicuota']`
    en la factura o la configurada en el sistema (ajustes `factura_iva_alicuota`) en los demás casos."""
    ahora = ahora or datetime.now()
    L = ANCHO
    if moneda == "bs" and tasa <= 0:
        moneda = "usd"
    en_bs = moneda == "bs"

    def monto(v: float) -> str:
        return fmt_bs(v * tasa) if en_bs else fmt_money(v)

    def dos_columnas(izq: str, der: str, negrita: bool = False) -> str:
        espacio = max(1, L - len(izq) - len(der))
        if len(izq) + len(der) + 1 > L:
            izq = izq[: max(1, L - len(der) - 1)]
            espacio = max(1, L - len(izq) - len(der))
        t = izq + " " * espacio + der
        return f"**{t}**" if negrita else t

    if factura:
        fiscal = True
        L_ = [f"**{'FACTURA'.center(L)}**", "(NO FISCAL - PRUEBA)".center(L)]
        L_ += [RAZON_SOCIAL.center(L), f"RIF: {RIF_NEGOCIO}".center(L)]
        L_ += [t.center(L).rstrip() for t in textwrap.wrap(DOMICILIO_FISCAL, L)]
        if telefono:
            L_.append(f"Tel: {telefono}".center(L))
    else:
        L_ = [f"**{'COUNTRY POOL'.center(L)}**"]
        if fiscal:
            L_ += [RAZON_SOCIAL.center(L), f"RIF: {RIF_NEGOCIO}".center(L)]
            L_ += [t.center(L).rstrip() for t in textwrap.wrap(DOMICILIO_FISCAL, L)]
            if telefono:
                L_.append(f"Tel: {telefono}".center(L))
        else:
            L_.append("BAR & BILLAR".center(L))
    if precuenta:
        L_ += [f"**{'PRE-CUENTA'.center(L)}**", "(NO ES FACTURA)".center(L)]
    L_.append("-" * L)

    orden = None
    if order_id:
        try:
            orden = models.get_order(conn, order_id)
        except Exception:
            orden = None
        L_.append(f"Cuenta: #{order_id}")
    if factura:
        c = factura.get("cliente", {})
        L_.insert(len(L_) - (1 if order_id else 0), f"Factura N°: {factura.get('numero', '')}")
        L_.insert(len(L_) - (1 if order_id else 0), f"N° de control: {factura.get('control') or '(pendiente)'}")
        L_ += ["**CLIENTE**", *textwrap.wrap(c.get("nombre") or "-", L)]
        if c.get("rif"):
            L_.append(f"RIF/CI: {c['rif']}")
        if c.get("domicilio"):
            L_ += textwrap.wrap(f"Dir: {c['domicilio']}", L, subsequent_indent="     ")
        if c.get("telefono"):
            L_.append(f"Tel: {c['telefono']}")
    else:
        L_ += textwrap.wrap(f"Cliente: {cliente or '-'}", L, subsequent_indent="  ")
    mm = f"Mesa: {mesa or '-'}" + (f"   Mesero: {mesero}" if mesero else "")
    L_ += [mm] if len(mm) <= L else [f"Mesa: {mesa or '-'}", f"Mesero: {mesero}"]
    abrio = _ddmm_hhmm(orden["created_at"]) if orden else ""
    if factura:
        L_.append(f"Fecha: {ahora.strftime('%d/%m/%Y')}  Hora: {ahora.strftime('%H:%M')}")
    elif precuenta:
        L_.append(f"Abrió: {abrio}  Ahora: {ahora.strftime('%H:%M')}" if abrio else f"Fecha: {ahora.strftime('%d/%m/%Y %H:%M')}")
    else:
        cerro = (_hhmm(orden["closed_at"]) if orden else "") or ahora.strftime("%H:%M")
        L_.append(f"Abrió: {abrio}  Cerró: {cerro}" if abrio else f"Fecha: {ahora.strftime('%d/%m/%Y')}  Hora: {cerro}")
    L_.append("-" * L)

    # --- renglones agrupados por categoría (en el orden en que aparecen) ---
    grupos: dict[str, list[tuple[str, float, float]]] = {}
    total = tiempo = 0.0
    for nombre, qty, precio in items:
        cat = categoria_de(conn, nombre)
        es_tiempo = nombre.startswith(_PREFIJO_TIEMPO)
        if es_tiempo:
            nombre = "Tiempo " + nombre[len(_PREFIJO_TIEMPO):]          # «Tiempo BILLAR 3»
            tiempo += qty * precio
        total += qty * precio
        grupos.setdefault(cat, []).append((nombre, qty, precio))
    for cat, lista in grupos.items():
        L_.append(f"**{cat[:L - 4]}**")
        for nombre, qty, precio in lista:
            m = monto(qty * precio)
            ancho_m = max(len(m), 8)
            ancho_n = max(6, L - len(f"{qty:g} x ") - 1 - ancho_m)
            L_.append(f"{qty:g} x {nombre[:ancho_n]:<{ancho_n}} {m:>{ancho_m}}")
        if len(lista) > 1:
            L_.append(dos_columnas(f"Subtotal {cat.lower()}"[: L - 11], monto(sum(q * p for _, q, p in lista))))
    L_.append("-" * L)

    if tiempo > 0.004:
        L_.append(dos_columnas("Consumo", monto(total - tiempo)))
        L_.append(dos_columnas("Tiempo billar", monto(tiempo)))
    else:
        L_.append(dos_columnas("CONSUMO BASE", monto(total)))
    if factura:
        alicuota = factura.get("alicuota", 16)
    else:
        alicuota = float(models.get_setting(conn, "factura_iva_alicuota", "16") or 16)
    base_imp, iva = _desglosar_iva(total, alicuota)
    mostrar_iva_en_ticket = True
    if not factura:
        mostrar_iva_en_ticket = models.get_setting(conn, "factura_mostrar_iva_ticket", "1") == "1"
    if iva > 0.004 and (factura or mostrar_iva_en_ticket):
        L_.append(dos_columnas("Base imponible", monto(base_imp)))
        L_.append(dos_columnas(f"IVA {alicuota:g}%", monto(iva)))
    L_.append(dos_columnas("TOTAL A LA FECHA" if precuenta else "TOTAL", monto(total), negrita=True))
    if moneda == "ambos" and tasa > 0:
        L_.append(f"{fmt_bs(total * tasa):>{L}}")
        if tasa_eur > 0:
            L_.append(f"{fmt_bs(total * tasa_eur) + ' (€)':>{L}}")
    if moneda != "usd" and tasa > 0:
        L_.append(f"Tasa BCV {tasa:,.2f}" + (f"  EUR {tasa_eur:,.2f}" if tasa_eur > 0 else ""))
    if factura:
        if factura.get("igtf", 0) > 0.004:
            L_.append(dos_columnas(f"IGTF {factura.get('igtf_alicuota', 3):g}% (divisas)", monto(factura["igtf"])))
        if factura.get("retencion", 0) > 0.004:
            L_.append(dos_columnas("Retención IVA 75%", "-" + monto(factura["retencion"])))
            L_.append(dos_columnas("Neto a recibir", monto(total - factura["retencion"]), negrita=True))
    # v13: el 10 % ya calculado -- debajo del total, la línea «+10 %» y el total con el 10 %
    con_propina = total
    if order_id and (_esta_pagada(orden) or _tiene_propina(conn, order_id)):
        propina_pct = None      # cuenta ya cobrada: abajo sale la propina que de verdad se anotó (si la hubo)
    if propina_pct and propina_pct > 0 and total > 0.004:
        import v13_cobro as _v13
        mas = round(_v13.base_servicio(conn, order_id, total) * propina_pct / 100.0, 2)
        con_propina = total + mas
        L_.append(dos_columnas(f"+ {propina_pct:g}% servicio", monto(mas)))
        L_.append(dos_columnas(f"TOTAL CON {propina_pct:g}%", monto(con_propina), negrita=True))
        if moneda == "ambos" and tasa > 0:
            L_.append(f"{fmt_bs(con_propina * tasa):>{L}}")
    L_.append("-" * L)

    # --- pagos / por pagar ---
    pagado = 0.0
    n_antes = len(L_)
    if order_id:
        try:
            for p in models.list_payments(conn, order_id):
                etiqueta = _ETIQUETAS_PAGO.get(p["method"], models.PAYMENT_LABELS.get(p["method"], p["method"]))
                L_.append(dos_columnas(etiqueta, f"{p['amount']:,.2f}"))
                try:   # v13: la comisión que va dentro del pago con tarjeta
                    import v13_cobro
                    _com = v13_cobro.comision_de_pago(conn, p["id"])
                    if _com > 0.004:
                        L_.append(dos_columnas(f"  incluye comisión {v13_cobro.PCT_COMISION:g}%", f"{_com:,.2f}"))
                except Exception:
                    pass
            pagado = float(models.total_pagado_usd(conn, order_id, tasa or 0.0))
        except Exception:
            pass
        resta = max(con_propina - pagado, 0.0)
        if resta > 0.004 and (pagado > 0.004 or precuenta or not _esta_pagada(orden)):
            L_.append(dos_columnas("POR PAGAR", monto(resta)))
    if len(L_) > n_antes:           # solo si hubo pagos o saldo
        L_.append("-" * L)

    # --- propina: la registrada, o la sugerida ---
    registrada = False
    if order_id:
        try:
            import v4_propinas
            # En el ticket final NUNCA sale el nombre del mesero ni la propina de sobrante: solo, si se cobró, el «Servicio 10%»
            # (anónimo, un solo renglón). El detalle por mesero queda en Propinas y en el Cierre del día.
            servicio = sum(float(pr["monto_usd"]) for pr in v4_propinas.de_cuenta(conn, order_id)
                           if "al cobrar" in str(pr.get("nota") or "").lower())
            if servicio > 0.004:
                registrada = True
                L_.append(dos_columnas(f"Servicio {PORCENTAJE_PROPINA}%", "$" + format(servicio, ",.2f")))
        except Exception:
            pass

    if factura:
        L_ += ["Documento de prueba, sin".center(L), "validez fiscal.".center(L)]
    elif precuenta:
        L_ += ["Este papel es solo un detalle".center(L), "de lo consumido hasta ahora.".center(L)]
    else:
        L_.append("¡Gracias por su visita!".center(L))
    return "\n".join(L_)


def _esta_pagada(orden) -> bool:
    try:
        return orden is not None and orden["status"] == models.STATUS_PAGADA
    except Exception:
        return False
