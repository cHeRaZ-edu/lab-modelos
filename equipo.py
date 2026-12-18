#!/usr/bin/env python3
"""Perfil del equipo: detecta el hardware y arma la configuración del laboratorio para ESTA máquina.

Precedencia:  equipo.conf (lo que tú fijes)  >  automático según el hardware  >  valores por defecto.

Uso:
  python3 equipo.py            -> escribe equipo.json y muestra el perfil
  python3 equipo.py --env      -> variables para bash (lab.sh y servicio.sh hacen eval de esto)
  python3 equipo.py --migrar   -> agrega las columnas equipo/config a resultados.csv y bench.csv viejos
"""
import csv
import json
import math
import os
import re
import shlex
import socket
import subprocess
import sys
import time

LAB = os.environ.get("LAB") or os.path.expanduser("~/lab")
CONF = os.path.join(LAB, "equipo.conf")
SALIDA = os.path.join(LAB, "equipo.json")

DEFECTOS = {
    "EQUIPO": "",                       # vacío = el hostname
    "MODELS": "~/models",
    "BIN": "~/llama.cpp/build/bin",
    "HF": "~/.venvs/hf/bin/hf",
    "PY": "~/.venvs/hf/bin/python",
    "PORT": "8081",
    "CTX": "16384",
    "KV": "q8_0",                       # tipo de caché KV (q8_0, f16, q4_0)
    "FA": "on",                         # flash attention
    "GPU_MAX_GB": "",                   # vacío = automático (84% de la VRAM)
    "MAX_GB_DENSO": "",                 # vacío = automático (1.5 x VRAM)
    "MAX_GB_MOE": "",                   # vacío = automático (85% de la RAM)
    "MIN_LIBRE_GB": "15",
    "BORRAR_SI_MENOR": "0",
    "TIEMPO_MAX": "120m",
    "ESPERA_CARGA": "300",
    "AUTO_DESCUBRIR": "1",
    "LIMPIAR_PCT": "35",                # limpiar.py: qué % del espacio de los modelos ya probados liberar
    "LIMPIAR_UMBRAL": "90",             # debajo de este puntaje un modelo se considera "no candidato"
    "AUTO_LIMPIAR": "0",
    "CICLO_HORAS": "3",                 # lab-ciclo: cada cuántas horas da una vuelta (texto + generativos)
    "CICLO_HORARIO": "",                # p. ej. "22-8" = solo de 10 pm a 8 am; vacío = a cualquier hora
    "CICLO_GPU_OCUPADA": "25",          # % de uso de GPU arriba del cual se salta la vuelta (la estás usando)                # 1 = si falta disco para descargar, limpiar.py corre solo antes de saltar
    "SERVICIO": "llama-server",         # unidad systemd del servicio de inferencia ("" = no hay)
    "SERVICIO_PARAR": "",               # comandos; vacíos = systemctl con SERVICIO
    "SERVICIO_INICIAR": "",
    "SERVICIO_ACTIVO": "",              # comando que sale con 0 si el servicio está arriba
    "SERVICIO_MODELO": "",              # nombre del modelo del servicio (vacío = se lee de la unidad systemd)
    "EQUIPOS": "",                      # otros paneles para comparar: "giga=http://192.168.50.158:8090 dell=..."
    # --- Generativos (imagen y voz) ---
    "GEN_MODELS": "~/models-gen",       # modelos de imagen/voz (aparte de ~/models para que el lab de texto no los tome)
    "SD_BIN": "~/sd.cpp/build/bin",     # stable-diffusion.cpp
    "WHISPER_BIN": "~/whisper.cpp/build/bin",
    "AUDIOCPP_BIN": "~/audio.cpp/build/linux-cuda-release/bin",   # audio.cpp (texto a voz, efectos, más ASR)
    "GEN_RES": "512",                   # resolución de las imágenes de prueba (igual en todas las máquinas para comparar)
    "GEN_JUEZ_MODELO": "",              # modelo de visión que califica las imágenes (vacío = Qwen3.5-4B si está)
    "GEN_JUEZ_MMPROJ": "",
}
NUMERICOS = {"PORT", "CTX", "MIN_LIBRE_GB", "BORRAR_SI_MENOR", "ESPERA_CARGA", "AUTO_DESCUBRIR", "LIMPIAR_PCT",
             "LIMPIAR_UMBRAL", "AUTO_LIMPIAR", "CICLO_HORAS", "CICLO_GPU_OCUPADA"}


