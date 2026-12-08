"""
Dashboard web local del bot (modo SOLO LECTURA)

Uso:
  streamlit run dashboard.py
Se abre solo en el navegador (http://localhost:8501).
Los datos llegan en tiempo real por WebSocket (monitor_ws.py).
"""

import os
from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

import paso1_mercado as pm
from monitor_ws import MonitorWS
from paso2_monitor import CARPETA_DATOS

st.set_page_config(page_title="Polymarket BTC - Simulador", page_icon="📈", layout="wide")

COLORES = {"15m": "#257de0", "5m": "#f47230"}  # azul / naranja


@st.cache_resource
def obtener_monitor():
    """Un solo monitor para toda la app: sigue vivo aunque recargues la pagina."""
    return MonitorWS()


mon = obtener_monitor()


def ruta_hoy(nombre):
    return os.path.join(CARPETA_DATOS, f"{nombre}_{datetime.now():%Y-%m-%d}.csv")


# ---------------------------------------------------------------------------
# Barra lateral: controles
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Configuración")
    periodos = st.multiselect("Mercados", ["15m", "5m"], default=["15m", "5m"],
                              disabled=mon.corriendo)
    umbral = st.number_input("Umbral del par (≤)", 0.80, 1.00, pm.UMBRAL, 0.01, format="%.2f")
    mon.umbral = umbral  # se puede cambiar en caliente

    c1, c2 = st.columns(2)
    if c1.button("▶ Iniciar", width="stretch", disabled=mon.corriendo or not periodos):
        mon.iniciar(periodos, umbral)
        st.rerun()
    if c2.button("■ Detener", width="stretch", disabled=not mon.corriendo):
        mon.detener()
        st.rerun()

    st.divider()
    st.caption("Modo simulación: solo lee datos públicos de Polymarket. "
               "No usa claves ni envía órdenes.")


st.title("📈 Polymarket BTC Up/Down — Simulador de arbitraje de pares")


# ---------------------------------------------------------------------------
# Panel en vivo (se refresca cada segundo mientras corre)
# ---------------------------------------------------------------------------

@st.fragment(run_every=1 if mon.corriendo else None)
def panel_en_vivo():
    e = mon.estado()

    if e["corriendo"]:
        estado = "🟢 Conectado en tiempo real" if e["conectado"] else "🟡 Conectando..."
        st.caption(f"{estado} · {e['mensajes']:,} mensajes recibidos".replace(",", "."))
    else:
        st.caption("⚪ Detenido. Tocá **Iniciar** en la barra lateral.")

    # --- Tarjetas por mercado ---
    mercados = e["mercados"] or {p: (None, None, False) for p in periodos}
    cols = st.columns(max(len(mercados), 1))
    for col, (per, (f, titulo, abierta)) in zip(cols, mercados.items()):
        with col.container(border=True):
            st.subheader(f"BTC {per}")
            if not f:
                st.write("Esperando datos...")
                continue
            restante = max(int(f["seg_restantes"]), 0)
            st.caption(f"{titulo} · cierra en {restante // 60}m {restante % 60:02d}s")
            a, b, c = st.columns(3)
            a.metric("Up", f["mejor_up"])
            b.metric("Down", f["mejor_down"])
            c.metric("Suma", f["suma_mejores"])
            d, g = st.columns(2)
            d.metric("Costo real (10 pares)", f["costo_10_pares"] or "sin liquidez")
            if abierta:
                g.metric("✅ Oportunidad", f"{f['pares_rentables']:g} pares",
                         f"+${f['ganancia_si_compraba']}")
            else:
                g.metric("Oportunidad", "No")

    # --- Grafico de la suma Up + Down ---
    if e["historial"]:
        df = pd.DataFrame(e["historial"])
        df = df[df["suma_mejores"] != ""]
        df["hora"] = pd.to_datetime(df["hora"])
        df["suma_mejores"] = df["suma_mejores"].astype(float)

        st.markdown("**Suma de mejores precios (Up + Down)**, la línea punteada es el umbral")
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

    # --- Ultimas oportunidades de esta sesion ---
    if e["episodios"]:
        st.markdown("**Oportunidades de esta sesión** (en vivo)")
        eps = pd.DataFrame(e["episodios"]).iloc[::-1]
        st.dataframe(eps[["inicio", "periodo", "duracion_ms", "mejor_costo_par",
                          "max_pares", "max_ganancia", "seg_restantes_al_inicio"]].head(20),
                     hide_index=True, width="stretch")

    for err in e["errores"][-3:]:
        st.warning(err)


panel_en_vivo()


# ---------------------------------------------------------------------------
# Resumen del dia (lee los CSV)
# ---------------------------------------------------------------------------

st.divider()
st.subheader("Resumen de hoy")

ruta_lect, ruta_ops = ruta_hoy("lecturas"), ruta_hoy("oportunidades")
lecturas = pd.read_csv(ruta_lect) if os.path.exists(ruta_lect) else pd.DataFrame()
ops = pd.read_csv(ruta_ops) if os.path.exists(ruta_ops) else pd.DataFrame()

a, b, c, d, g = st.columns(5)
a.metric("Fotos guardadas", len(lecturas))
b.metric("Oportunidades", len(ops))
if len(ops):
    mejor_por_ventana = ops.groupby("slug")["max_ganancia"].max()
    c.metric("Ventanas con oportunidad", mejor_por_ventana.size)
    d.metric("Duración mediana", f"{ops['duracion_ms'].median():.0f} ms")
    g.metric("Ganancia teórica", f"${mejor_por_ventana.sum():.2f}",
             help="Suma de la mejor oportunidad de cada ventana. Supone que se llenan las "
                  "dos patas al precio visto y sin demora, así que es un techo, no una promesa.")
    st.dataframe(ops.sort_values("inicio", ascending=False), hide_index=True, width="stretch")
else:
    c.metric("Ventanas con oportunidad", 0)
    d.metric("Duración mediana", "-")
    g.metric("Ganancia teórica", "$0.00")
st.caption(f"Archivos: {ruta_lect} · {ruta_ops}")
