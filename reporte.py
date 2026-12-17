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
EQUIPO_JSON = os.path.join(LAB, "equipo.json")


def perfil_equipo():
    """(nombre, 'Dell: GTX 1050 4GB + 23GB RAM, i5-7300HQ') desde equipo.json (lo escribe equipo.py)."""
    try:
        import json
        with open(EQUIPO_JSON) as f:
            p = json.load(f)
        hw = p["hardware"]
        g = hw["gpus"][0] if hw.get("gpus") else None
        gtxt = f"{g['nombre'].replace('NVIDIA GeForce ', '')} {g['vram_mib'] / 1024:.0f}GB" if g else "sin GPU"
        cpu = hw["cpu"]["nombre"].replace("Intel(R) Core(TM) ", "").replace("CPU ", "").split(" @")[0]
        return p["equipo"], f"{gtxt} + {hw['ram_gb']:.0f}GB RAM, {cpu}"
    except Exception:
        import socket
        return socket.gethostname(), "hardware sin detectar (corre equipo.py)"

SUITES = ["trabajo", "instrucciones", "contexto", "agente", "codigo", "razonamiento", "traduccion", "vision"]
CORTO_SUITE = {"trabajo": "trabajo", "instrucciones": "instruc", "contexto": "contexto", "agente": "agente",
               "codigo": "código", "razonamiento": "razona", "traduccion": "traduc", "vision": "visión"}