def sh(*cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception:
        return 1, ""


def leer(ruta):
    try:
        with open(ruta) as f:
            return f.read()
    except OSError:
        return ""


def leer_conf():
    """KEY=valor (con comillas opcionales), # comentarios. Se ignoran claves desconocidas."""
    conf = {}
    for linea in leer(CONF).splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        k, _, v = linea.partition("=")
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        try:
            partes = shlex.split(v, comments=True)
            v = " ".join(partes) if partes else ""
        except ValueError:
            v = v.strip().strip("'\"")
        if k in DEFECTOS:
            conf[k] = v
    return conf


# ---------------- detección ----------------

def gpus():
    """Lista de GPUs NVIDIA. Reintenta (nvidia-smi a veces tarda o falla un momento) y, si sigue sin
    contestar pero el driver está cargado, usa lo último que se detectó en equipo.json: nunca debe
    quedar "sin GPU" por un tropiezo, porque eso mandaría toda la corrida a CPU."""
    for intento in range(3):
        lista = _gpus()
        if lista:
            return lista
        time.sleep(3)
    if os.path.exists("/dev/nvidia0"):
        previo = leer_guardado() or {}
        if previo.get("hardware", {}).get("gpus"):
            print("aviso: nvidia-smi no contestó; uso la GPU detectada antes", file=sys.stderr)
            return previo["hardware"]["gpus"]
    return []


def _gpus():
    c, out = sh("nvidia-smi", "--query-gpu=name,memory.total,driver_version,compute_cap",
                "--format=csv,noheader,nounits", timeout=30)
    if c != 0 or not out:
        c, out = sh("nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits")
    lista = []
    if c == 0:
        for l in out.splitlines():
            p = [x.strip() for x in l.split(",")]
            try:
                lista.append({"nombre": p[0], "vram_mib": int(float(p[1])), "driver": p[2],
                              "compute": p[3] if len(p) > 3 else ""})
            except (ValueError, IndexError):
                pass
    return lista


def cpu():
    info = leer("/proc/cpuinfo")
    modelo = re.search(r"model name\s*:\s*(.+)", info)
    nucleos = re.search(r"cpu cores\s*:\s*(\d+)", info)
    return {"nombre": re.sub(r"\s+", " ", modelo.group(1)).strip() if modelo else "?",
            "nucleos": int(nucleos.group(1)) if nucleos else None, "hilos": os.cpu_count()}


def ram_mib():
    m = re.search(r"MemTotal:\s*(\d+)", leer("/proc/meminfo"))
    return int(m.group(1)) // 1024 if m else 0


def sistema():
    m = re.search(r'PRETTY_NAME="?([^"\n]+)', leer("/etc/os-release"))
    return {"so": m.group(1) if m else "?", "kernel": os.uname().release}


def llama_version(bin_dir):
    exe = os.path.join(os.path.expanduser(bin_dir), "llama-server")
    if not os.path.exists(exe):
        return "no encontrado"
    _, out = sh(exe, "--version", timeout=15)
    m = re.search(r"version:\s*(\d+)\s*\(([0-9a-f]+)\)", out)
    return f"b{m.group(1)} ({m.group(2)})" if m else (out.splitlines()[0][:60] if out else "?")


def cuda_version():
    for nvcc in ("/usr/local/cuda/bin/nvcc", "nvcc"):
        c, out = sh(nvcc, "--version")
        m = re.search(r"release ([\d.]+)", out)
        if c == 0 and m:
            return m.group(1)
    return ""


def temp_cpu():
    """°C del paquete del CPU (coretemp / k10temp / zona x86_pkg_temp)."""
    base = "/sys/class/hwmon"
    try:
        for h in os.listdir(base):
            nombre = leer(os.path.join(base, h, "name")).strip()
            if nombre in ("coretemp", "k10temp", "zenpower"):
                t = leer(os.path.join(base, h, "temp1_input")).strip()
                if t:
                    return round(int(t) / 1000)
    except OSError:
        pass
    try:
        for z in os.listdir("/sys/class/thermal"):
            if leer(f"/sys/class/thermal/{z}/type").strip() in ("x86_pkg_temp", "cpu-thermal"):
                return round(int(leer(f"/sys/class/thermal/{z}/temp").strip()) / 1000)
    except (OSError, ValueError):
        pass
    return None


# ---------------- configuración ----------------

def piso(x, dec=1):
    f = 10 ** dec
    return math.floor(x * f) / f


def cargar(detectar_version=True):
    """Perfil completo: {'equipo', 'hardware', 'config', 'origen'}."""
    conf = leer_conf()
    g = gpus()
    vram_gib = (g[0]["vram_mib"] / 1024) if g else 0.0
    ram_gib = ram_mib() / 1024
    auto = {
        "EQUIPO": socket.gethostname(),
        "GPU_MAX_GB": str(piso(vram_gib * 0.84)) if g else "0",
        "MAX_GB_DENSO": str(round(max(vram_gib * 1.5, 3.0))) if g else str(round(ram_gib * 0.3)),
        "MAX_GB_MOE": str(math.floor(ram_gib * 0.85)),
    }
    cfg, origen = {}, {}
    for k, v in DEFECTOS.items():
        if conf.get(k, "") != "":
            cfg[k], origen[k] = conf[k], "equipo.conf"
        elif auto.get(k, "") != "":
            cfg[k], origen[k] = auto[k], "auto"
        else:
            cfg[k], origen[k] = v, "defecto"
    for k in ("MODELS", "BIN", "HF", "PY", "GEN_MODELS", "SD_BIN", "WHISPER_BIN", "AUDIOCPP_BIN", "GEN_JUEZ_MODELO", "GEN_JUEZ_MMPROJ"):
        cfg[k] = os.path.expanduser(cfg[k])
    s = cfg["SERVICIO"]
    if not cfg["SERVICIO_PARAR"] and s:
        cfg["SERVICIO_PARAR"] = f"sudo -n systemctl stop {s}"
    if not cfg["SERVICIO_INICIAR"] and s:
        cfg["SERVICIO_INICIAR"] = f"sudo -n systemctl start {s}"
    if not cfg["SERVICIO_ACTIVO"] and s:
        cfg["SERVICIO_ACTIVO"] = f"systemctl is-active --quiet {s}"
    hw = {"cpu": cpu(), "ram_gb": round(ram_gib, 1), "gpus": g, **sistema(),
          "cuda": cuda_version() if detectar_version else "",
          "llama_cpp": llama_version(cfg["BIN"]) if detectar_version else ""}
    return {"equipo": cfg["EQUIPO"], "hardware": hw, "config": cfg, "origen": origen,
            "detectado": time.strftime("%F %R")}


def resumen_hw(p):
    hw = p["hardware"]
    g = hw["gpus"][0] if hw["gpus"] else None
    gtxt = f"{g['nombre'].replace('NVIDIA GeForce ', '')} {g['vram_mib'] / 1024:.0f}GB" if g else "sin GPU"
    return f"{p['equipo']}: {gtxt} + {hw['ram_gb']:.0f}GB RAM, {hw['cpu']['nombre']}"


def guardar(p):
    os.makedirs(LAB, exist_ok=True)
    tmp = SALIDA + ".tmp"
    with open(tmp, "w") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SALIDA)


