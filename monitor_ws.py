"""
Monitor en tiempo real por WebSocket (modo SOLO LECTURA)

En vez de preguntar cada 2 segundos, se conecta al canal de mercado de
Polymarket y recibe cada cambio del libro de ordenes al instante. Mantiene
una copia local de los libros de Up y Down y re-evalua la estrategia con
cada mensaje, asi no se pierde oportunidades que duran milisegundos.

Guarda dos archivos en datos/:
  - lecturas_FECHA.csv      -> una foto por segundo de cada mercado
  - oportunidades_FECHA.csv -> cada oportunidad, con su inicio, fin y duracion

Uso por terminal:
  python monitor_ws.py                    -> 15m y 5m
  python monitor_ws.py --periodos 15m
  python monitor_ws.py --umbral 0.97
Para cortar: Ctrl + C

El dashboard (dashboard.py) usa esta misma clase.
"""

import argparse
import asyncio
import csv
import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime

import paso1_mercado as pm
from paso2_monitor import CARPETA_DATOS, COLUMNAS, pares_rentables

try:  # websockets >= 13
    from websockets.asyncio.client import connect
except ImportError:  # versiones anteriores
    from websockets import connect

WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
SEG_LATIDO = 10      # Polymarket pide un PING cada 10 segundos
SEG_SIN_DATOS = 30   # sin ningun mensaje en este tiempo -> reconectar
SEG_MERCADO_QUIETO = 90  # un mercado sin cambios en su libro este tiempo -> reconectar

log = logging.getLogger("bot")

COLUMNAS_OP = [
    "inicio", "fin", "duracion_ms", "periodo", "slug", "seg_restantes_al_inicio",
    "mejor_costo_par", "max_pares", "max_ganancia", "actualizaciones",
]


def ahora_iso():
    return datetime.now().isoformat(timespec="milliseconds")


def anexar_csv(nombre, columnas, fila):
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    ruta = os.path.join(CARPETA_DATOS, f"{nombre}_{datetime.now():%Y-%m-%d}.csv")
    nuevo = not os.path.exists(ruta)
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columnas, extrasaction="ignore")
        if nuevo:
            w.writeheader()
        w.writerow(fila)


class MercadoWS:
    """Estado de un periodo (15m o 5m): ventana actual, tokens y ultima evaluacion."""

    def __init__(self, periodo):
        self.periodo = periodo
        self.t0 = None
        self.t0_fallido = None   # para no repetir el mismo error cada segundo
        self.slug = None
        self.titulo = None
        self.up = None
        self.down = None
        self.ultimo = None       # ultima evaluacion (mismas columnas que lecturas)
        self.ultimo_cambio = 0.0 # hora del ultimo cambio recibido en sus libros
        self.episodio = None     # oportunidad en curso, si hay


