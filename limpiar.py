#!/usr/bin/env python3
"""Libera espacio borrando los ARCHIVOS de modelos ya probados: primero los peores o los que no son candidatos.
Los resultados (CSV, ranking, galería) se quedan, y "Repetir" en el panel los vuelve a descargar.

  python3 limpiar.py                  -> solo muestra el plan (no borra nada)
  python3 limpiar.py --aplicar        -> borra lo del plan
     --pct N        qué % del espacio de los modelos probados liberar (default LIMPIAR_PCT del equipo, 35)
     --solo llm|gen solo el lab de texto o solo generativos
     --json         el plan en JSON (lo usa el panel)
     --incluir-buenos  si con los no candidatos y los dominados no se llega al objetivo, sigue con los buenos

Orden en que se borra (se detiene al llegar al objetivo):
  1. no cargaron o fallaron todo        3. "dominados": otro modelo saca igual o más Y es igual o más rápido
  2. menos de LIMPIAR_UMBRAL% (90)      4. el resto, del peor al mejor (solo con --incluir-buenos)
Nunca se borra: el modelo del servicio, el juez de imágenes, el Whisper que califica la voz, lo que está en
la cola sin probar, lo que diga conservar.txt (un nombre o patrón por línea) y lo que no se sabe de dónde
volver a bajar. Cada borrado se anota en borrados.tsv (nombre, repo, ruta, GB, fecha) para re-descargarlo.
"""
import fnmatch
import glob
import json
import os
import re
import sys
import time

LAB = os.environ.get("LAB") or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LAB)
BORRADOS = os.path.join(LAB, "borrados.tsv")
ORIGEN = os.path.join(LAB, "origen.tsv")          # lab.sh anota aquí de qué repo y ruta salió cada .gguf
CONSERVAR = os.path.join(LAB, "conservar.txt")
PARTE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$")


def config():
    """Config del equipo sin volver a detectar hardware (eso tarda): equipo.json, y si no existe, equipo.py."""
    try:
        with open(os.path.join(LAB, "equipo.json")) as f:
            c = json.load(f)["config"]
    except (OSError, ValueError, KeyError):
        import equipo
        c = equipo.cargar(detectar_version=False)["config"]
    for k, v in (("LIMPIAR_PCT", "35"), ("LIMPIAR_UMBRAL", "90")):
        c.setdefault(k, v)
    return {k: (os.path.expanduser(v) if isinstance(v, str) and v.startswith("~") else v) for k, v in c.items()}


def leer_lineas(ruta):
    try:
        return [l.strip() for l in open(ruta) if l.strip() and not l.startswith("#")]
    except OSError:
        return []


def conservar(nombre):
    return any(fnmatch.fnmatch(nombre, p) or p == nombre for p in leer_lineas(CONSERVAR))


def anotar_borrado(nombre, repo, ruta, gb, tipo):
    nuevo = not os.path.exists(BORRADOS)
    with open(BORRADOS, "a") as f:
        if nuevo:
            f.write("nombre\trepo\truta\tgb\tfecha\ttipo\n")
        f.write(f"{nombre}\t{repo}\t{ruta}\t{gb}\t{time.strftime('%F %R')}\t{tipo}\n")


def origen_borrado(nombre):
    """(repo, ruta relativa) del último borrado con ese nombre, o None."""
    hallado = None
    for l in leer_lineas(BORRADOS)[1:] if os.path.exists(BORRADOS) else []:
        p = l.split("\t")
        if len(p) >= 3 and p[0] == nombre and p[1] not in ("", "local", "?"):
            hallado = (p[1], p[2])
    return hallado


# ============================================================ lab de texto (LLM)

def ggufs(models):
    """{nombre: {"rutas": [...], "rel": ruta de la parte 1, "gb": total}} (los partidos en -0000N-of- cuentan juntos)."""
    out = {}
    if not os.path.isdir(models):
        return out
    for raiz, dirs, archivos in os.walk(models):
        if os.path.relpath(raiz, models).split(os.sep)[0] in ("mmproj", ".cache"):
            dirs[:] = []
            continue
        for a in archivos:
            if not a.endswith(".gguf") or re.search(r"mmproj|MTP|mtp-", a):
                continue
            ruta = os.path.join(raiz, a)
            m = PARTE.search(a)
            nombre = a if not m else a.replace(m.group(0), f"-00001-of-{m.group(2)}.gguf")
            e = out.setdefault(nombre, {"rutas": [], "rel": None, "gb": 0.0})
            e["rutas"].append(ruta)
            e["gb"] += os.path.getsize(ruta) / 1024 ** 3
            if not m or m.group(1) == "00001":
                e["rel"] = os.path.relpath(ruta, models)
    return out


