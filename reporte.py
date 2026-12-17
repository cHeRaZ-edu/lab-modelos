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

TAREAS = ["extraer_json", "contar_log", "log_script", "php_fix", "clasificar", "sql", "tool_call"]
CORTO = {"extraer_json": "json", "contar_log": "contar", "log_script": "script",
         "php_fix": "php", "clasificar": "clasif", "sql": "sql", "tool_call": "agente"}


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
    """Lista de modelos (último resultado de cada uno), ordenada por puntaje."""
    ultimo = {}
    for r in leer_csv(RES):
        ultimo[(r["modelo"], r["modo"], r["tarea"])] = r
    bench = {r.get("modelo"): r for r in leer_csv(BENCH)}
    mods = {}
    for (modelo, modo, tarea), r in ultimo.items():
        m = mods.setdefault((modelo, modo), {"modelo": modelo, "modo": modo, "tareas": {},
                                              "seg": 0.0, "fecha": ""})
        p = None if r["puntaje"] == "" else float(r["puntaje"])
        m["tareas"][tarea] = {"p": p, "detalle": r["detalle"], "seg": float(r["segundos"] or 0)}
        m["seg"] += float(r["segundos"] or 0)
        m["fecha"] = max(m["fecha"], r["fecha"])
    salida = []
    for m in mods.values():
        pts = [t["p"] for t in m["tareas"].values() if t["p"] is not None]
        m["prom"] = round(100 * sum(pts) / len(pts), 1) if pts else 0.0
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
            salida.append({"modelo": nombre, "modo": "-", "tareas": {}, "seg": 0, "fecha": b.get("fecha", ""),
                           "prom": 0.0, "tamano_gb": b.get("tamano_gb", "?"), "pp512": b.get("pp512", "?"),
                           "tg128": b.get("tg128", "?"), "vram_mib": b.get("vram_mib", "?"),
                           "ram_mib": b.get("ram_mib", "?"), "modo_hw": b.get("modo") or "?",
                           "fallo_carga": True})
    por_repo, archivos = fichas()
    for m in salida:
        m["ficha"] = ficha_corta(m["modelo"], por_repo, archivos)
    salida.sort(key=lambda m: (-m["prom"], m["seg"]))
    return salida


def origen_txt(m):
    f = m.get("ficha")
    if not f:
        return ""
    t = ",".join(f.get("tipos") or [])
    d = f" ← {f['deriva_de']}" if f.get("deriva_de") else ""
    return f" | tipo {t} | de {f.get('autor')}{d}"


def celda(t):
    if t is None:
        return "·"
    if t["p"] is None:
        return "—"
    p = t["p"] * 100
    return "✅" if p >= 99.5 else ("❌" if p <= 0.5 else f"{p:.0f}%")


def nombre_corto(m):
    return m["modelo"].replace(".gguf", "")


def resumen():
    """Texto compacto para pegarle a Claude: ranking + fallas."""
    ds = datos()
    if not ds:
        return "Sin resultados todavía."
    lin = [f"Lab GTX1050 ({time.strftime('%F %R')}). Tareas: " + ",".join(CORTO[t] for t in TAREAS)]
    for i, m in enumerate(ds, 1):
        if m.get("fallo_carga"):
            lin.append(f"{i}. {nombre_corto(m)} | NO CARGÓ | {m['tamano_gb']}GB {m['modo_hw']}")
            continue
        marcas = "".join("1" if (m["tareas"].get(t) or {}).get("p") == 1.0 else
                         ("-" if (m["tareas"].get(t) or {}).get("p") is None else "0")
                         for t in TAREAS)
        lin.append(f"{i}. {nombre_corto(m)} | {m['prom']:.0f}% | gen {m['tg128']} t/s, prompt {m['pp512']} t/s | "
                   f"{m['tamano_gb']}GB {m['modo_hw']} VRAM {m['vram_mib']} RAM {m['ram_mib']}MiB | "
                   f"pruebas {m['seg']:.0f}s | aciertos {marcas}{origen_txt(m)}")
        fallas = [f"{CORTO.get(t, t)}: {v['detalle']}" for t, v in m["tareas"].items()
                  if v["p"] is not None and v["p"] < 0.995]
        if fallas:
            lin.append("   fallas: " + "; ".join(fallas))
    return "\n".join(lin)


def generar():
    ds = datos()
    lin = ["# Laboratorio de modelos — GTX 1050 4GB + 24GB RAM",
           f"_Actualizado: {time.strftime('%F %R')}_", ""]
    if not ds:
        lin.append("Todavía no hay resultados.")
    else:
        lin += ["## Ranking", "",
                "| # | Modelo | Tipo | Deriva de | Puntaje | Gen t/s | Prompt t/s | GB | Modo | VRAM MiB | RAM MiB | Tiempo pruebas |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for i, m in enumerate(ds, 1):
            punt = "no cargó" if m.get("fallo_carga") else f"**{m['prom']:.0f}%**"
            fz = m.get("ficha") or {}
            lin.append(f"| {i} | {nombre_corto(m)} | {', '.join(fz.get('tipos') or []) or '?'} | "
                       f"{fz.get('deriva_de') or '-'} | {punt} | {m['tg128']} | {m['pp512']} | "
                       f"{m['tamano_gb']} | {m['modo_hw']} | {m['vram_mib']} | {m['ram_mib']} | {m['seg']:.0f} s |")
        lin += ["", "## Por tarea", "",
                "| Modelo | " + " | ".join(CORTO[t] for t in TAREAS) + " |",
                "|---|" + "---|" * len(TAREAS)]
        for m in ds:
            if not m.get("fallo_carga"):
                lin.append(f"| {nombre_corto(m)} | " +
                           " | ".join(celda(m["tareas"].get(t)) for t in TAREAS) + " |")
        lin += ["", "## Fallas", ""]
        for m in ds:
            fallas = [f"{t}: {v['detalle']}" for t, v in m["tareas"].items()
                      if v["p"] is not None and v["p"] < 0.995]
            if fallas:
                lin.append(f"- **{nombre_corto(m)}**: " + "; ".join(fallas))
        lin += ["", "Leyenda: ✅ 100% · ❌ 0% · — omitida · · sin dato. Respuestas en ~/lab/respuestas/."]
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
