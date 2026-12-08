"""
Paso 2 - Monitor continuo (modo SOLO LECTURA)

Revisa los mercados BTC Up/Down cada pocos segundos y guarda cada lectura
en un CSV dentro de la carpeta datos/. Cuando cambia la ventana de 15m/5m,
busca solo el mercado nuevo.

Ademas de los mejores precios, calcula cuantos pares se podrian haber
comprado con costo <= UMBRAL (con comisiones), recorriendo los dos libros.

Uso:
  python paso2_monitor.py                      -> 15m y 5m, cada 2 segundos
  python paso2_monitor.py --periodos 15m       -> solo 15 minutos
  python paso2_monitor.py --intervalo 5        -> cada 5 segundos
Para cortar: Ctrl + C
"""

import argparse
import csv
import os
import time
from datetime import datetime

import requests

import paso1_mercado as pm

CARPETA_DATOS = "datos"
COLUMNAS = [
    "hora", "periodo", "slug", "seg_restantes",
    "mejor_up", "acciones_up", "mejor_down", "acciones_down", "suma_mejores",
    "costo_10_pares", "pares_rentables", "ganancia_si_compraba",
]


def pares_rentables(asks_up, asks_down, umbral=pm.UMBRAL):
    """
    Recorre los dos libros a la vez comprando pares mientras el costo del
    par siguiente (precio Up + precio Down + comisiones) sea <= umbral.
    Devuelve (cantidad_de_pares, ganancia_total).
    """
    up = [list(x) for x in asks_up]      # copias, porque vamos descontando
    down = [list(x) for x in asks_down]
    i = j = 0
    pares = ganancia = 0.0
    while i < len(up) and j < len(down):
        pu, qu = up[i]
        pd, qd = down[j]
        costo_par = pu + pd + pm.comision(1, pu) + pm.comision(1, pd)
        if costo_par > umbral:
            break
        q = min(qu, qd)
        pares += q
        ganancia += q * (1 - costo_par)
        up[i][1] -= q
        down[j][1] -= q
        if up[i][1] <= 1e-9:
            i += 1
        if down[j][1] <= 1e-9:
            j += 1
    return pares, ganancia


class Mercado:
    """Guarda el mercado actual de un periodo y lo renueva al cambiar la ventana."""

    def __init__(self, periodo):
        self.periodo = periodo
        self.t0 = None
        self.tokens = None

    def actualizar(self):
        t0 = pm.inicio_ventana(self.periodo)
        if t0 != self.t0:
            self.tokens = pm.buscar_tokens(pm.armar_slug(self.periodo, t0))
            self.t0 = t0
            print(f"\n[{self.periodo}] Nueva ventana: {self.tokens['titulo']}")

    def leer(self, umbral=pm.UMBRAL):
        self.actualizar()
        asks_up = pm.leer_asks(self.tokens["Up"])
        asks_down = pm.leer_asks(self.tokens["Down"])
        r = pm.analizar(asks_up, asks_down, 10)
        pares, ganancia = pares_rentables(asks_up, asks_down, umbral)
        return {
            "hora": datetime.now().isoformat(timespec="seconds"),
            "periodo": self.periodo,
            "slug": pm.armar_slug(self.periodo, self.t0),
            "seg_restantes": self.t0 + pm.DURACION[self.periodo] - int(time.time()),
            "mejor_up": r["mejor_up"],
            "acciones_up": asks_up[0][1] if asks_up else 0,
            "mejor_down": r["mejor_down"],
            "acciones_down": asks_down[0][1] if asks_down else 0,
            "suma_mejores": round(r["suma_mejores"], 4) if r["suma_mejores"] else "",
            "costo_10_pares": round(r["costo_par_con_comision"], 4) if r["costo_par_con_comision"] else "",
            "pares_rentables": round(pares, 2),
            "ganancia_si_compraba": round(ganancia, 4),
        }


def abrir_csv():
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    ruta = os.path.join(CARPETA_DATOS, f"lecturas_{datetime.now():%Y-%m-%d}.csv")
    nuevo = not os.path.exists(ruta)
    archivo = open(ruta, "a", newline="", encoding="utf-8")
    escritor = csv.DictWriter(archivo, fieldnames=COLUMNAS)
    if nuevo:
        escritor.writeheader()
    return archivo, escritor, ruta


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--periodos", nargs="+", choices=pm.DURACION, default=["15m", "5m"])
    p.add_argument("--intervalo", type=float, default=2.0, help="segundos entre lecturas")
    args = p.parse_args()

    mercados = [Mercado(per) for per in args.periodos]
    archivo, escritor, ruta = abrir_csv()
    print(f"Guardando en {ruta}  (Ctrl + C para cortar)")

    lecturas = oportunidades = 0
    try:
        while True:
            for m in mercados:
                try:
                    fila = m.leer()
                except (requests.exceptions.RequestException, LookupError, ValueError) as e:
                    print(f"\n[{m.periodo}] error: {e} (reintento en la proxima vuelta)")
                    continue
                escritor.writerow(fila)
                lecturas += 1
                if fila["pares_rentables"] > 0:
                    oportunidades += 1
                    print(f"\n*** OPORTUNIDAD [{m.periodo}] {fila['pares_rentables']} pares, "
                          f"ganancia ${fila['ganancia_si_compraba']} ***")
                print(f"\r[{m.periodo}] Up {fila['mejor_up']} + Down {fila['mejor_down']} "
                      f"= {fila['suma_mejores']} | quedan {fila['seg_restantes']}s | "
                      f"lecturas {lecturas} | oportunidades {oportunidades}   ", end="")
            archivo.flush()
            time.sleep(args.intervalo)
    except KeyboardInterrupt:
        print(f"\n\nListo. {lecturas} lecturas, {oportunidades} con oportunidad. Datos en {ruta}")
    finally:
        archivo.close()


if __name__ == "__main__":
    main()
