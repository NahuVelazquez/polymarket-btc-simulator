"""
Analisis final: lee todo lo que junto el bot en datos/ y genera los
graficos y el resumen de resultados en resultados/.

Uso:
  python analisis.py
"""

import glob
import json
import os

import matplotlib

matplotlib.use("Agg")  # genera archivos sin abrir ventanas
import matplotlib.pyplot as plt
import pandas as pd

DATOS = "datos"
SALIDA = "resultados"
AZUL, NARANJA, GRIS, TEXTO = "#257de0", "#f47230", "#9c9c9c", "#333333"
COLOR = {"15m": AZUL, "5m": NARANJA}
SEG_FINALES = 15  # los ultimos segundos de cada ventana se excluyen (el resultado ya esta definido)
# Antes de esta hora corrian versiones de prueba (incluido un rato con datos congelados por un bug)
DESDE = "2026-12-08T17:36:14"

# Pruebas de red hechas el 9/12 (hora local). Se comparan contra el resto de los datos.
PRUEBAS_RED = {
    "WiFi, 2 mercados\n(tarde)": ("2026-12-09T13:00", "2026-12-09T17:05"),
    "Cable, 2 mercados": ("2026-12-09T17:08", "2026-12-09T18:13"),
    "Cable, solo 15m": ("2026-12-09T18:15", "2026-12-09T19:43"),
}


def num(x, dec=1):
    """Numero con formato argentino: 1.234,5"""
    texto = f"{x:,.{dec}f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


def leer(patron, **kwargs):
    archivos = sorted(glob.glob(os.path.join(DATOS, patron)))
    if not archivos:
        return pd.DataFrame()
    return pd.concat([pd.read_csv(f, **kwargs) for f in archivos], ignore_index=True)


def estilo(ax, titulo, ylabel=None):
    ax.set_title(titulo, loc="left", fontsize=13, color=TEXTO, pad=12)
    if ylabel:
        ax.set_ylabel(ylabel, color=TEXTO)
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    ax.spines["left"].set_color("#cccccc")
    ax.spines["bottom"].set_color("#cccccc")
    ax.tick_params(colors=TEXTO)
    ax.grid(axis="y", color="#eeeeee")
    ax.set_axisbelow(True)


def guardar(fig, nombre):
    fig.tight_layout()
    ruta = os.path.join(SALIDA, nombre)
    fig.savefig(ruta, dpi=150)
    plt.close(fig)
    return ruta


# ---------------------------------------------------------------------------
# 1. Precios: ¿cuanto suman Up + Down?
# ---------------------------------------------------------------------------

def analizar_precios(r):
    df = leer("lecturas_*.csv", usecols=["hora", "periodo", "seg_restantes", "suma_mejores"])
    df["suma"] = pd.to_numeric(df["suma_mejores"], errors="coerce")
    df["hora"] = pd.to_datetime(df["hora"], format="mixed")
    df = df[(df["hora"] >= DESDE) & (df["seg_restantes"] > SEG_FINALES)].dropna(subset=["suma"])
    df["suma"] = df["suma"].round(2)

    tramos = ["≤ 0,99", "1,00", "1,01", "1,02", "1,03 – 1,05", "> 1,05"]

    def tramo(s):
        if s <= 0.99:
            return tramos[0]
        if s >= 1.06:
            return tramos[5]
        if s >= 1.03:
            return tramos[4]
        return {1.00: tramos[1], 1.01: tramos[2], 1.02: tramos[3]}[s]

    df["tramo"] = df["suma"].map(tramo)
    tabla = (df.groupby("periodo")["tramo"].value_counts(normalize=True).unstack(fill_value=0)
             .reindex(columns=tramos, fill_value=0) * 100)

    fig, ax = plt.subplots(figsize=(9, 4.5))
    ancho = 0.38
    for i, per in enumerate(["15m", "5m"]):
        if per not in tabla.index:
            continue
        xs = [x + (i - 0.5) * ancho for x in range(len(tramos))]
        barras = ax.bar(xs, tabla.loc[per], ancho - 0.04, color=COLOR[per], label=f"Mercado {per}")
        for b, v in zip(barras, tabla.loc[per]):
            if v >= 1:
                ax.text(b.get_x() + b.get_width() / 2, v + 1, f"{v:.0f} %", ha="center",
                        fontsize=8, color=TEXTO)
    ax.set_xticks(range(len(tramos)), tramos)
    ax.set_xlabel("Suma de los mejores precios de venta (Up + Down)", color=TEXTO)
    estilo(ax, "La suma Up + Down casi siempre es 1,01 (para ganar hace falta ≤ 0,93)",
           "% del tiempo")
    ax.legend(frameon=False)
    r["grafico_precios"] = guardar(fig, "1_suma_precios.png")

    r["fotos"] = len(df)
    r["horas_precios"] = (df["hora"].max() - df["hora"].min()).total_seconds() / 3600
    r["fotos_bajo_1"] = int((df["suma"] <= 0.99).sum())
    r["pct_101"] = {p: round(tabla.loc[p, "1,01"], 1) for p in tabla.index}


