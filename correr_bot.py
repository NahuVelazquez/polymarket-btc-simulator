"""
Corre el bot completo, sin dashboard, pensado para dejarlo varias horas.

  - Monitor en tiempo real por WebSocket (con reconexion automatica).
  - Simulador de operaciones taker (sin dinero real).
  - Guarda todo en datos/ y un registro de eventos en datos/bot.log.
  - Publica su estado en datos/estado_bot.json para que el dashboard lo muestre.

Uso:
  python correr_bot.py                      -> 15m y 5m, demora 300 ms, saldo $100
  python correr_bot.py --demora 500         -> otra demora (tiene su propio saldo)
  python correr_bot.py --reiniciar          -> empieza el saldo de cero
  python correr_bot.py --sin-simulacion     -> solo registra oportunidades
Para cortar: Ctrl + C (muestra un reporte final)
"""

import argparse
import logging
import os
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

import paso1_mercado as pm
from monitor_ws import MonitorWS
from paso2_monitor import CARPETA_DATOS
from simulador import SimuladorTaker, archivo_estado_para, escribir_json

ARCHIVO_ESTADO_BOT = os.path.join(CARPETA_DATOS, "estado_bot.json")
log = logging.getLogger("bot")


def configurar_log():
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    formato = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    archivo = RotatingFileHandler(os.path.join(CARPETA_DATOS, "bot.log"),
                                  maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    archivo.setFormatter(formato)
    log.addHandler(archivo)
    log.setLevel(logging.INFO)


def publicar_estado(mon, sim, args):
    """Foto del estado para el dashboard (se reescribe cada segundo)."""
    e = mon.estado(con_historial=False)
    escribir_json(ARCHIVO_ESTADO_BOT, {
        "actualizado": time.time(),
        "inicio": e["inicio"],
        "conectado": e["conectado"],
        "mensajes": e["mensajes"],
        "reconexiones": e["reconexiones"],
        "umbral": e["umbral"],
        "atraso": e["atraso"],
        "periodos": args.periodos,
        "mercados": {p: {"ultimo": u, "titulo": t, "oportunidad_abierta": ab}
                     for p, (u, t, ab) in e["mercados"].items()},
        "errores": e["errores"],
        "archivo_simulador": sim.archivo_estado if sim else None,
    })


def reporte(mon, sim):
    e = mon.estado(con_historial=False)
    a = e["atraso"]
    horas = timedelta(seconds=int(time.time() - (e["inicio"] or time.time())))
    lineas = [
        "", "=" * 50, "REPORTE FINAL", "=" * 50,
        f"Tiempo corriendo     : {horas}",
        f"Mensajes recibidos   : {e['mensajes']:,}".replace(",", "."),
        f"Reconexiones         : {e['reconexiones']}",
        (f"Cola (últimos 60 s)  : p95 {a['cola_p95']} ms, máx {a['cola_max']} ms, "
         f"traba máx. del bot {a['bucle_max']} ms" if a["p50"] is not None
         else "Cola                 : sin datos"),
        f"Diagnóstico completo : {CARPETA_DATOS}/diagnostico_FECHA.csv y resúmenes en bot.log",
        f"Oportunidades        : {len(e['episodios'])} (en esta sesión)",
    ]
    if sim:
        s = sim.estado()
        lineas += [
            f"Operaciones          : {s['disparadas']} disparadas, {s['llenadas']} llenadas, "
            f"{s['perdidas_por_demora']} perdidas por demora, {s['con_pata_suelta']} con pata suelta",
            f"Saldo disponible     : ${s['saldo']:.2f} (inicial ${s['config']['saldo_inicial']:.2f})",
            f"En juego             : ${s['en_juego']:.2f} (se liquida al volver a correr)",
            f"Ganancia neta        : ${s['ganancia_neta']:+.2f}",
        ]
    lineas += [f"Datos en             : {CARPETA_DATOS}/", "=" * 50]
    texto = "\n".join(lineas)
    print(texto)
    log.info("Reporte final:%s", texto)


def main():
    p = argparse.ArgumentParser(description="Bot simulador Polymarket BTC Up/Down")
    p.add_argument("--periodos", nargs="+", choices=pm.DURACION, default=["15m", "5m"])
    p.add_argument("--umbral", type=float, default=pm.UMBRAL)
    p.add_argument("--demora", type=int, default=300, help="demora simulada de las órdenes (ms)")
    p.add_argument("--saldo", type=float, default=100.0, help="saldo inicial simulado (USD)")
    p.add_argument("--max-pares", type=int, default=50)
    p.add_argument("--reiniciar", action="store_true", help="ignora el saldo guardado")
    p.add_argument("--sin-simulacion", action="store_true")
    args = p.parse_args()

    configurar_log()
    log.info("Inicio: periodos=%s umbral=%s demora=%sms", args.periodos, args.umbral, args.demora)

    mon = MonitorWS()
    sim = None
    if not args.sin_simulacion:
        sim = SimuladorTaker(args.saldo, args.demora, args.max_pares,
                             archivo_estado=archivo_estado_para(args.demora))
        if not args.reiniciar and sim.cargar():
            print(f"Retomando simulación guardada: saldo ${sim.saldo:.2f}, "
                  f"{sum(o['estado'] == 'esperando cierre' for o in sim.operaciones)} "
                  f"operaciones esperando cierre.")
            log.info("Estado del simulador retomado (saldo $%.2f)", sim.saldo)
        else:
            sim.guardar()
        mon.simulador = sim

    mon.iniciar(args.periodos, args.umbral)
    print(f"Bot corriendo desde {datetime.now():%H:%M}. Registro en {CARPETA_DATOS}/bot.log")
    print("Abrí el dashboard en otra ventana:  streamlit run dashboard.py")
    print("Para cortar: Ctrl + C\n")

    try:
        while True:
            time.sleep(1)
            publicar_estado(mon, sim, args)
            e = mon.estado(con_historial=False)
            partes = [f"[{per}] {u['suma_mejores']}" + (" ¡OPORTUNIDAD!" if ab else "")
                      for per, (u, _, ab) in e["mercados"].items() if u]
            conex = "conectado" if e["conectado"] else "reconectando"
            saldo = f" | saldo ${sim.saldo:.2f}" if sim else ""
            print(f"\r{datetime.now():%H:%M:%S} {conex} | msgs {e['mensajes']} | "
                  f"cola {e['atraso']['cola_p95'] if e['atraso']['cola_p95'] is not None else '-'} ms | "
                  f"oport. {len(e['episodios'])}{saldo} | " + " ".join(partes) + "      ",
                  end="", flush=True)
    except KeyboardInterrupt:
        print("\nDeteniendo...")
        mon.detener()
        if sim:
            sim.guardar()
        publicar_estado(mon, sim, args)
        reporte(mon, sim)


if __name__ == "__main__":
    main()
