# Polymarket BTC Up/Down: simulador de arbitraje de pares

Bot en Python que monitorea en tiempo real los mercados **"Bitcoin Up or Down"** de 5 y
15 minutos de Polymarket y evalúa, con datos reales, una estrategia de arbitraje de pares:
comprar **Up + Down** cuando el par cuesta **≤ 0,96** con comisiones incluidas. Como uno de
los dos lados siempre paga $1, la diferencia sería ganancia sin riesgo.

**Resultado:** después de unas 26 horas de datos y casi 150.000 fotos del mercado, la
estrategia **no es viable**. Los detalles están en [Resultados y conclusiones](#resultados-y-conclusiones).

> **Modo solo simulación.** El bot lee datos públicos de la Gamma API, la CLOB API y el
> WebSocket de Polymarket. No usa claves, no conecta billeteras y no envía órdenes reales.

## Resultados y conclusiones

Datos recolectados entre el 8 y el 9 de diciembre de 2026 con `correr_bot.py`; números y
gráficos generados con `analisis.py` (resumen completo en [`resultados/resumen.md`](resultados/resumen.md)).

### 1. Nunca hubo un par barato

![Distribución de la suma Up + Down](resultados/1_suma_precios.png)

Los market makers mantienen la suma de los mejores precios de venta clavada en **1,01** el
87 % del tiempo en el mercado de 15 minutos y el 80 % en el de 5. En 149.924 fotos, solo 2
bajaron a 0,99, y ninguna se acercó al umbral. Con la comisión de taker
(`acciones × 0,05 × p × (1 − p)`), en precios cercanos a 0,50 haría falta una suma de
alrededor de 0,93 para ganar.

### 2. Las "oportunidades" eran destellos, y dejaban una pata suelta

El monitor por WebSocket detectó 28 oportunidades: **26 duraron 0 ms** y la más larga, 37 ms.
Aparecían aun cuando los datos llegaban sin atraso, así que no eran un error de medición:
son órdenes que se publican y se ejecutan en el mismo instante.

![Saldo simulado](resultados/2_saldo_simulado.png)

El simulador intentó comprarlas con una demora realista de 250 ms (la medida desde
Argentina hasta los servidores de Polymarket en Londres): de 22 operaciones, **ninguna
consiguió las dos patas**. 14 compraron un solo lado y 8 llegaron tarde. Cada pata suelta
convierte el arbitraje en una apuesta a si BTC sube o baja: 5 ganadas, 9 perdidas, y el
saldo terminó en **$84,62** de $100.

### 3. Desde una conexión hogareña lejana, los datos llegan tarde

![Atraso por hora](resultados/3_atraso_por_hora.png)

Cada mensaje de Polymarket trae su hora de origen, y el bot mide cuánto tarda en
procesarlo. El bot nunca fue el cuello de botella (dedicó ~2 % del tiempo a procesar
mensajes y nunca se trabó), pero en WiFi el **23 % de los segundos** tuvo datos con más de
500 ms de atraso, sobre todo en horario diurno, con picos de hasta 43 s. Polymarket además cortaba la conexión con
`slow consumer: send buffer full` cuando el tráfico superaba lo que la red podía traer.

![Prueba de red](resultados/4_prueba_de_red.png)

Una prueba controlada mostró que el cable y la reducción del tráfico (un solo mercado)
mejoran mucho, pero queda un piso de alrededor del 5 % de segundos atrasados que ya no
depende de la red local.

### Conclusión

Comprar ambos lados como taker no funciona en estos mercados: el margen no existe, las
apariciones aisladas duran milisegundos y las aprovechan bots ubicados junto a los
servidores, y llegar tarde es peor que no llegar porque deja una apuesta abierta. La única
variante que quedaría por probar es la de **maker** (dejar órdenes límite en ambos lados y
esperar a que se llenen), que no paga comisión pero mantiene el riesgo de pata suelta.

## Cómo funciona

1. Calcula la ventana actual y arma el slug del mercado (`btc-updown-15m-<timestamp>`).
2. Obtiene los tokens Up y Down desde la Gamma API.
3. Se suscribe al WebSocket de mercado y mantiene una copia local de ambos libros de órdenes.
4. Con cada mensaje hace un chequeo rápido del par más barato; si cuesta ≤ umbral, recorre
   los libros para calcular cuántos pares se podían comprar y la ganancia, con comisiones.
5. El simulador "envía" las órdenes, las llena contra el libro real después de la demora
   configurada y liquida cada ventana al cierre.
6. Guarda todo en `datos/` y publica el estado para el dashboard.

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
python correr_bot.py --demora 250         # otra demora (cada demora tiene su propio saldo)
python correr_bot.py --periodos 15m       # un solo mercado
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

**3. Análisis** (cuando hay datos juntados):

```bash
python analisis.py                        # genera los gráficos y resultados/resumen.md
```

### Archivos que genera (`datos/`)

| Archivo | Contenido |
|---|---|
| `lecturas_FECHA.csv` | Una foto por segundo de cada mercado |
| `oportunidades_FECHA.csv` | Cada oportunidad con inicio, fin, duración, pares, ganancia máxima y atraso |
| `operaciones_FECHA.csv` | Cada operación simulada y su resultado |
| `simulador_demoraXms.json` | Estado del simulador (saldo y operaciones) para retomar |
| `diagnostico_FECHA.csv` | Una fila por segundo: mensajes, atraso, cola, trabas del bot y tiempo de procesamiento |
| `bot.log` | Conexiones, reconexiones, errores, operaciones y un resumen de rendimiento cada 5 minutos |

### Herramientas de diagnóstico

```bash
python paso1_mercado.py                   # una lectura puntual del mercado actual
python paso2_monitor.py                   # monitor por consultas REST cada 2 s
python monitor_ws.py                      # monitor WebSocket sin simulación
python medir_latencia.py                  # mide la demora hasta la API de Polymarket
```

## Desarrollo

- [x] Paso 1: descubrimiento del mercado y análisis del libro de órdenes
- [x] Paso 2: monitoreo continuo y registro de lecturas en CSV
- [x] Dashboard web con Streamlit
- [x] Datos en tiempo real por WebSocket, con registro de cada oportunidad y su duración
- [x] Paso 3a: ejecución simulada en modo taker con demora configurable, patas sueltas,
      liquidación al cierre de la ventana y saldo virtual
- [x] Versión estable para correr horas: bot separado del dashboard, reconexión ante
      conexiones muertas, estado persistente y registro de eventos
- [x] Rendimiento: chequeo rápido por mensaje (2,6x más rápido) y cola de WebSocket sin límite
- [x] Diagnóstico por segundo del atraso de los datos, para separar problemas propios de los de la red
- [x] Paso 4: análisis final de resultados
- [ ] Paso 3b (no realizado): ejecución simulada en modo maker

## Tecnologías

Python · WebSockets (asyncio) · REST APIs · hilos · pandas · Matplotlib · Streamlit · Altair ·
análisis de libros de órdenes · simulación de ejecución