def origenes():
    """nombre -> repo, con lo que anotó lab.sh y, para lo más viejo, el mapa de fichas.json."""
    o = {}
    try:
        o.update(json.load(open(os.path.join(LAB, "fichas.json"))).get("archivos", {}))
    except (OSError, ValueError):
        pass
    for l in leer_lineas(ORIGEN):
        p = l.split("\t")
        if len(p) >= 2 and p[1] and p[1] != "local":
            o[p[0]] = p[1]
    return o


def servicio(c):
    if c.get("SERVICIO_MODELO"):
        return os.path.basename(c["SERVICIO_MODELO"])
    try:
        unidad = open(f"/etc/systemd/system/{c.get('SERVICIO') or 'llama-server'}.service").read()
        m = re.search(r"-m\s+(\S+\.gguf)", unidad)
        return os.path.basename(m.group(1)) if m else None
    except OSError:
        return None


def pendientes_cola():
    """(repo, patrón) de la cola que todavía no se prueban (no se tocan)."""
    hechos = set(leer_lineas(os.path.join(LAB, "hechos.txt")))
    salida = []
    for l in leer_lineas(os.path.join(LAB, "cola.txt")):
        p = [x.strip() for x in l.split("|")]
        if len(p) >= 2 and f"{p[0]}|{p[1]}" not in hechos:
            salida.append((p[0], os.path.basename(p[1])))
    return salida


def en_cola(nombre, repo, cola):
    return any((r == repo or r == "local") and (fnmatch.fnmatch(nombre, pt) or nombre == pt) for r, pt in cola)


def plan_llm(c, pct):
    import reporte
    models = c["MODELS"]
    umbral = float(c.get("LIMPIAR_UMBRAL") or 90)
    disco = ggufs(models)
    origen = origenes()
    mejor = {}                               # nombre -> mejor resultado (puede haber varias configs)
    for m in reporte.datos():
        n = m["modelo"]
        tg = float(m["tg128"]) if re.match(r"^[\d.]+$", str(m.get("tg128") or "")) else 0.0
        r = {"prom": -1.0 if m.get("fallo_carga") else float(m.get("prom") or 0), "tg": tg}
        if n not in mejor or r["prom"] > mejor[n]["prom"]:
            mejor[n] = r
    juez = os.path.basename(c.get("GEN_JUEZ_MODELO") or "") or "Qwen3.5-4B-Q4_K_M.gguf"
    serv, cola = servicio(c), pendientes_cola()
    try:
        corriendo = json.load(open(os.path.join(LAB, "estado.json"))).get("modelo") if \
            os.path.exists(os.path.join(LAB, ".tarea")) else None
    except (OSError, ValueError):
        corriendo = None

    probados, protegidos = [], []
    for n, f in disco.items():
        if n not in mejor:
            continue                                     # sin probar: no es asunto de la limpieza
        motivo = ("es el modelo del servicio" if n == serv else "es el juez de las imágenes" if n == juez else
                  "se está probando" if n == corriendo else "está en conservar.txt" if conservar(n) else
                  "está en la cola" if en_cola(n, origen.get(n), cola) else
                  "no sé de qué repo volver a bajarlo" if n not in origen else None)
        it = {"nombre": n, "gb": round(f["gb"], 2), "rel": f["rel"], "rutas": f["rutas"], "repo": origen.get(n),
              **mejor[n]}
        probados.append(it)
        if motivo:
            protegidos.append({**it, "motivo": motivo})
    total = sum(x["gb"] for x in probados)
    libres = [x for x in probados if x["nombre"] not in {p["nombre"] for p in protegidos}]

    def dominado(x):      # otro de tamaño parecido (no 4x más grande) que saca igual o más Y es igual o más rápido
        return next((o["nombre"] for o in probados if o is not x and o["prom"] >= x["prom"] and o["tg"] >= x["tg"]
                     and o["gb"] <= x["gb"] * 1.5 and (o["prom"] > x["prom"] or o["tg"] > x["tg"])), None)

    orden = []
    for x in libres:
        d = dominado(x) if x["prom"] >= umbral else None
        if x["prom"] < 0:
            g, mot = 0, "no cargó"
        elif x["prom"] < umbral:
            g, mot = 1, f"sacó {x['prom']:.0f}% (menos de {umbral:.0f}%)"
        elif d:
            g, mot = 2, f"{d.replace('.gguf', '')} saca igual o más y es igual o más rápido"
        else:
            g, mot = 3, f"de los buenos ({x['prom']:.0f}%, {x['tg']:.0f} t/s), pero el peor de los que quedan"
        orden.append((g, x["prom"], -x["gb"], x, mot))
    orden.sort(key=lambda t: t[:3])
    return elegir(orden, total, pct, protegidos)