# ---------------------------------------------------------------------------
# 2. Oportunidades y simulacion
# ---------------------------------------------------------------------------

def analizar_oportunidades(r):
    op = leer("oportunidades_*.csv")
    op = op[pd.to_datetime(op["inicio"]) >= DESDE]
    r["oportunidades"] = len(op)
    r["oport_0ms"] = int((op["duracion_ms"] == 0).sum()) if len(op) else 0
    r["oport_max_ms"] = int(op["duracion_ms"].max()) if len(op) else 0


def analizar_simulacion(r):
    archivos = sorted(glob.glob(os.path.join(DATOS, "simulador_demora*.json")))
    estados = [json.load(open(f, encoding="utf-8")) for f in archivos]
    estados = [e for e in estados if e["operaciones"]]
    if not estados:
        return
    e = max(estados, key=lambda x: len(x["operaciones"]))  # la simulacion principal
    ops = e["operaciones"]
    dos = sum(1 for o in ops if o["pares_completos"] > 0)
    uno = sum(1 for o in ops if o["acciones_sueltas"] > 0)
    nada = sum(1 for o in ops if o["estado"] == "perdida por demora")
    sueltas = [o["resultado"] for o in ops if o["estado"] == "cerrada" and o["acciones_sueltas"] > 0]
    r.update({"sim_demora": e["config"]["demora_ms"], "sim_ops": len(ops), "sim_dos": dos,
              "sim_uno": uno, "sim_nada": nada, "sim_saldo": e["saldo"],
              "sim_inicial": e["config"]["saldo_inicial"],
              "sim_ganadas": sum(1 for x in sueltas if x > 0),
              "sim_perdidas": sum(1 for x in sueltas if x < 0),
              "sim_neto": sum(sueltas)})

    hs = pd.DataFrame(e["historial_saldo"], columns=["hora", "saldo"])
    hs["hora"] = pd.to_datetime(hs["hora"])
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.step(hs["hora"], hs["saldo"], where="post", color=AZUL, linewidth=2)
    ax.axhline(e["config"]["saldo_inicial"], color=GRIS, linestyle="--", linewidth=1)
    ax.text(hs["hora"].iloc[0], e["config"]["saldo_inicial"] + 1, "saldo inicial",
            color=GRIS, fontsize=8)
    estilo(ax, f"Saldo simulado ({len(ops)} operaciones, ninguna con las dos patas): "
               "sube y baja por azar", "Saldo disponible (USD)")
    import matplotlib.dates as mdates
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d/%m %H h"))
    fig.autofmt_xdate()
    r["grafico_saldo"] = guardar(fig, "2_saldo_simulado.png")


# ---------------------------------------------------------------------------
# 3. Atraso de los datos
# ---------------------------------------------------------------------------

def analizar_atraso(r):
    d = leer("diagnostico_*.csv")
    if d.empty:
        return
    d["hora"] = pd.to_datetime(d["hora"])
    d = d[d["mensajes"] > 0].dropna(subset=["cola_max"])
    r["diag_horas"] = round(len(d) / 3600, 1)
    r["traba_max"] = round(d["bucle_max_ms"].max(), 1)
    r["proceso_pct"] = round(d["proceso_ms"].median() / 10, 1)
    r["pct_500"] = round((d["cola_max"] > 500).mean() * 100, 1)
    r["pct_2000"] = round((d["cola_max"] > 2000).mean() * 100, 1)

    # % de segundos con atraso > 500 ms por hora del dia (fuera de las pruebas de red)
    base = d.copy()
    for nombre, (a, b) in PRUEBAS_RED.items():
        if nombre.startswith("Cable"):
            base = base[~((base["hora"] >= a) & (base["hora"] < b))]
    grupos = base.groupby(base["hora"].dt.hour)["cola_max"]
    por_hora = grupos.apply(lambda x: (x > 500).mean() * 100)[grupos.size() >= 600]  # >= 10 min de datos
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.bar(por_hora.index, por_hora.values, 0.75, color=AZUL)
    ax.set_xticks(range(0, 24, 2), [f"{h} h" for h in range(0, 24, 2)])
    ax.set_xlabel("Hora del día (Argentina)", color=TEXTO)
    ax.set_xlim(-0.6, 23.6)
    estilo(ax, "Segundos con datos atrasados más de 500 ms, por hora (WiFi; horas sin barra: sin datos)",
           "% de los segundos")
    r["grafico_atraso"] = guardar(fig, "3_atraso_por_hora.png")

    # pruebas de red
    filas = []
    for nombre, (a, b) in PRUEBAS_RED.items():
        g = d[(d["hora"] >= a) & (d["hora"] < b)]
        if len(g):
            filas.append({"config": nombre, "msgs": g["mensajes"].mean(),
                          "pct_500": (g["cola_max"] > 500).mean() * 100,
                          "pct_2000": (g["cola_max"] > 2000).mean() * 100,
                          "max_s": g["cola_max"].max() / 1000, "minutos": len(g) / 60})
    if filas:
        t = pd.DataFrame(filas)
        r["pruebas_red"] = t
        fig, ax = plt.subplots(figsize=(9, 4))
        xs = range(len(t))
        ancho = 0.38
        b1 = ax.bar([x - ancho / 2 for x in xs], t["pct_500"], ancho - 0.04, color=AZUL,
                    label="atraso > 500 ms")
        b2 = ax.bar([x + ancho / 2 for x in xs], t["pct_2000"], ancho - 0.04, color=NARANJA,
                    label="atraso > 2 s")
        for barras in (b1, b2):
            for b in barras:
                ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.3,
                        f"{num(b.get_height())} %", ha="center", fontsize=8, color=TEXTO)
        ax.set_xticks(list(xs), [f"{c}\n({num(m, 0)} msg/s)" for c, m in zip(t["config"], t["msgs"])])
        estilo(ax, "Prueba de red: el cable y menos tráfico ayudan, pero no llevan el atraso a cero",
               "% de los segundos")
        ax.legend(frameon=False)
        r["grafico_red"] = guardar(fig, "4_prueba_de_red.png")


