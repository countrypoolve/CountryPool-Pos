"""Impresión de tickets desde el servidor web, en la impresora térmica conectada a la PC donde corre el servidor.

Es el MISMO método que usa el escritorio (app.py: imprimir_ticket_gdi_texto): texto real por el driver de Windows
(GDI), con Consolas en negrita y el tamaño calculado para que las 32 columnas del ticket entren en el rollo de 58mm.
La impresora es la de la configuración `impresora_tickets` (la misma llave del escritorio) o, si no hay, la
predeterminada de Windows. Nunca imprime en impresoras virtuales (PDF, XPS, OneNote, Fax).

A diferencia del escritorio, aquí no hay ventanas: si algo falla se lanza ImpresionError con un mensaje claro y la
pantalla web lo muestra (y deja ver el ticket en pantalla).
"""
from __future__ import annotations

import sqlite3
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

TICKET_ANCHO_COLUMNAS = 32
SETTING_IMPRESORA = "impresora_tickets"
SETTING_AUTO = "web_imprimir_al_cerrar"

_IMPRESORAS_VIRTUALES_CONOCIDAS = (
    "microsoft print to pdf",
    "microsoft xps document writer",
    "onenote",
    "fax",
    "enviar a onenote",
)

_LOG = Path(__file__).with_name("impresion_web.log")


class ImpresionError(Exception):
    pass


def _log(mensaje: str) -> None:
    try:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='milliseconds')} | {mensaje}\n")
    except Exception:
        pass


def _setting(conn: sqlite3.Connection, clave: str, defecto: str = "") -> str:
    fila = conn.execute("SELECT value FROM settings WHERE key = ?", (clave,)).fetchone()
    return (fila[0] if fila else defecto) or defecto


def disponible() -> tuple[bool, str]:
    """(se puede imprimir aqui, motivo si no)."""
    if not sys.platform.startswith("win"):
        return False, "El servidor no está corriendo en Windows: solo se puede ver el ticket en pantalla."
    try:
        import win32print  # noqa: F401
        import win32ui  # noqa: F401
    except Exception:
        return False, "Falta instalar pywin32 en la PC del servidor: py -3.12 -m pip install pywin32"
    return True, ""


def impresoras() -> list[str]:
    ok, _ = disponible()
    if not ok:
        return []
    import win32print
    try:
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        return sorted({p[2] for p in win32print.EnumPrinters(flags)})
    except Exception:
        return []


def impresora_configurada(conn: sqlite3.Connection) -> str:
    nombre = _setting(conn, SETTING_IMPRESORA).strip()
    if nombre:
        return nombre
    ok, _ = disponible()
    if not ok:
        return ""
    import win32print
    try:
        return win32print.GetDefaultPrinter() or ""
    except Exception:
        return ""


def auto_al_cerrar(conn: sqlite3.Connection) -> bool:
    return _setting(conn, SETTING_AUTO, "0") == "1"


def imprimir(conn: sqlite3.Connection, texto: str, nombre_impresora: Optional[str] = None) -> str:
    """Imprime el ticket y devuelve el nombre de la impresora usada. Lanza ImpresionError si no se pudo."""
    ok, motivo = disponible()
    if not ok:
        raise ImpresionError(motivo)
    import win32con
    import win32print  # noqa: F401
    import win32ui

    # las marcas **negrita** del escritorio no se imprimen
    lineas = []
    for linea in texto.split("\n"):
        s = linea.strip()
        if s.startswith("**") and s.endswith("**") and len(s) > 4:
            i1, i2 = linea.find("**"), linea.rfind("**")
            linea = linea[:i1] + linea[i1 + 2:i2] + linea[i2 + 2:]
        lineas.append(linea)

    nombre = (nombre_impresora or impresora_configurada(conn)).strip()
    if not nombre:
        raise ImpresionError("No hay impresora de tickets configurada ni impresora predeterminada en Windows.")
    if nombre.lower() in _IMPRESORAS_VIRTUALES_CONOCIDAS:
        raise ImpresionError(f'"{nombre}" es una impresora virtual (no tiene papel). En Configuración elige la '
                             "impresora térmica de 58mm.")
    _log("=" * 60)
    _log(f"[WEB/GDI] {len(lineas)} lineas -> {nombre!r}")
    try:
        dc = win32ui.CreateDC()
        dc.CreatePrinterDC(nombre)
        ancho_px = dc.GetDeviceCaps(win32con.HORZRES)
        alto_px = dc.GetDeviceCaps(win32con.VERTRES)
        if ancho_px <= 0 or alto_px <= 0:
            raise ImpresionError(f"El driver de {nombre} reportó un área imprimible inválida.")
        margen_px = max(2, ancho_px // 40)
        ancho_util_px = max(1, ancho_px - 2 * margen_px)
        ancho_char_px = max(1, ancho_util_px // TICKET_ANCHO_COLUMNAS)
        alto_fuente_px = max(6, int(ancho_char_px / 0.6))
        interlineado_px = max(alto_fuente_px + 2, int(alto_fuente_px * 1.3))
        fuente = win32ui.CreateFont({"name": "Consolas", "height": -alto_fuente_px, "weight": 700,
                                     "pitch and family": win32con.FIXED_PITCH | win32con.FF_MODERN})
        dc.SelectObject(fuente)
        dc.StartDoc("Recibo COUNTRY POOL")
        dc.StartPage()
        dc.SelectObject(fuente)
        y = margen_px
        for linea in lineas:
            if y > alto_px - interlineado_px:
                dc.EndPage()
                dc.StartPage()
                dc.SelectObject(fuente)
                y = margen_px
            dc.TextOut(margen_px, y, linea)
            y += interlineado_px
        dc.EndPage()
        dc.EndDoc()
        _log("[WEB/GDI] OK")
        return nombre
    except ImpresionError:
        raise
    except Exception as e:
        _log("[WEB/GDI] ERROR\n" + traceback.format_exc())
        raise ImpresionError(f"No se pudo imprimir en {nombre}: {e}. Revisa que esté encendida, con papel y conectada.")