def leer_guardado():
    try:
        return json.loads(leer(SALIDA))
    except ValueError:
        return None


# ---------------- migración de CSV viejos ----------------

def migrar(equipo):
    """Agrega columnas equipo y config al final (sin perder nada). config viejo = el modo de bench."""
    bench = os.path.join(LAB, "bench.csv")
    res = os.path.join(LAB, "resultados.csv")
    modo_de = {}
    for ruta, extra in ((bench, ["equipo", "config"]), (res, ["equipo", "config"])):
        if not os.path.exists(ruta):
            continue
        with open(ruta, newline="") as f:
            filas = list(csv.reader(f))
        if not filas or "equipo" in filas[0]:
            if filas and ruta == bench:
                h = filas[0]
                for r in filas[1:]:
                    d = dict(zip(h, r))
                    modo_de[d.get("modelo")] = d.get("config") or d.get("modo", "")
            continue
        h = filas[0]
        nuevas = [h + extra]
        for r in filas[1:]:
            d = dict(zip(h, r))
            cfg = d.get("modo", "") if ruta == bench else modo_de.get(d.get("modelo"), "")
            if ruta == bench:
                modo_de[d.get("modelo")] = cfg
            nuevas.append(r + [equipo, cfg])
        tmp = ruta + ".tmp"
        with open(tmp, "w", newline="") as f:
            csv.writer(f).writerows(nuevas)
        os.replace(tmp, ruta)
        print(f"migrado {os.path.basename(ruta)}: +equipo,config ({len(nuevas) - 1} filas)")


def main():
    args = sys.argv[1:]
    if "--env" in args:
        p = cargar(detectar_version=False)
        for k, v in p["config"].items():
            print(f"{k}={shlex.quote(str(v))}")
        return
    p = cargar()
    if "--migrar" in args:
        migrar(p["equipo"])
        return
    guardar(p)
    if "--json" in args:
        print(json.dumps(p, ensure_ascii=False, indent=1))
        return
    hw = p["hardware"]
    print(resumen_hw(p))
    print(f"  {hw['so']} · kernel {hw['kernel']} · CUDA {hw['cuda'] or '-'} · llama.cpp {hw['llama_cpp']}")
    for g in hw["gpus"]:
        print(f"  GPU {g['nombre']} {g['vram_mib']} MiB · driver {g['driver']} · compute {g['compute'] or '?'}")
    print("  config:")
    for k in ("GPU_MAX_GB", "MAX_GB_DENSO", "MAX_GB_MOE", "CTX", "KV", "FA", "SERVICIO_PARAR", "SERVICIO_INICIAR"):
        print(f"    {k:16s} {p['config'][k]!s:40s} ({p['origen'][k]})")


if __name__ == "__main__":
    main()