# ---------------------------------------------------------------------------
# Resumen
# ---------------------------------------------------------------------------

def escribir_resumen(r):
    lineas = [
        "# Resultados del simulador",
        "",
        "Generado por `analisis.py` a partir de los datos en `datos/`.",
        "",
        "## Precios",
        f"- Fotos analizadas: {num(r['fotos'], 0)} (unas {num(r['horas_precios'], 1)} h), sin los "
        f"últimos {SEG_FINALES} s de cada ventana.",
        "- Suma Up + Down = 1,01: " + ", ".join(f"{p} {num(v)} %" for p, v in r["pct_101"].items())
        + " del tiempo.",
        f"- Fotos con suma ≤ 0,99: {r['fotos_bajo_1']}. Ninguna llegó al umbral de 0,96.",
        "",
        "## Oportunidades",
        f"- Detectadas: {r['oportunidades']} ({r['oport_0ms']} duraron 0 ms; la más larga "
        f"{r['oport_max_ms']} ms).",
    ]
    if "sim_ops" in r:
        lineas += [
            "",
            f"## Simulación (taker, demora {r['sim_demora']} ms)",
            f"- Operaciones: {r['sim_ops']}: con las dos patas {r['sim_dos']}, un solo lado "
            f"{r['sim_uno']}, nada {r['sim_nada']}.",
            f"- Apuestas de un solo lado: {r['sim_ganadas']} ganadas, {r['sim_perdidas']} perdidas, "
            f"neto {'+' if r['sim_neto'] >= 0 else '−'}${num(abs(r['sim_neto']), 2)}.",
            f"- Saldo: ${num(r['sim_inicial'], 2)} → ${num(r['sim_saldo'], 2)}.",
        ]
    if "diag_horas" in r:
        lineas += [
            "",
            "## Atraso de los datos",
            f"- Diagnóstico: {num(r['diag_horas'])} h. Traba máxima del bot {num(r['traba_max'])} ms; "
            f"procesando ~{num(r['proceso_pct'])} % del tiempo.",
            f"- Segundos con atraso > 500 ms: {num(r['pct_500'])} %; > 2 s: {num(r['pct_2000'])} %.",
        ]
        if "pruebas_red" in r:
            lineas += ["", "| Configuración | msg/s | > 500 ms | > 2 s | Peor atraso |",
                       "|---|---|---|---|---|"]
            for _, f in r["pruebas_red"].iterrows():
                lineas.append(f"| {f['config'].replace(chr(10), ' ')} | {num(f['msgs'], 0)} | "
                              f"{num(f['pct_500'])} % | {num(f['pct_2000'])} % | {num(f['max_s'])} s |")
    ruta = os.path.join(SALIDA, "resumen.md")
    with open(ruta, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas) + "\n")
    return ruta


def main():
    os.makedirs(SALIDA, exist_ok=True)
    r = {}
    analizar_precios(r)
    analizar_oportunidades(r)
    analizar_simulacion(r)
    analizar_atraso(r)
    ruta = escribir_resumen(r)
    print(open(ruta, encoding="utf-8").read())
    print(f"Gráficos en {SALIDA}/")


if __name__ == "__main__":
    main()
