"""
Dashboard web local del bot (modo SOLO LECTURA)

Uso:
  streamlit run dashboard.py
Se abre solo en el navegador (http://localhost:8501).
"""

import csv
import os
import time
from datetime import datetime

import altair as alt
import pandas as pd
import requests
import streamlit as st

import paso1_mercado as pm
from paso2_monitor import CARPETA_DATOS, COLUMNAS, Mercado

st.set_page_config(page_title="Polymarket BTC - Simulador", page_icon="📈", layout="wide")

COLORES = {"15m": "#257de0", "5m": "#f47230"}  # azul / naranja
MAX_HISTORIAL = 1500                          # lecturas que se guardan en memoria


# ---------------------------------------------------------------------------
# Estado de la sesion
# ---------------------------------------------------------------------------

ss = st.session_state
ss.setdefault("corriendo", False)
ss.setdefault("mercados", {})
ss.setdefault("historial", [])
ss.setdefault("ultimo", {})
ss.setdefault("errores", [])


def ruta_csv_hoy():
    return os.path.join(CARPETA_DATOS, f"lecturas_{datetime.now():%Y-%m-%d}.csv")


def guardar_fila(fila):
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    ruta = ruta_csv_hoy()
    nuevo = not os.path.exists(ruta)
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNAS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def tomar_lectura(periodos, umbral):
    for per in periodos:
        m = ss.mercados.setdefault(per, Mercado(per))
        try:
            fila = m.leer(umbral)
        except (requests.exceptions.RequestException, LookupError, ValueError) as e:
            ss.errores.append(f"{datetime.now():%H:%M:%S} [{per}] {e}")
            ss.errores = ss.errores[-5:]
            continue
        guardar_fila(fila)
        ss.ultimo[per] = fila
        ss.historial.append(fila)
    ss.historial = ss.historial[-MAX_HISTORIAL:]


# ---------------------------------------------------------------------------
# Barra lateral: controles
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Configuración")
    periodos = st.multiselect("Mercados", ["15m", "5m"], default=["15m", "5m"])
    intervalo = st.slider("Intervalo entre lecturas (s)", 1, 10, 2)
    umbral = st.number_input("Umbral del par (≤)", 0.80, 1.00, pm.UMBRAL, 0.01, format="%.2f")

    c1, c2 = st.columns(2)
    if c1.button("▶ Iniciar", width="stretch", disabled=ss.corriendo or not periodos):
        ss.corriendo = True
        st.rerun()
    if c2.button("■ Detener", width="stretch", disabled=not ss.corriendo):
        ss.corriendo = False
        st.rerun()

    st.caption("🟢 Monitoreando" if ss.corriendo else "⚪ Detenido")
    st.divider()
    st.caption("Modo simulación: solo lee datos públicos de Polymarket. "
               "No usa claves ni envía órdenes.")


st.title("📈 Polymarket BTC Up/Down — Simulador de arbitraje de pares")


# ---------------------------------------------------------------------------
# Panel en vivo (se refresca solo mientras corre)
# ---------------------------------------------------------------------------

@st.fragment(run_every=intervalo if ss.corriendo else None)
def panel_en_vivo():
    if ss.corriendo:
        tomar_lectura(periodos, umbral)

    # --- Tarjetas por mercado ---
    cols = st.columns(max(len(periodos), 1))
    for col, per in zip(cols, periodos):
        f = ss.ultimo.get(per)
        with col.container(border=True):
            st.subheader(f"BTC {per}")
            if not f:
                st.write("Sin datos todavía. Tocá **Iniciar**.")
                continue
            restante = max(int(f["seg_restantes"]), 0)
            st.caption(f"{f['slug']} · cierra en {restante // 60}m {restante % 60:02d}s")
            a, b, c = st.columns(3)
            a.metric("Up", f["mejor_up"])
            b.metric("Down", f["mejor_down"])
            c.metric("Suma", f["suma_mejores"])
            d, e = st.columns(2)
            d.metric("Costo real (10 pares)", f["costo_10_pares"] or "sin liquidez")
            if f["pares_rentables"] > 0:
                e.metric("✅ Oportunidad", f"{f['pares_rentables']:g} pares",
                         f"+${f['ganancia_si_compraba']}")
            else:
                e.metric("Oportunidad", "No")

    # --- Grafico de la suma Up + Down ---
    if ss.historial:
        df = pd.DataFrame(ss.historial)
        df["hora"] = pd.to_datetime(df["hora"])
        df = df[df["suma_mejores"] != ""]
        df["suma_mejores"] = df["suma_mejores"].astype(float)

        st.markdown("**Suma de mejores precios (Up + Down)** — la línea punteada es el umbral")
        lineas = alt.Chart(df).mark_line(strokeWidth=2).encode(
            x=alt.X("hora:T", title=None),
            y=alt.Y("suma_mejores:Q", title="Up + Down", scale=alt.Scale(zero=False)),
            color=alt.Color("periodo:N", title="Mercado",
                            scale=alt.Scale(domain=list(COLORES), range=list(COLORES.values()))),
            tooltip=[alt.Tooltip("hora:T", format="%H:%M:%S"), "periodo", "mejor_up",
                     "mejor_down", "suma_mejores", "costo_10_pares", "pares_rentables"],
        )
        linea_umbral = alt.Chart(pd.DataFrame({"y": [umbral]})).mark_rule(
            strokeDash=[6, 4], color="#9c9c9c").encode(y="y:Q")
        st.altair_chart((lineas + linea_umbral).properties(height=320), width="stretch")

    for err in ss.errores[-3:]:
        st.warning(err)


panel_en_vivo()


# ---------------------------------------------------------------------------
# Resumen del dia (lee el CSV completo)
# ---------------------------------------------------------------------------

st.divider()
st.subheader("Resumen de hoy")
ruta = ruta_csv_hoy()
if not os.path.exists(ruta):
    st.write("Todavía no hay lecturas guardadas hoy.")
else:
    hoy = pd.read_csv(ruta)
    ops = hoy[hoy["pares_rentables"] > 0]
    # Una misma oportunidad aparece en varias lecturas seguidas: por ventana
    # contamos solo la mejor, para no sumar la misma ganancia varias veces.
    mejor_por_ventana = ops.groupby("slug")["ganancia_si_compraba"].max()

    a, b, c, d = st.columns(4)
    a.metric("Lecturas", len(hoy))
    b.metric("Lecturas con oportunidad", len(ops))
    c.metric("Ventanas con oportunidad", mejor_por_ventana.size)
    d.metric("Ganancia teórica", f"${mejor_por_ventana.sum():.2f}",
             help="Suma de la mejor oportunidad de cada ventana. Supone que se llenan "
                  "las dos patas al precio visto, así que es un techo, no una promesa.")

    if len(ops):
        st.markdown("**Oportunidades detectadas**")
        st.dataframe(
            ops[["hora", "periodo", "mejor_up", "mejor_down", "suma_mejores",
                 "pares_rentables", "ganancia_si_compraba", "seg_restantes"]]
            .sort_values("hora", ascending=False),
            hide_index=True, width="stretch",
        )
    st.caption(f"Archivo: {ruta}")
