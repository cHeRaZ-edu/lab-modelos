#!/usr/bin/env python3
"""Genera ~/lab/REPORTE.md a partir de resultados.csv y bench.csv. También lo usa panel.py.

Uso:  python3 reporte.py                 -> escribe REPORTE.md
      python3 reporte.py puntaje ARCHIVO -> imprime el puntaje promedio (%) de ese modelo
      python3 reporte.py resumen         -> resumen corto en texto (para pasárselo a Claude)
"""
import csv
import os
import sys
import time

LAB = os.path.expanduser("~/lab")
RES = os.path.join(LAB, "resultados.csv")
BENCH = os.path.join(LAB, "bench.csv")
SALIDA = os.path.join(LAB, "REPORTE.md")
FICHAS = os.path.join(LAB, "fichas.json")

SUITES = ["trabajo", "instrucciones", "contexto", "agente", "codigo", "razonamiento", "vision"]
CORTO_SUITE = {"trabajo": "trabajo", "instrucciones": "instruc", "contexto": "contexto", "agente": "agente",
               "codigo": "código", "razonamiento": "razona", "vision": "visión"}
# lo que el modelo dice ser (tipo de su ficha) -> la suite que lo mide
ESPECIALIDAD = {"visión": "vision", "código": "codigo", "razonamiento": "razonamiento",
                "agente": "agente", "matemáticas": "razonamiento"}
NO_EVALUABLE = ["audio", "médico", "imagen", "embeddings"]


def leer_csv(ruta):
    if not os.path.exists(ruta):
        return []
    with open(ruta, newline="") as f:
        return list(csv.DictReader(f))


def fichas():
    try:
        import json
        with open(FICHAS) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    return d.get("por_repo", {}), d.get("archivos", {})


def ficha_corta(modelo, por_repo, archivos):
    f = por_repo.get(archivos.get(modelo, ""))
    if not f:
        return None
    return {k: f.get(k) for k in ("repo", "modelo", "autor", "tipos", "deriva_de", "deriva_rel", "params_b")}


def datos():
    """Lista de modelos (último resultado de cada uno), ordenada por puntaje general."""
    ultimo = {}
    for r in leer_csv(RES):
        suite = r.get("suite") or "trabajo"
        ultimo[(r["modelo"], r["modo"], suite, r["tarea"])] = r
    bench = {r.get("modelo"): r for r in leer_csv(BENCH)}
    mods = {}
    for (modelo, modo, suite, tarea), r in ultimo.items():
        m = mods.setdefault((modelo, modo), {"modelo": modelo, "modo": modo, "tareas": {}, "por_suite": {},
                                              "seg": 0.0, "fecha": ""})
        p = None if r["puntaje"] == "" else float(r["puntaje"])
        m["tareas"][tarea] = {"p": p, "detalle": r["detalle"], "seg": float(r["segundos"] or 0), "suite": suite}
        m["por_suite"].setdefault(suite, [])
        if p is not None:
            m["por_suite"][suite].append(p)
        m["seg"] += float(r["segundos"] or 0)
        m["fecha"] = max(m["fecha"], r["fecha"])
    salida = []
    for m in mods.values():
        m["suites"] = {s: round(100 * sum(ps) / len(ps), 1) for s, ps in m.pop("por_suite").items() if ps}
        # general = promedio de suites (cada suite pesa igual, no importa cuántas pruebas tenga)
        m["prom"] = round(sum(m["suites"].values()) / len(m["suites"]), 1) if m["suites"] else 0.0
        b = bench.get(m["modelo"], {})
        for k in ("tamano_gb", "pp512", "tg128", "vram_mib", "ram_mib"):
            m[k] = b.get(k) or "?"
        m["modo_hw"] = b.get("modo") or "GPU"
        m["seg"] = round(m["seg"], 1)
        salida.append(m)
    # modelos que se intentaron pero no tienen resultados (no cargaron)
    probados = {m["modelo"] for m in salida}
    for nombre, b in bench.items():
        if nombre and nombre not in probados:
            salida.append({"modelo": nombre, "modo": "-", "tareas": {}, "suites": {}, "seg": 0,
                           "fecha": b.get("fecha", ""), "prom": 0.0, "tamano_gb": b.get("tamano_gb", "?"),
                           "pp512": b.get("pp512", "?"), "tg128": b.get("tg128", "?"),
                           "vram_mib": b.get("vram_mib", "?"), "ram_mib": b.get("ram_mib", "?"),
                           "modo_hw": b.get("modo") or "?", "fallo_carga": True})
    por_repo, archivos = fichas()
    for m in salida:
        m["ficha"] = ficha_corta(m["modelo"], por_repo, archivos)
        tipos = (m["ficha"] or {}).get("tipos") or []
        m["especialidad"] = sorted({ESPECIALIDAD[t] for t in tipos if t in ESPECIALIDAD})
        m["no_evaluado"] = [t for t in tipos if t in NO_EVALUABLE]
    salida.sort(key=lambda m: (-m["prom"], m["seg"]))
    return salida


