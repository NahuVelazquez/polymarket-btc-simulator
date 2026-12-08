"""
Mide la demora real entre tu PC y la API de Polymarket.

Hace varias consultas livianas reutilizando la misma conexion (como haria
un bot real) y muestra el tiempo de ida y vuelta de cada una.

Uso:
  python medir_latencia.py
"""

import statistics
import time

import requests

URL = "https://clob.polymarket.com/time"
INTENTOS = 20

sesion = requests.Session()
sesion.get(URL, timeout=10)  # primera consulta: abre la conexion (no se cuenta)

tiempos = []
for i in range(INTENTOS):
    t = time.perf_counter()
    sesion.get(URL, timeout=10)
    ms = (time.perf_counter() - t) * 1000
    tiempos.append(ms)
    print(f"Consulta {i + 1:2d}: {ms:6.0f} ms")
    time.sleep(0.3)

ida_y_vuelta = statistics.median(tiempos)
print("\nIda y vuelta (mediana):", f"{ida_y_vuelta:.0f} ms")
print("Mínimo / máximo       :", f"{min(tiempos):.0f} / {max(tiempos):.0f} ms")
print("\nDemora estimada para el simulador:")
print(f"  el dato tarda en llegarte ~{ida_y_vuelta / 2:.0f} ms y tu orden en llegar allá ~{ida_y_vuelta / 2:.0f} ms,")
print(f"  más el procesamiento y la firma de la orden (~20-50 ms):")
print(f"  usá --demora {round((ida_y_vuelta + 35) / 50) * 50}")
