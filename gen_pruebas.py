#!/usr/bin/env python3
"""Pruebas de modelos GENERATIVOS (imagen y voz a texto). Las corre generativos.sh.

  --modelo ID     genera con esa receta de gen_modelos.py y anota tiempos/VRAM en gen_resultados.csv
                  · imagen: 4 prompts con contenido verificable, misma semilla, misma resolución
                  · voz-a-texto: transcribe audios/*.wav y compara palabra por palabra (WER)
  --juzgar URL    califica las imágenes pendientes preguntándole a un modelo de visión (API OpenAI)

Variables: LAB, GEN_MODELS, SD_BIN, WHISPER_BIN, GEN_RES, EQUIPO, ESTADO_GEN, GEN_TIEMPO_IMG
"""
import base64
import csv
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
LAB = os.environ.get("LAB") or os.path.expanduser("~/lab")
GEN_MODELS = os.path.expanduser(os.environ.get("GEN_MODELS", "~/models-gen"))
SD_BIN = os.path.expanduser(os.environ.get("SD_BIN", "~/sd.cpp/build/bin"))
WHISPER_BIN = os.path.expanduser(os.environ.get("WHISPER_BIN", "~/whisper.cpp/build/bin"))
RES = int(os.environ.get("GEN_RES", "512"))
EQUIPO = os.environ.get("EQUIPO") or socket.gethostname()
CSV = os.path.join(LAB, "gen_resultados.csv")
SALIDAS = os.path.join(LAB, "gen_salidas")
ESTADO = os.environ.get("ESTADO_GEN")
TIEMPO_IMG = int(os.environ.get("GEN_TIEMPO_IMG", "1500"))
HILOS = str(max(1, (os.cpu_count() or 4) - 1))
ENCABEZADO = ["fecha", "equipo", "modelo", "tipo", "config", "prueba", "puntaje", "segundos", "vram_mib",
              "detalle", "archivo"]

sys.path.insert(0, AQUI)
from gen_modelos import CATALOGO  # noqa: E402

# ---------------------------------------------------------------- imagen
# Cada prompt pide algo que se puede verificar. El juez no conoce el prompt: solo ve la imagen y contesta
# preguntas neutras; la calificación compara sus respuestas con lo que se pidió.
PROMPTS = {
    "manzanas": {
        "prompt": "a photo of exactly three red apples on a blue plate, plain white background, studio lighting",
        "pregunta": "Mira la imagen y responde SOLO un JSON con: 'fruta' (qué fruta hay, o 'ninguna'), "
                    "'cantidad' (cuántas piezas de esa fruta hay, número entero), 'color_fruta' y "
                    "'color_recipiente' (color del plato o recipiente, o 'ninguno').",
        "revisar": lambda d: [_hay(d, "fruta", r"manzana|apple"), _num(d, "cantidad") == 3,
                              _hay(d, "color_fruta", r"roj|red"), _hay(d, "color_recipiente", r"azul|blue")],
        "nombres": ["manzanas", "son 3", "rojas", "plato azul"],
    },
    "letrero": {
        "prompt": 'a wooden sign in a forest with the text "LAB 2026" painted on it in large white letters',
        "pregunta": "Lee el texto escrito en la imagen. Responde SOLO un JSON con 'texto' (exactamente como se "
                    "ve, o '' si no hay texto) y 'material' (de qué está hecho el letrero o la superficie).",
        "revisar": lambda d: [_texto(d) == "LAB2026", _texto(d) == "LAB2026", "LAB" in _texto(d),
                              _hay(d, "material", r"madera|wood|tabl")],
        "nombres": ["dice LAB 2026", "(vale doble)", "al menos 'LAB'", "de madera"],
    },
    "gato": {
        "prompt": "digital illustration of a black cat sitting next to an open yellow umbrella",
        "pregunta": "Responde SOLO un JSON con: 'animal' (qué animal hay, o 'ninguno'), 'color_animal', "
                    "'objeto' (qué objeto está junto al animal, o 'ninguno') y 'color_objeto'.",
        "revisar": lambda d: [_hay(d, "animal", r"gat|cat|felin"), _hay(d, "color_animal", r"negr|black"),
                              _hay(d, "objeto", r"paraguas|sombrilla|umbrella|parasol"),
                              _hay(d, "color_objeto", r"amarill|yellow")],
        "nombres": ["gato", "negro", "paraguas", "amarillo"],
    },
    "posicion": {
        "prompt": "a street photo: a red car on the left side of the image and a green bicycle on the right side",
        "pregunta": "Responde SOLO un JSON con: 'izquierda' (el objeto principal del lado izquierdo de la imagen), "
                    "'color_izquierda', 'derecha' (el objeto principal del lado derecho) y 'color_derecha'.",
        "revisar": lambda d: [_hay(d, "izquierda", r"coche|carro|auto|car\b|veh[ií]culo"),
                              _hay(d, "color_izquierda", r"roj|red"),
                              _hay(d, "derecha", r"bici|bicycle|bike"), _hay(d, "color_derecha", r"verde|green")],
        "nombres": ["coche a la izquierda", "rojo", "bici a la derecha", "verde"],
    },
}


