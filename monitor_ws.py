"""
Monitor en tiempo real por WebSocket (modo SOLO LECTURA)

Se conecta al canal de mercado de Polymarket y recibe cada cambio del libro
de ordenes al instante. Mantiene una copia local de los libros de Up y Down
y, con cada mensaje, hace un chequeo rapido: ¿el par mas barato (mejor Up +
mejor Down + comisiones) cuesta <= umbral? Solo si la respuesta es si hace
el calculo completo. El resto (precios, costo de 10 pares, etc.) se calcula
una vez por segundo para la foto.

Tambien mide el ATRASO: cuanto tarda cada mensaje desde que Polymarket lo
genera hasta que el bot lo procesa (usando la marca de tiempo del mensaje).
Como el reloj de la PC puede estar corrido, lo importante es la COLA: el
atraso por encima del minimo de los ultimos 10 minutos. Cada segundo se
anota tambien si el bot se trabo (bucle_max_ms) y cuanto tiempo uso
procesando (proceso_ms), para saber si un atraso es nuestro o viene de afuera.

Guarda en datos/:
  - lecturas_FECHA.csv      -> una foto por segundo de cada mercado
  - oportunidades_FECHA.csv -> cada oportunidad, con inicio, fin, duracion y atraso
  - diagnostico_FECHA.csv   -> una fila por segundo con atraso, trabas y procesamiento

Uso por terminal:
  python monitor_ws.py                    -> 15m y 5m
  python monitor_ws.py --periodos 15m
Para cortar: Ctrl + C
"""

import argparse
import asyncio
import csv
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime

import paso1_mercado as pm
from paso2_monitor import CARPETA_DATOS, COLUMNAS, pares_rentables

try:  # orjson es varias veces mas rapido; si no esta instalado, se usa json
    import orjson as _json

    def cargar_json(texto):
        return _json.loads(texto)

    def volcar_json(obj):
        return _json.dumps(obj).decode()
except ImportError:
    import json as _json

    def cargar_json(texto):
        return _json.loads(texto)

    def volcar_json(obj):
        return _json.dumps(obj)

try:  # websockets >= 13
    from websockets.asyncio.client import connect
except ImportError:  # versiones anteriores
    from websockets import connect

WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
SEG_LATIDO = 10          # Polymarket pide un PING cada 10 segundos
SEG_SIN_DATOS = 30       # sin ningun mensaje en este tiempo -> reconectar
SEG_MERCADO_QUIETO = 90  # un mercado sin cambios en su libro este tiempo -> reconectar
SEG_RESUMEN_LOG = 300    # cada cuanto se anota en el log un resumen de rendimiento

log = logging.getLogger("bot")

COLUMNAS_OP = [
    "inicio", "fin", "duracion_ms", "periodo", "slug", "seg_restantes_al_inicio",
    "mejor_costo_par", "max_pares", "max_ganancia", "actualizaciones", "atraso_ms", "cola_ms",
]

# Una fila por segundo para diagnosticar el atraso
COLUMNAS_DIAG = [
    "hora", "mensajes", "atraso_min", "atraso_p50", "atraso_max", "cola_p50", "cola_max",
    "bucle_max_ms", "proceso_ms",
]
SEG_BASE_ATRASO = 600  # la "base" del atraso es el minimo de los ultimos 10 minutos


def ahora_iso():
    return datetime.now().isoformat(timespec="milliseconds")


# ---------------------------------------------------------------------------
# Escritura de CSV
# ---------------------------------------------------------------------------