# lo que el modelo dice ser (tipo de su ficha) -> la suite que lo mide
ESPECIALIDAD = {"visión": "vision", "código": "codigo", "razonamiento": "razonamiento",
                "agente": "agente", "matemáticas": "razonamiento", "traducción": "traduccion"}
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
        ultimo[(r["modelo"], r["modo"], r.get("config") or "", suite, r["tarea"])] = r
    bench_filas = leer_csv(BENCH)
    bench = {r.get("modelo"): r for r in bench_filas}                       # último por modelo
    bench_cfg = {(r.get("modelo"), r.get("config") or ""): r for r in bench_filas}
    mods = {}
    for (modelo, modo, config, suite, tarea), r in ultimo.items():
        m = mods.setdefault((modelo, modo, config), {"modelo": modelo, "modo": modo, "config": config,
                                                      "equipo": r.get("equipo") or "", "tareas": {},
                                                      "por_suite": {}, "vel": {}, "seg": 0.0, "fecha": ""})
        p = None if r["puntaje"] == "" else float(r["puntaje"])
        seg_t, tok_t = float(r["segundos"] or 0), int(float(r.get("tokens") or 0))
        m["tareas"][tarea] = {"p": p, "detalle": r["detalle"], "seg": seg_t, "tokens": tok_t, "suite": suite}
        v = m["vel"].setdefault(suite, [0.0, 0])
        v[0] += seg_t
        v[1] += tok_t
        m["por_suite"].setdefault(suite, [])
        if p is not None:
            m["por_suite"][suite].append(p)
        m["seg"] += float(r["segundos"] or 0)
        m["fecha"] = max(m["fecha"], r["fecha"])
    salida = []
    for m in mods.values():
        m["suites"] = {s: round(100 * sum(ps) / len(ps), 1) for s, ps in m.pop("por_suite").items() if ps}
        # velocidad por suite: segundos totales y tokens generados por segundo
        m["suite_vel"] = {s: {"seg": round(sg, 1), "tps": round(tk / sg, 1) if sg else None}
                          for s, (sg, tk) in m.pop("vel").items()}
        # general = promedio de suites (cada suite pesa igual, no importa cuántas pruebas tenga)
        m["prom"] = round(sum(m["suites"].values()) / len(m["suites"]), 1) if m["suites"] else 0.0
        b = bench_cfg.get((m["modelo"], m["config"])) or bench.get(m["modelo"], {})
        for k in ("tamano_gb", "pp512", "tg128", "vram_mib", "ram_mib"):
            m[k] = b.get(k) or "?"
        m["modo_hw"] = b.get("modo") or "GPU"
        m["seg"] = round(m["seg"], 1)
        salida.append(m)
    # modelos que se intentaron pero no tienen resultados (no cargaron)
    probados = {m["modelo"] for m in salida}
    for nombre, b in bench.items():
        if nombre and nombre not in probados:
            salida.append({"modelo": nombre, "modo": "-", "config": b.get("config") or b.get("modo") or "",
                           "equipo": b.get("equipo") or "", "tareas": {}, "suites": {}, "suite_vel": {}, "seg": 0,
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
            v = m.get("suite_vel", {}).get(s) or {}
            partes.append(f"{estrella}{CORTO_SUITE[s]} {m['suites'][s]:.0f}" + (f" ({v['seg']:.0f}s)" if v.get("seg") else ""))
    return " · ".join(partes)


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
    eq, hw = perfil_equipo()
    lin = [f"Lab {eq} — {hw} ({time.strftime('%F %R')}). General = promedio de suites. ★ = su especialidad según la ficha."]
    for i, m in enumerate(ds, 1):
        if m.get("fallo_carga"):
            lin.append(f"{i}. {nombre_corto(m)} | NO CARGÓ | {m['tamano_gb']}GB {m['modo_hw']}{origen_txt(m)}")
            continue
        ne = f" | no evaluado: {','.join(m['no_evaluado'])}" if m.get("no_evaluado") else ""
        lin.append(f"{i}. {nombre_corto(m)} | {m['prom']:.0f}% | {perfil_txt(m)} | gen {m['tg128']} t/s, "
                   f"prompt {m['pp512']} t/s | {m['tamano_gb']}GB {m.get('config') or m['modo_hw']} VRAM {m['vram_mib']} "
                   f"RAM {m['ram_mib']}MiB | pruebas {m['seg']:.0f}s{origen_txt(m)}{ne}")
        f = fallas_de(m)
        if f:
            lin.append("   fallas: " + "; ".join(f))
    return "\n".join(lin)


def generar():
    ds = datos()
    eq, hw = perfil_equipo()
    lin = [f"# Laboratorio de modelos — {eq}", f"**Equipo:** {hw}", "",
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
                       f" | {m['tg128']} | {m['pp512']} | {m['tamano_gb']} | {m.get('config') or m['modo_hw']} | "
                       f"{m['vram_mib']} | {m['ram_mib']} |")
        lin += ["", "## Mejor por suite", ""]
        for s in SUITES:
            con = [m for m in ds if s in m.get("suites", {})]
            if con:
                top = sorted(con, key=lambda m: (-m["suites"][s], -float(m["tg128"]) if
                                                 str(m["tg128"]).replace(".", "").isdigit() else 0))[:3]
                lin.append(f"- **{CORTO_SUITE[s]}**: " + ", ".join(f"{nombre_corto(m)} {m['suites'][s]:.0f}%" for m in top))
        tr = [m for m in ds if "traduccion" in m.get("suites", {})]
        if tr:
            pares = ["tr_en_es", "tr_fr_es", "tr_ja_es", "tr_ko_es", "tr_zh_es",
                     "tr_es_en", "tr_es_fr", "tr_es_ja", "tr_es_ko", "tr_es_zh"]
            lin += ["", "## Traducción (resultado y velocidad)", "",
                    "| Modelo | " + " | ".join(p[3:].replace("_", "→") for p in pares) + " | total | t/s |",
                    "|---|" + "---|" * (len(pares) + 2)]
            for m in sorted(tr, key=lambda m: -m["suites"]["traduccion"]):
                v = m["suite_vel"].get("traduccion", {})
                cel = [celda(m["tareas"].get(p)) for p in pares]
                lin.append(f"| {nombre_corto(m)} | " + " | ".join(cel) +
                           f" | **{m['suites']['traduccion']:.0f}%** {v.get('seg', 0):.0f}s | {v.get('tps') or '?'} |")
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
