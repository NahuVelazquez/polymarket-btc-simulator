"""
Paso 3a - Ejecucion simulada en modo taker (SIN DINERO REAL)

Cuando el monitor detecta una oportunidad, el simulador "manda" dos ordenes
de compra (Up y Down) con un precio limite. Las ordenes "llegan" despues de
una demora configurable, y recien ahi se llenan contra el libro REAL de ese
momento. Si la oportunidad ya desaparecio, no se compra nada; si se llena
una sola pata, queda una posicion descubierta que se define al cierre.

Al cierre de cada ventana:
  - cada par completo (1 Up + 1 Down) paga $1 seguro;
  - las acciones sueltas pagan $1 si su lado gano, o $0 si perdio.

Todo se registra en datos/operaciones_FECHA.csv y en un saldo virtual.
"""

import asyncio
import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime

import paso1_mercado as pm
from monitor_ws import anexar_csv
from paso2_monitor import CARPETA_DATOS

log = logging.getLogger("bot")

COLUMNAS_OPER = [
    "id", "detectada", "ejecutada", "periodo", "slug", "demora_ms", "pares_objetivo",
    "limite_up", "limite_down", "acciones_up", "acciones_down", "pares_completos",
    "lado_suelto", "acciones_sueltas", "costo_total", "ganador", "pago", "resultado",
    "estado",
]


def plan_compra(asks_up, asks_down, umbral, max_pares):
    """
    Igual que pares_rentables, pero ademas devuelve el precio mas alto que se
    uso de cada lado: ese es el precio limite de cada orden.
    """
    up = [list(x) for x in asks_up]
    down = [list(x) for x in asks_down]
    i = j = 0
    pares = 0.0
    lim_up = lim_down = None
    while i < len(up) and j < len(down) and pares < max_pares:
        pu, qu = up[i]
        pd, qd = down[j]
        if pu + pd + pm.comision(1, pu) + pm.comision(1, pd) > umbral:
            break
        q = min(qu, qd, max_pares - pares)
        pares += q
        lim_up, lim_down = pu, pd
        up[i][1] -= q
        down[j][1] -= q
        if up[i][1] <= 1e-9:
            i += 1
        if down[j][1] <= 1e-9:
            j += 1
    return pares, lim_up, lim_down


def llenar(asks, cantidad, limite):
    """Compra hasta 'cantidad' acciones a precio <= limite. Devuelve (acciones, costo)."""
    comprado = costo = 0.0
    for precio, disponible in asks:
        if precio > limite + 1e-9 or comprado >= cantidad:
            break
        q = min(disponible, cantidad - comprado)
        comprado += q
        costo += q * precio + pm.comision(q, precio)
    return comprado, costo


