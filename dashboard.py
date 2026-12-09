"""
Dashboard web local: VISOR del bot (modo SOLO LECTURA)

Primero arrancá el bot en una ventana de PowerShell:
  python correr_bot.py
Y en otra ventana el dashboard:
  streamlit run dashboard.py

El dashboard solo lee los archivos de datos/: podés abrirlo, cerrarlo o
recargarlo cuando quieras sin afectar al bot.
"""

import glob
import io
import json
import os
import time
from datetime import datetime, timedelta

import altair as alt
import pandas as pd
import streamlit as st

from paso2_monitor import CARPETA_DATOS

st.set_page_config(page_title="Polymarket BTC - Simulador", page_icon="📈", layout="wide")

COLORES = {"15m": "#257de0", "5m": "#f47230"}  # azul / naranja
ARCHIVO_ESTADO_BOT = os.path.join(CARPETA_DATOS, "estado_bot.json")


# ---------------------------------------------------------------------------
# Lectura de archivos
# ---------------------------------------------------------------------------

def leer_json(ruta):
    for _ in range(3):  # por si justo lo esta reescribiendo el bot
        try:
            with open(ruta, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, PermissionError):
            time.sleep(0.05)
    return None


def leer_cola_csv(ruta, max_bytes=600_000):
    """Lee solo el final de un CSV grande (mas el encabezado)."""
    if not os.path.exists(ruta):
        return pd.DataFrame()
    tam = os.path.getsize(ruta)
    with open(ruta, "rb") as f:
        encabezado = f.readline()
        if tam <= max_bytes:
            cuerpo = f.read()
        else:
            f.seek(tam - max_bytes)
            f.readline()  # descarta la linea cortada
            cuerpo = f.read()
    return pd.read_csv(io.BytesIO(encabezado + cuerpo))


@st.cache_data
def leer_csv_completo(ruta, _mtime):
    """Cacheado: solo se vuelve a leer si el archivo cambio."""
    return pd.read_csv(ruta)


def ruta_hoy(nombre):
    return os.path.join(CARPETA_DATOS, f"{nombre}_{datetime.now():%Y-%m-%d}.csv")


# ---------------------------------------------------------------------------
# Barra lateral
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Visor")
    minutos = st.slider("Minutos en el gráfico", 5, 120, 30, 5)
    simuladores = sorted(glob.glob(os.path.join(CARPETA_DATOS, "simulador_demora*.json")))
    actual = (leer_json(ARCHIVO_ESTADO_BOT) or {}).get("archivo_simulador")
    opciones = [os.path.basename(x) for x in simuladores]
    elegido = None
    if opciones:
        nombre_actual = os.path.basename(actual) if actual else None
        idx = opciones.index(nombre_actual) if nombre_actual in opciones else 0
        elegido = st.selectbox("Simulación a mostrar", opciones, index=idx,
                               help="Hay un archivo por cada demora que probaste.")
    st.divider()
    st.caption("El bot se controla desde PowerShell: `python correr_bot.py` para "
               "iniciarlo, **Ctrl + C** para cortarlo.")
    st.caption("Modo simulación: solo lee datos públicos de Polymarket. "
               "No usa claves ni envía órdenes.")


st.title("📈 Polymarket BTC Up/Down — Simulador de arbitraje de pares")


# ---------------------------------------------------------------------------
# Panel en vivo
# ---------------------------------------------------------------------------

def mostrar_simulacion(s):
    ops = s["operaciones"]
    cerradas = [o for o in ops if o["estado"] == "cerrada"]
    pendientes = [o for o in ops if o["estado"] == "esperando cierre"]
    llenadas = [o for o in ops if o["estado"] != "perdida por demora"]
    cfg = s["config"]

    st.divider()
    st.subheader("💼 Simulación de operaciones (taker)")
    st.caption(f"Demora {cfg['demora_ms']} ms · máx. {cfg['max_pares']} pares por operación · "
               f"saldo inicial ${cfg['saldo_inicial']:.2f} · guardado {s['guardado']}")
    a, b, c, d = st.columns(4)
    a.metric("Saldo disponible", f"${s['saldo']:.2f}")
    b.metric("En juego (esperando cierre)", f"${sum(o['costo_total'] for o in pendientes):.2f}")
    c.metric("Ganancia neta (cerradas)", f"${sum(o['resultado'] for o in cerradas):+.2f}")
    d.metric("Órdenes que llegaron a tiempo",
             f"{len(llenadas) / len(ops) * 100:.0f}%" if ops else "-",
             help="De las órdenes disparadas, cuántas compraron al menos una acción.")
    a, b, c, _ = st.columns(4)
    a.metric("Oportunidades vistas", s["oportunidades_vistas"])
    b.metric("Perdidas por demora", len(ops) - len(llenadas))
    c.metric("Con pata suelta", sum(1 for o in llenadas if o["acciones_sueltas"] > 0),
             help="Se llenó un lado más que el otro: esas acciones quedan apostadas.")

    if len(s["historial_saldo"]) > 1:
        hs = pd.DataFrame(s["historial_saldo"], columns=["hora", "saldo"])
        hs["hora"] = pd.to_datetime(hs["hora"])
        st.markdown("**Saldo disponible**, baja al comprar y sube al cobrar en el cierre")
        graf = alt.Chart(hs).mark_line(strokeWidth=2, interpolate="step-after",
                                       color=COLORES["15m"]).encode(
            x=alt.X("hora:T", title=None),
            y=alt.Y("saldo:Q", title="USD", scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip("hora:T", format="%H:%M:%S"),
                     alt.Tooltip("saldo:Q", format="$.2f")])
        st.altair_chart(graf.properties(height=220), width="stretch")

    if ops:
        st.dataframe(pd.DataFrame(ops).iloc[::-1][
            ["id", "detectada", "periodo", "estado", "pares_objetivo", "acciones_up",
             "acciones_down", "lado_suelto", "costo_total", "ganador", "pago", "resultado"]],
            hide_index=True, width="stretch")


