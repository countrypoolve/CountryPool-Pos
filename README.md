# CountryPoolPOS Web - Fase 1 (backend + sincronizacion en vivo)

Primer paso de la migracion a web con datos compartidos en tiempo real
entre dispositivos (barra + remoto), sin depender de escritorio remoto.

## Que incluye esta fase

- `server/main.py`: servidor (FastAPI) que lee y escribe la MISMA base
  de datos SQLite que ya usa la app de escritorio (mismo esquema:
  users, products, days, orders, order_items, payments...). No se
  inventa un esquema nuevo.
- `server/models.pyc`, `models_ext.py`, etc.: copiados del codigo de
  escritorio para poder reutilizar la logica ya probada en las
  siguientes fases (cobro, servicio 10%, propinas) en vez de
  reescribirla desde cero en JavaScript.
- `web/index.html`: pagina de prueba minima - login por PIN y lista de
  mesas abiertas, que se actualiza SOLA por WebSocket cuando otro
  dispositivo abre o cambia una cuenta. Esto es justo lo que probamos:
  que varios dispositivos vean lo mismo en vivo.
- Lo que falta (Fases 2 en adelante): cobro real (precios, servicio
  10%, propinas, descuentos), agregar/quitar productos desde la
  interfaz, cierre de cuentas, reportes, inventario, nomina, etc.

## Como correrlo

```bash
cd server
pip install -r requirements.txt
# apunte a la base de datos real de la app de escritorio, o a una copia:
export COUNTRYPOOL_DB=/ruta/a/country_pool_pos.db
uvicorn main:app --host 0.0.0.0 --port 8000
```

Luego abra `web/index.html` en el navegador (o sirvalo con cualquier
servidor estatico) y cambie la linea `const API = location.origin;`
por la direccion del servidor si no estan en el mismo origen.

Desde cualquier dispositivo en la misma red (celular, tablet, otra PC)
se puede entrar a `http://<ip-del-servidor>:8000` y ver las mismas
mesas en tiempo real.

## Importante sobre la base de datos

Este servidor LEE Y ESCRIBE la base de datos real. Para probarlo sin
riesgo, use una copia (`cp country_pool_pos.db copia_prueba.db`) antes
de apuntar `COUNTRYPOOL_DB` a ella. Antes de usarlo con datos reales de
produccion, hay que decidir como evitar que la app de escritorio y este
servidor escriban la misma base al mismo tiempo (eso se resuelve en
Fase 1 completa, aqui solo se dejo el mecanismo base funcionando).

## Siguiente paso

Fase 2: conectar la logica real de cobro (precios de venta, servicio
10%, propinas, descuentos) reutilizando los modulos ya probados de la
app de escritorio, y una interfaz completa para agregar/quitar
productos y cobrar desde el navegador.

## Fase 2 (parcial): billar con cronometro

Ya incluido en `server/main.py`:
- `GET /api/billar` - estado de las 4 mesas de billar (Disponible / En Juego / PAUSADO / COBRADO), con el monto que llevan acumulado.
- `POST /api/billar/{mesa}/iniciar` - abre la cuenta si hace falta y arranca el cronometro.
- `POST /api/billar/{mesa}/pausar` y `/reanudar`.
- `POST /api/billar/{mesa}/cobrar` - detiene el cronometro y deja el monto final cargado en la cuenta (igual que `models.actualizar_cargo_billar` en la app de escritorio).

Usa la MISMA regla de cobro que la app de escritorio (bloques de 30 min,
redondeo hacia arriba, minimo 1 bloque al arrancar) y el mismo lugar de
almacenamiento (`settings.billar_estado_<MESA>`), asi que es compatible
si en algun momento corren las dos apps en paralelo.

**Pendiente (no incluido todavia):** modo "bloque" (prepago de minutos
fijos) y minutos cubiertos por una Promo - la app de escritorio los
soporta, esta version web por ahora solo el modo de tiempo abierto
(el que se usa a diario). Falta tambien la pantalla web para
iniciar/pausar/cobrar (por ahora son solo los endpoints; agregar
precios de venta reales, servicio 10% y pantalla de cobro completa
sigue en la Fase 2).

## Fase 2 (continuacion): pantalla del billar

