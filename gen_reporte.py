#!/usr/bin/env python3
"""Junta gen_resultados.csv por modelo (para el panel y el resumen). Uso: python3 gen_reporte.py"""
import csv
import os
import re
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
LAB = os.environ.get("LAB") or os.path.expanduser("~/lab")
CSV = os.path.join(LAB, "gen_resultados.csv")
sys.path.insert(0, AQUI)
from gen_modelos import CATALOGO  # noqa: E402
from gen_pruebas import PROMPTS  # noqa: E402

TIPO_TXT = {"imagen": "imagen", "voz-a-texto": "voz a texto"}


def datos():
    """Lista de modelos con su último resultado por prueba, ordenada por tipo y puntaje."""
    ultimo = {}
    if os.path.exists(CSV):
        with open(CSV, newline="") as f:
            for r in csv.DictReader(f):
                ultimo[(r["modelo"], r["prueba"])] = r
    mods = {}
    for (mid, prueba), r in ultimo.items():
        cat = CATALOGO.get(mid, {})
        m = mods.setdefault(mid, {"id": mid, "nombre": cat.get("nombre", mid), "de": cat.get("de", ""),
                                  "tipo": r["tipo"], "config": r["config"], "equipo": r["equipo"],
                                  "fecha": "", "pruebas": {}})
        p = None if r["puntaje"] == "" else float(r["puntaje"])
        rt = re.search(r"([\d.]+)x tiempo real", r["detalle"])
        m["pruebas"][prueba] = {"p": p, "seg": float(r["segundos"] or 0), "vram": r["vram_mib"],
                                "detalle": r["detalle"], "archivo": r["archivo"], "rt": float(rt.group(1)) if rt else None}
        m["fecha"] = max(m["fecha"], r["fecha"])
        m["config"] = r["config"]
    salida = []
    for m in mods.values():
        ps = [x["p"] for x in m["pruebas"].values() if x["p"] is not None]
        m["puntaje"] = round(100 * sum(ps) / len(ps), 1) if ps else None
        m["pendientes"] = sum(1 for x in m["pruebas"].values() if x["p"] is None)
        segs = [x["seg"] for x in m["pruebas"].values()]
        m["seg_prom"] = round(sum(segs) / len(segs), 1) if segs else None
        rts = [x["rt"] for x in m["pruebas"].values() if x["rt"]]
        m["rt_prom"] = round(sum(rts) / len(rts), 1) if rts else None
        vr = [int(x["vram"]) for x in m["pruebas"].values() if str(x["vram"]).isdigit()]
        m["vram_max"] = max(vr) if vr else None
        salida.append(m)
    salida.sort(key=lambda m: (m["tipo"] != "imagen", -(m["puntaje"] or -1), m["seg_prom"] or 0))
    return salida


def resumen(equipo=""):
    ds = datos()
    if not ds:
        return ""
    lin = [f"Generativos {equipo} ({time.strftime('%F %R')}). Imagen: puntaje = lo que el juez de visión confirmó "
           f"de cada prompt. Voz a texto: puntaje = 100 - % de palabras equivocadas."]
    for m in ds:
        if m["tipo"] == "imagen":
            vel = f"{m['seg_prom']:.0f} s/imagen" if m["seg_prom"] is not None else "?"
        else:
            vel = f"{m['rt_prom']}x tiempo real" if m["rt_prom"] else "?"
        pend = f" ({m['pendientes']} sin calificar)" if m["pendientes"] else ""
        punt = "—" if m["puntaje"] is None else f"{m['puntaje']:.0f}%"
        lin.append(f"- {m['nombre']} [{TIPO_TXT.get(m['tipo'], m['tipo'])}] | {punt}{pend} | {vel} | "
                   f"VRAM pico {m['vram_max'] or 'NA'} MiB | {m['config']}")
        fallas = [f"{k}: {v['detalle'][:80]}" for k, v in m["pruebas"].items()
                  if v["p"] is not None and v["p"] < 0.995]
        if fallas:
            lin.append("   fallas: " + "; ".join(fallas))
    return "\n".join(lin)


if __name__ == "__main__":
    print(resumen() or "Sin resultados de generativos todavía.")