def _norm(x):
    x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode()
    return x.lower()


def _hay(d, clave, rx):
    return bool(re.search(rx, _norm(d.get(clave, "")), re.I))


def _num(d, clave):
    try:
        return int(re.sub(r"[^\d]", "", str(d.get(clave, ""))) or -1)
    except ValueError:
        return -1


def _texto(d):
    return re.sub(r"[^A-Z0-9]", "", str(d.get("texto", "")).upper())


# ---------------------------------------------------------------- utilidades

def estado(txt):
    if ESTADO:
        with open(ESTADO, "w") as f:
            f.write(txt)


class VramPico:
    """Mide la VRAM máxima usada mientras corre algo (nvidia-smi cada medio segundo)."""
    def __init__(self):
        self.pico, self._seguir = None, True
        self._h = threading.Thread(target=self._medir, daemon=True)

    def _medir(self):
        while self._seguir:
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=5).stdout
                v = int(out.split()[0])
                self.pico = v if self.pico is None else max(self.pico, v)
            except Exception:
                pass
            time.sleep(0.5)

    def __enter__(self):
        self._h.start()
        return self

    def __exit__(self, *a):
        self._seguir = False
        self._h.join(timeout=2)


def binario(carpeta, *nombres):
    for n in nombres:
        p = os.path.join(carpeta, n)
        if os.path.exists(p):
            return p
    return None


def ruta_local(repo, archivo):
    return os.path.join(GEN_MODELS, repo.replace("/", "__"), archivo)


def abrir_csv():
    nuevo = not os.path.exists(CSV)
    f = open(CSV, "a", newline="")
    w = csv.writer(f)
    if nuevo:
        w.writerow(ENCABEZADO)
    return f, w


def anotar(w, modelo, tipo, config, prueba, puntaje, seg, vram, detalle, archivo=""):
    w.writerow([time.strftime("%F %R"), EQUIPO, modelo, tipo, config, prueba,
                "" if puntaje is None else round(puntaje, 3), round(seg, 1), vram if vram is not None else "NA",
                detalle, archivo])


# ---------------------------------------------------------------- generar imágenes

def imagen_plana(ruta):
    """True si la imagen salió de un solo color (típico de un fallo: negra, gris o NaN).
    Sin PIL (python3-pil) no se puede revisar: se deja pasar y que el juez decida."""
    try:
        from PIL import Image, ImageStat
    except ImportError:
        return False
    try:
        with Image.open(ruta) as im:
            return max(ImageStat.Stat(im.convert("L")).stddev) < 4
    except Exception:
        return True          # el archivo no se puede abrir: sí es una falla