`web/index.html` ya trae la seccion "Billar con cronometro": tarjetas
para BILLAR 1-4 con el tiempo corriendo en vivo (se actualiza cada
segundo en el navegador, sin golpear el servidor), el monto que llevan
acumulado, y botones Iniciar / Pausar / Reanudar / Cobrar. Cuando
cualquier dispositivo hace una accion, los demas lo ven reflejado al
instante por WebSocket.

## Fase 2 (continuacion): cobro real, servicio 10% y cierre de cuenta

Ya probado de punta a punta contra la base de datos real:

- `POST /api/mesas/{id}/items` ahora usa el precio de venta REAL del
  producto (`models.get_current_price`, el mismo historial de precios
  que usa la app de escritorio) en vez del precio en $0 de la Fase 1.
- `DELETE /api/mesas/{id}/items/{item_id}` - quitar un producto de la cuenta.
- `GET /api/mesas/{id}/cobro` - total, servicio %, total con servicio,
  pagos registrados y lo que falta.
- `POST /api/mesas/{id}/servicio` - cambiar el % de servicio de esa cuenta
  (10% por defecto, igual que la app de escritorio).
- `POST /api/mesas/{id}/pagos` - registrar un pago (acepta pagos
  parciales/divididos entre varios metodos).
- `POST /api/mesas/{id}/cerrar` - cierra la cuenta (rechaza si falta por
  pagar) y deja el servicio 10% registrado como fondo aparte trazado al
  mesero, exactamente igual que hace la app de escritorio
  (`v4_propinas.registrar` con motivo "SERVICIO 10%").

`web/index.html` ya tiene la pantalla completa: abrir mesa, agregar/quitar
productos con precio real, panel de cobro con servicio editable, registrar
pago(s) y cerrar la cuenta - todo sincronizado en vivo entre dispositivos.

**Pendiente para cerrar la Fase 2 del todo:** comision de tarjeta de
credito (hoy el metodo TARJETA se registra como un pago mas, sin el
calculo de comision que tiene la app de escritorio), propinas/redondeo
cuando el cliente paga de mas (sobrante), dividir cuenta entre varias
personas, y reportes/cierre del dia.

## Un solo servidor para todo

Ya no hace falta abrir `web/index.html` por separado: al correr
`uvicorn main:app`, la pagina principal se sirve directo desde
`http://<ip-del-servidor>:8000/`. Desde cualquier celular o PC en la
misma red WiFi, entrando a esa direccion ya se puede usar.

## Requisito: Python 3.12

`server/models.pyc` (la logica de la app de escritorio) esta compilado para
Python 3.12 y solo carga con esa version. En Windows:

```
py install 3.12
cd server
py -3.12 -m pip install -r requirements.txt
set COUNTRYPOOL_DB=C:\ruta\a\copia.db
py -3.12 -m uvicorn main:app --host 0.0.0.0 --port 8000
```

## Fase 2: dia de negocio, inventario, controles y pagos reales

- **Mismas reglas que el escritorio RELEASE** (`server/runtime_release.py`):
  al arrancar, el servidor activa lo mismo que activa la app de escritorio
  (tasa propia por pago, metodo tarjeta de credito y su comision en el
  cierre, sobrante explicado como declarado al cerrar el dia, stock de
  licores). Sin esto, la web calcularia distinto que el escritorio.
- **Inventario**: agregar/quitar productos pasa SIEMPRE por
  `models.create_open_order` / `models.update_open_order` (las mismas del
  escritorio): descuenta y repone stock (tobos contra la unidad incluidos) y
  rechaza si no hay existencia. Cancelar una cuenta repone el stock.
- **Operaciones controladas** (igual que v12_control en RELEASE): quitar
  productos y cancelar cuenta piden motivo y, si no eres administrador, el
  PIN de un administrador; quedan en `auditoria_operaciones` (la pestana
  Auditoria del escritorio las muestra).
- **Pagos reales**: solo los metodos del escritorio (`PAGO_MOVIL_BS`,
  `PUNTO_VENTA_BS`, `EFECTIVO_BS`, `EFECTIVO_USD`, `USDT_ZELLE_USD`). Los de
  Bs se registran en bolivares y se convierten con la tasa del dia.
  Tarjeta de credito queda fuera hasta portar su comision.
- **Sobrante**: si el cliente paga de mas, hay que decir que es (Propina,
  Redondeo, Vuelto, Otro) antes de cerrar la cuenta, como en RELEASE.