def perfil_txt(m):
    """'trabajo 86 · instruc 75 · ★código 100 ...'"""
    partes = []
    for s in SUITES:
        if s in m.get("suites", {}):
            estrella = "★" if s in m.get("especialidad", []) else ""
            partes.append(f"{estrella}{CORTO_SUITE[s]} {m['suites'][s]:.0f}")
    return " · ".join(partes)


def origen_txt(m):
    f = m.get("ficha")
    if not f:
        return ""
    t = ",".join(f.get("tipos") or [])
    d = f" ← {f['deriva_de']}" if f.get("deriva_de") else ""
    return f" | tipo {t} | de {f.get('autor')}{d}"


def celda_suite(m, s):
    if s not in m.get("suites", {}):
        return "·"
    v = m["suites"][s]
    return ("★" if s in m.get("especialidad", []) else "") + f"{v:.0f}%"


def nombre_corto(m):
    return m["modelo"].replace(".gguf", "")


def fallas_de(m):
    return [f"{t}: {v['detalle'][:70]}" for t, v in m["tareas"].items() if v["p"] is not None and v["p"] < 0.995]


def resumen():
    """Texto compacto para pegarle a Claude: ranking con perfil por suite + fallas."""
    ds = datos()
    if not ds:
        return "Sin resultados todavía."
    lin = [f"Lab GTX1050 ({time.strftime('%F %R')}). General = promedio de suites. ★ = su especialidad según la ficha."]
    for i, m in enumerate(ds, 1):
        if m.get("fallo_carga"):
            lin.append(f"{i}. {nombre_corto(m)} | NO CARGÓ | {m['tamano_gb']}GB {m['modo_hw']}{origen_txt(m)}")
            continue
        ne = f" | no evaluado: {','.join(m['no_evaluado'])}" if m.get("no_evaluado") else ""
        lin.append(f"{i}. {nombre_corto(m)} | {m['prom']:.0f}% | {perfil_txt(m)} | gen {m['tg128']} t/s, "
                   f"prompt {m['pp512']} t/s | {m['tamano_gb']}GB {m['modo_hw']} VRAM {m['vram_mib']} "
                   f"RAM {m['ram_mib']}MiB | pruebas {m['seg']:.0f}s{origen_txt(m)}{ne}")
        f = fallas_de(m)
        if f:
            lin.append("   fallas: " + "; ".join(f))
    return "\n".join(lin)


def generar():
    ds = datos()
    lin = ["# Laboratorio de modelos — GTX 1050 4GB + 24GB RAM",
           f"_Actualizado: {time.strftime('%F %R')}_", "",
           "General = promedio de las suites que hizo el modelo. ★ = lo que su ficha dice que es su especialidad.", ""]
    if not ds:
        lin.append("Todavía no hay resultados.")
    else:
        lin += ["## Ranking", "",
                "| # | Modelo | Tipo | Deriva de | General | " + " | ".join(CORTO_SUITE[s] for s in SUITES) +
                " | Gen t/s | Prompt t/s | GB | Modo | VRAM MiB | RAM MiB |",
                "|---|---|---|---|---|" + "---|" * len(SUITES) + "---|---|---|---|---|---|"]
        for i, m in enumerate(ds, 1):
            punt = "no cargó" if m.get("fallo_carga") else f"**{m['prom']:.0f}%**"
            fz = m.get("ficha") or {}
            lin.append(f"| {i} | {nombre_corto(m)} | {', '.join(fz.get('tipos') or []) or '?'} | "
                       f"{fz.get('deriva_de') or '-'} | {punt} | " +
                       " | ".join(celda_suite(m, s) for s in SUITES) +
                       f" | {m['tg128']} | {m['pp512']} | {m['tamano_gb']} | {m['modo_hw']} | "
                       f"{m['vram_mib']} | {m['ram_mib']} |")
        lin += ["", "## Mejor por suite", ""]
        for s in SUITES:
            con = [m for m in ds if s in m.get("suites", {})]
            if con:
                top = sorted(con, key=lambda m: (-m["suites"][s], -float(m["tg128"]) if
                                                 str(m["tg128"]).replace(".", "").isdigit() else 0))[:3]
                lin.append(f"- **{CORTO_SUITE[s]}**: " + ", ".join(f"{nombre_corto(m)} {m['suites'][s]:.0f}%" for m in top))
        ne = [m for m in ds if m.get("no_evaluado")]
        if ne:
            lin += ["", "## No evaluado (estas pruebas no miden eso)", ""]
            lin += [f"- {nombre_corto(m)}: {', '.join(m['no_evaluado'])}" for m in ne]
        lin += ["", "## Fallas", ""]
        for m in ds:
            f = fallas_de(m)
            if f:
                lin.append(f"- **{nombre_corto(m)}**: " + "; ".join(f))
        lin += ["", "Leyenda: · = no le tocó esa suite. Respuestas en ~/lab/respuestas/."]
    with open(SALIDA, "w") as f:
        f.write("\n".join(lin) + "\n")
    return SALIDA


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "puntaje":
        ps = [m["prom"] for m in datos() if m["modelo"] == sys.argv[2]]
        print(f"{max(ps):.0f}" if ps else "0")
    elif len(sys.argv) == 2 and sys.argv[1] == "resumen":
        print(resumen())
    else:
        print(generar())