@st.fragment(run_every=2)
def panel_en_vivo():
    e = leer_json(ARCHIVO_ESTADO_BOT)
    if not e:
        st.info("No encuentro datos del bot. Arrancalo con `python correr_bot.py`.")
        return

    atraso = time.time() - e["actualizado"]
    if atraso > 10:
        st.error(f"⚪ El bot no está corriendo (última actualización hace "
                 f"{timedelta(seconds=int(atraso))}). Se muestran los últimos datos.")
    else:
        corriendo = timedelta(seconds=int(time.time() - e["inicio"])) if e.get("inicio") else "-"
        estado = "🟢 Conectado en tiempo real" if e["conectado"] else "🟡 Reconectando..."
        a = e.get("atraso") or {}
        atraso = (f" · cola de datos p95 {a['cola_p95']} ms (máx {a['cola_max']} ms, último minuto)"
                  if a.get("cola_p95") is not None else "")
        st.caption(f"{estado} · corriendo hace {corriendo} · "
                   f"{e['mensajes']:,} mensajes · {e['reconexiones']} reconexiones"
                   .replace(",", ".") + atraso)

    # --- Tarjetas por mercado ---
    mercados = e.get("mercados", {})
    cols = st.columns(max(len(mercados), 1))
    for col, (per, info) in zip(cols, mercados.items()):
        f = info["ultimo"]
        with col.container(border=True):
            st.subheader(f"BTC {per}")
            if not f:
                st.write("Esperando datos...")
                continue
            restante = max(int(f["seg_restantes"]), 0)
            st.caption(f"{info['titulo']} · cierra en {restante // 60}m {restante % 60:02d}s")
            a, b, c = st.columns(3)
            a.metric("Up", f["mejor_up"])
            b.metric("Down", f["mejor_down"])
            c.metric("Suma", f["suma_mejores"])
            d, g = st.columns(2)
            d.metric("Costo real (10 pares)", f["costo_10_pares"] or "sin liquidez")
            if info["oportunidad_abierta"]:
                g.metric("✅ Oportunidad", f"{f['pares_rentables']:g} pares",
                         f"+${f['ganancia_si_compraba']}")
            else:
                g.metric("Oportunidad", "No")

    # --- Grafico de la suma Up + Down ---
    df = leer_cola_csv(ruta_hoy("lecturas"))
    if len(df):
        df = df.dropna(subset=["suma_mejores"])
        df["hora"] = pd.to_datetime(df["hora"])
        df = df[df["hora"] >= datetime.now() - timedelta(minutes=minutos)]
    if len(df):
        st.markdown(f"**Suma de mejores precios (Up + Down)**, últimos {minutos} min; "
                    "la línea punteada es el umbral")
        lineas = alt.Chart(df).mark_line(strokeWidth=2).encode(
            x=alt.X("hora:T", title=None),
            y=alt.Y("suma_mejores:Q", title="Up + Down", scale=alt.Scale(zero=False)),
            color=alt.Color("periodo:N", title="Mercado",
                            scale=alt.Scale(domain=list(COLORES), range=list(COLORES.values()))),
            tooltip=[alt.Tooltip("hora:T", format="%H:%M:%S"), "periodo", "mejor_up",
                     "mejor_down", "suma_mejores", "costo_10_pares", "pares_rentables"],
        )
        linea_umbral = alt.Chart(pd.DataFrame({"y": [e["umbral"]]})).mark_rule(
            strokeDash=[6, 4], color="#9c9c9c").encode(y="y:Q")
        st.altair_chart((lineas + linea_umbral).properties(height=320), width="stretch")

    for err in e.get("errores", [])[-3:]:
        st.warning(err)

    if elegido:
        s = leer_json(os.path.join(CARPETA_DATOS, elegido))
        if s:
            mostrar_simulacion(s)


panel_en_vivo()


# ---------------------------------------------------------------------------
# Resumen del dia (se actualiza cada 30 s)
# ---------------------------------------------------------------------------

@st.fragment(run_every=30)
def resumen_del_dia():
    st.divider()
    st.subheader("Resumen de hoy")
    ruta_ops = ruta_hoy("oportunidades")
    ops = (leer_csv_completo(ruta_ops, os.path.getmtime(ruta_ops))
           if os.path.exists(ruta_ops) else pd.DataFrame())

    a, b, c, d = st.columns(4)
    a.metric("Oportunidades", len(ops))
    if len(ops):
        mejor_por_ventana = ops.groupby("slug")["max_ganancia"].max()
        b.metric("Ventanas con oportunidad", mejor_por_ventana.size)
        c.metric("Duración mediana", f"{ops['duracion_ms'].median():.0f} ms")
        d.metric("Ganancia teórica", f"${mejor_por_ventana.sum():.2f}",
                 help="Suma de la mejor oportunidad de cada ventana. Supone que se llenan las "
                      "dos patas al precio visto y sin demora, así que es un techo.")
        st.dataframe(ops.sort_values("inicio", ascending=False), hide_index=True, width="stretch")
    else:
        b.metric("Ventanas con oportunidad", 0)
        c.metric("Duración mediana", "-")
        d.metric("Ganancia teórica", "$0.00")
    st.caption(f"Archivos en {CARPETA_DATOS}/ · registro de eventos en {CARPETA_DATOS}/bot.log")


resumen_del_dia()