INCLUIR_BUENOS = False


def escoger(orden, objetivo, tam):
    """Los no candidatos (grupos 0 y 1) se van todos. De los dominados (2), solo lo que falte para el objetivo:
    el más chico que lo complete; si ninguno alcanza, el peor y se sigue. Los buenos (3) nunca, salvo --incluir-buenos:
    así una segunda limpieza no se come a los mejores."""
    elegidos = [t for t in orden if t[0] <= 1]
    liberado = sum(tam(t[3]) for t in elegidos)
    resto = [t for t in orden if t[0] == 2 or (t[0] == 3 and INCLUIR_BUENOS)]
    while liberado < objetivo and resto:
        g = min(t[0] for t in resto)
        grupo = [t for t in resto if t[0] == g]
        falta = objetivo - liberado
        alcanza = sorted((t for t in grupo if tam(t[3]) >= falta), key=lambda t: tam(t[3]))
        t = alcanza[0] if alcanza else grupo[0]
        resto.remove(t)
        elegidos.append(t)
        liberado += tam(t[3])
    return elegidos


def elegir(orden, total, pct, protegidos):
    objetivo = total * pct / 100
    borrar, liberado = [], 0.0
    for g, _, _, x, mot in escoger(orden, objetivo, lambda x: x["gb"]):
        borrar.append({**x, "motivo": mot, "grupo": g})
        liberado += x["gb"]
    limpio = lambda l: [{k: v for k, v in i.items() if k not in ("rutas", "archivos")} for i in l]  # noqa: E731
    return {"total_gb": round(total, 1), "objetivo_gb": round(objetivo, 1), "liberar_gb": round(liberado, 1),
            "borrar": limpio(borrar), "protegidos": limpio(protegidos), "_borrar": borrar,
            "aviso": aviso(liberado, objetivo)}


def aviso(liberado, objetivo):
    if liberado + 0.05 >= objetivo or INCLUIR_BUENOS:
        return ""
    return (f"Con los no candidatos y los dominados solo se liberan {liberado:.1f} de {objetivo:.1f} GB: lo que queda "
            f"son los mejores. Bórralos a mano (🗑) o corre limpiar.py --incluir-buenos.")


def aplicar_llm(c, plan):
    models = c["MODELS"]
    hechos = []
    for x in plan["_borrar"]:
        for r in x["rutas"]:
            try:
                os.remove(r)
            except OSError:
                pass
        anotar_borrado(x["nombre"], x["repo"], x["rel"], x["gb"], "llm")
        hechos.append(x["nombre"])
    # mmproj de un repo que ya no tiene ningún modelo en disco (el juez nunca: su mmproj se queda)
    quedan = {r for n, r in origenes().items() if n in ggufs(models)}
    for x in plan["_borrar"]:
        d = os.path.join(models, "mmproj", (x["repo"] or "").replace("/", "__"))
        if x["repo"] and x["repo"] not in quedan and os.path.isdir(d) and "Qwen3.5-4B" not in d:
            for r in glob.glob(os.path.join(d, "**", "*"), recursive=True):
                if os.path.isfile(r):
                    os.remove(r)
    for raiz, _, _ in sorted(os.walk(models), key=lambda t: -len(t[0])):
        if raiz != models and not os.listdir(raiz):
            os.rmdir(raiz)
    return hechos


