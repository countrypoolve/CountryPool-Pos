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
