#!/usr/bin/env python3
"""Panel web del laboratorio de modelos. Sin dependencias (solo Python estándar).

Corre en cada máquina del lab como servicio (lab-panel) en el puerto 8090, p. ej.
    http://192.168.50.175:8090  (Dell)   http://192.168.50.158:8090  (gigaserver)
Con EQUIPOS en equipo.conf, compara sus resultados con los de los otros paneles.
Muestra qué se está probando, hardware, ranking, cola, candidatos y log, y permite
agregar/quitar/repetir modelos, arrancar o detener la corrida y copiar un resumen.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LAB = os.environ.get("LAB") or os.path.expanduser("~/lab")
COLA = os.path.join(LAB, "cola.txt")
HECHOS = os.path.join(LAB, "hechos.txt")
BENCH = os.path.join(LAB, "bench.csv")
LOG = os.path.join(LAB, "lab.log")
ESTADO = os.path.join(LAB, "estado.json")
TAREA = os.path.join(LAB, ".tarea")
RESP = os.path.join(LAB, "respuestas")
FICHAS = os.path.join(LAB, "fichas.json")
OTROS = os.path.join(LAB, "otros")          # copia de los resultados de los otros equipos
PUERTO = int(os.environ.get("PANEL_PUERTO", "8090"))

sys.path.insert(0, LAB)
import equipo     # noqa: E402

PERFIL = equipo.cargar()
equipo.guardar(PERFIL)
CFG = PERFIL["config"]
MODELS = CFG["MODELS"]
os.environ.setdefault("MAX_GB_DENSO", CFG["MAX_GB_DENSO"])   # la búsqueda de candidatos usa los de esta máquina
os.environ.setdefault("MAX_GB_MOE", CFG["MAX_GB_MOE"])
UNIDAD_SERVICIO = os.environ.get("PANEL_UNIDAD", f"/etc/systemd/system/{CFG['SERVICIO'] or 'llama-server'}.service")

import descubrir  # noqa: E402
import reporte    # noqa: E402
import gen_modelos  # noqa: E402
import gen_reporte  # noqa: E402
import gen_pruebas  # noqa: E402
import limpiar     # noqa: E402

RE_REPO = re.compile(r"^(local|[\w.\-]+/[\w.\-]+)$")
RE_ARCHIVO = re.compile(r"^[\w.\-/*]+$")
RE_EXTRA = re.compile(r"^[\w\-=.,:+ ]{0,200}$")


# ---------------- utilidades ----------------

def sh(*cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def leer(ruta, defecto=""):
    try:
        with open(ruta) as f:
            return f.read()
    except OSError:
        return defecto


def activo(unidad):
    return sh("systemctl", "is-active", unidad)[1] in ("active", "activating", "reloading")


def items_cola():
    items = []
    for linea in leer(COLA).splitlines():
        s = linea.strip()
        if not s or s.startswith("#"):
            continue
        partes = [p.strip() for p in s.split("|")] + ["", ""]
        if partes[0]:
            items.append({"repo": partes[0], "archivo": partes[1], "extra": partes[2]})
    return items


def hechos():
    return {l.strip() for l in leer(HECHOS).splitlines() if l.strip()}


def bench_modelos():
    return {l.split(",")[1].lower() for l in leer(BENCH).splitlines()[1:] if "," in l}


def ggufs_locales():
    salida = []
    if not os.path.isdir(MODELS):
        return salida
    for raiz, dirs, archivos in os.walk(MODELS):
        if raiz.count(os.sep) - MODELS.count(os.sep) >= 2:
            dirs[:] = []
        for a in archivos:
            if a.endswith(".gguf") and not re.search(r"mmproj|MTP|mtp-|-0000[2-9]-of-", a):
                ruta = os.path.join(raiz, a)
                salida.append({"rel": os.path.relpath(ruta, MODELS), "nombre": a,
                               "gb": round(os.path.getsize(ruta) / 1024 ** 3, 2)})
    return sorted(salida, key=lambda x: x["rel"])


def es_actual(archivo, e):
    m = (e or {}).get("modelo") or ""
    if not (e or {}).get("corriendo") or not m:
        return False
    b = os.path.basename(archivo)
    return archivo == m or b == m or fnmatch.fnmatch(m, b)


def pendientes(e=None):
    h = hechos()
    cola = items_cola()
    pend = [dict(it, origen="cola") for it in cola if f"{it['repo']}|{it['archivo']}" not in h]
    patrones = [os.path.basename(it["archivo"]).lower() for it in cola]
    probados = bench_modelos()
    for g in ggufs_locales():
        n = g["nombre"].lower()
        if n in probados or any(n == pt or fnmatch.fnmatch(n, pt) for pt in patrones):
            continue
        if f"local|{g['rel']}" in h:
            continue
        pend.append({"repo": "local", "archivo": g["rel"], "extra": "", "origen": "carpeta"})
    fx = leer_fichas()
    for p in pend:
        p["actual"] = es_actual(p["archivo"], e)
        p["tipos"] = (fx["por_repo"].get(p["repo"]) or {}).get("tipos", [])
    return pend


def leer_fichas():
    try:
        d = json.loads(leer(FICHAS, "{}") or "{}")
    except ValueError:
        d = {}
    d.setdefault("por_repo", {})
    d.setdefault("archivos", {})
    return d


def ficha_api(q):
    fx = leer_fichas()
    repo = q.get("repo", [""])[0] or fx["archivos"].get(os.path.basename(q.get("modelo", [""])[0]), "")
    f = fx["por_repo"].get(repo)
    if not f:
        return 404, {"error": "sin ficha todavía (se crean al buscar/probar; o pica 'Actualizar fichas')", "repo": repo}
    return 200, f


ACTUALIZANDO = {"proc": None}


def actualizar_fichas(_):
    p = ACTUALIZANDO["proc"]
    if p and p.poll() is None:
        return 200, {"ok": True, "ya_corriendo": True}
    ACTUALIZANDO["proc"] = subprocess.Popen([sys.executable, os.path.join(LAB, "fichas.py")],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 200, {"ok": True}


def modelo_servicio():
    if CFG["SERVICIO_MODELO"]:
        return CFG["SERVICIO_MODELO"]
    m = re.search(r"-m\s+(\S+\.gguf)", leer(UNIDAD_SERVICIO))
    return os.path.basename(m.group(1)) if m else "?"


def servicio_activo():
    return bool(CFG["SERVICIO_ACTIVO"]) and sh("bash", "-c", CFG["SERVICIO_ACTIVO"])[0] == 0


def info_equipo():
    nombre, hw = reporte.perfil_equipo()
    c = CFG
    return {"nombre": nombre, "resumen": hw, "cpu": PERFIL["hardware"]["cpu"]["nombre"],
            "llama_cpp": PERFIL["hardware"]["llama_cpp"], "cuda": PERFIL["hardware"]["cuda"],
            "so": PERFIL["hardware"]["so"],
            "config": {k: c[k] for k in ("GPU_MAX_GB", "MAX_GB_DENSO", "MAX_GB_MOE", "CTX", "KV", "FA")},
            "servicio": c["SERVICIO"] or "externo", "otros": [x.split("=", 1)[0] for x in c["EQUIPOS"].split() if "=" in x]}


# ---------------- comparar equipos ----------------

def exportar():
    return {"equipo": info_equipo(), "ranking": reporte.datos(), "generativos": gen_reporte.datos(),
            "generado": time.strftime("%F %R")}


def comparar(_q=None):
    """Este equipo + los de EQUIPOS. Si uno está apagado se usa la última copia guardada."""
    import urllib.request
    salida = [dict(exportar(), nombre="este", url="", en_linea=True, local=True)]
    os.makedirs(OTROS, exist_ok=True)
    for par in CFG["EQUIPOS"].split():
        if "=" not in par:
            continue
        nombre, url = par.split("=", 1)
        if not re.match(r"^[\w\-]+$", nombre) or not re.match(r"^https?://[\w.\-:\[\]]+/?$", url):
            continue
        cache = os.path.join(OTROS, f"{nombre}.json")
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/api/exportar", timeout=4) as r:
                d = json.loads(r.read().decode())
            with open(cache, "w") as f:
                json.dump(d, f, ensure_ascii=False)
            salida.append(dict(d, nombre=nombre, url=url, en_linea=True))
        except Exception as e:
            try:
                d = json.loads(leer(cache, "{}") or "{}")
            except ValueError:
                d = {}
            salida.append(dict(d, nombre=nombre, url=url, en_linea=False, error=str(e)[:80]))
    return 200, {"equipos": salida}


def gpu():
    c, out, _ = sh("nvidia-smi", "--query-gpu=name,memory.used,memory.total,temperature.gpu,utilization.gpu",
                   "--format=csv,noheader,nounits")
    if c != 0 or not out:
        return None
    p = [x.strip() for x in out.splitlines()[0].split(",")]
    try:
        return {"nombre": p[0], "usada": int(p[1]), "total": int(p[2]), "temp": int(p[3]), "uso": int(p[4])}
    except (ValueError, IndexError):
        return None


def ram():
    info = {}
    for l in leer("/proc/meminfo").splitlines():
        k, _, v = l.partition(":")
        info[k] = int(v.split()[0]) if v.split() else 0
    total = info.get("MemTotal", 0) // 1024
    libre = info.get("MemAvailable", 0) // 1024
    return {"total": total, "usada": total - libre}


def estado():
    e = {}
    try:
        e = json.loads(leer(ESTADO, "{}") or "{}")
    except ValueError:
        pass
    corriendo = activo("lab-modelos")
    e["corriendo"] = corriendo
    e["gen_corriendo"] = activo("lab-generativos")
    e["tarea"] = leer(TAREA).strip() if corriendo else ""
    prox = sh("systemctl", "show", "lab-modelos.timer", "-p", "NextElapseUSecRealtime", "--value")[1]
    ciclo = None
    if activo("lab-ciclo.timer"):
        horas = float(CFG.get("CICLO_HORAS") or 3)
        try:
            ultimo = int(leer(os.path.join(LAB, ".ultimo_ciclo")).strip() or 0)
        except ValueError:
            ultimo = 0
        toca = max(time.time(), ultimo + horas * 3600 - 600)          # el timer revisa a los :40 de cada hora
        t = time.localtime(toca)
        siguiente = time.mktime(t[:4] + (40, 0) + t[6:]) + (3600 if t.tm_min >= 40 else 0)
        ult_tipo = leer(os.path.join(LAB, ".ultimo_tipo")).strip() or "gen"
        ciclo = {"horas": horas, "horario": CFG.get("CICLO_HORARIO") or "", "ultimo": ultimo,
                 "siguiente": "generativos" if ult_tipo == "texto" else "chat",
                 "proxima": time.strftime("%a %d %H:%M", time.localtime(siguiente))}
    du = shutil.disk_usage(MODELS if os.path.isdir(MODELS) else os.path.expanduser("~"))
    return {
        "ahora": int(time.time()),
        "lab": e,
        "timer": {"activo": activo("lab-modelos.timer"), "proxima": prox, "ciclo": ciclo},
        "servicio": {"activo": servicio_activo(), "modelo": modelo_servicio(), "nombre": CFG["SERVICIO"] or "externo"},
        "equipo": info_equipo(),
        "cpu_temp": equipo.temp_cpu(),
        "gpu": gpu(),
        "ram": ram(),
        "disco": {"libre_gb": round(du.free / 1024 ** 3, 1), "total_gb": round(du.total / 1024 ** 3, 1)},
        "pendientes": pendientes(e),
        "hechos": len(hechos()),
        "locales": ggufs_locales(),
        "ranking": reporte.datos(),
        "log": leer(LOG).splitlines()[-40:],
    }


# ---------------- acciones ----------------

def agregar(d):
    repo, archivo, extra = (d.get("repo") or "").strip(), (d.get("archivo") or "").strip(), (d.get("extra") or "").strip()
    if not RE_REPO.match(repo):
        return 400, {"error": "repo inválido (formato autor/nombre)"}
    if not RE_ARCHIVO.match(archivo) or ".." in archivo:
        return 400, {"error": "archivo inválido"}
    if not RE_EXTRA.match(extra):
        return 400, {"error": "flags extra inválidos"}
    linea = f"{repo} | {archivo} | {extra}".rstrip()
    with open(COLA, "a") as f:
        f.write(f"\n# panel {time.strftime('%F %R')}\n{linea}\n")
    clave = f"{repo}|{archivo}"
    if clave in hechos():   # si ya se había probado, que se vuelva a probar
        quitar_de_hechos(lambda l: l == clave)
    return 200, {"ok": True, "linea": linea}


def quitar_de_hechos(cond):
    lineas = [l for l in leer(HECHOS).splitlines() if l.strip()]
    nuevas = [l for l in lineas if not cond(l.strip())]
    with open(HECHOS, "w") as f:
        f.write("\n".join(nuevas) + ("\n" if nuevas else ""))
    return len(lineas) - len(nuevas)


def quitar(d):
    repo, archivo = (d.get("repo") or "").strip(), (d.get("archivo") or "").strip()
    if not repo or not archivo:
        return 400, {"error": "falta repo o archivo"}
    with open(HECHOS, "a") as f:            # marcarlo como hecho = el lab lo salta (aunque esté corriendo)
        f.write(f"{repo}|{archivo}\n")
    if repo != "local":                     # y sacarlo de la cola
        nuevas = []
        for l in leer(COLA).splitlines():
            p = [x.strip() for x in l.split("|")]
            if not l.strip().startswith("#") and len(p) >= 2 and p[0] == repo and p[1] == archivo:
                continue
            nuevas.append(l)
        with open(COLA, "w") as f:
            f.write("\n".join(nuevas) + "\n")
    return 200, {"ok": True}


def repetir(d):
    modelo = os.path.basename((d.get("modelo") or "").strip())
    if not modelo.endswith(".gguf"):
        return 400, {"error": "modelo inválido"}
    n = quitar_de_hechos(lambda l: "|" in l and (
        os.path.basename(l.split("|", 1)[1]) == modelo or fnmatch.fnmatch(modelo, os.path.basename(l.split("|", 1)[1]))))
    en_cola = any(os.path.basename(it["archivo"]) == modelo or fnmatch.fnmatch(modelo, os.path.basename(it["archivo"]))
                  for it in items_cola())
    if not en_cola:
        loc = next((g for g in ggufs_locales() if g["nombre"] == modelo), None)
        if loc:
            repo = limpiar.origenes().get(modelo) or "local"
            linea = f"{repo} | {loc['rel']} |"
        else:
            # ya no está en disco (lo borró la limpieza o a mano): se vuelve a bajar del mismo repo y ruta
            o = limpiar.origen_borrado(modelo) or ((limpiar.origenes().get(modelo), modelo)
                                                   if limpiar.origenes().get(modelo) else None)
            if not o:
                return 404, {"error": "ya no está en disco y no sé de qué repo bajarlo (agrégalo a mano a la cola)"}
            linea = f"{o[0]} | {o[1]} |"
        with open(COLA, "a") as f:
            f.write(f"\n# repetir {time.strftime('%F %R')}\n{linea}\n")
        clave = linea.rstrip(" |").replace(" | ", "|")
        quitar_de_hechos(lambda l: l == clave)
        return 200, {"ok": True, "desmarcados": n, "descarga": not loc}
    return 200, {"ok": True, "desmarcados": n}


def limpiar_plan(q):
    solo = (q.get("solo", [""])[0] or None)
    if solo not in (None, "llm", "gen"):
        return 400, {"error": "solo=llm o gen"}
    pct = q.get("pct", [""])[0] or None
    return 200, limpiar.publico(limpiar.plan(solo, pct, dict(CFG)))


def limpiar_aplicar(d):
    solo = d.get("solo")
    if solo not in ("llm", "gen"):
        return 400, {"error": "solo=llm o gen"}
    if activo("lab-modelos" if solo == "llm" else "lab-generativos"):
        return 409, {"error": "el lab está corriendo: espera a que termine o detenlo"}
    p, b = limpiar.aplicar(solo, d.get("pct"), dict(CFG))
    return 200, {"ok": True, "liberado_gb": p[solo]["liberar_gb"], "borrados": b.get(solo, [])}


def borrar_modelo(d):
    nombre = os.path.basename((d.get("modelo") or "").strip())
    if not nombre.endswith(".gguf"):
        return 400, {"error": "nombre inválido"}
    if nombre == modelo_servicio():
        return 400, {"error": "es el modelo del servicio, no se borra"}
    st = estado_lab_rapido()
    if st.get("corriendo") and st.get("modelo") == nombre:
        return 400, {"error": "se está probando ahorita"}
    loc = next((g for g in ggufs_locales() if g["nombre"] == nombre), None)
    if not loc:
        return 404, {"error": "no existe en ~/models"}
    os.remove(os.path.join(MODELS, loc["rel"]))
    return 200, {"ok": True, "liberado_gb": loc["gb"]}


def estado_lab_rapido():
    try:
        e = json.loads(leer(ESTADO, "{}") or "{}")
    except ValueError:
        e = {}
    e["corriendo"] = activo("lab-modelos")
    return e


def correr(_):
    c, out, err = sh("sudo", "-n", "systemctl", "start", "--no-block", "lab-modelos")
    return (200, {"ok": True}) if c == 0 else (500, {"error": err or out or "no se pudo arrancar"})


def detener(_):
    c1, _, e1 = sh("sudo", "-n", "systemctl", "stop", "lab-modelos", timeout=60)
    c2, _, e2 = sh("bash", "-c", CFG["SERVICIO_INICIAR"] or "true", timeout=90)
    if c1 or c2:
        return 500, {"error": (e1 + " " + e2).strip()}
    return 200, {"ok": True}


def respuesta(q):
    modelo = os.path.basename(q.get("modelo", [""])[0]).replace(".gguf", "")
    modo = q.get("modo", ["no-think"])[0]
    tarea = os.path.basename(q.get("tarea", [""])[0])
    if not re.match(r"^[\w\-]+$", modo) or not re.match(r"^[\w]+$", tarea):
        return 400, {"error": "parámetros inválidos"}
    ruta = os.path.join(RESP, f"{modelo}_{modo}", f"{tarea}.txt")
    if not os.path.realpath(ruta).startswith(os.path.realpath(RESP)):
        return 400, {"error": "ruta inválida"}
    return 200, {"texto": leer(ruta, "(sin respuesta guardada)")}


# ---------------- generativos (imagen y voz) ----------------

COLA_GEN = os.path.join(LAB, "cola_gen.txt")
HECHOS_GEN = os.path.join(LAB, "hechos_gen.txt")
ESTADO_GEN = os.path.join(LAB, "estado_gen.json")
SALIDAS_GEN = os.path.join(LAB, "gen_salidas")
AUDIOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audios")
RE_GEN = re.compile(r"^[\w.\-]+$")


def ids_cola_gen():
    return [l.split()[0] for l in leer(COLA_GEN).splitlines() if l.strip() and not l.strip().startswith("#")]


def juez_gen():
    """El modelo de visión que califica las imágenes (lo mismo que busca generativos.sh)."""
    import glob
    m = CFG.get("GEN_JUEZ_MODELO")
    if m:
        return os.path.basename(m) if os.path.exists(m) else None
    modelo = glob.glob(os.path.join(MODELS, "Qwen3.5-4B-Q4_K_M.gguf")) + \
        glob.glob(os.path.join(MODELS, "*", "Qwen3.5-4B-Q4_K_M.gguf"))
    mm = [p for p in glob.glob(os.path.join(MODELS, "mmproj", "**", "*mmproj*.gguf"), recursive=True) if "Qwen3.5-4B" in p]
    return "Qwen3.5-4B Q4_K_M (visión)" if modelo and mm else None


def gen_en_disco():
    gm = CFG.get("GEN_MODELS") or os.path.expanduser("~/models-gen")
    return {i: all(os.path.exists(os.path.join(gm, r.replace("/", "__"), a)) for r, a, _ in c["archivos"])
            for i, c in gen_modelos.CATALOGO.items()}


def gen_estado():
    try:
        e = json.loads(leer(ESTADO_GEN, "{}") or "{}")
    except ValueError:
        e = {}
    e["corriendo"] = activo("lab-generativos")
    hechos = set(leer(HECHOS_GEN).split())
    cat = gen_modelos.CATALOGO
    cola = [dict(cat.get(i, {}), id=i, archivos=None) for i in ids_cola_gen() if i not in hechos]
    import glob
    herr = {"sd": any(os.path.exists(os.path.join(CFG["SD_BIN"], n)) for n in ("sd-cli", "sd")),
            "whisper": os.path.exists(os.path.join(CFG["WHISPER_BIN"], "whisper-cli")),
            "audio": os.path.exists(os.path.join(CFG.get("AUDIOCPP_BIN", ""), "audiocpp_cli"))
            or bool(glob.glob(os.path.expanduser("~/audio.cpp/build/*/bin/audiocpp_cli")))}
    try:
        textos = json.loads(leer(os.path.join(AUDIOS, "textos.json"), "{}"))
    except ValueError:
        textos = {}
    return {
        "estado": e, "cola": cola, "hechos": sorted(hechos),
        "catalogo": [dict(v, id=k, archivos=None) for k, v in cat.items()],
        "resultados": gen_reporte.datos(), "en_disco": gen_en_disco(), "herramientas": herr, "juez": juez_gen(), "res": CFG.get("GEN_RES"),
        "prompts": {k: v["prompt"] for k, v in gen_pruebas.TODOS_PROMPTS.items()}, "audios": textos,
        "sfx": gen_pruebas.SFX_PROMPTS,
        "musica": {k: {"texto": v["texto"], "letra": v.get("letra", "")} for k, v in gen_pruebas.MUSICA.items()},
        "log": "\n".join(leer(os.path.join(LAB, "gen.log")).splitlines()[-40:]),
    }


def gen_agregar(d):
    i = str(d.get("id", ""))
    if i not in gen_modelos.CATALOGO:
        return 400, {"error": "no está en el catálogo"}
    if i not in ids_cola_gen():
        with open(COLA_GEN, "a") as f:
            f.write(i + "\n")
    return 200, {"ok": True}


def gen_quitar(d):
    i = str(d.get("id", ""))
    if not RE_GEN.match(i):
        return 400, {"error": "id inválido"}
    lineas = [l for l in leer(COLA_GEN).splitlines() if (l.split() or [""])[0] != i]
    with open(COLA_GEN, "w") as f:
        f.write("\n".join(lineas) + "\n")
    return 200, {"ok": True}


def gen_repetir(d):
    i = str(d.get("id", ""))
    if i not in gen_modelos.CATALOGO:
        return 400, {"error": "no está en el catálogo"}
    hechos = [l for l in leer(HECHOS_GEN).splitlines() if l.strip() and l.strip() != i]
    with open(HECHOS_GEN, "w") as f:
        f.write("\n".join(hechos) + ("\n" if hechos else ""))
    return gen_agregar(d)


def gen_correr(_):
    c, out, err = sh("sudo", "-n", "systemctl", "start", "--no-block", "lab-generativos")
    return (200, {"ok": True}) if c == 0 else (500, {"error": err or out or "no se pudo arrancar (¿corriste instalar.sh otra vez?)"})


def gen_detener(_):
    c1, _, e1 = sh("sudo", "-n", "systemctl", "stop", "lab-generativos", timeout=60)
    c2, _, e2 = sh("bash", "-c", CFG["SERVICIO_INICIAR"] or "true", timeout=90)
    return (500, {"error": (e1 + " " + e2).strip()}) if (c1 or c2) else (200, {"ok": True})


def gen_archivo(q):
    """Sirve una imagen, video (gif), audio o transcripción de gen_salidas (sin salir de la carpeta)."""
    ruta = q.get("ruta", [""])[0]
    real = os.path.realpath(os.path.join(SALIDAS_GEN, ruta))
    if not real.startswith(os.path.realpath(SALIDAS_GEN) + os.sep) or not os.path.isfile(real):
        return 404, b"no existe", "text/plain"
    tipo = {".png": "image/png", ".gif": "image/gif", ".wav": "audio/wav",
            ".txt": "text/plain; charset=utf-8"}.get(os.path.splitext(real)[1].lower())
    if not tipo:
        return 400, b"tipo no permitido", "text/plain"
    with open(real, "rb") as f:
        return 200, f.read(), tipo


def gen_audio(q):
    i = q.get("id", [""])[0]
    ruta = os.path.join(AUDIOS, f"{i}.wav")
    if not re.match(r"^[\w\-]+$", i) or not os.path.isfile(ruta):
        return 404, b"no existe", "text/plain"
    with open(ruta, "rb") as f:
        return 200, f.read(), "audio/wav"


# ---------------- servidor ----------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def enviar(self, codigo, cuerpo, tipo="application/json; charset=utf-8"):
        datos = cuerpo if isinstance(cuerpo, bytes) else (
            cuerpo.encode() if isinstance(cuerpo, str) else json.dumps(cuerpo, ensure_ascii=False).encode())
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/":
                return self.enviar(200, PAGINA, "text/html; charset=utf-8")
            if u.path == "/favicon.ico":
                return self.enviar(200, ICONO, "image/svg+xml")
            if u.path == "/api/estado":
                return self.enviar(200, estado())
            if u.path == "/api/exportar":
                return self.enviar(200, exportar())
            if u.path == "/api/comparar":
                return self.enviar(*comparar(q))
            if u.path == "/api/resumen":
                g = gen_reporte.resumen(PERFIL["equipo"])
                return self.enviar(200, {"texto": reporte.resumen() + ("\n\n" + g if g else "")})
            if u.path == "/api/gen/estado":
                return self.enviar(200, gen_estado())
            if u.path == "/api/gen/archivo":
                return self.enviar(*gen_archivo(q))
            if u.path == "/api/gen/audio":
                return self.enviar(*gen_audio(q))
            if u.path == "/api/ficha":
                return self.enviar(*ficha_api(q))
            if u.path == "/api/respuesta":
                return self.enviar(*respuesta(q))
            if u.path == "/api/limpiar":
                return self.enviar(*limpiar_plan(q))
            if u.path == "/api/candidatos":
                return self.enviar(200, {"candidatos": descubrir.lista_candidatos(maximo=12)})
            if u.path == "/api/verificar":
                repo, arch = q.get("repo", [""])[0], q.get("archivo", ["*.gguf"])[0] or "*.gguf"
                if not RE_REPO.match(repo) or repo == "local":
                    return self.enviar(400, {"error": "repo inválido"})
                return self.enviar(200, descubrir.verificar(repo, arch))
            return self.enviar(404, {"error": "no existe"})
        except Exception as e:
            return self.enviar(500, {"error": str(e)})

    def do_POST(self):
        acciones = {"/api/fichas": actualizar_fichas, "/api/cola/agregar": agregar, "/api/cola/quitar": quitar, "/api/repetir": repetir,
                    "/api/borrar": borrar_modelo, "/api/correr": correr, "/api/detener": detener,
                    "/api/gen/cola/agregar": gen_agregar, "/api/gen/cola/quitar": gen_quitar,
                    "/api/gen/repetir": gen_repetir, "/api/gen/correr": gen_correr, "/api/gen/detener": gen_detener,
                    "/api/limpiar": limpiar_aplicar}
        fn = acciones.get(urllib.parse.urlparse(self.path).path)
        if not fn:
            return self.enviar(404, {"error": "no existe"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(n) or b"{}") if n else {}
            return self.enviar(*fn(d))
        except Exception as e:
            return self.enviar(500, {"error": str(e)})


ICONO = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><text y=".9em" font-size="90">🧪</text></svg>'

PAGINA = r"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lab de modelos</title><link rel="icon" href="/favicon.ico">
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--txt:#e6e8ee;--mut:#8b93a7;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--acc:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);z-index:5}
header h1{font-size:16px;margin:0;font-weight:600}.sp{flex:1}
.pill{padding:3px 10px;border-radius:99px;font-size:12px;font-weight:600}
.pill.on{background:#12361d;color:var(--ok)}.pill.off{background:#262b36;color:var(--mut)}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:14px;padding:14px 18px;max-width:1500px;margin:auto}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:0 0 10px;font-weight:600}
.wide{grid-column:1/-1}
a{color:var(--txt);text-decoration:none;border-bottom:1px dashed #4b5263}a:hover{color:var(--acc);border-color:var(--acc)}
.big{font-size:18px;font-weight:600;word-break:break-all}.mut{color:var(--mut)}.sm{font-size:12px}
.bar{height:8px;background:#0b0d11;border-radius:4px;overflow:hidden;margin:4px 0 8px}.bar>i{display:block;height:100%;background:var(--acc)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
button{background:#21262d;color:var(--txt);border:1px solid #30363d;border-radius:6px;padding:6px 11px;cursor:pointer;font:inherit}
button:hover{border-color:var(--acc)}button.p{background:#1f6feb;border-color:#1f6feb}button.d{color:var(--bad)}
button:disabled{opacity:.5;cursor:default}
input{background:#0b0d11;border:1px solid #30363d;color:var(--txt);border-radius:6px;padding:6px 8px;font:inherit;min-width:0}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{padding:6px 7px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--mut);font-weight:500}td.n{text-align:right;font-variant-numeric:tabular-nums}
.tw{overflow-x:auto}.c{cursor:pointer;text-align:center}.c:hover{background:#21262d}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
pre{background:#0b0d11;border:1px solid var(--line);border-radius:6px;padding:10px;max-height:340px;overflow:auto;font-size:12px;white-space:pre-wrap;word-break:break-word;margin:0}
.kv{display:grid;grid-template-columns:auto 1fr;gap:3px 12px}
.list>div{display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-bottom:1px solid var(--line);align-items:center}
.list>div:last-child{border:0}.tag{font-size:11px;padding:1px 6px;border-radius:4px;background:#262b36;color:var(--mut)}
#modal{position:fixed;inset:0;background:#000a;display:none;align-items:center;justify-content:center;padding:20px;z-index:10}
#modal .card{max-width:900px;width:100%;max-height:85vh;display:flex;flex-direction:column}#modal pre{max-height:none;flex:1}
@media(max-width:640px){header{flex-wrap:wrap;gap:8px}header h1{font-size:15px}.hide-m{display:none}main{padding:10px}}
.t-visión{background:#1d2b4a;color:#79a8ff}.t-audio{background:#3a2342;color:#e18cf0}.t-código{background:#1e3b2c;color:#56d38a}
.t-razonamiento{background:#3d3118;color:#e3b341}.t-agente{background:#123a3a;color:#4fd1c5}.t-médico{background:#4a1d22;color:#ff8a8a}
.t-imagen{background:#3a2342;color:#e18cf0}.t-endispositivo{background:#262b36;color:#8b93a7}
#toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#1f6feb;padding:8px 14px;border-radius:6px;display:none;z-index:20}
th.sel{color:var(--acc)}td.esp{background:rgba(255,200,60,.07)}.tag.ne{text-decoration:line-through;opacity:.7}
.trow{white-space:normal;cursor:pointer;padding:7px 4px;border-bottom:1px solid #262b36}.trow:hover{background:#1d222c}
select{background:#11151c;color:inherit;border:1px solid #2a303c;border-radius:6px;padding:3px 6px}
.tabs{display:flex;gap:4px}.tab{background:none;border:1px solid transparent;color:var(--mut);padding:5px 12px;border-radius:6px;cursor:pointer;font:inherit}
.tab.sel{border-color:var(--line);background:var(--card);color:var(--txt)}
.gal{display:flex;gap:10px;flex-wrap:wrap;margin:6px 0 14px}.th{margin:0;width:170px;cursor:pointer}
.th img{width:170px;height:170px;object-fit:cover;border-radius:6px;border:1px solid var(--line);background:#0b0d11;display:block}
.th figcaption{font-size:12px;color:var(--mut);margin-top:3px}.th .vacia{width:170px;height:170px;border:1px dashed var(--line);border-radius:6px;display:flex;align-items:center;justify-content:center;color:var(--mut);font-size:12px;text-align:center;padding:8px}
audio{height:32px;width:220px}
</style></head><body>
<header><h1 id="titulo">🧪 Lab de modelos</h1><span id="pill" class="pill off">…</span>
<nav class="tabs"><button class="tab sel" id="tabTexto" onclick="tab('texto')">Texto (LLM)</button><button class="tab" id="tabGen" onclick="tab('gen')">Generativos</button></nav>
<span class="sp"></span>
<button onclick="copiarResumen()">📋 Copiar resumen<span class="hide-m"> para Claude</span></button></header>
<main id="mTexto">
 <section class="card"><h2>Ahora</h2><div id="ahora">cargando…</div></section>
 <section class="card"><h2>Hardware</h2><div id="hw"></div></section>
 <section class="card wide"><div class="row"><h2 style="margin:0">Ranking</h2>
  <label class="sm mut">Ordenar por <select id="orden" onchange="ordenar(this.value)"><option value="general">General</option>
  <option value="trabajo">Trabajo</option><option value="instrucciones">Instrucciones</option><option value="contexto">Contexto largo</option>
  <option value="agente">Agente</option><option value="codigo">Código</option><option value="razonamiento">Razonamiento</option><option value="traduccion">Traducción</option>
  <option value="vision">Visión</option></select></label><span class="sp"></span>
  <span class="mut sm">Clic en el nombre = ficha del modelo (para qué lo hicieron y de dónde viene)</span>
  <button onclick="accion('/api/fichas');toast('Actualizando fichas desde Hugging Face…',3000)">↻ Actualizar fichas</button>
  <button onclick="verLimpieza('llm')" title="Borra los archivos de los peores modelos ya probados (los resultados se quedan)">🧹 Liberar espacio</button></div>
  <div class="tw" id="ranking" style="margin-top:10px"></div></section>
 <section class="card"><h2>Cola (pendientes)</h2><div id="cola" class="list"></div>
  <h2 style="margin-top:14px">Agregar modelo</h2>
  <div class="row"><input id="fRepo" placeholder="autor/repo-GGUF" style="flex:2">
  <input id="fArch" placeholder="*Q4_K_M*.gguf" style="flex:2"></div>
  <div class="row" style="margin-top:6px"><input id="fExtra" placeholder="flags extra (opcional)" style="flex:1">
  <button onclick="verificar()">Verificar</button><button class="p" onclick="agregar()">Agregar</button></div>
  <div id="verif" class="sm" style="margin-top:8px"></div></section>
 <section class="card"><h2>Buscar candidatos en Hugging Face</h2>
  <div class="row"><button class="p" id="bBuscar" onclick="buscar()">🔎 Buscar ahora</button>
  <span class="mut sm" id="limites">Recientes, sin repetir lo probado</span></div>
  <div id="cands" class="list" style="margin-top:8px"></div></section>
 <section class="card wide" id="secComp"><div class="row"><h2 style="margin:0">Comparar equipos</h2>
  <span class="mut sm">Mismo modelo en cada máquina: puntaje (o la suite de "Ordenar por") · velocidad de generación · configuración</span>
  <span class="sp"></span><button onclick="cargarComparar()">↻ Actualizar</button></div>
  <div class="tw" id="comp" style="margin-top:10px"><span class="mut">cargando…</span></div></section>
 <section class="card wide"><h2>Log</h2><pre id="log"></pre></section>
</main>
<main id="mGen" style="display:none">
 <section class="card"><h2>Ahora · Generativos</h2><div id="gAhora">cargando…</div></section>
 <section class="card"><h2>Cola (pendientes)</h2><div id="gCola" class="list"></div>
  <h2 style="margin-top:14px">Agregar del catálogo</h2>
  <div class="row"><select id="gSel" style="flex:1" onchange="genNota()"></select><button class="p" onclick="genAgregar()">Agregar</button></div>
  <div id="gNota" class="sm mut" style="margin-top:6px"></div></section>
 <section class="card wide"><div class="row"><h2 style="margin:0">Resultados</h2><span class="sp"></span>
  <button onclick="verLimpieza('gen')" title="Borra los archivos de los peores modelos ya probados (los resultados se quedan)">🧹 Liberar espacio</button></div>
  <div class="tw" id="gRes" style="margin-top:10px"></div></section>
 <section class="card wide"><div class="row"><h2 style="margin:0">Galería</h2><span class="mut sm">Misma semilla y resolución en todos: la diferencia es el modelo. Clic en una imagen para ver qué dijo el juez.</span></div><div id="gGal" style="margin-top:10px"></div></section>
 <section class="card wide"><h2>Voz y sonido</h2><div id="gVoz"></div></section>
 <section class="card wide"><h2>Log</h2><pre id="gLog"></pre></section>
</main>
<div id="modal" onclick="if(event.target===this)this.style.display='none'"><div class="card">
 <div class="row"><h2 id="mTit" style="margin:0">Respuesta</h2><span class="sp"></span><button onclick="modal.style.display='none'">Cerrar</button></div>
 <pre id="mTxt" style="margin-top:10px"></pre></div></div>
<div id="toast"></div>
<script>
const S=["trabajo","instrucciones","contexto","agente","codigo","razonamiento","traduccion","vision"];
const SC={trabajo:"trabajo",instrucciones:"instruc.",contexto:"contexto",agente:"agente",codigo:"código",razonamiento:"razona",traduccion:"traduc.",vision:"visión"};
const SD={trabajo:"Las 7 de siempre: JSON, contar log, script, PHP, clasificar, SQL, herramienta",
 instrucciones:"Seguir formato y reglas al pie de la letra (viñetas, JSON, correo formal, traducción)",
 contexto:"Encontrar datos escondidos en ~7k tokens de texto",agente:"Investigar un servidor simulado en varios pasos y no inventar",
 codigo:"Escribir código desde cero, ejecutado con casos de prueba",razonamiento:"Problemas con respuesta exacta (pensando si es modelo de razonamiento)",
 traduccion:"Español ↔ inglés, francés, japonés, coreano y chino (ida y vuelta). Se mide resultado y velocidad",
 vision:"Leer imágenes: factura, figuras, HUD de juego, gráfica"};
let ORDEN="general";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dur=s=>{s=Math.max(0,s|0);const h=s/3600|0,m=(s%3600)/60|0,x=s%60;return (h?h+"h ":"")+(h||m?m+"m ":"")+x+"s"};
function toast(t,ms=2200){const e=$("toast");e.textContent=t;e.style.display="block";clearTimeout(e._t);e._t=setTimeout(()=>e.style.display="none",ms)}
async function api(url,body){const r=await fetch(url,body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 const j=await r.json().catch(()=>({error:"respuesta inválida"}));if(!r.ok)throw new Error(j.error||r.status);return j}
function barra(u,t){const p=t?Math.min(100,100*u/t):0;const col=p>92?"var(--bad)":p>80?"var(--warn)":"var(--acc)";return `<div class="bar"><i style="width:${p}%;background:${col}"></i></div>`}
let ULT=null;
async function refrescar(){
 let d;try{d=await api("/api/estado")}catch(e){$("ahora").innerHTML=`<span class="bad">Sin conexión con el panel: ${esc(e.message)}</span>`;return}
 ULT=d;const L=d.lab||{};
 const G=!!L.gen_corriendo;$("pill").className="pill "+(L.corriendo||G?"on":"off");$("pill").textContent=L.corriendo?"● Probando":G?"● Generativos":"○ Detenido";
 let h="";
 if(L.corriendo){
  const tar=(L.tarea||"").split(" ");
  h+=`<div class="mut sm">Modelo ${L.idx||"?"} de ${L.total||"?"}</div>${barra((L.idx||1)-1+(L.fase==="pruebas"&&tar[0]?(+tar[0].split("/")[0]-1)/(+tar[0].split("/")[1]||1):0),L.total||1)}
   <div class="big">${esc(L.modelo||"…")}</div>
   <div class="kv" style="margin-top:8px"><span class="mut">Fase</span><span>${esc(L.fase||"")}</span>
   ${L.suites?`<span class="mut">Suites</span><span>${L.suites.split(",").map(x=>`<span class="tag">${esc(SC[x]||x)}</span>`).join(" ")}</span>`:""}
   ${L.fase==="pruebas"&&L.tarea?`<span class="mut">Prueba</span><span>${esc((tar[1]||"").replace(":"," · "))} (${esc(tar[0]||"")})</span>`:""}
   <span class="mut">En este modelo</span><span>${L.inicio_modelo?dur(d.ahora-L.inicio_modelo):"-"}</span>
   <span class="mut">Corrida total</span><span>${L.inicio_corrida?dur(d.ahora-L.inicio_corrida):"-"}</span></div>
   <div class="row" style="margin-top:12px"><button class="d" onclick="accion('/api/detener','¿Detener la corrida y regresar el servicio?')">■ Detener</button></div>`;
 }else{
  h+=`<div class="big">${d.pendientes.length?d.pendientes.length+" pendiente(s) en cola":"Nada pendiente"}</div>
   <div class="kv" style="margin-top:8px"><span class="mut">Probados</span><span>${d.hechos}</span>
   <span class="mut">Próxima corrida</span><span>${d.timer.ciclo?`${esc(d.timer.ciclo.proxima)} · <b>${esc(d.timer.ciclo.siguiente)}</b> <span class="mut sm">· vuelta cada ${d.timer.ciclo.horas} h${d.timer.ciclo.horario?" ("+esc(d.timer.ciclo.horario)+" h)":""}, alterna chat y generativos, si la GPU está libre</span>`:d.timer.activo?esc(d.timer.proxima||"?"):"timer desactivado"}</span></div>
   <div class="row" style="margin-top:12px"><button class="p" onclick="accion('/api/correr')">▶ Correr ahora</button></div>`;
 }
 $("ahora").innerHTML=h;
 const g=d.gpu,r=d.ram,E=d.equipo||{},C=E.config||{};
 $("hw").innerHTML=`${g?`<div class="row"><b>${esc(g.nombre)}</b><span class="sp"></span><span class="${g.temp>80?"bad":g.temp>70?"warn":"mut"}">${g.temp}°C</span><span class="mut">uso ${g.uso}%</span></div>
  <div class="sm mut">VRAM ${g.usada} / ${g.total} MiB</div>${barra(g.usada,g.total)}`:`<div class="bad">GPU sin datos (¿driver?)</div>`}
  <div class="sm mut">RAM ${(r.usada/1024).toFixed(1)} / ${(r.total/1024).toFixed(1)} GB</div>${barra(r.usada,r.total)}
  <div class="sm mut">Disco libre ${d.disco.libre_gb} de ${d.disco.total_gb} GB</div>${barra(d.disco.total_gb-d.disco.libre_gb,d.disco.total_gb)}
  <div class="kv sm" style="margin-top:6px"><span class="mut">CPU</span><span>${esc(E.cpu)} ${d.cpu_temp!=null?`<span class="${d.cpu_temp>90?"bad":d.cpu_temp>80?"warn":"mut"}">${d.cpu_temp}°C</span>`:""}</span>
  <span class="mut">Servicio</span><span class="${d.servicio.activo?"ok":"warn"}">${esc(d.servicio.nombre)} · ${d.servicio.activo?"activo":"detenido"} · ${esc(d.servicio.modelo)}</span>
  <span class="mut">Config</span><span>GPU completa ≤ ${esc(C.GPU_MAX_GB)} GB · ctx ${Math.round(C.CTX/1024)}k · KV ${esc(C.KV)} · FA ${esc(C.FA)}</span>
  <span class="mut">Software</span><span>llama.cpp ${esc(E.llama_cpp)}${E.cuda?" · CUDA "+esc(E.cuda):""} · ${esc(E.so)}</span></div>`;
 $("titulo").textContent="🧪 Lab de modelos · "+E.nombre;document.title="Lab · "+E.nombre;
 $("limites").textContent=`Recientes, densos ≤ ${C.MAX_GB_DENSO} GB y MoE ≤ ${C.MAX_GB_MOE} GB, sin repetir lo probado`;
 if(!(E.otros||[]).length&&!$("secComp").dataset.ok){$("comp").innerHTML='<span class="mut">Agrega los otros paneles en equipo.conf, por ejemplo <code>EQUIPOS="giga=http://192.168.50.158:8090"</code>, y reinicia el panel.</span>'}
 pintarRanking();
 const P=d.pendientes;
 $("cola").innerHTML=P.length?P.map(p=>`<div><span><span class="tag">${p.origen==="carpeta"?"carpeta":"cola"}</span> ${esc(p.repo==="local"?"":p.repo+" · ")}<b>${esc(p.archivo)}</b>${(p.tipos||[]).filter(t=>t!=="chat").map(t=>` <span class="tag t-${esc(t.replace(/ /g,""))}">${esc(t)}</span>`).join("")}${p.extra?` <span class="mut sm">${esc(p.extra)}</span>`:""}</span>
  ${p.actual?'<span class="pill on">probando</span>':`<button class="d" onclick='quitar(${JSON.stringify({repo:p.repo,archivo:p.archivo}).replace(/'/g,"&#39;")})'>Quitar</button>`}</div>`).join(""):`<span class="mut">Vacía. Agrega abajo, busca candidatos o deja un .gguf en ~/models.</span>`;
 const lg=$("log");const abajo=lg.scrollTop+lg.clientHeight>=lg.scrollHeight-20;lg.textContent=d.log.join("\n");if(abajo)lg.scrollTop=lg.scrollHeight;
}
function GMAX(){return +(((ULT||{}).equipo||{}).config||{}).GPU_MAX_GB||3.3}
let COMP=null;
async function cargarComparar(){try{const j=await api("/api/comparar");COMP=j.equipos;$("secComp").dataset.ok=COMP.length>1?"1":"";pintarComparar()}
 catch(e){$("comp").innerHTML=`<span class="bad">${esc(e.message)}</span>`}}
function pintarComparar(){
 if(!COMP||COMP.length<2)return;
 const val=m=>m.fallo_carga?null:ORDEN==="general"?m.prom:((m.suites||{})[ORDEN]);
 const nombres=[...new Set(COMP.flatMap(q=>(q.ranking||[]).map(m=>m.modelo)))];
 const fila=n=>COMP.map(q=>{const ms=(q.ranking||[]).filter(m=>m.modelo===n);
   return ms.length?ms.reduce((a,b)=>(val(b)??-1)>(val(a)??-1)?b:a):null});
 const mejor=n=>Math.max(...fila(n).map(m=>m?(val(m)??-1):-1));
 nombres.sort((a,b)=>mejor(b)-mejor(a));
 $("comp").innerHTML=`<table><tr><th>Modelo</th>${COMP.map(q=>`<th>${esc(q.local?(q.equipo||{}).nombre+" (este)":q.nombre)}
   <div class="sm mut" style="font-weight:400">${esc((q.equipo||{}).resumen||"sin datos")}</div>
   ${q.local?"":`<div class="sm ${q.en_linea?"ok":"warn"}" style="font-weight:400">${q.en_linea?"en línea":"apagado · copia del "+esc(q.generado||"?")}</div>`}</th>`).join("")}</tr>`+
  nombres.map(n=>{const fs=fila(n);const vs=fs.map(m=>m?val(m):null);const top=Math.max(...vs.map(v=>v??-1));
   const vel=fs.map(m=>m&&+m.tg128||0);const vtop=Math.max(...vel);
   return `<tr><td>${esc(n.replace(".gguf",""))}</td>${fs.map((m,i)=>{if(!m)return `<td class="mut">—</td>`;
    if(m.fallo_carga)return `<td class="bad">no cargó <span class="sm mut">${esc(m.config||"")}</span></td>`;
    const v=vs[i];return `<td><b class="${v==null?"mut":colorP(v)}">${v==null?"·":Math.round(v)+"%"}</b>${v!=null&&v===top&&top>0&&vs.filter(x=>x===top).length===1?" 🏆":""}
     · <span class="${vel[i]===vtop&&vtop>0?"ok":""}">${esc(m.tg128)} t/s</span><div class="sm mut">${esc(m.config||m.modo_hw||"")}</div></td>`}).join("")}</tr>`}).join("")+`</table>
  <div class="mut sm" style="margin-top:6px">🏆 = mejor puntaje en esa fila · velocidad en verde = la más rápida. Un equipo apagado muestra la última copia que se guardó.</div>`}
function colorP(p){return p>=80?"ok":p>=60?"warn":"bad"}
function pintarRanking(){
 const d=ULT;if(!d)return;
 const val=m=>m.fallo_carga?-1:ORDEN==="general"?m.prom:((m.suites||{})[ORDEN]??-1);
 const R=[...(d.ranking||[])].sort((a,b)=>val(b)-val(a)||(+b.tg128||0)-(+a.tg128||0));
 $("ranking").innerHTML=R.length?`<table><tr><th>#</th><th>Modelo</th><th>General</th>${S.map(s=>`<th title="${esc(SD[s])}" class="${ORDEN===s?"sel":""}">${SC[s]}</th>`).join("")}<th>Gen t/s</th><th>Prompt t/s</th><th>GB</th><th>Modo</th><th>VRAM</th><th>RAM MiB</th><th>Tiempo</th><th></th></tr>`+
  R.map((m,i)=>{const nm=m.modelo.replace(".gguf","");const serv=m.modelo===d.servicio.modelo;
   const disco=(d.locales||[]).some(g=>g.nombre===m.modelo);
   const cel=S.map(s=>{const v=(m.suites||{})[s];if(v===undefined)return `<td class="c mut" title="No le tocó esta suite">·</td>`;
    const star=(m.especialidad||[]).includes(s);
    const sv=(m.suite_vel||{})[s]||{};
    return `<td class="c ${star?"esp":""}" title="${star?"Su especialidad según la ficha. ":""}${sv.seg?Math.round(sv.seg)+" s · "+(sv.tps??"?")+" t/s. ":""}Clic para ver las pruebas" onclick="verSuite('${esc(m.modelo)}','${s}')"><span class="${colorP(v)}">${star?"★":""}${Math.round(v)}%</span></td>`}).join("");
   const tp=((m.ficha||{}).tipos||[]).map(t=>`<span class="tag t-${esc(t.replace(/ /g,""))}${(m.no_evaluado||[]).includes(t)?" ne":""}" ${(m.no_evaluado||[]).includes(t)?'title="No evaluado: estas pruebas no miden esto"':""}>${esc(t)}</span>`).join(" ");
   return `<tr><td>${i+1}</td><td><a href="#" onclick="verFicha('${esc(m.modelo)}');return false">${esc(nm)}</a> ${serv?'<span class="tag">servicio</span>':""}${disco?"":' <span class="tag" title="El archivo ya no está en disco; Repetir lo vuelve a descargar">☁ borrado</span>'}
    <div style="margin-top:2px">${tp}${m.ficha&&m.ficha.deriva_de?` <span class="mut sm">← ${esc(m.ficha.deriva_de)}</span>`:""}</div></td>
    <td class="n"><b class="${m.fallo_carga?"bad":colorP(m.prom)}">${m.fallo_carga?"no cargó":m.prom.toFixed(0)+"%"}</b></td>${cel}
    <td class="n">${esc(m.tg128)}</td><td class="n">${esc(m.pp512)}</td><td class="n">${esc(m.tamano_gb)}</td><td class="sm">${esc(m.config||m.modo_hw)}</td>
    <td class="n">${esc(m.vram_mib)}</td><td class="n">${esc(m.ram_mib)}</td><td class="n">${m.seg?Math.round(m.seg)+"s":"-"}</td>
    <td><button onclick="repetir('${esc(m.modelo)}',${disco})" title="${disco?"Volver a probar":"Volver a descargar y probar"}">↻</button>
    ${serv||!disco?"":`<button class="d" onclick="borrar('${esc(m.modelo)}')" title="Borrar el archivo .gguf">🗑</button>`}</td></tr>`}).join("")+`</table>
   <div class="mut sm" style="margin-top:6px">General = promedio de las suites que hizo. ★ = lo que su ficha dice que es su especialidad. Tipos tachados = no evaluado (no se puede medir aquí, no cuenta en contra). Clic en un % para ver cada prueba y la respuesta.</div>`
  :`<span class="mut">Todavía no hay resultados.</span>`;
}
function ordenar(v){ORDEN=v;pintarRanking();pintarComparar()}
function verSuite(m,s){const r=(ULT.ranking||[]).find(x=>x.modelo===m);if(!r)return;
 const sv=(r.suite_vel||{})[s]||{};
 $("mTit").textContent=m.replace(".gguf","")+" · "+SC[s]+" "+Math.round(r.suites[s])+"%"+(sv.seg?" · "+Math.round(sv.seg)+" s · "+(sv.tps??"?")+" t/s":"");
 const ts=Object.entries(r.tareas||{}).filter(([t,x])=>x.suite===s);
 $("mTxt").innerHTML=`<div class="mut" style="margin-bottom:8px">${esc(SD[s])}</div>`+ts.map(([t,x])=>{const p=x.p;
  const e=p===null?"—":p>=.995?"✅":p<=.005?"❌":Math.round(p*100)+"%";
  return `<div class="trow" onclick="verResp('${esc(m)}','${esc(r.modo)}','${esc(t)}')"><b style="min-width:3.5em;display:inline-block">${e}</b> <b>${esc(t)}</b> <span class="mut">${esc(x.detalle)} · ${Math.round(x.seg)}s${x.seg&&x.tokens?" · "+Math.round(x.tokens/x.seg)+" t/s":""}</span></div>`}).join("")+
  `<div class="mut sm" style="margin-top:8px">Clic en una prueba para ver lo que contestó el modelo.</div>`;
 $("modal").style.display="flex"}
async function accion(url,conf){if(conf&&!confirm(conf))return;try{await api(url,{});toast("Listo");setTimeout(refrescar,800)}catch(e){toast("Error: "+e.message,5000)}}
async function quitar(it){if(!confirm("¿Quitar "+it.archivo+" de la cola?"))return;try{await api("/api/cola/quitar",it);toast("Quitado");refrescar()}catch(e){toast("Error: "+e.message,5000)}}
async function repetir(m,disco=true){if(!confirm(disco?"¿Volver a probar "+m+" en la próxima corrida?":"El archivo de "+m+" ya no está en disco. ¿Volver a descargarlo y probarlo en la próxima corrida?"))return;try{const j=await api("/api/repetir",{modelo:m});toast(j.descarga?"A la cola: se vuelve a descargar":"Agregado a la cola");refrescar()}catch(e){toast("Error: "+e.message,6000)}}
async function verLimpieza(solo){$("mTit").textContent="Liberar espacio · "+(solo==="llm"?"lab de texto":"generativos");$("mTxt").textContent="calculando…";$("modal").style.display="flex";
 try{const p=await api("/api/limpiar?solo="+solo),s=p[solo];
  const fila=(x,b)=>`<tr><td>${b?"🗑":"🔒"}</td><td>${esc(x.titulo||x.nombre)}</td><td class="n">${x.gb!=null?x.gb.toFixed(2)+" GB":""}</td><td class="sm mut">${esc(x.motivo)}</td></tr>`;
  $("mTxt").innerHTML=`<div>Modelos ya probados en disco: <b>${s.total_gb} GB</b>. Objetivo: liberar el ${p.pct}% = ${s.objetivo_gb} GB. Con este plan se liberan <b class="ok">${s.liberar_gb} GB</b>.</div>
   <div class="mut sm" style="margin:6px 0">Se borran primero los que no cargaron, luego los de menos de 90%, luego los "dominados" (otro saca igual o más y es igual o más rápido). Los resultados se quedan y ↻ Repetir los vuelve a descargar.</div>
   ${s.aviso?`<div class="warn sm" style="margin-bottom:6px">⚠ ${esc(s.aviso)}</div>`:""}
   <table>${s.borrar.map(x=>fila(x,1)).join("")}${s.protegidos.map(x=>fila(x,0)).join("")}</table>
   ${s.borrar.length?`<div class="row" style="margin-top:10px"><button class="d" onclick="aplicarLimpieza('${solo}')">🧹 Borrar estos ${s.borrar.length} (${s.liberar_gb} GB)</button></div>`:'<div class="mut" style="margin-top:8px">Nada que borrar.</div>'}`}
 catch(e){$("mTxt").textContent=e.message}}
async function aplicarLimpieza(solo){if(!confirm("¿Borrar esos archivos? Los resultados se quedan."))return;
 try{const j=await api("/api/limpiar",{solo});toast("Liberados "+j.liberado_gb+" GB ("+j.borrados.length+" modelos)",5000);$("modal").style.display="none";refrescar();if(solo==="gen")refrescarGen()}catch(e){toast("Error: "+e.message,6000)}}
async function borrar(m){if(!confirm("¿Borrar el archivo "+m+" del disco? Sus resultados se quedan."))return;try{const j=await api("/api/borrar",{modelo:m});toast("Borrado, liberados "+j.liberado_gb+" GB");refrescar()}catch(e){toast("Error: "+e.message,5000)}}
async function agregar(repo,arch,extra){repo=repo||$("fRepo").value.trim();arch=arch||$("fArch").value.trim();extra=extra??$("fExtra").value.trim();
 if(!repo||!arch){toast("Falta repo o archivo");return}try{await api("/api/cola/agregar",{repo,archivo:arch,extra});toast("Agregado: "+arch);$("verif").innerHTML="";refrescar()}catch(e){toast("Error: "+e.message,5000)}}
async function verificar(){const repo=$("fRepo").value.trim(),arch=$("fArch").value.trim()||"*.gguf";if(!repo)return toast("Escribe el repo");
 $("verif").innerHTML='<span class="mut">Consultando Hugging Face…</span>';
 try{const v=await api("/api/verificar?repo="+encodeURIComponent(repo)+"&archivo="+encodeURIComponent(arch));
  const lst=(v.coinciden.length?v.coinciden:v.todos);
  $("verif").innerHTML=`${v.moe?'<span class="tag">MoE</span> ':""}${v.coinciden.length?`<span class="ok">${v.coinciden.length} archivo(s) coinciden</span>`:`<span class="warn">Ningún archivo coincide con "${esc(arch)}". Estos hay:</span>`}
   ${v.sugerido?`<div class="mut">Sugerido: ${esc(v.sugerido.archivo)} (${v.sugerido.gb} GB)</div>`:""}
   <div class="list">${lst.map(f=>`<div><span>${esc(f.archivo)} <span class="mut">${f.gb} GB${f.gb>GMAX()?" · GPU+RAM":""}</span></span><button onclick="$('fArch').value='${esc(f.archivo)}'">Usar</button></div>`).join("")}</div>`}
 catch(e){$("verif").innerHTML=`<span class="bad">${esc(e.message)}</span>`}}
async function buscar(){const b=$("bBuscar");b.disabled=true;$("cands").innerHTML='<span class="mut">Buscando en Hugging Face (puede tardar ~30 s)…</span>';
 try{const j=await api("/api/candidatos");const C=j.candidatos;
  $("cands").innerHTML=C.length?C.map(c=>`<div><span><b>${esc(c.repo)}</b><br><span class="mut sm">${esc(c.archivo)} · ${c.gb} GB · ${c.moe?"MoE":"denso"}${c.gb>GMAX()?" · GPU+RAM":""} · ${c.descargas} descargas · ${esc(c.creado)}</span></span>
   <button class="p" onclick='agregar(${JSON.stringify(c.repo)},${JSON.stringify(c.archivo)},"");this.disabled=true;this.textContent="✓"'>Agregar</button></div>`).join(""):'<span class="mut">Nada nuevo que no se haya probado.</span>'}
 catch(e){$("cands").innerHTML=`<span class="bad">${esc(e.message)}</span>`}b.disabled=false}
async function verFicha(m){$("mTit").textContent="Ficha · "+m.replace(".gguf","");$("mTxt").textContent="cargando…";$("modal").style.display="flex";
 try{const f=await api("/api/ficha?modelo="+encodeURIComponent(m));
  const lin=(f.linaje||[]).map((p,i)=>(i?"  ↑ "+p.rel+" de ":"  ")+p.repo).join("\n");
  $("mTxt").textContent=`Modelo:       ${f.modelo}  (${f.autor})
Tipo:         ${(f.tipos||[]).join(", ")}${f.pipeline?"   ["+f.pipeline+"]":""}
${f.deriva_de?`Deriva de:    ${f.deriva_de}  (${f.deriva_rel})\n`:""}Licencia:     ${f.licencia||"?"}
Arquitectura: ${f.arquitectura||"?"}${f.params_b?"   ·   "+f.params_b+" B parámetros":""}${f.contexto?"   ·   contexto "+f.contexto:""}
Publicado:    ${f.creado||"?"}

Linaje:
${lin}

Para qué lo hicieron (model card):
${f.descripcion||"(el model card no trae descripción)"}

${f.url}`}catch(e){$("mTxt").textContent=e.message}}
async function verResp(m,modo,t){$("mTit").textContent=m.replace(".gguf","")+" · "+t;$("mTxt").textContent="cargando…";$("modal").style.display="flex";
 try{const j=await api("/api/respuesta?modelo="+encodeURIComponent(m)+"&modo="+encodeURIComponent(modo)+"&tarea="+t);
  const x=(ULT.ranking.find(r=>r.modelo===m)||{tareas:{}}).tareas[t];$("mTxt").textContent=(x?"Resultado: "+x.detalle+"\n\n":"")+j.texto}catch(e){$("mTxt").textContent=e.message}}
// ---------------- Generativos ----------------
let GEN=null,TAB="texto";
function tab(t){TAB=t;$("mTexto").style.display=t==="texto"?"":"none";$("mGen").style.display=t==="gen"?"":"none";
 $("tabTexto").classList.toggle("sel",t==="texto");$("tabGen").classList.toggle("sel",t==="gen");history.replaceState(null,"","#"+t);if(t==="gen")refrescarGen()}
const TIPO={"imagen":"imagen","video":"video","voz-a-texto":"voz a texto","texto-a-voz":"texto a voz","efectos":"efectos","musica":"música"};
const ESCUCHAR=t=>t==="efectos"||t==="musica";
const TAGC=t=>t==="imagen"||t==="video"?"imagen":"audio";
function velGen(m){return m.tipo==="imagen"||m.tipo==="video"?(m.seg_prom!=null?m.seg_prom+" s/"+m.tipo:"?"):(m.rt_prom?m.rt_prom+"x tiempo real":"?")}
function pctTxt(p){return p==null?"<span class='mut'>pendiente</span>":p>=.995?"✅":p<=.005?"❌":Math.round(p*100)+"%"}
async function refrescarGen(){
 let d;try{d=await api("/api/gen/estado")}catch(e){$("gAhora").innerHTML=`<span class="bad">${esc(e.message)}</span>`;return}
 GEN=d;const E=d.estado||{},H=d.herramientas||{};
 const falta=[!H.sd?"stable-diffusion.cpp":"",!H.whisper?"whisper.cpp":""].filter(Boolean);
 const t=(E.tarea||"").split(" ");
 $("gAhora").innerHTML=(E.corriendo?`<div class="big">${esc(E.modelo||"…")}</div>
   <div class="kv"><span class="mut">Fase</span><span>${esc(E.fase||"")}</span><span class="mut">Prueba</span><span>${esc((t[1]||"").replace(":"," · "))} ${t[0]?"("+esc(t[0])+")":""}</span>
   <span class="mut">Modelo</span><span>${esc(E.idx||0)} de ${esc(E.total||0)}</span></div>
   <div class="row" style="margin-top:12px"><button class="d" onclick="genAccion('/api/gen/detener','¿Detener y regresar el servicio?')">■ Detener</button></div>`
  :`<div class="big">${d.cola.length?d.cola.length+" pendiente(s)":"Nada pendiente"}</div>
   <div class="row" style="margin-top:12px"><button class="p" onclick="genAccion('/api/gen/correr')">▶ Correr generativos</button></div>`)+
  `<div class="kv sm" style="margin-top:12px"><span class="mut">Programas</span><span>${falta.length?`<span class="warn">falta compilar ${esc(falta.join(" y "))}: <code>bash ~/lab/compilar_generativos.sh</code></span>`:'<span class="ok">sd.cpp y whisper.cpp listos</span>'}${H.audio?' · <span class="ok">audio.cpp listo</span>':' · <span class="warn">audio.cpp sin compilar (texto a voz y efectos): <code>bash ~/lab/compilar_generativos.sh audio</code></span>'}</span>
   <span class="mut">Juez</span><span>${d.juez?esc(d.juez):'<span class="warn">sin juez: las imágenes quedan sin calificar</span>'}</span>
   <span class="mut">Imágenes</span><span>${esc(d.res)}×${esc(d.res)}, semilla 42</span></div>
   <div class="mut sm" style="margin-top:8px">Comparte la GPU con el lab de texto: nunca corren los dos a la vez.</div>`;
 $("gCola").innerHTML=d.cola.length?d.cola.map(c=>`<div class="item"><span><span class="tag t-${TAGC(c.tipo)}">${esc(TIPO[c.tipo]||c.tipo)}</span> <b>${esc(c.nombre)}</b>
   <span class="mut sm">· ${esc(c.gb)} GB</span></span><button class="d" onclick="genQuitar('${esc(c.id)}')">Quitar</button></div>`).join("")
  :'<span class="mut">Vacía</span>';
 const enCola=new Set(d.cola.map(c=>c.id)),sel=$("gSel"),prev=sel.value;
 sel.innerHTML=d.catalogo.filter(c=>!enCola.has(c.id)).map(c=>`<option value="${esc(c.id)}">${esc(TIPO[c.tipo])} · ${esc(c.nombre)} (${esc(c.gb)} GB)</option>`).join("");
 if(prev)sel.value=prev;genNota();
 const R=d.resultados||[];
 $("gRes").innerHTML=R.length?`<table><tr><th>Modelo</th><th>Tipo</th><th>Puntaje</th><th>Velocidad</th><th>VRAM pico</th><th>Configuración</th><th></th></tr>`+
  R.map(m=>`<tr><td><b>${esc(m.nombre)}</b> <span class="mut sm">${esc(m.de)}</span></td><td>${esc(TIPO[m.tipo]||m.tipo)}</td>
   <td class="n"><b class="${m.puntaje==null?"mut":colorP(m.puntaje)}">${m.puntaje==null?(ESCUCHAR(m.tipo)?"🎧":"—"):Math.round(m.puntaje)+"%"}</b>${m.pendientes&&!ESCUCHAR(m.tipo)?` <span class="mut sm">(${m.pendientes} sin juez)</span>`:""}</td>
   <td class="n">${velGen(m)}</td>
   <td class="n">${m.vram_max!=null?m.vram_max+" MiB":"NA"}</td><td class="sm">${esc(m.config)}</td>
   <td><button onclick="genRepetir('${esc(m.id)}',${(d.en_disco||{})[m.id]!==false})" title="${(d.en_disco||{})[m.id]===false?"Volver a descargar y probar":"Volver a probar"}">↻</button>${(d.en_disco||{})[m.id]===false?' <span class="tag" title="Sus archivos ya no están en disco; Repetir los vuelve a descargar">☁</span>':""}</td></tr>`).join("")+`</table>
   <div class="mut sm" style="margin-top:6px">Imagen y video: el juez de visión revisa si tiene lo que pidió el prompt (sin ver el prompt); al video además se le exige que se mueva. Voz a texto: 100% menos el porcentaje de palabras equivocadas. Texto a voz: Whisper escucha la voz generada y se cuenta cuántas palabras entendió. Música: cuánto de la letra entiende Whisper; los instrumentales y los efectos se escuchan. El tiempo incluye cargar el modelo.</div>`
  :'<span class="mut">Todavía no hay resultados.</span>';
 const I=R.filter(m=>m.tipo==="imagen"),P=d.prompts||{};
 $("gGal").innerHTML=I.length?I.map(m=>`<div><b>${esc(m.nombre)}</b> <span class="mut sm">${m.puntaje==null?"":Math.round(m.puntaje)+"% · "}${esc(m.config)}</span>
  <div class="gal">${Object.keys(P).map(k=>{const x=m.pruebas[k];if(!x)return "";
   return x.archivo?`<figure class="th" onclick="verImg('${esc(m.id)}','${esc(k)}')"><img loading="lazy" src="/api/gen/archivo?ruta=${encodeURIComponent(x.archivo)}&v=${encodeURIComponent(m.fecha)}"><figcaption>${esc(k)} · ${pctTxt(x.p)} · ${Math.round(x.seg)}s</figcaption></figure>`
   :`<figure class="th" onclick="verImg('${esc(m.id)}','${esc(k)}')"><div class="vacia">❌ ${esc(x.detalle)}</div><figcaption>${esc(k)}</figcaption></figure>`}).join("")}</div></div>`).join("")
  :'<span class="mut">Sin imágenes todavía.</span>';
 const VI=R.filter(m=>m.tipo==="video");
 if(VI.length)$("gGal").innerHTML+=`<h3 style="margin:16px 0 6px">Video</h3>`+VI.map(m=>`<div><b>${esc(m.nombre)}</b> <span class="mut sm">${m.puntaje==null?"":Math.round(m.puntaje)+"% · "}${esc(m.config)}</span>
  <div class="gal">${Object.entries(m.pruebas).map(([k,x])=>x.archivo?`<figure class="th" onclick="verImg('${esc(m.id)}','${esc(k)}')"><img loading="lazy" src="/api/gen/archivo?ruta=${encodeURIComponent(m.id+"/"+k+".gif")}&v=${encodeURIComponent(m.fecha)}" onerror="this.onerror=null;this.src='/api/gen/archivo?ruta=${encodeURIComponent(x.archivo)}'"><figcaption>${esc(k)} · ${pctTxt(x.p)} · ${Math.round(x.seg)}s</figcaption></figure>`
   :`<figure class="th" onclick="verImg('${esc(m.id)}','${esc(k)}')"><div class="vacia">❌ ${esc(x.detalle)}</div><figcaption>${esc(k)}</figcaption></figure>`).join("")}</div></div>`).join("");
 const V=R.filter(m=>m.tipo==="voz-a-texto"),A=d.audios||{};
 $("gVoz").innerHTML=`<div class="mut sm">Audios de prueba (voz sintética con texto exacto conocido):</div>
  <div class="gal">${Object.entries(A).map(([k,a])=>`<div class="sm" style="width:240px"><b>${esc(k)}</b> <span class="mut">(${esc(a.idioma)})</span><br><audio controls preload="none" src="/api/gen/audio?id=${encodeURIComponent(k)}"></audio><div class="mut">«${esc(a.texto)}»</div></div>`).join("")}</div>`+
  (V.length?`<div class="tw"><table><tr><th>Modelo</th>${Object.keys(A).map(k=>`<th>${esc(k)}</th>`).join("")}<th>Velocidad</th></tr>`+
   V.map(m=>`<tr><td><b>${esc(m.nombre)}</b></td>${Object.keys(A).map(k=>{const x=m.pruebas[k];return x?`<td class="c" style="cursor:pointer" title="${esc(x.detalle)}" onclick="verTxt('${esc(m.id)}','${esc(k)}')"><span class="${x.p==null?"mut":colorP(x.p*100)}">${pctTxt(x.p)}</span></td>`:"<td class='mut'>·</td>"}).join("")}
    <td class="n">${m.rt_prom?m.rt_prom+"x":"?"}</td></tr>`).join("")+`</table></div><div class="mut sm" style="margin-top:6px">Clic en una celda para ver la transcripción contra el texto real.</div>`:"")+tablaMusica(R,d.musica||{})+tablaTTS(R)+tablaSFX(R,d.sfx||{});
 $("gLog").textContent=d.log||"";
}
function wavGen(x,ancho){return x&&x.archivo?`<audio controls preload="none"${ancho?` style="width:${ancho}px"`:""} src="/api/gen/archivo?ruta=${encodeURIComponent(x.archivo)}"></audio>`:""}
function tablaTTS(R){const T=R.filter(m=>m.tipo==="texto-a-voz");if(!T.length)return "";
 const ks=[...new Set(T.flatMap(m=>Object.keys(m.pruebas)))];
 return `<h3 style="margin:16px 0 6px">Texto a voz</h3><div class="mut sm">Dicen los mismos textos en español; Whisper los escucha de regreso. El porcentaje es cuánto entendió.</div>
  <div class="tw"><table><tr><th>Modelo</th>${ks.map(k=>`<th>${esc(k)}</th>`).join("")}<th>Velocidad</th></tr>`+
  T.map(m=>`<tr><td><b>${esc(m.nombre)}</b><div class="mut sm">${esc(m.config)}</div></td>${ks.map(k=>{const x=m.pruebas[k];return x?`<td title="${esc(x.detalle)}"><span class="${x.p==null?"mut":colorP(x.p*100)}">${pctTxt(x.p)}</span><br>${wavGen(x,150)}</td>`:"<td class='mut'>·</td>"}).join("")}
   <td class="n">${m.rt_prom?m.rt_prom+"x":"?"}</td></tr>`).join("")+`</table></div>`}
function tablaMusica(R,M){const T=R.filter(m=>m.tipo==="musica");if(!T.length)return "";
 return `<h3 style="margin:16px 0 6px">Música</h3><div class="mut sm">La canción lleva letra en español: el porcentaje es cuánto de la letra entiende Whisper. Los instrumentales se escuchan.</div>`+
  T.map(m=>`<div style="margin-top:8px"><b>${esc(m.nombre)}</b> <span class="mut sm">${esc(m.config)}</span><div class="gal">${Object.entries(m.pruebas).map(([k,x])=>`<div class="sm" style="width:300px"><b>${esc(k)}</b> ${x.p==null?"":`<span class="${colorP(x.p*100)}">${pctTxt(x.p)}</span>`}<br>${x.archivo?wavGen(x,280):`<span class="bad">${esc(x.detalle)}</span>`}<div class="mut">«${esc((M[k]||{}).texto||"")}» · ${Math.round(x.seg)}s</div>${x.archivo?`<div class="mut" title="${esc(x.detalle)}">${esc(x.detalle.slice(0,90))}</div>`:""}</div>`).join("")}</div></div>`).join("")}
function tablaSFX(R,S){const T=R.filter(m=>m.tipo==="efectos");if(!T.length)return "";
 return `<h3 style="margin:16px 0 6px">Efectos de sonido</h3>`+T.map(m=>`<div><b>${esc(m.nombre)}</b> <span class="mut sm">${esc(m.config)}</span><div class="gal">${Object.entries(m.pruebas).map(([k,x])=>`<div class="sm" style="width:240px"><b>${esc(k)}</b><br>${x.archivo?wavGen(x):`<span class="bad">${esc(x.detalle)}</span>`}<div class="mut">«${esc(S[k]||"")}» · ${Math.round(x.seg)}s</div></div>`).join("")}</div></div>`).join("")}
function genNota(){const c=(GEN&&GEN.catalogo||[]).find(x=>x.id===$("gSel").value);$("gNota").textContent=c?`${c.de} · ${c.nota} · VRAM mínima sugerida ${c.vram_min} GB`:""}
async function genAccion(url,conf){if(conf&&!confirm(conf))return;try{await api(url,{});toast("Listo");setTimeout(refrescarGen,800);setTimeout(refrescar,800)}catch(e){toast("Error: "+e.message,6000)}}
async function genAgregar(){const id=$("gSel").value;if(!id)return;try{await api("/api/gen/cola/agregar",{id});refrescarGen()}catch(e){toast("Error: "+e.message,5000)}}
async function genQuitar(id){try{await api("/api/gen/cola/quitar",{id});refrescarGen()}catch(e){toast("Error: "+e.message,5000)}}
async function genRepetir(id,disco=true){if(!confirm(disco?"¿Volver a probar este modelo en la próxima corrida?":"Sus archivos ya no están en disco. ¿Volver a descargarlo y probarlo en la próxima corrida?"))return;try{await api("/api/gen/repetir",{id});toast("En cola");refrescarGen()}catch(e){toast("Error: "+e.message,5000)}}
function verImg(id,k){const m=GEN.resultados.find(x=>x.id===id),x=m.pruebas[k];$("mTit").textContent=m.nombre+" · "+k+" · "+(x.p==null?"pendiente":Math.round(x.p*100)+"%");
 const src=m.tipo==="video"?m.id+"/"+k+".gif":x.archivo;
 $("mTxt").innerHTML=(x.archivo?`<img src="/api/gen/archivo?ruta=${encodeURIComponent(src)}&v=${encodeURIComponent(m.fecha)}" style="max-width:100%;max-height:60vh;display:block;margin:auto;border-radius:6px">`:"")+
  `<div style="white-space:normal;margin-top:10px"><b>Prompt:</b> ${esc((GEN.prompts||{})[k])}<br><b>Resultado:</b> ${esc(x.detalle)}<br><span class="mut">${Math.round(x.seg)} s · VRAM pico ${esc(x.vram)} MiB · ${esc(m.config)}</span></div>`;
 $("modal").style.display="flex"}
async function verTxt(id,k){const m=GEN.resultados.find(x=>x.id===id),x=m.pruebas[k];$("mTit").textContent=m.nombre+" · "+k;$("mTxt").textContent="cargando…";$("modal").style.display="flex";
 try{const r=await fetch("/api/gen/archivo?ruta="+encodeURIComponent(x.archivo));$("mTxt").textContent=(await r.text())+"\n"+x.detalle}catch(e){$("mTxt").textContent=x.detalle}}
async function copiarResumen(){try{const j=await api("/api/resumen");const t=j.texto;
 if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(t)}else{const a=document.createElement("textarea");a.value=t;document.body.appendChild(a);a.select();document.execCommand("copy");a.remove()}
 toast("Resumen copiado. Pégalo en el chat.")}catch(e){$("mTit").textContent="Resumen (cópialo)";$("mTxt").textContent=e.message;$("modal").style.display="flex"}}
if(location.hash==="#gen")tab("gen");
setInterval(()=>{if(TAB==="gen")refrescarGen()},5000);
refrescar().then(cargarComparar);setInterval(refrescar,4000);setInterval(cargarComparar,60000);
</script></body></html>"""


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PUERTO), Handler)
    print(f"Panel en http://0.0.0.0:{PUERTO}")
    srv.serve_forever()
