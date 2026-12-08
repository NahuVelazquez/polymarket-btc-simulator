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

## Dashboard

```bash
streamlit run dashboard.py
```

Abre un panel en el navegador (http://localhost:8501) con precios **en tiempo real
por WebSocket** de los mercados de 15 y 5 minutos, gráfico de la suma Up + Down contra el umbral, oportunidades
detectadas y resumen del día. Se inicia y detiene desde la barra lateral.

## Uso por terminal

```bash
python paso1_mercado.py                       # mercado de 15 minutos, 10 pares
python paso1_mercado.py --periodo 5m          # mercado de 5 minutos
python paso1_mercado.py --pares 50            # simula 50 pares
python paso2_monitor.py                       # monitor por consultas (REST) cada 2 s
python monitor_ws.py                          # monitor en tiempo real (WebSocket)
```

## Hoja de ruta

- [x] Paso 1: descubrimiento del mercado y análisis del libro de órdenes
- [x] Paso 2: monitoreo continuo y registro de lecturas en CSV (`paso2_monitor.py`)
- [x] Dashboard web con Streamlit (`dashboard.py`)
- [x] Datos en tiempo real por WebSocket, con registro de cada oportunidad y su duración (`monitor_ws.py`)
- [x] Paso 3a: ejecución simulada en modo taker con demora configurable, patas sueltas,
      liquidación al cierre de la ventana y saldo virtual (`simulador.py`)
- [ ] Paso 3b: ejecución simulada en modo maker (órdenes límite)
- [ ] Paso 4: análisis de resultados (oportunidades por día, duración, ganancia neta)

## Tecnologías

Python · REST APIs · WebSockets (asyncio) · hilos · Streamlit · pandas · Altair · análisis de libros de órdenes