def revisar_planas():
    """Vuelve a revisar las imágenes marcadas como 'plana'. Si en realidad no lo son (p. ej. se marcaron
    porque faltaba PIL), quedan pendientes de juez sin tener que generarlas otra vez."""
    if not os.path.exists(CSV):
        return 0
    with open(CSV, newline="") as f:
        filas = list(csv.DictReader(f))
    n = 0
    for x in filas:
        if x["tipo"] == "imagen" and x["detalle"].startswith("imagen plana") and x["archivo"]:
            ruta = os.path.join(SALIDAS, x["archivo"])
            if os.path.exists(ruta) and not imagen_plana(ruta):
                x["puntaje"], x["detalle"] = "", "pendiente de juez"
                n += 1
    if n:
        with open(CSV + ".tmp", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=ENCABEZADO)
            w.writeheader()
            w.writerows(filas)
        os.replace(CSV + ".tmp", CSV)
    print(f"revisión de imágenes 'planas': {n} recuperada(s) para el juez")
    return 0


ESENCIALES = {"--diffusion-model", "--vae", "--llm"}          # archivos: nunca se quitan
CON_VALOR = {"--cfg-scale", "--steps", "--type", "--sampling-method", "--sampler", "--flash-attn"} | ESENCIALES
ALIAS = {"--diffusion-fa": [["--flash-attn", "on"]], "--sampling-method": [["--sampler"]], "--llm": [["--text-encoder"]]}


def adaptar_args(args, ayuda):
    """stable-diffusion.cpp renombra parámetros entre versiones (p. ej. --diffusion-fa -> --flash-attn on).
    Se revisa contra `sd-cli -h` y se usa el nombre que entienda esta versión. Regresa (args, avisos)."""
    if not ayuda or not re.search(r"--steps|--prompt|--cfg-scale", ayuda):
        return args, []          # la ayuda no se pudo leer: se usan los parámetros tal cual
    def existe(f):
        return re.search(r"(^|[\s,])" + re.escape(f) + r"([\s,=]|$)", ayuda, re.M) is not None
    salida, avisos, i = [], [], 0
    while i < len(args):
        f = args[i]
        if not f.startswith("--"):
            salida.append(f); i += 1; continue
        valor = [args[i + 1]] if f in CON_VALOR and i + 1 < len(args) else []
        i += 1 + len(valor)
        if existe(f):
            salida += [f] + valor
            continue
        alterno = next((a for a in ALIAS.get(f, []) if existe(a[0])), None)
        if alterno:
            salida += alterno + (valor if len(alterno) == 1 else [])
            avisos.append(f"{f}→{' '.join(alterno)}")
        elif f in ESENCIALES:
            salida += [f] + valor          # si esta versión no lo entiende, que sd-cli diga el error
        else:
            avisos.append(f"sin {f}")
    return salida, avisos