class MonitorWS:
    """Corre en un hilo aparte; el dashboard o la terminal leen su estado()."""

    def __init__(self):
        self._lock = threading.RLock()
        self._parar = threading.Event()
        self._hilo = None
        self._ws_inicial = False
        self.corriendo = False
        self.conectado = False
        self.umbral = pm.UMBRAL
        self.mercados = {}
        self.libros = {}                     # asset_id -> {"asks": {precio: cant}, "bids": {...}}
        self.historial = deque(maxlen=3000)  # fotos por segundo (para el grafico)
        self.episodios = deque(maxlen=500)   # oportunidades cerradas
        self.errores = deque(maxlen=5)
        self.mensajes = 0
        self.reconexiones = 0
        self.inicio = None
        self._ultimo_msg = 0.0
        self.simulador = None                # opcional: simulador.SimuladorTaker

    # ----------------------------------------------------------- control

    def iniciar(self, periodos, umbral=pm.UMBRAL):
        if self.corriendo:
            return
        self.umbral = umbral
        self.mercados = {p: MercadoWS(p) for p in periodos}
        self.libros = {}
        self._parar.clear()
        self.corriendo = True
        self.inicio = time.time()
        self._hilo = threading.Thread(target=lambda: asyncio.run(self._principal()), daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=5)
        with self._lock:
            for m in self.mercados.values():
                self._cerrar_episodio(m)
        self.corriendo = False
        self.conectado = False

    def estado(self):
        """Copia segura del estado para mostrar."""
        with self._lock:
            return {
                "corriendo": self.corriendo,
                "conectado": self.conectado,
                "mensajes": self.mensajes,
                "reconexiones": self.reconexiones,
                "inicio": self.inicio,
                "umbral": self.umbral,
                "mercados": {p: (dict(m.ultimo) if m.ultimo else None, m.titulo,
                                 m.episodio is not None)
                             for p, m in self.mercados.items()},
                "historial": list(self.historial),
                "episodios": list(self.episodios),
                "errores": list(self.errores),
            }

    def _error(self, texto):
        log.warning(texto)
        with self._lock:
            self.errores.append(f"{datetime.now():%H:%M:%S} {texto}")

    # ----------------------------------------------------------- conexion

    async def _principal(self):
        while not self._parar.is_set():
            try:
                async with connect(WS_URL, ping_interval=None) as ws:
                    self.conectado = True
                    self._ultimo_msg = time.time()
                    log.info("WebSocket conectado")
                    self._ws_inicial = False
                    with self._lock:
                        self.libros = {}
                        for m in self.mercados.values():
                            m.t0 = None  # fuerza a suscribirse de nuevo
                            m.up = m.down = None  # conexion nueva: no hay nada que desuscribir
                    tareas = [asyncio.create_task(self._latido(ws)),
                              asyncio.create_task(self._reloj(ws))]
                    try:
                        async for crudo in ws:
                            self._procesar(crudo)
                    finally:
                        for t in tareas:
                            t.cancel()
            except Exception as e:  # corte de red, servidor, etc.
                if not self._parar.is_set():
                    self._error(f"conexión: {e!r}")
            self.conectado = False
            if not self._parar.is_set():
                self.reconexiones += 1
                log.info("Reconectando en 2 s (reconexión n.º %d)", self.reconexiones)
                await asyncio.sleep(2)  # reintento

    async def _latido(self, ws):
        while True:
            await asyncio.sleep(SEG_LATIDO)
            await ws.send("PING")

    async def _reloj(self, ws):
        """Cada segundo: revisa cambio de ventana y guarda una foto."""
        try:
            while not self._parar.is_set():
                for m in self.mercados.values():
                    t0 = pm.inicio_ventana(m.periodo)
                    if t0 != m.t0:
                        await self._cambiar_ventana(ws, m, t0)
                if time.time() - self._ultimo_msg > SEG_SIN_DATOS:
                    self._error(f"{SEG_SIN_DATOS} s sin datos: la conexión parece muerta, reconectando")
                    break
                quietos = [m.periodo for m in self.mercados.values()
                           if m.up and time.time() - m.ultimo_cambio > SEG_MERCADO_QUIETO]
                if quietos:
                    self._error(f"{quietos} sin cambios hace {SEG_MERCADO_QUIETO} s: "
                                "datos congelados, reconectando")
                    break
                self._foto()
                if self.simulador:
                    self.simulador.tick()
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._error(f"reloj: {e!r}")
        await ws.close()  # al detener (o ante un error) se corta la conexion

    async def _cambiar_ventana(self, ws, m, t0):
        slug = pm.armar_slug(m.periodo, t0)
        try:
            tokens = await asyncio.to_thread(pm.buscar_tokens, slug)
        except Exception as e:
            if m.t0_fallido != t0:
                self._error(f"[{m.periodo}] {e}")
                m.t0_fallido = t0
            return  # se reintenta en el proximo segundo

        nuevos = [tokens["Up"], tokens["Down"]]
        viejos = [a for a in (m.up, m.down) if a and a not in nuevos]
        with self._lock:
            self._cerrar_episodio(m)
            for a in viejos:
                self.libros.pop(a, None)
            m.t0, m.slug, m.titulo = t0, slug, tokens["titulo"]
            m.up, m.down = tokens["Up"], tokens["Down"]
            m.ultimo = None
            m.ultimo_cambio = time.time()

        log.info("[%s] Suscripto a la ventana: %s", m.periodo, m.titulo)
        if not self._ws_inicial:
            await ws.send(json.dumps({"type": "market", "assets_ids": nuevos}))
            self._ws_inicial = True
        else:
            await ws.send(json.dumps({"assets_ids": nuevos, "operation": "subscribe"}))
        if viejos:
            await ws.send(json.dumps({"assets_ids": viejos, "operation": "unsubscribe"}))

    # ----------------------------------------------------------- mensajes

    def _procesar(self, crudo):
        self._ultimo_msg = time.time()
        if not isinstance(crudo, str) or crudo.strip() in ("", "PONG"):
            return
        try:
            datos = json.loads(crudo)
        except ValueError:
            return
        eventos = datos if isinstance(datos, list) else [datos]
        tocados = set()

        with self._lock:
            self.mensajes += 1
            for ev in eventos:
                tipo = ev.get("event_type")
                if tipo == "book":  # foto completa del libro
                    self.libros[ev["asset_id"]] = {
                        "asks": {float(x["price"]): float(x["size"]) for x in ev.get("asks", [])},
                        "bids": {float(x["price"]): float(x["size"]) for x in ev.get("bids", [])},
                    }
                    tocados.add(ev["asset_id"])
                elif tipo == "price_change":  # cambio en un nivel de precio
                    cambios = ev.get("price_changes") or [
                        dict(c, asset_id=ev.get("asset_id")) for c in ev.get("changes", [])]
                    for c in cambios:
                        libro = self.libros.get(c.get("asset_id"))
                        if libro is None:
                            continue
                        lado = "asks" if str(c.get("side")).upper() == "SELL" else "bids"
                        precio, cant = float(c["price"]), float(c["size"])
                        if cant <= 0:
                            libro[lado].pop(precio, None)
                        else:
                            libro[lado][precio] = cant  # size = cantidad total nueva en ese precio
                        tocados.add(c["asset_id"])

            for m in self.mercados.values():
                if m.up in tocados or m.down in tocados:
                    m.ultimo_cambio = time.time()
                    self._evaluar(m)

    def _evaluar(self, m):
        """Recalcula la estrategia con los libros actuales (con el lock tomado)."""
        lu, ld = self.libros.get(m.up), self.libros.get(m.down)
        if not lu or not ld:
            return
        asks_up, asks_down = sorted(lu["asks"].items()), sorted(ld["asks"].items())
        r = pm.analizar(asks_up, asks_down, 10)
        pares, ganancia = pares_rentables(asks_up, asks_down, self.umbral)
        resta = int(m.t0 + pm.DURACION[m.periodo] - time.time())

        m.ultimo = {
            "hora": ahora_iso(),
            "periodo": m.periodo,
            "slug": m.slug,
            "seg_restantes": resta,
            "mejor_up": r["mejor_up"],
            "acciones_up": asks_up[0][1] if asks_up else 0,
            "mejor_down": r["mejor_down"],
            "acciones_down": asks_down[0][1] if asks_down else 0,
            "suma_mejores": round(r["suma_mejores"], 4) if r["suma_mejores"] else "",
            "costo_10_pares": round(r["costo_par_con_comision"], 4) if r["costo_par_con_comision"] else "",
            "pares_rentables": round(pares, 2),
            "ganancia_si_compraba": round(ganancia, 4),
        }

        if pares > 0:
            pu, pd = asks_up[0][0], asks_down[0][0]
            costo = pu + pd + pm.comision(1, pu) + pm.comision(1, pd)
            ep = m.episodio
            if ep is None:
                if self.simulador:
                    self.simulador.al_abrir_oportunidad(self, m, asks_up, asks_down)
                m.episodio = {
                    "inicio": ahora_iso(), "_t": time.time(), "periodo": m.periodo,
                    "slug": m.slug, "seg_restantes_al_inicio": resta,
                    "mejor_costo_par": costo, "max_pares": pares,
                    "max_ganancia": ganancia, "actualizaciones": 1,
                }
            else:
                ep["mejor_costo_par"] = min(ep["mejor_costo_par"], costo)
                ep["max_pares"] = max(ep["max_pares"], pares)
                ep["max_ganancia"] = max(ep["max_ganancia"], ganancia)
                ep["actualizaciones"] += 1
        elif m.episodio:
            self._cerrar_episodio(m)

    def _cerrar_episodio(self, m):
        ep = m.episodio
        if not ep:
            return
        ep["duracion_ms"] = int((time.time() - ep.pop("_t")) * 1000)
        ep["fin"] = ahora_iso()
        ep["mejor_costo_par"] = round(ep["mejor_costo_par"], 4)
        ep["max_pares"] = round(ep["max_pares"], 2)
        ep["max_ganancia"] = round(ep["max_ganancia"], 4)
        self.episodios.append(ep)
        anexar_csv("oportunidades", COLUMNAS_OP, ep)
        log.info("Oportunidad [%s] duró %d ms, hasta %s pares, ganancia máx. $%s",
                 ep["periodo"], ep["duracion_ms"], ep["max_pares"], ep["max_ganancia"])
        m.episodio = None

    def _foto(self):
        with self._lock:
            for m in self.mercados.values():
                if not m.ultimo:
                    continue
                fila = dict(m.ultimo)
                fila["hora"] = datetime.now().isoformat(timespec="seconds")
                fila["seg_restantes"] = int(m.t0 + pm.DURACION[m.periodo] - time.time())
                self.historial.append(fila)
                anexar_csv("lecturas", COLUMNAS, fila)