class EscritorCSV:
    """
    Mantiene los archivos abiertos (en vez de abrir y cerrar cada vez, que en
    Windows puede ser lento por el antivirus). Cambia de archivo solo al
    cambiar el dia. Si un archivo existente tiene columnas viejas, lo migra.
    """

    def __init__(self):
        self._abiertos = {}  # nombre -> (ruta, archivo, escritor)
        self._lock = threading.Lock()

    def anexar(self, nombre, columnas, fila, forzar=False):
        with self._lock:
            ruta = os.path.join(CARPETA_DATOS, f"{nombre}_{datetime.now():%Y-%m-%d}.csv")
            actual = self._abiertos.get(nombre)
            if actual is None or actual[0] != ruta:
                if actual:
                    actual[1].close()
                actual = self._abrir(ruta, columnas)
                self._abiertos[nombre] = actual
            actual[2].writerow(fila)
            if forzar:
                actual[1].flush()

    def _abrir(self, ruta, columnas):
        os.makedirs(CARPETA_DATOS, exist_ok=True)
        if os.path.exists(ruta):
            with open(ruta, encoding="utf-8") as f:
                encabezado = f.readline().strip().split(",")
            if encabezado != columnas:  # archivo de una version anterior: lo migro
                with open(ruta, encoding="utf-8") as f:
                    filas = list(csv.DictReader(f))
                with open(ruta, "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=columnas, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(filas)
            archivo = open(ruta, "a", newline="", encoding="utf-8")
            escritor = csv.DictWriter(archivo, fieldnames=columnas, extrasaction="ignore")
        else:
            archivo = open(ruta, "a", newline="", encoding="utf-8")
            escritor = csv.DictWriter(archivo, fieldnames=columnas, extrasaction="ignore")
            escritor.writeheader()
        return ruta, archivo, escritor

    def vaciar(self):
        with self._lock:
            for _, archivo, _ in self._abiertos.values():
                archivo.flush()

    def cerrar(self):
        with self._lock:
            for _, archivo, _ in self._abiertos.values():
                archivo.close()
            self._abiertos = {}


ESCRITOR = EscritorCSV()


def anexar_csv(nombre, columnas, fila):
    """Para eventos poco frecuentes (oportunidades, operaciones): se graba al instante."""
    ESCRITOR.anexar(nombre, columnas, fila, forzar=True)


# ---------------------------------------------------------------------------
# Estado de cada mercado
# ---------------------------------------------------------------------------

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
        self.ultimo = None       # ultima foto calculada (mismas columnas que lecturas)
        self.sucio = False       # hubo cambios desde la ultima foto
        self.ultimo_cambio = 0.0
        self.episodio = None     # oportunidad en curso, si hay


def mejor_precio(lado):
    """Precio mas bajo de un lado del libro (dict precio -> cantidad)."""
    return min(lado) if lado else None


def costo_par(pu, pd):
    return pu + pd + pm.comision(1, pu) + pm.comision(1, pd)


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------

class MonitorWS:
    """Corre en un hilo aparte; el bot y la terminal leen su estado()."""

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
        self.historial = deque(maxlen=3000)  # fotos por segundo
        self.episodios = deque(maxlen=500)   # oportunidades cerradas
        self.errores = deque(maxlen=5)
        self.mensajes = 0
        self.reconexiones = 0
        self.inicio = None
        self.simulador = None
        self._ultimo_msg = 0.0
        # medicion de atraso (ms)
        self._atraso_actual = None
        self._atrasos_seg = []          # atrasos de los mensajes de este segundo
        self._proceso_seg = 0.0         # segundos usados en _procesar en este segundo
        self._bucle_max_seg = 0.0       # mayor traba del bucle en este segundo
        self._mensajes_seg = 0
        self._minimos = deque(maxlen=SEG_BASE_ATRASO)  # minimo de cada segundo
        self.diagnostico = deque(maxlen=SEG_RESUMEN_LOG)  # filas de los ultimos 5 min
        self._ultimo_resumen = 0.0

    # ----------------------------------------------------------- control

    def iniciar(self, periodos, umbral=pm.UMBRAL):
        if self.corriendo:
            return
        self.umbral = umbral
        self.mercados = {p: MercadoWS(p) for p in periodos}
        self.libros = {}
        self._parar.clear()
        self.corriendo = True
        self.inicio = self._ultimo_resumen = time.time()
        self._hilo = threading.Thread(target=lambda: asyncio.run(self._principal()), daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=5)
        with self._lock:
            for m in self.mercados.values():
                self._cerrar_episodio(m)
        ESCRITOR.vaciar()
        self.corriendo = False
        self.conectado = False

    def base_atraso(self):
        """Minimo atraso de los ultimos 10 min: el viaje 'limpio' + la diferencia de reloj."""
        return min(self._minimos) if self._minimos else None

    def estadisticas_atraso(self, segundos=60):
        """Resumen de los ultimos 'segundos' a partir de las filas de diagnostico."""
        with self._lock:
            filas = [f for f in list(self.diagnostico)[-segundos:] if f["atraso_p50"] != ""]
        if not filas:
            return {"p50": None, "p95": None, "max": None, "cola_p95": None,
                    "cola_max": None, "seg_cola_500": 0, "bucle_max": None, "muestras": 0}
        p50s = sorted(f["atraso_p50"] for f in filas)
        colas = sorted(f["cola_max"] for f in filas)
        n = len(filas)
        return {
            "p50": p50s[n // 2],
            "p95": p50s[min(n - 1, int(n * 0.95))],
            "max": max(f["atraso_max"] for f in filas),
            "cola_p95": colas[min(n - 1, int(n * 0.95))],
            "cola_max": colas[-1],
            "seg_cola_500": sum(1 for c in colas if c > 500),
            "bucle_max": max(f["bucle_max_ms"] for f in filas),
            "muestras": n,
        }

    def estado(self, con_historial=True):
        """Copia segura del estado para mostrar."""
        atraso = self.estadisticas_atraso()
        with self._lock:
            return {
                "corriendo": self.corriendo,
                "conectado": self.conectado,
                "mensajes": self.mensajes,
                "reconexiones": self.reconexiones,
                "inicio": self.inicio,
                "umbral": self.umbral,
                "atraso": atraso,
                "mercados": {p: (dict(m.ultimo) if m.ultimo else None, m.titulo,
                                 m.episodio is not None)
                             for p, m in self.mercados.items()},
                "historial": list(self.historial) if con_historial else [],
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
                # max_queue=None: la libreria siempre vacia la conexion aunque el bot
                # este ocupado un momento. Sin esto, con la cola por defecto (16
                # mensajes) Polymarket corta con "slow consumer: send buffer full".
                async with connect(WS_URL, ping_interval=None, max_queue=None,
                                   max_size=None) as ws:
                    self.conectado = True
                    self._ultimo_msg = time.time()
                    self._ws_inicial = False
                    log.info("WebSocket conectado")
                    with self._lock:
                        self.libros = {}
                        for m in self.mercados.values():
                            m.t0 = None           # fuerza a suscribirse de nuevo
                            m.up = m.down = None  # conexion nueva: nada que desuscribir
                    tareas = [asyncio.create_task(self._latido(ws)),
                              asyncio.create_task(self._reloj(ws)),
                              asyncio.create_task(self._vigia_bucle())]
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
                await asyncio.sleep(2)

    async def _latido(self, ws):
        while True:
            await asyncio.sleep(SEG_LATIDO)
            await ws.send("PING")

    async def _vigia_bucle(self):
        """Duerme 50 ms y mide cuanto se paso: si el bot se traba, se despierta tarde."""
        while True:
            t = time.perf_counter()
            await asyncio.sleep(0.05)
            exceso = time.perf_counter() - t - 0.05
            if exceso > self._bucle_max_seg:
                self._bucle_max_seg = exceso

    async def _reloj(self, ws):
        """Cada segundo: revisa cambio de ventana, conexion congelada y guarda una foto."""
        try:
            while not self._parar.is_set():
                for m in self.mercados.values():
                    t0 = pm.inicio_ventana(m.periodo)
                    if t0 != m.t0:
                        await self._cambiar_ventana(ws, m, t0)
                ahora = time.time()
                if ahora - self._ultimo_msg > SEG_SIN_DATOS:
                    self._error(f"{SEG_SIN_DATOS} s sin datos: la conexión parece muerta, reconectando")
                    break
                quietos = [m.periodo for m in self.mercados.values()
                           if m.up and ahora - m.ultimo_cambio > SEG_MERCADO_QUIETO]
                if quietos:
                    self._error(f"{quietos} sin cambios hace {SEG_MERCADO_QUIETO} s: "
                                "datos congelados, reconectando")
                    break
                self._foto()
                self._registrar_diagnostico()
                if self.simulador:
                    self.simulador.tick()
                if ahora - self._ultimo_resumen >= SEG_RESUMEN_LOG:
                    self._resumen_rendimiento(ahora)
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._error(f"reloj: {e!r}")
        await ws.close()  # al detener (o ante un error) se corta la conexion

    def _registrar_diagnostico(self):
        with self._lock:
            atrasos = sorted(self._atrasos_seg)
            fila = {"hora": datetime.now().isoformat(timespec="seconds"),
                    "mensajes": self._mensajes_seg,
                    "bucle_max_ms": round(self._bucle_max_seg * 1000, 1),
                    "proceso_ms": round(self._proceso_seg * 1000, 1)}
            if atrasos:
                self._minimos.append(atrasos[0])
                base = min(self._minimos)
                p50 = atrasos[len(atrasos) // 2]
                fila.update({"atraso_min": round(atrasos[0]), "atraso_p50": round(p50),
                             "atraso_max": round(atrasos[-1]),
                             "cola_p50": round(p50 - base), "cola_max": round(atrasos[-1] - base)})
            else:
                fila.update({k: "" for k in ("atraso_min", "atraso_p50", "atraso_max",
                                             "cola_p50", "cola_max")})
            self.diagnostico.append(fila)
            self._atrasos_seg, self._proceso_seg = [], 0.0
            self._bucle_max_seg, self._mensajes_seg = 0.0, 0
        ESCRITOR.anexar("diagnostico", COLUMNAS_DIAG, fila)

    def _resumen_rendimiento(self, ahora):
        a = self.estadisticas_atraso(SEG_RESUMEN_LOG)
        with self._lock:
            filas = list(self.diagnostico)
        tasa = sum(f["mensajes"] for f in filas) / max(len(filas), 1)
        proceso = sum(f["proceso_ms"] for f in filas) / max(len(filas), 1) / 10  # % de cada segundo
        log.info("Rendimiento 5 min: %.0f msg/s | cola p95 %s ms, máx %s ms, %s s con cola > 500 ms | "
                 "traba máx. del bot %s ms | procesando %.1f %% del tiempo | atraso p50 %s ms "
                 "(incluye diferencia de reloj)", tasa, a["cola_p95"], a["cola_max"],
                 a["seg_cola_500"], a["bucle_max"], proceso, a["p50"])
        self._ultimo_resumen = ahora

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
            m.up, m.down = nuevos
            m.ultimo = None
            m.ultimo_cambio = time.time()

        log.info("[%s] Suscripto a la ventana: %s", m.periodo, m.titulo)
        if not self._ws_inicial:
            await ws.send(volcar_json({"type": "market", "assets_ids": nuevos}))
            self._ws_inicial = True
        else:
            await ws.send(volcar_json({"assets_ids": nuevos, "operation": "subscribe"}))
        if viejos:
            await ws.send(volcar_json({"assets_ids": viejos, "operation": "unsubscribe"}))

    # ----------------------------------------------------------- mensajes

    def _procesar(self, crudo):
        t_proc = time.perf_counter()
        try:
            self._procesar_mensaje(crudo)
        finally:
            self._proceso_seg += time.perf_counter() - t_proc

    def _procesar_mensaje(self, crudo):
        ahora = time.time()
        self._ultimo_msg = ahora
        if isinstance(crudo, bytes):
            crudo = crudo.decode("utf-8", "replace")
        if not crudo or crudo == "PONG" or crudo[0] not in "[{":
            return
        try:
            datos = cargar_json(crudo)
        except ValueError:
            return
        eventos = datos if isinstance(datos, list) else (datos,)
        tocados = set()

        with self._lock:
            self.mensajes += 1
            self._mensajes_seg += 1
            for ev in eventos:
                tipo = ev.get("event_type")
                if tipo == "book":  # foto completa del libro
                    self.libros[ev["asset_id"]] = {
                        "asks": {float(x["price"]): float(x["size"]) for x in ev.get("asks", ())},
                        "bids": {float(x["price"]): float(x["size"]) for x in ev.get("bids", ())},
                    }
                    tocados.add(ev["asset_id"])
                elif tipo == "price_change":  # cambio en un nivel de precio
                    cambios = ev.get("price_changes")
                    if cambios is None:  # formato anterior
                        cambios = [dict(c, asset_id=ev.get("asset_id")) for c in ev.get("changes", ())]
                    for c in cambios:
                        libro = self.libros.get(c.get("asset_id"))
                        if libro is None:
                            continue
                        lado = libro["asks"] if c.get("side") in ("SELL", "sell") else libro["bids"]
                        precio, cant = float(c["price"]), float(c["size"])
                        if cant <= 0:
                            lado.pop(precio, None)
                        else:
                            lado[precio] = cant  # size = cantidad total nueva en ese precio
                        tocados.add(c["asset_id"])
                else:
                    continue
                ts = ev.get("timestamp")
                if ts:
                    self._atraso_actual = ahora * 1000 - float(ts)
                    self._atrasos_seg.append(self._atraso_actual)

            if tocados:
                for m in self.mercados.values():
                    if m.up in tocados or m.down in tocados:
                        m.ultimo_cambio = ahora
                        m.sucio = True
                        self._chequeo_rapido(m)

    def _chequeo_rapido(self, m):
        """Solo mira el par mas barato. Hay oportunidad si y solo si ese par cuesta <= umbral."""
        lu, ld = self.libros.get(m.up), self.libros.get(m.down)
        if not lu or not ld:
            return
        pu, pd = mejor_precio(lu["asks"]), mejor_precio(ld["asks"])
        if pu is not None and pd is not None and costo_par(pu, pd) <= self.umbral:
            self._oportunidad(m, pu, pd)
        elif m.episodio:
            self._cerrar_episodio(m)

    def _oportunidad(self, m, pu, pd):
        """Hay oportunidad: calculo completo (pasa pocas veces, asi que puede ser lento)."""
        asks_up = sorted(self.libros[m.up]["asks"].items())
        asks_down = sorted(self.libros[m.down]["asks"].items())
        pares, ganancia = pares_rentables(asks_up, asks_down, self.umbral)
        costo = costo_par(pu, pd)
        ep = m.episodio
        if ep is None:
            if self.simulador:
                self.simulador.al_abrir_oportunidad(self, m, asks_up, asks_down)
            m.episodio = {
                "inicio": ahora_iso(), "_t": time.time(), "periodo": m.periodo,
                "slug": m.slug,
                "seg_restantes_al_inicio": int(m.t0 + pm.DURACION[m.periodo] - time.time()),
                "mejor_costo_par": costo, "max_pares": pares, "max_ganancia": ganancia,
                "actualizaciones": 1,
                "atraso_ms": int(self._atraso_actual) if self._atraso_actual is not None else "-",
                "cola_ms": (int(self._atraso_actual - self.base_atraso())
                            if self._atraso_actual is not None and self._minimos else "-"),
            }
        else:
            ep["mejor_costo_par"] = min(ep["mejor_costo_par"], costo)
            ep["max_pares"] = max(ep["max_pares"], pares)
            ep["max_ganancia"] = max(ep["max_ganancia"], ganancia)
            ep["actualizaciones"] += 1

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
        log.info("Oportunidad [%s] duró %d ms, hasta %s pares, ganancia máx. $%s (cola %s ms)",
                 ep["periodo"], ep["duracion_ms"], ep["max_pares"], ep["max_ganancia"],
                 ep["cola_ms"])
        m.episodio = None

    # ----------------------------------------------------------- foto por segundo

    def _calcular_fila(self, m):
        lu, ld = self.libros.get(m.up), self.libros.get(m.down)
        if not lu or not ld:
            return None
        asks_up, asks_down = sorted(lu["asks"].items()), sorted(ld["asks"].items())
        r = pm.analizar(asks_up, asks_down, 10)
        pares, ganancia = pares_rentables(asks_up, asks_down, self.umbral)
        return {
            "hora": ahora_iso(),
            "periodo": m.periodo,
            "slug": m.slug,
            "seg_restantes": int(m.t0 + pm.DURACION[m.periodo] - time.time()),
            "mejor_up": r["mejor_up"],
            "acciones_up": asks_up[0][1] if asks_up else 0,
            "mejor_down": r["mejor_down"],
            "acciones_down": asks_down[0][1] if asks_down else 0,
            "suma_mejores": round(r["suma_mejores"], 4) if r["suma_mejores"] else "",
            "costo_10_pares": round(r["costo_par_con_comision"], 4) if r["costo_par_con_comision"] else "",
            "pares_rentables": round(pares, 2),
            "ganancia_si_compraba": round(ganancia, 4),
        }

    def _foto(self):
        with self._lock:
            for m in self.mercados.values():
                if m.sucio:
                    m.ultimo = self._calcular_fila(m) or m.ultimo
                    m.sucio = False
                if not m.ultimo:
                    continue
                fila = dict(m.ultimo)
                fila["hora"] = datetime.now().isoformat(timespec="seconds")
                fila["seg_restantes"] = int(m.t0 + pm.DURACION[m.periodo] - time.time())
                m.ultimo["seg_restantes"] = fila["seg_restantes"]
                self.historial.append(fila)
                ESCRITOR.anexar("lecturas", COLUMNAS, fila)
        ESCRITOR.vaciar()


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
            e = mon.estado(con_historial=False)
            for ep in e["episodios"][vistos:]:
                print(f"\n*** OPORTUNIDAD [{ep['periodo']}] duró {ep['duracion_ms']} ms, "
                      f"hasta {ep['max_pares']} pares, ganancia ${ep['max_ganancia']} ***")
            vistos = len(e["episodios"])
            partes = [f"[{per}] {u['mejor_up']}+{u['mejor_down']}={u['suma_mejores']}"
                      for per, (u, _, _) in e["mercados"].items() if u]
            estado = "conectado" if e["conectado"] else "conectando..."
            print(f"\r{estado} | msgs {e['mensajes']} | cola {e['atraso']['cola_p95']} ms | "
                  + " | ".join(partes) + "     ", end="")
    except KeyboardInterrupt:
        mon.detener()
        print(f"\n\nListo. {len(mon.episodios)} oportunidades registradas en {CARPETA_DATOS}/")


if __name__ == "__main__":
    main()
