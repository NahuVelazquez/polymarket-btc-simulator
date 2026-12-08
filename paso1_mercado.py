"""
Paso 1 - Bot Polymarket BTC Up/Down (modo SOLO LECTURA)

Que hace:
  1. Calcula cual es la ventana actual del mercado BTC Up/Down (5m o 15m).
  2. Busca ese mercado en la Gamma API y obtiene los IDs de los tokens Up y Down.
  3. Lee los libros de ordenes de ambos tokens en la CLOB API.
  4. Calcula cuanto costaria comprar N pares (Up + Down) incluyendo comisiones
     y la profundidad del libro, y dice si hay oportunidad (costo <= umbral).

No usa claves ni billetera: solo lee datos publicos. No compra nada.

Uso:
  python paso1_mercado.py                 -> mercado de 15 minutos, 10 pares
  python paso1_mercado.py --periodo 5m    -> mercado de 5 minutos
  python paso1_mercado.py --pares 50      -> simula comprar 50 pares
"""

import argparse
import json
import time
from datetime import datetime

import requests

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"

DURACION = {"5m": 300, "15m": 900}  # segundos por ventana
TASA_COMISION = 0.05                # taker fee de BTC 5m/15m (docs de Polymarket)
UMBRAL = 0.96                       # comprar el par si cuesta <= esto


# ---------------------------------------------------------------------------
# 1. Descubrir el mercado
# ---------------------------------------------------------------------------

def inicio_ventana(periodo: str, ahora: int | None = None) -> int:
    """Timestamp UNIX (UTC) de inicio de la ventana actual."""
    dur = DURACION[periodo]
    ahora = int(time.time()) if ahora is None else ahora
    return ahora - (ahora % dur)


def armar_slug(periodo: str, t_inicio: int) -> str:
    return f"btc-updown-{periodo}-{t_inicio}"


def _parsear_lista(valor):
    """Algunos campos vienen como string JSON ("[\"a\",\"b\"]") y otros como lista."""
    if valor is None:
        return None
    if isinstance(valor, str):
        return json.loads(valor)
    return list(valor)


def buscar_tokens(slug: str) -> dict:
    """Devuelve {'titulo', 'Up': token_id, 'Down': token_id}."""
    r = requests.get(f"{GAMMA_URL}/events/slug/{slug}", timeout=10)
    if r.status_code == 404:
        raise LookupError(f"No existe (todavia) el mercado {slug}")
    r.raise_for_status()
    evento = r.json()

    mercado = evento["markets"][0]
    ids = _parsear_lista(mercado.get("clobTokenIds")) or _parsear_lista(mercado.get("positionIds"))
    nombres = _parsear_lista(mercado.get("outcomes")) or ["Up", "Down"]
    if not ids or len(ids) != 2:
        raise ValueError(f"No pude leer los IDs de los tokens: {mercado.keys()}")

    tokens = dict(zip(nombres, ids))
    if "Up" not in tokens or "Down" not in tokens:
        raise ValueError(f"Resultados inesperados: {nombres}")
    return {"titulo": evento.get("title", slug), "Up": tokens["Up"], "Down": tokens["Down"]}


def resultado(slug: str):
    """
    Devuelve 'Up' o 'Down' si la ventana ya se resolvio, o None si todavia no.
    Se considera resuelta cuando el mercado figura cerrado y un resultado vale ~1.
    """
    r = requests.get(f"{GAMMA_URL}/events/slug/{slug}", timeout=10)
    r.raise_for_status()
    mercado = r.json()["markets"][0]
    if not mercado.get("closed"):
        return None
    nombres = _parsear_lista(mercado.get("outcomes")) or ["Up", "Down"]
    precios = [float(x) for x in (_parsear_lista(mercado.get("outcomePrices")) or [])]
    for nombre, precio in zip(nombres, precios):
        if precio >= 0.99:
            return nombre
    return None