def correr_imagen(mid, r):
    sd = binario(SD_BIN, "sd-cli", "sd")
    if not sd:
        print(f"no encuentro sd-cli en {SD_BIN} (corre compilar_generativos.sh)")
        return 2
    try:
        h = subprocess.run([sd, "-h"], capture_output=True, text=True, timeout=60)
        ayuda = h.stdout + h.stderr
    except Exception:
        ayuda = ""
    args = []
    for repo, archivo, rol in r["archivos"]:
        p = ruta_local(repo, archivo)
        if not os.path.exists(p):
            print(f"falta {p}")
            return 2
        args += {"diffusion": ["--diffusion-model"], "llm": ["--llm"], "vae": ["--vae"], "modelo": ["-m"]}[rol] + [p]
    args, av1 = adaptar_args(args, ayuda)
    a, av2 = adaptar_args(list(r["args"]), ayuda)
    if av1 + av2:
        print("  parámetros adaptados a esta versión de sd-cli:", ", ".join(av1 + av2))
    pasos = a[a.index("--steps") + 1] if "--steps" in a else "?"
    cfg = a[a.index("--cfg-scale") + 1] if "--cfg-scale" in a else "?"
    config = f"{RES}x{RES} {pasos} pasos cfg{cfg}" + (" offload" if "--offload-to-cpu" in a else "") + \
             (" fa" if ("--diffusion-fa" in a or "--flash-attn" in a) else "") + (f" {a[a.index('--type') + 1]}" if "--type" in a else "")
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    f, w = abrir_csv()
    try:
        for i, (pid, p) in enumerate(PROMPTS.items(), 1):
            estado(f"{i}/{len(PROMPTS)} imagen:{pid}")
            salida = os.path.join(carpeta, f"{pid}.png")
            if os.path.exists(salida):
                os.remove(salida)
            log = os.path.join(carpeta, f"{pid}.log")
            cmd = [sd] + args + ["-p", p["prompt"], "-W", str(RES), "-H", str(RES), "-s", "42",
                                 "-o", salida, "-t", HILOS] + a
            t0 = time.time()
            with VramPico() as vram, open(log, "w") as lf:
                try:
                    rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=TIEMPO_IMG).returncode
                except subprocess.TimeoutExpired:
                    rc = "tiempo"
            seg = time.time() - t0
            texto_log = open(log, errors="ignore").read()
            muestreo = re.findall(r"sampling completed, taking ([\d.]+)\s*s", texto_log)
            extra = f" · muestreo {float(muestreo[-1]):.0f}s" if muestreo else ""
            rel = os.path.relpath(salida, SALIDAS)
            if rc != 0 or not os.path.exists(salida):
                err = next((l.strip() for l in reversed(texto_log.splitlines())
                            if re.search(r"error|fail|out of memory", l, re.I)), f"código {rc}")
                anotar(w, mid, "imagen", config, pid, 0.0, seg, vram.pico, f"no generó: {err[:90]}")
            elif imagen_plana(salida):
                anotar(w, mid, "imagen", config, pid, 0.0, seg, vram.pico, "imagen plana (un solo color): falló", rel)
            else:
                anotar(w, mid, "imagen", config, pid, None, seg, vram.pico, "pendiente de juez" + extra, rel)
            f.flush()
            print(f"  {pid:10s} {seg:7.1f}s  VRAM {vram.pico}  {'ok' if os.path.exists(salida) else 'FALLÓ'}")
    finally:
        f.close()
    return 0


# ---------------------------------------------------------------- voz a texto

def palabras(t):
    return re.findall(r"[a-z0-9ñ]+", _norm(t).replace("n~", "n"))


def wer(ref, hip):
    """Tasa de error de palabras (sustituciones + borrados + inserciones) / palabras de la referencia."""
    r, h = palabras(ref), palabras(hip)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def duracion_wav(ruta):
    import wave
    with wave.open(ruta) as w:
        return w.getnframes() / w.getframerate()


def correr_stt(mid, r):
    wh = binario(WHISPER_BIN, "whisper-cli", "main")
    if not wh:
        print(f"no encuentro whisper-cli en {WHISPER_BIN} (corre compilar_generativos.sh)")
        return 2
    repo, archivo, _ = r["archivos"][0]
    modelo = ruta_local(repo, archivo)
    if not os.path.exists(modelo):
        print(f"falta {modelo}")
        return 2
    textos = json.load(open(os.path.join(AQUI, "audios", "textos.json")))
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    f, w = abrir_csv()
    try:
        for i, (aid, a) in enumerate(textos.items(), 1):
            estado(f"{i}/{len(textos)} voz:{aid}")
            wav = os.path.join(AQUI, "audios", f"{aid}.wav")
            t0 = time.time()
            with VramPico() as vram:
                try:
                    p = subprocess.run([wh, "-m", modelo, "-f", wav, "-l", a["idioma"], "-nt", "-np", "-t", HILOS],
                                       capture_output=True, text=True, timeout=600)
                    hip = p.stdout.strip()
                except subprocess.TimeoutExpired:
                    hip = ""
            seg = time.time() - t0
            with open(os.path.join(carpeta, f"{aid}.txt"), "w") as tf:
                tf.write(f"REFERENCIA: {a['texto']}\nTRANSCRIPCIÓN: {hip}\n")
            e = wer(a["texto"], hip)
            rt = duracion_wav(wav) / seg if seg else 0
            anotar(w, mid, "voz-a-texto", f"whisper.cpp {HILOS} hilos", aid, max(0.0, 1 - e), seg, vram.pico,
                   f"WER {e * 100:.0f}% · {rt:.1f}x tiempo real · «{hip[:60]}»", os.path.relpath(
                       os.path.join(carpeta, f"{aid}.txt"), SALIDAS))
            f.flush()
            print(f"  {aid:12s} WER {e * 100:5.1f}%  {seg:5.1f}s  «{hip[:50]}»")
    finally:
        f.close()
    return 0