# ---------------------------------------------------------------------------
# Uso por terminal
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--periodos", nargs="+", choices=pm.DURACION, default=["15m", "5m"])
    p.add_argument("--umbral", type=float, default=pm.UMBRAL)
    args = p.parse_args()

    mon = MonitorWS()
    mon.iniciar(args.periodos, args.umbral)
    print("Conectando al WebSocket de Polymarket... (Ctrl + C para cortar)")
    vistos = 0
    try:
        while True:
            time.sleep(1)
            e = mon.estado()
            for ep in e["episodios"][vistos:]:
                print(f"\n*** OPORTUNIDAD [{ep['periodo']}] duró {ep['duracion_ms']} ms, "
                      f"hasta {ep['max_pares']} pares, ganancia ${ep['max_ganancia']} ***")
            vistos = len(e["episodios"])
            partes = []
            for per, (u, _, abierta) in e["mercados"].items():
                if u:
                    partes.append(f"[{per}] {u['mejor_up']}+{u['mejor_down']}={u['suma_mejores']}"
                                  f"{' OPORTUNIDAD' if abierta else ''} ({u['seg_restantes']}s)")
            estado = "conectado" if e["conectado"] else "conectando..."
            print(f"\r{estado} | msgs {e['mensajes']} | " + " | ".join(partes) + "     ", end="")
    except KeyboardInterrupt:
        mon.detener()
        print(f"\n\nListo. {len(mon.episodios)} oportunidades registradas en {CARPETA_DATOS}/")


if __name__ == "__main__":
    main()