# ---------------------------------------------------------------------------
# 2. Leer libros de ordenes
# ---------------------------------------------------------------------------

def leer_asks(token_id: str) -> list[tuple[float, float]]:
    """Ofertas de venta (lo que nosotros compramos), de la mas barata a la mas cara."""
    r = requests.get(f"{CLOB_URL}/book", params={"token_id": token_id}, timeout=10)
    r.raise_for_status()
    asks = [(float(a["price"]), float(a["size"])) for a in r.json().get("asks", [])]
    return sorted(asks)  # ordenamos nosotros para no depender del orden de la API


# ---------------------------------------------------------------------------
# 3. Calcular costo real
# ---------------------------------------------------------------------------

def comision(acciones: float, precio: float) -> float:
    """Formula oficial: acciones x tasa x p x (1 - p)."""
    return acciones * TASA_COMISION * precio * (1 - precio)


def costo_compra(asks: list[tuple[float, float]], acciones: float):
    """
    Recorre el libro comprando 'acciones' como taker.
    Devuelve (costo_total_con_comision, acciones_conseguidas).
    """
    faltan, costo = acciones, 0.0
    for precio, disponible in asks:
        tomo = min(faltan, disponible)
        costo += tomo * precio + comision(tomo, precio)
        faltan -= tomo
        if faltan <= 0:
            break
    return costo, acciones - faltan


def analizar(asks_up, asks_down, pares: float) -> dict:
    mejor_up = asks_up[0][0] if asks_up else None
    mejor_down = asks_down[0][0] if asks_down else None

    costo_up, got_up = costo_compra(asks_up, pares)
    costo_down, got_down = costo_compra(asks_down, pares)
    llenados = min(got_up, got_down)
    costo_par = (costo_up + costo_down) / pares if llenados >= pares else None

    return {
        "mejor_up": mejor_up,
        "mejor_down": mejor_down,
        "suma_mejores": (mejor_up + mejor_down) if mejor_up and mejor_down else None,
        "costo_par_con_comision": costo_par,
        "ganancia_por_par": (1 - costo_par) if costo_par else None,
        "liquidez_suficiente": llenados >= pares,
        "oportunidad": bool(costo_par and costo_par <= UMBRAL),
    }


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--periodo", choices=DURACION, default="15m")
    p.add_argument("--pares", type=float, default=10)
    args = p.parse_args()

    t0 = inicio_ventana(args.periodo)
    slug = armar_slug(args.periodo, t0)
    resta = t0 + DURACION[args.periodo] - int(time.time())

    print(f"Ventana : {datetime.fromtimestamp(t0):%H:%M} (cierra en {resta // 60}m {resta % 60}s)")
    print(f"Slug    : {slug}")

    try:
        tokens = buscar_tokens(slug)
        asks_up = leer_asks(tokens["Up"])
        asks_down = leer_asks(tokens["Down"])
    except requests.exceptions.ConnectionError:
        print("\nNo se pudo conectar con la API de Polymarket desde esta conexion.")
        return
    except (LookupError, ValueError) as e:
        print(f"\n{e}")
        return

    r = analizar(asks_up, asks_down, args.pares)
    print(f"Mercado : {tokens['titulo']}\n")
    print(f"Mejor precio Up   : {r['mejor_up']}")
    print(f"Mejor precio Down : {r['mejor_down']}")
    print(f"Suma              : {r['suma_mejores']:.3f}" if r["suma_mejores"] else "Suma              : -")

    if not r["liquidez_suficiente"]:
        print(f"\nNo hay liquidez para {args.pares:g} pares.")
        return
    print(f"\nPara {args.pares:g} pares (con comisiones y profundidad):")
    print(f"  Costo por par     : {r['costo_par_con_comision']:.4f}")
    print(f"  Ganancia por par  : {r['ganancia_por_par']:+.4f}")
    print(f"  Oportunidad (<= {UMBRAL}): {'SI' if r['oportunidad'] else 'no'}")


if __name__ == "__main__":
    main()