# ---------------------------------------------------------------- juez de imágenes

def sacar_json(t):
    t = re.sub(r"<think>.*?</think>", "", t or "", flags=re.S)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def preguntar_imagen(url, ruta, pregunta):
    with open(ruta, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    body = {"messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        {"type": "text", "text": pregunta}]}],
        "temperature": 0, "max_tokens": 400,
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"}}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["choices"][0]["message"].get("content") or ""


def juzgar(url, juez):
    if not os.path.exists(CSV):
        return 0
    with open(CSV, newline="") as f:
        filas = list(csv.DictReader(f))
    pendientes = [x for x in filas if x["tipo"] == "imagen" and x["puntaje"] == "" and x["archivo"]]
    print(f"juez: {juez} · {len(pendientes)} imágenes")
    for i, x in enumerate(pendientes, 1):
        estado(f"{i}/{len(pendientes)} juez:{x['modelo']}:{x['prueba']}")
        p = PROMPTS.get(x["prueba"])
        ruta = os.path.join(SALIDAS, x["archivo"])
        if not p or not os.path.exists(ruta):
            continue
        try:
            d = sacar_json(preguntar_imagen(url, ruta, p["pregunta"]))
        except Exception as e:
            x["detalle"] = f"el juez falló: {str(e)[:60]}"
            continue
        if not isinstance(d, dict):
            x["puntaje"], x["detalle"] = "", "el juez no devolvió JSON"
            continue
        checks = p["revisar"](d)
        falla = [n for n, ok in zip(p["nombres"], checks) if not ok and not n.startswith("(")]
        x["puntaje"] = round(sum(checks) / len(checks), 3)
        base = re.sub(r"pendiente de juez", "", x["detalle"]).strip(" ·")
        x["detalle"] = (f"{sum(checks)}/{len(checks)}" + (f" · falta: {', '.join(falla)}" if falla else "")
                        + f" · juez vio {json.dumps(d, ensure_ascii=False)[:90]}" + (f" · {base}" if base else ""))
        print(f"  {x['modelo']:22s} {x['prueba']:10s} {x['puntaje']}")
    with open(CSV + ".tmp", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ENCABEZADO)
        w.writeheader()
        w.writerows(filas)
    os.replace(CSV + ".tmp", CSV)
    return 0


def main():
    a = sys.argv[1:]
    if a[:1] == ["--modelo"] and len(a) > 1:
        r = CATALOGO.get(a[1])
        if not r:
            print("no existe en el catálogo:", a[1])
            return 2
        print(f"== {a[1]} ({r['tipo']}) en {EQUIPO} ==")
        return correr_imagen(a[1], r) if r["tipo"] == "imagen" else correr_stt(a[1], r)
    if a[:1] == ["--revisar-planas"]:
        return revisar_planas()
    if a[:1] == ["--juzgar"] and len(a) > 1:
        return juzgar(a[1], a[2] if len(a) > 2 else "?")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