# ============================================================ generativos

def plan_gen(c, pct):
    import gen_modelos
    import gen_reporte
    gm = c.get("GEN_MODELS") or os.path.expanduser("~/models-gen")
    cat = gen_modelos.CATALOGO
    ruta = lambda repo, a: os.path.join(gm, repo.replace("/", "__"), a)  # noqa: E731
    datos = {m["id"]: m for m in gen_reporte.datos()}
    cola = [l.split()[0] for l in leer_lineas(os.path.join(LAB, "cola_gen.txt"))]
    hechos = set(leer_lineas(os.path.join(LAB, "hechos_gen.txt")))
    juez_wh = next((i for i in ("whisper-large-v3-turbo-q5", "whisper-large-v3-turbo", "whisper-medium-q5",
                                "whisper-small") if os.path.exists(ruta(*cat[i]["archivos"][0][:2]))), None)

    def archivos(i):
        return [ruta(r, a) for r, a, _ in cat[i]["archivos"]]

    probados, protegidos = [], []
    for i, m in datos.items():
        if i not in cat:
            continue
        en_disco = [p for p in archivos(i) if os.path.exists(p)]
        if not en_disco:
            continue
        motivo = ("es el Whisper que califica la voz" if i == juez_wh else "está en conservar.txt" if conservar(i)
                  else "está en la cola" if i in cola and i not in hechos else None)
        it = {"nombre": i, "titulo": m.get("nombre", i), "tipo": m.get("tipo"), "prom": m.get("puntaje"),
              "seg": m.get("seg_prom"), "rt": m.get("rt_prom"), "archivos": en_disco}
        probados.append(it)
        if motivo:
            protegidos.append({**it, "motivo": motivo})
    # un archivo compartido (codificador de texto, VAE) solo se borra si nadie que se queda lo usa
    usados_por = {}
    for i in cat:
        for p in archivos(i):
            usados_por.setdefault(p, set()).add(i)
    total = sum(os.path.getsize(p) for p in {p for x in probados for p in x["archivos"]}) / 1024 ** 3
    prot = {p["nombre"] for p in protegidos}
    libres = [x for x in probados if x["nombre"] not in prot]
    umbral = float(c.get("LIMPIAR_UMBRAL") or 90)

    def rapidez(x):            # más alto = más rápido (imagen/video: segundos; audio: x tiempo real)
        if x["tipo"] in ("imagen", "video"):
            return -(x["seg"] or 1e9)
        return x["rt"] or 0

    def dominado(x):
        return next((o["titulo"] for o in probados if o is not x and o["tipo"] == x["tipo"] and o["prom"] is not None
                     and x["prom"] is not None and o["prom"] >= x["prom"] and rapidez(o) >= rapidez(x)
                     and (o["prom"] > x["prom"] or rapidez(o) > rapidez(x))), None)

    orden = []
    for x in libres:
        p = x["prom"]
        if p is not None and p <= 0:
            g, mot = 0, "falló todas sus pruebas"
        elif p is None:
            g, mot = 4, "solo para escuchar (no se califica sola)"
        elif p < umbral:
            g, mot = 1, f"sacó {p:.0f}% (menos de {umbral:.0f}%)"
        elif dominado(x):
            g, mot = 2, f"{dominado(x)} saca igual o más y es igual o más rápido"
        else:
            g, mot = 3, f"de los buenos ({p:.0f}%), pero el peor de los que quedan"
        orden.append([g, p if p is not None else 50, 0, x, mot])
    orden.sort(key=lambda t: t[:2])
    # lo que libera cada uno = sus archivos que ningún otro modelo que se queda (o en cola) necesita
    otros = {x["nombre"] for x in probados} | {i for i in cola if i not in hechos}
    for t in orden:
        x = t[3]
        x["propios"] = [p for p in x["archivos"] if not (usados_por.get(p, set()) & (otros - {x["nombre"]}))]
        x["gb"] = round(sum(os.path.getsize(p) for p in x["propios"]) / 1024 ** 3, 2)
    orden = [t for t in orden if t[3]["gb"] >= 0.05 and t[0] != 4]   # "solo para escuchar": no se borran solos
    objetivo = total * pct / 100
    elegidos, liberado = [], 0.0
    for g, _, _, x, mot in escoger(orden, objetivo, lambda x: x["gb"]):
        elegidos.append({**x, "motivo": mot, "grupo": g})
        liberado += x["gb"]
    # si dos que se borran compartían un archivo (p. ej. dos cuantizaciones con el mismo codificador), también se va
    fuera = {x["nombre"] for x in elegidos}
    for x in elegidos:
        extra = [p for p in x["archivos"] if p not in x["propios"] and usados_por.get(p, set()) & otros <= fuera]
        if extra:
            x["propios"] += extra
            gb = sum(os.path.getsize(p) for p in extra) / 1024 ** 3
            x["gb"] = round(x["gb"] + gb, 2)
            liberado += gb
    limpio = lambda l: [{k: v for k, v in i.items() if k not in ("archivos", "propios")} for i in l]  # noqa: E731
    return {"total_gb": round(total, 1), "objetivo_gb": round(objetivo, 1), "liberar_gb": round(liberado, 1),
            "borrar": limpio(elegidos), "protegidos": limpio(protegidos), "_borrar": elegidos,
            "aviso": aviso(liberado, objetivo)}