class SimuladorTaker:

    def __init__(self, saldo_inicial=100.0, demora_ms=300, max_pares=50, max_por_ventana=3,
                 archivo_estado=None):
        self._lock = threading.RLock()
        self.archivo_estado = archivo_estado
        self.saldo_inicial = saldo_inicial
        self.saldo = saldo_inicial
        self.demora_ms = demora_ms
        self.max_pares = max_pares
        self.max_por_ventana = max_por_ventana
        self.operaciones = deque(maxlen=1000)
        self.historial_saldo = deque([(datetime.now().isoformat(timespec="seconds"),
                                       saldo_inicial)], maxlen=5000)
        self.oportunidades_vistas = 0
        self.por_ventana = {}       # slug -> operaciones disparadas
        self._siguiente_id = 1
        self._ultimo_chequeo = 0.0
        self._resolviendo = False

    # ----------------------------------------------------------- disparo

    def al_abrir_oportunidad(self, monitor, m, asks_up, asks_down):
        """Lo llama el monitor (dentro del bucle asyncio) al aparecer una oportunidad."""
        with self._lock:
            self.oportunidades_vistas += 1
            if self.por_ventana.get(m.slug, 0) >= self.max_por_ventana:
                return
            # no gastar mas de lo que hay: cada par cuesta como mucho ~umbral
            tope = min(self.max_pares, int(self.saldo / max(monitor.umbral, 0.01)))
            if tope < 1:
                return
            pares, lim_up, lim_down = plan_compra(asks_up, asks_down, monitor.umbral, tope)
            if pares <= 0:
                return
            self.por_ventana[m.slug] = self.por_ventana.get(m.slug, 0) + 1
            orden = {
                "id": self._siguiente_id,
                "detectada": datetime.now().isoformat(timespec="milliseconds"),
                "periodo": m.periodo, "slug": m.slug, "fin_ventana": m.t0 + pm.DURACION[m.periodo],
                "up": m.up, "down": m.down, "demora_ms": self.demora_ms,
                "pares_objetivo": round(pares, 2), "limite_up": lim_up, "limite_down": lim_down,
            }
            self._siguiente_id += 1
        asyncio.get_running_loop().call_later(
            self.demora_ms / 1000, self._ejecutar, monitor, orden)

    def _ejecutar(self, monitor, orden):
        """Pasada la demora: llena contra el libro tal como esta AHORA."""
        with monitor._lock:
            lu = monitor.libros.get(orden["up"])
            ld = monitor.libros.get(orden["down"])
            asks_up = sorted(lu["asks"].items()) if lu else []
            asks_down = sorted(ld["asks"].items()) if ld else []
        q_up, c_up = llenar(asks_up, orden["pares_objetivo"], orden["limite_up"])
        q_dn, c_dn = llenar(asks_down, orden["pares_objetivo"], orden["limite_down"])

        completos = min(q_up, q_dn)
        suelto = "Up" if q_up > q_dn else "Down" if q_dn > q_up else ""
        costo = c_up + c_dn
        op = dict(orden)
        op.update({
            "ejecutada": datetime.now().isoformat(timespec="milliseconds"),
            "acciones_up": round(q_up, 2), "acciones_down": round(q_dn, 2),
            "pares_completos": round(completos, 2), "lado_suelto": suelto,
            "acciones_sueltas": round(abs(q_up - q_dn), 2), "costo_total": round(costo, 4),
            "ganador": "", "pago": "", "resultado": "",
        })
        with self._lock:
            if q_up == 0 and q_dn == 0:
                op["estado"] = "perdida por demora"   # la oportunidad ya no estaba
                op["resultado"] = 0.0
                anexar_csv("operaciones", COLUMNAS_OPER, op)
            else:
                op["estado"] = "esperando cierre"
                self.saldo -= costo
                self._anotar_saldo()
            self.operaciones.append(op)
            log.info("Operación #%d [%s]: %s (Up %s / Down %s, costo $%s)", op["id"], op["periodo"],
                     op["estado"], op["acciones_up"], op["acciones_down"], op["costo_total"])
            self.guardar()

    # ----------------------------------------------------------- liquidacion

    def tick(self):
        """Lo llama el monitor cada segundo: cada 15 s revisa ventanas cerradas."""
        with self._lock:
            ahora = time.time()
            if self._resolviendo or ahora - self._ultimo_chequeo < 15:
                return
            pendientes = [op for op in self.operaciones
                          if op["estado"] == "esperando cierre" and ahora > op["fin_ventana"]]
            if not pendientes:
                return
            self._ultimo_chequeo = ahora
            self._resolviendo = True
        asyncio.get_running_loop().create_task(self._liquidar(pendientes))

    async def _liquidar(self, pendientes):
        try:
            ganadores = {}
            for slug in {op["slug"] for op in pendientes}:
                try:
                    ganadores[slug] = await asyncio.to_thread(pm.resultado, slug)
                except Exception:
                    ganadores[slug] = None  # se reintenta en el proximo chequeo
            with self._lock:
                for op in pendientes:
                    ganador = ganadores.get(op["slug"])
                    if not ganador:
                        continue
                    pago = op["pares_completos"]
                    if op["lado_suelto"] == ganador:
                        pago += op["acciones_sueltas"]
                    op.update({"ganador": ganador, "pago": round(pago, 4),
                               "resultado": round(pago - op["costo_total"], 4),
                               "estado": "cerrada"})
                    self.saldo += pago
                    anexar_csv("operaciones", COLUMNAS_OPER, op)
                    log.info("Operación #%d liquidada: ganó %s, cobra $%s, resultado $%+.4f",
                             op["id"], ganador, op["pago"], op["resultado"])
                self._anotar_saldo()
                self.guardar()
        finally:
            self._resolviendo = False

    # ----------------------------------------------------------- persistencia

    def guardar(self):
        """Guarda saldo y operaciones para poder retomar si el bot se corta."""
        if not self.archivo_estado:
            return
        with self._lock:
            datos = {
                "config": {"saldo_inicial": self.saldo_inicial, "demora_ms": self.demora_ms,
                           "max_pares": self.max_pares, "max_por_ventana": self.max_por_ventana},
                "saldo": self.saldo,
                "siguiente_id": self._siguiente_id,
                "oportunidades_vistas": self.oportunidades_vistas,
                "por_ventana": self.por_ventana,
                "operaciones": list(self.operaciones),
                "historial_saldo": list(self.historial_saldo),
                "guardado": datetime.now().isoformat(timespec="seconds"),
            }
        escribir_json(self.archivo_estado, datos)

    def cargar(self):
        """Retoma un estado guardado. Devuelve True si habia uno."""
        if not self.archivo_estado or not os.path.exists(self.archivo_estado):
            return False
        with open(self.archivo_estado, encoding="utf-8") as f:
            d = json.load(f)
        with self._lock:
            self.saldo_inicial = d["config"]["saldo_inicial"]
            self.saldo = d["saldo"]
            self._siguiente_id = d["siguiente_id"]
            self.oportunidades_vistas = d["oportunidades_vistas"]
            self.por_ventana = d["por_ventana"]
            self.operaciones = deque(d["operaciones"], maxlen=1000)
            self.historial_saldo = deque([tuple(x) for x in d["historial_saldo"]], maxlen=5000)
        return True

    # ----------------------------------------------------------- estado

    def _anotar_saldo(self):
        self.historial_saldo.append((datetime.now().isoformat(timespec="seconds"), self.saldo))

    def estado(self):
        with self._lock:
            ops = list(self.operaciones)
            cerradas = [o for o in ops if o["estado"] == "cerrada"]
            en_juego = sum(o["costo_total"] for o in ops if o["estado"] == "esperando cierre")
            llenadas = [o for o in ops if o["estado"] != "perdida por demora"]
            return {
                "config": {"saldo_inicial": self.saldo_inicial, "demora_ms": self.demora_ms,
                           "max_pares": self.max_pares},
                "saldo": self.saldo,
                "en_juego": en_juego,
                "ganancia_neta": sum(o["resultado"] for o in cerradas),
                "oportunidades_vistas": self.oportunidades_vistas,
                "disparadas": len(ops),
                "llenadas": len(llenadas),
                "perdidas_por_demora": len(ops) - len(llenadas),
                "con_pata_suelta": sum(1 for o in llenadas if o["acciones_sueltas"] > 0),
                "operaciones": ops,
                "historial_saldo": list(self.historial_saldo),
            }


def escribir_json(ruta, datos):
    """Escribe en un archivo temporal y lo renombra, asi nunca queda un JSON a medias."""
    os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False)
    for _ in range(5):  # en Windows puede fallar si el dashboard lo esta leyendo justo
        try:
            os.replace(tmp, ruta)
            return
        except PermissionError:
            time.sleep(0.05)


def archivo_estado_para(demora_ms):
    """Un archivo de estado por demora: asi cada prueba tiene su propio saldo."""
    return os.path.join(CARPETA_DATOS, f"simulador_demora{demora_ms}ms.json")
