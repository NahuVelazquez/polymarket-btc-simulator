# Polymarket BTC Up/Down: simulador de arbitraje de pares

Bot en Python que monitorea los mercados **"Bitcoin Up or Down"** de 5 y 15 minutos de
Polymarket y evalúa una estrategia de arbitraje de pares: comprar **Up + Down** cuando el
costo total del par, con comisiones y profundidad del libro, es **≤ 0,96**. Como uno de
los dos lados siempre paga $1, la diferencia sería ganancia.

> **Modo solo simulación.** El bot lee datos públicos de la Gamma API y la CLOB API.
> No usa claves, no conecta billeteras y no envía órdenes reales. Sirve para medir con
> datos reales si la estrategia rinde antes de arriesgar dinero.

## Cómo funciona

1. Calcula la ventana actual y arma el slug del mercado (`btc-updown-15m-<timestamp>`).
2. Obtiene los tokens Up y Down desde la Gamma API.
3. Lee los libros de órdenes desde la CLOB API.
4. Recorre el libro para calcular el costo real de N pares, incluyendo la comisión de
   taker (`acciones × 0,05 × p × (1 − p)`).
5. Indica si hay oportunidad según el umbral configurado.

## Instalación

Requiere Python 3.10 o superior.

```bash
pip install -r requirements.txt
```

## Uso

El bot y el dashboard corren por separado, así el bot puede quedar funcionando
varias horas aunque cierres o recargues el panel.

**1. Bot** (en una ventana de terminal):

```bash
python correr_bot.py                      # 15m y 5m, demora simulada 300 ms, saldo $100
python correr_bot.py --demora 500         # otra demora (cada demora tiene su propio saldo)
python correr_bot.py --reiniciar          # empieza la simulación de cero
python correr_bot.py --sin-simulacion     # solo registra oportunidades
```

Se corta con `Ctrl + C` y muestra un reporte final. Si se corta, al volver a
correrlo retoma el saldo y liquida las operaciones que quedaron pendientes.

**2. Dashboard** (en otra ventana):

```bash
streamlit run dashboard.py
```

Abre un visor en el navegador (http://localhost:8501) con precios en tiempo real,
gráfico de la suma Up + Down contra el umbral, la simulación de operaciones y el
resumen del día.

### Archivos que genera (`datos/`)

| Archivo | Contenido |
|---|---|
| `lecturas_FECHA.csv` | Una foto por segundo de cada mercado |
| `oportunidades_FECHA.csv` | Cada oportunidad con inicio, fin, duración, pares y ganancia máxima |
| `operaciones_FECHA.csv` | Cada operación simulada y su resultado |
| `simulador_demoraXms.json` | Estado del simulador (saldo y operaciones) para retomar |
| `diagnostico_FECHA.csv` | Una fila por segundo: mensajes, atraso de los datos, cola, trabas del bot y tiempo de procesamiento |
| `bot.log` | Registro de eventos: conexiones, reconexiones, errores, operaciones y,
  cada 5 minutos, mensajes por segundo y atraso de los datos |

### Herramientas de diagnóstico

```bash
python paso1_mercado.py                   # una lectura puntual del mercado actual
python paso2_monitor.py                   # monitor por consultas REST cada 2 s
python monitor_ws.py                      # monitor WebSocket sin simulación
```

## Hoja de ruta

- [x] Paso 1: descubrimiento del mercado y análisis del libro de órdenes
- [x] Paso 2: monitoreo continuo y registro de lecturas en CSV (`paso2_monitor.py`)
- [x] Dashboard web con Streamlit (`dashboard.py`)
- [x] Datos en tiempo real por WebSocket, con registro de cada oportunidad y su duración (`monitor_ws.py`)
- [x] Paso 3a: ejecución simulada en modo taker con demora configurable, patas sueltas,
      liquidación al cierre de la ventana y saldo virtual (`simulador.py`)
- [x] Versión estable para correr horas: bot separado del dashboard, reconexión ante
      conexiones muertas, estado persistente y registro de eventos (`correr_bot.py`)
- [x] Rendimiento: chequeo rápido por mensaje (2,6x más rápido), cola de WebSocket sin
      límite (evita desconexiones por "slow consumer") y medición del atraso de los datos
- [ ] Paso 3b: ejecución simulada en modo maker (órdenes límite)
- [ ] Paso 4: análisis de resultados (oportunidades por día, duración, ganancia neta)

## Tecnologías

Python · REST APIs · WebSockets (asyncio) · hilos · Streamlit · pandas · Altair · análisis de libros de órdenes