def aplicar_gen(c, plan):
    gm = c.get("GEN_MODELS") or os.path.expanduser("~/models-gen")
    for x in plan["_borrar"]:
        for p in x["propios"]:
            try:
                os.remove(p)
            except OSError:
                pass
        anotar_borrado(x["nombre"], "catálogo", "", x["gb"], "gen")   # generativos.sh lo vuelve a bajar solo
    for raiz, _, _ in sorted(os.walk(gm), key=lambda t: -len(t[0])):
        if raiz != gm and not os.listdir(raiz):
            os.rmdir(raiz)
    return [x["nombre"] for x in plan["_borrar"]]


# ============================================================

def plan(solo=None, pct=None, c=None):
    c = c or config()
    pct = float(pct or c.get("LIMPIAR_PCT") or 35)
    out = {"pct": pct}
    if solo in (None, "llm"):
        out["llm"] = plan_llm(c, pct)
    if solo in (None, "gen"):
        out["gen"] = plan_gen(c, pct)
    return out


def aplicar(solo=None, pct=None, c=None):
    c = c or config()
    p = plan(solo, pct, c)
    borrados = {}
    if "llm" in p:
        borrados["llm"] = aplicar_llm(c, p["llm"])
    if "gen" in p:
        borrados["gen"] = aplicar_gen(c, p["gen"])
    return p, borrados


def publico(p):
    return {k: ({kk: vv for kk, vv in v.items() if not kk.startswith("_")} if isinstance(v, dict) else v)
            for k, v in p.items()}


def main():
    global INCLUIR_BUENOS
    a = sys.argv[1:]
    INCLUIR_BUENOS = "--incluir-buenos" in a
    solo = a[a.index("--solo") + 1] if "--solo" in a else None
    pct = a[a.index("--pct") + 1] if "--pct" in a else None
    if "--aplicar" in a:
        p, b = aplicar(solo, pct)
    else:
        p, b = plan(solo, pct), None
    if "--json" in a:
        print(json.dumps(publico(p), ensure_ascii=False, indent=1))
        return 0
    for k, titulo in (("llm", "Lab de texto (~/models)"), ("gen", "Generativos (~/models-gen)")):
        if k not in p:
            continue
        s = p[k]
        print(f"\n== {titulo}: modelos probados en disco {s['total_gb']} GB · objetivo {p['pct']:.0f}% = "
              f"{s['objetivo_gb']} GB · {'liberados' if b else 'se liberarían'} {s['liberar_gb']} GB")
        for x in s["borrar"]:
            print(f"  {'borrado' if b else 'borrar '}  {x['gb']:6.2f} GB  {x['nombre']:55s} {x['motivo']}")
        for x in s["protegidos"]:
            print(f"  se queda             {x['nombre']:55s} {x['motivo']}")
        if s.get("aviso"):
            print(f"  ⚠ {s['aviso']}")
    if not b:
        print("\n(nada se borró: para hacerlo, agrega --aplicar. Los resultados se quedan y 'Repetir' lo vuelve a bajar)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