- **Dia de negocio**: abrir el dia (con tasa BCV sugerida en linea) y
  cerrarlo con el mismo resumen y la misma validacion de diferencia de caja
  del escritorio. La web siempre trabaja sobre la fecha de negocio de HOY
  (hora de corte), no sobre dias viejos sin cerrar.
- **Billar**: el cargo del tiempo se actualiza en la cuenta mientras corre, y
  no se puede cerrar la cuenta con el cronometro activo.

**Pendiente:** tarjeta de credito con comision, dividir cuenta, cuentas a
credito / por cobrar, reabrir cuenta pagada y anular pago (con control),
reportes, inventario/almacen, nomina, promociones. El diseno visual va al
final.

## Fase 2 (cierre): cobro completo

- **Tarjeta de credito (Bs)** con la comision del 5% sobre el consumo
  (no sobre el servicio), igual que v13 del escritorio. Los pagos se
  registran con la misma funcion del escritorio (`server/cobro_datos.py`,
  copia de las funciones puras de `v4_cobro.py`): comision, tasa propia y
  referencia de pago movil / punto / Zelle / tarjeta.
- **Monto sugerido por metodo** (la "calculadora" del cobro).
- **Anular pago** y **reabrir cuenta pagada**: motivo + PIN de admin +
  Auditoria; al reabrir se anulan los pagos (quedan en el historial) y las
  propinas de la cuenta, y si el dia estaba cerrado se reabre.
- **Cuentas a credito**: con responsable y el **cupo semanal** del
  escritorio (`server/cupo_datos.py`); si se pasa, PIN de admin y queda
  anotado el exceso. No bloquean el cierre del dia. **Cuentas por cobrar**
  agrupadas por cliente y cobro posterior a la tasa de hoy.
- **Mover cuenta** (con las reglas del cronometro: billar->billar se lleva el
  cronometro; billar->mesa lo detiene y cobra el tiempo), **unir** y
  **dividir** cuentas. Cada traslado queda en el registro de movimientos.

## Fase 3: migracion completa del servidor (todas las pestanas del escritorio)

Ya estan en el servidor todas las funciones del escritorio RELEASE, reusando
sus capas de datos (copias sin pantallas: `*_datos.py`):

| Escritorio | Web (`/api/...`) | Quien |
|---|---|---|
| Sesion por PIN | `login`, token en cada llamada y en el WebSocket | todos |
| Punto de venta, Control de mesas (abierto y **bloque**), Cuentas del dia | `mesas`, `billar`, `cuentas` | todos (el mesero solo sus cuentas) |
| Cobro, credito, por cobrar, factura, pre-cuenta, recibo | `mesas/{id}/...`, `cuentas-por-cobrar`, `factura` | todos |
| Promociones | `promos` (aplicar) / `admin/promos` | todos / ADMIN |
| Inventario (compras, despachos, ajustes, conteo, deshacer, reportes, plantilla) | `inventario` | ADMIN y CAJERO |
| Propinas (por mesero y fondo 10%) | `propinas` | ver: ADMIN y CAJERO; pagar: ADMIN |
| Cierre del dia, Cuentas por pagar, Productos/precios/recetas, Usuarios, Nomina, Reportes, Consolidado, Dashboard, Diarios, Valoracion, Reporte general, Auditoria, Configuracion | `dia/{id}/cerrar`, `gastos`, `admin/...`, `nomina`, `reportes`, `valoracion`, `auditoria` | ADMIN |

Reglas del escritorio respetadas: inventario via `models.update_open_order`,
operaciones delicadas con motivo + PIN de admin + Auditoria, cupo semanal de
credito, sobrante con motivo, servicio 10% como fondo aparte, comision de
tarjeta, tasa propia por pago, mesero solo sus cuentas, nunca mezclar un
cliente nuevo de billar con la cuenta sin pagar del anterior.

**No se porto (no aplica a la web):** el modo REMOTO del escritorio
(`v16_remoto`), porque la web ya es acceso remoto en vivo.

**Pendiente:** el diseno nuevo de la pantalla. Hoy `web/index.html` cubre la
operacion diaria; las pantallas de administracion (gastos, nomina, reportes,
inventario, productos...) ya funcionan en el servidor pero todavia no tienen
pantalla web.

**IMPORTANTE:** nunca subir archivos `.db` al repositorio (traen los datos del
negocio y los PIN). El `.gitignore` incluido ya los excluye.
