# Resultados del simulador

Generado por `analisis.py` a partir de los datos en `datos/`.

## Precios
- Fotos analizadas: 149.924 (unas 26,1 h), sin los últimos 15 s de cada ventana.
- Suma Up + Down = 1,01: 15m 86,9 %, 5m 79,6 % del tiempo.
- Fotos con suma ≤ 0,99: 2. Ninguna llegó al umbral de 0,96.

## Oportunidades
- Detectadas: 28 (26 duraron 0 ms; la más larga 37 ms).

## Simulación (taker, demora 250 ms)
- Operaciones: 22: con las dos patas 0, un solo lado 14, nada 8.
- Apuestas de un solo lado: 5 ganadas, 9 perdidas, neto −$15,38.
- Saldo: $100,00 → $84,62.

## Atraso de los datos
- Diagnóstico: 19,0 h. Traba máxima del bot 40,8 ms; procesando ~1,8 % del tiempo.
- Segundos con atraso > 500 ms: 23,3 %; > 2 s: 14,1 %.

| Configuración | msg/s | > 500 ms | > 2 s | Peor atraso |
|---|---|---|---|---|
| WiFi, 2 mercados (tarde) | 896 | 17,3 % | 9,1 % | 19,3 s |
| Cable, 2 mercados | 723 | 6,6 % | 3,2 % | 7,5 s |
| Cable, solo 15m | 284 | 4,8 % | 0,6 % | 4,5 s |
