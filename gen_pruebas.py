#!/usr/bin/env python3
"""Pruebas de modelos GENERATIVOS. Las corre generativos.sh.

  --modelo ID     genera con esa receta de gen_modelos.py y anota tiempos/VRAM en gen_resultados.csv
                  · imagen: 9 prompts con contenido verificable, misma semilla, misma resolución
                  · video: un prompt; el juez revisa el cuadro de en medio y se mide si hay movimiento
                  · voz-a-texto: transcribe audios/*.wav y compara palabra por palabra (WER)
                  · texto-a-voz: dice textos en español y Whisper los transcribe de regreso (WER = qué tan claro)
                  · efectos: genera sonidos para escuchar (sin calificación automática)
                  · musica: canción con letra en español (Whisper revisa cuánto de la letra se entiende) e
                    instrumentales para escuchar
  --completar     vuelve a encolar los modelos ya probados a los que les faltan pruebas nuevas (solo corren esas)
  --juzgar URL    califica las imágenes y videos pendientes preguntándole a un modelo de visión (API OpenAI)

Variables: LAB, GEN_MODELS, SD_BIN, WHISPER_BIN, AUDIOCPP_BIN, GEN_RES, EQUIPO, ESTADO_GEN, GEN_TIEMPO_IMG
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
AUDIOCPP_BIN = os.path.expanduser(os.environ.get("AUDIOCPP_BIN", "~/audio.cpp/build/linux-cuda-release/bin"))
RES = int(os.environ.get("GEN_RES", "512"))
EQUIPO = os.environ.get("EQUIPO") or socket.gethostname()
CSV = os.path.join(LAB, "gen_resultados.csv")
SALIDAS = os.path.join(LAB, "gen_salidas")
ESTADO = os.environ.get("ESTADO_GEN")
TIEMPO_IMG = int(os.environ.get("GEN_TIEMPO_IMG", "1500"))
TIEMPO_VIDEO = int(os.environ.get("GEN_TIEMPO_VIDEO", "3600"))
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
    # --- dic 2026: más difíciles y más útiles para juegos ---
    "pixel_dragon": {
        "prompt": "pixel art sprite of a red dragon, retro 16-bit video game style, plain white background",
        "pregunta": "Responde SOLO un JSON con: 'criatura' (qué criatura o animal hay), 'color' (color principal de "
                    "la criatura), 'estilo' (estilo visual: foto, pintura, pixel art, 3D, caricatura u otro) y "
                    "'fondo' (color del fondo).",
        "revisar": lambda d: [_hay(d, "criatura", r"drag[oó]n|dragon|wyvern"), _hay(d, "color", r"roj|red"),
                              _hay(d, "estilo", r"pixel|8.?bit|16.?bit|retro"), _hay(d, "fondo", r"blanc|white")],
        "nombres": ["dragón", "rojo", "pixel art", "fondo blanco"],
    },
    "apilado": {
        "prompt": "a red cube sitting on top of a blue sphere, on a gray floor, studio lighting, 3D render",
        "pregunta": "Responde SOLO un JSON con: 'arriba' (forma del objeto que está encima), 'color_arriba', "
                    "'abajo' (forma del objeto que está debajo) y 'color_abajo'.",
        "revisar": lambda d: [_hay(d, "arriba", r"cub|dado|cube|box|caja"), _hay(d, "color_arriba", r"roj|red"),
                              _hay(d, "abajo", r"esfer|bol|sphere|ball|pelota"), _hay(d, "color_abajo", r"azul|blue")],
        "nombres": ["cubo arriba", "rojo", "esfera abajo", "azul"],
    },
    "globos": {
        "prompt": "exactly five blue balloons floating in a clear sky, photo",
        "pregunta": "Responde SOLO un JSON con: 'objeto' (qué objetos hay), 'cantidad' (cuántos, número entero) "
                    "y 'color' (color de esos objetos).",
        "revisar": lambda d: [_hay(d, "objeto", r"glob|balloon"), _num(d, "cantidad") == 5,
                              _hay(d, "color", r"azul|blue")],
        "nombres": ["globos", "son 5", "azules"],
    },
    "letrero_cafe": {
        "prompt": 'the front of a small coffee shop at night with a neon sign that says "CAFE ABIERTO"',
        "pregunta": "Lee el texto del letrero principal. Responde SOLO un JSON con 'texto' (exactamente como se "
                    "ve, o '' si no hay) y 'lugar' (qué tipo de negocio o lugar es).",
        "revisar": lambda d: ["CAFE" in _texto(d), "ABIERTO" in _texto(d), _texto(d) == "CAFEABIERTO",
                              _hay(d, "lugar", r"caf|coffee|restaur|bar|tienda|shop")],
        "nombres": ["dice CAFE", "dice ABIERTO", "nada más", "es un café"],
    },
    "icono_moneda": {
        "prompt": "a single golden coin game icon, centered, flat design, plain white background",
        "pregunta": "Responde SOLO un JSON con: 'objeto' (qué objeto hay), 'cantidad' (cuántos, número entero), "
                    "'color' (color del objeto) y 'fondo' (color del fondo).",
        "revisar": lambda d: [_hay(d, "objeto", r"moneda|coin|medalla|ficha"), _num(d, "cantidad") == 1,
                              _hay(d, "color", r"dorad|oro|gold|amarill|yellow"), _hay(d, "fondo", r"blanc|white")],
        "nombres": ["moneda", "solo 1", "dorada", "fondo blanco"],
    },
}

# Video: el juez ve el cuadro de en medio (mismas preguntas neutras) y aparte se mide si hay movimiento.
VIDEO_PROMPTS = {
    "gato_camina": {
        "prompt": "a black cat walking slowly across a wooden table, side view, natural light, smooth motion",
        "negativo": "static, still image, blurry, distorted, low quality, text, watermark",
        "pregunta": "Responde SOLO un JSON con: 'animal' (qué animal hay, o 'ninguno'), 'color_animal' y "
                    "'superficie' (sobre qué está el animal y de qué material).",
        "revisar": lambda d: [_hay(d, "animal", r"gat|cat|felin"), _hay(d, "color_animal", r"negr|black"),
                              _hay(d, "superficie", r"mesa|madera|wood|table")],
        "nombres": ["gato", "negro", "mesa de madera"],
    },
}
TODOS_PROMPTS = {**PROMPTS, **VIDEO_PROMPTS}

# Efectos de sonido (para juegos): se generan para escucharlos, no se califican solos.
SFX_PROMPTS = {
    "espada": "a metal sword hitting a metal shield, single sharp clang",
    "pasos": "slow footsteps on gravel",
    "explosion": "a distant explosion with a long low rumble",
}
SFX_SEGUNDOS = 4

# Música: "cancion_es" lleva letra (original, escrita para el lab) y Whisper intenta reconocerla;
# los instrumentales no se califican solos (se escuchan), solo se revisa que no salga silencio.
LETRA_ES = ("[verse]\nEn el cuarto del servidor la luz nunca se apaga\n"
            "las máquinas cantan toda la madrugada\n"
            "[chorus]\nPrende la tarjeta, que empiece la prueba\n"
            "la noche es larga y la canción es nueva")
MUSICA = {
    "cancion_es": {"texto": "upbeat latin pop song, acoustic guitar, percussion, clear female vocals",
                   "tags": "latin pop,acoustic guitar,percussion,female vocals,upbeat",
                   "letra": LETRA_ES, "idioma": "es", "segundos": 30},
    "chiptune": {"texto": "8-bit chiptune video game boss battle music, fast tempo, energetic", "segundos": 20},
    "ambiente": {"texto": "calm fantasy forest ambient music, soft flute and harp, peaceful", "segundos": 20},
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


FALTANTES = os.path.join(AQUI, ".gen_faltantes")   # modelos que solo deben correr las pruebas nuevas


def ya_probadas(mid):
    """Pruebas que este modelo ya tiene en gen_resultados.csv (cualquier resultado)."""
    if not os.path.exists(CSV):
        return set()
    with open(CSV, newline="") as f:
        return {r["prueba"] for r in csv.DictReader(f) if r["modelo"] == mid}


def solo_faltantes(mid):
    return os.path.exists(FALTANTES) and mid in open(FALTANTES).read().split()


def quitar_faltante(mid):
    if os.path.exists(FALTANTES):
        resto = [l for l in open(FALTANTES).read().split() if l != mid]
        with open(FALTANTES, "w") as f:
            f.write("\n".join(resto) + ("\n" if resto else ""))


def pruebas_de(mid):
    r = CATALOGO[mid]
    return {"imagen": list(PROMPTS), "musica": r.get("pruebas", list(MUSICA)),
            "video": list(VIDEO_PROMPTS), "efectos": list(SFX_PROMPTS)}.get(r["tipo"])


def completar():
    """Vuelve a encolar los modelos ya probados a los que les faltan pruebas nuevas (solo corren esas)."""
    hechos_p, cola_p = os.path.join(AQUI, "hechos_gen.txt"), os.path.join(AQUI, "cola_gen.txt")
    hechos = [l.strip() for l in open(hechos_p)] if os.path.exists(hechos_p) else []
    cola = [l.split()[0] for l in open(cola_p) if l.strip() and not l.startswith("#")] if os.path.exists(cola_p) else []
    otra_vez = []
    completos = []
    for mid in dict.fromkeys(h for h in hechos if h in CATALOGO):
        hay = ya_probadas(mid)
        if not hay:                       # marcado como hecho pero sin ningún resultado (tronó): otra vez completo
            completos.append(mid)
            print(f"  {mid}: marcado como hecho pero sin resultados, va completo")
            continue
        quiere = pruebas_de(mid)
        falta = [p for p in (quiere or []) if p not in hay]
        if falta:
            otra_vez.append(mid)
            print(f"  {mid}: le faltan {', '.join(falta)}")
    if not otra_vez and not completos:
        print("nada que completar")
        return 0
    todos = otra_vez + completos
    with open(hechos_p, "w") as f:
        resto = [h for h in hechos if h and h not in todos]
        f.write("\n".join(resto) + ("\n" if resto else ""))
    with open(cola_p, "a") as f:
        for mid in todos:
            if mid not in cola:
                f.write(mid + "\n")
    previos = open(FALTANTES).read().split() if os.path.exists(FALTANTES) else []
    with open(FALTANTES, "w") as f:
        f.write("\n".join(dict.fromkeys(previos + otra_vez)) + "\n")
    print(f"{len(todos)} modelo(s) a la cola ({len(otra_vez)} solo con las pruebas que les faltan)")
    return 0


def audiocpp():
    """El CLI de audio.cpp (compilar_generativos.sh lo deja en build/linux-cuda-release/bin)."""
    import glob
    p = binario(AUDIOCPP_BIN, "audiocpp_cli")
    if p:
        return p
    otros = sorted(glob.glob(os.path.expanduser("~/audio.cpp/build/*/bin/audiocpp_cli")) +
                   glob.glob(os.path.expanduser("~/audio.cpp/build/bin/audiocpp_cli")))
    return otros[0] if otros else None


def duracion_audio(ruta):
    """Segundos de un .wav leyendo su encabezado (sirve con PCM y con float, que el módulo wave no abre)."""
    import struct
    try:
        with open(ruta, "rb") as f:
            if f.read(4) != b"RIFF":
                return 0.0
            f.read(8)
            byte_rate, datos = 0, 0
            while True:
                h = f.read(8)
                if len(h) < 8:
                    break
                cid, tam = h[:4], struct.unpack("<I", h[4:])[0]
                if cid == b"fmt ":
                    fmt = f.read(tam)
                    byte_rate = struct.unpack("<I", fmt[8:12])[0]
                    continue
                if cid == b"data":
                    datos = tam
                    break
                f.seek(tam + (tam & 1), 1)
        return datos / byte_rate if byte_rate else 0.0
    except Exception:
        return 0.0


def a_16k(ruta):
    """Whisper espera 16 kHz mono. Si hay ffmpeg se convierte; si no, se usa tal cual (whisper.cpp suele remuestrear)."""
    if not shutil.which("ffmpeg"):
        return ruta
    salida = ruta[:-4] + ".16k.wav"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", ruta, "-ar", "16000", "-ac", "1", salida],
                       capture_output=True, timeout=120)
    return salida if r.returncode == 0 and os.path.exists(salida) else ruta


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
        if x["tipo"] in ("imagen", "video") and re.match(r"(imagen|video) plan[ao]", x["detalle"]) and x["archivo"]:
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


ESENCIALES = {"--diffusion-model", "--vae", "--llm", "--t5xxl"}          # archivos: nunca se quitan
CON_VALOR = {"--cfg-scale", "--steps", "--type", "--sampling-method", "--sampler", "--flash-attn", "--sigmas",
             "--model-args", "--flow-shift", "--video-frames", "--fps", "--scheduler"} | ESENCIALES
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


def preparar_sd(r):
    """Arma los parámetros de sd-cli para una receta. Regresa (sd, args_archivos, args_receta, config) o None."""
    sd = binario(SD_BIN, "sd-cli", "sd")
    if not sd:
        print(f"no encuentro sd-cli en {SD_BIN} (corre compilar_generativos.sh)")
        return None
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
            return None
        args += {"diffusion": ["--diffusion-model"], "llm": ["--llm"], "vae": ["--vae"], "t5": ["--t5xxl"],
                 "modelo": ["-m"]}[rol] + [p]
    args, av1 = adaptar_args(args, ayuda)
    a, av2 = adaptar_args(list(r["args"]), ayuda)
    if av1 + av2:
        print("  parámetros adaptados a esta versión de sd-cli:", ", ".join(av1 + av2))
    w, h = r.get("res") or (RES, RES)
    pasos = a[a.index("--steps") + 1] if "--steps" in a else "?"
    cfg = a[a.index("--cfg-scale") + 1] if "--cfg-scale" in a else "?"
    config = f"{w}x{h} {pasos} pasos cfg{cfg}" + (" offload" if "--offload-to-cpu" in a else "") + \
             (" fa" if ("--diffusion-fa" in a or "--flash-attn" in a) else "") + (f" {a[a.index('--type') + 1]}" if "--type" in a else "")
    if "--video-frames" in a:
        config += f" {a[a.index('--video-frames') + 1]} cuadros"
    return sd, args, a, config


def error_de_log(texto_log, rc):
    return next((l.strip() for l in reversed(texto_log.splitlines())
                 if re.search(r"error|fail|out of memory", l, re.I)), f"código {rc}")


def correr_imagen(mid, r):
    prep = preparar_sd(r)
    if not prep:
        return 2
    sd, args, a, config = prep
    saltar = ya_probadas(mid) if solo_faltantes(mid) else set()
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    f, w = abrir_csv()
    try:
        for i, (pid, p) in enumerate(PROMPTS.items(), 1):
            if pid in saltar:
                continue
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
                anotar(w, mid, "imagen", config, pid, 0.0, seg, vram.pico, f"no generó: {error_de_log(texto_log, rc)[:90]}")
            elif imagen_plana(salida):
                anotar(w, mid, "imagen", config, pid, 0.0, seg, vram.pico, "imagen plana (un solo color): falló", rel)
            else:
                anotar(w, mid, "imagen", config, pid, None, seg, vram.pico, "pendiente de juez" + extra, rel)
            f.flush()
            print(f"  {pid:10s} {seg:7.1f}s  VRAM {vram.pico}  {'ok' if os.path.exists(salida) else 'FALLÓ'}")
    finally:
        f.close()
    quitar_faltante(mid)
    return 0


# ---------------------------------------------------------------- video

def movimiento(cuadros):
    """Diferencia promedio (0-255) entre el primer y el último cuadro. Casi 0 = video congelado."""
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        return None
    try:
        with Image.open(cuadros[0]) as a, Image.open(cuadros[-1]) as b:
            return ImageStat.Stat(ImageChops.difference(a.convert("L"), b.convert("L"))).mean[0]
    except Exception:
        return None


def hacer_gif(cuadros, salida, fps=8):
    try:
        from PIL import Image
        ims = [Image.open(c).convert("RGB") for c in cuadros]
        ims[0].save(salida, save_all=True, append_images=ims[1:], duration=int(1000 / fps), loop=0)
        return True
    except Exception:
        return False


def correr_video(mid, r):
    import glob
    prep = preparar_sd(r)
    if not prep:
        return 2
    sd, args, a, config = prep
    w_, h_ = r.get("res") or (RES, RES)
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    f, w = abrir_csv()
    try:
        for i, (pid, p) in enumerate(VIDEO_PROMPTS.items(), 1):
            estado(f"{i}/{len(VIDEO_PROMPTS)} video:{pid}")
            dir_cuadros = os.path.join(carpeta, pid)
            shutil.rmtree(dir_cuadros, ignore_errors=True)
            os.makedirs(dir_cuadros)
            log = os.path.join(carpeta, f"{pid}.log")
            cmd = [sd] + args + ["-p", p["prompt"], "-n", p["negativo"], "-W", str(w_), "-H", str(h_), "-s", "42",
                                 "-o", os.path.join(dir_cuadros, "f_%03d.png"), "-t", HILOS] + a
            t0 = time.time()
            with VramPico() as vram, open(log, "w") as lf:
                try:
                    rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=TIEMPO_VIDEO).returncode
                except subprocess.TimeoutExpired:
                    rc = "tiempo"
            seg = time.time() - t0
            cuadros = sorted(glob.glob(os.path.join(dir_cuadros, "f_*.png")))
            if rc != 0 or not cuadros:
                anotar(w, mid, "video", config, pid, 0.0, seg, vram.pico,
                       f"no generó: {error_de_log(open(log, errors='ignore').read(), rc)[:90]}")
                f.flush()
                continue
            medio = cuadros[len(cuadros) // 2]
            rel = os.path.relpath(medio, SALIDAS)
            hacer_gif(cuadros, os.path.join(carpeta, f"{pid}.gif"))
            mov = movimiento(cuadros)
            txt_mov = "movimiento: ?" if mov is None else f"movimiento: {'sí' if mov >= 2 else 'no'} (Δ{mov:.1f})"
            if imagen_plana(medio):
                anotar(w, mid, "video", config, pid, 0.0, seg, vram.pico, "video plano (un solo color): falló", rel)
            else:
                anotar(w, mid, "video", config, pid, None, seg, vram.pico,
                       f"pendiente de juez · {txt_mov} · {len(cuadros)} cuadros", rel)
            f.flush()
            print(f"  {pid:12s} {seg:7.1f}s  VRAM {vram.pico}  {len(cuadros)} cuadros  {txt_mov}")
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


def transcribir_audiocpp(cli, familia, modelo, wav, idioma, salida_txt):
    """idioma=None para los que detectan el idioma solos (audio.cpp rechaza opciones que el modelo no tiene)."""
    p = subprocess.run([cli, "--task", "asr", "--family", familia, "--model", modelo, "--backend", "cuda",
                        "--audio", wav, "--text-out", salida_txt, "--threads", HILOS] +
                       (["--language", idioma] if idioma else []),
                       capture_output=True, text=True, timeout=600)
    if os.path.exists(salida_txt):
        return open(salida_txt, errors="ignore").read().strip()
    err = (p.stderr or p.stdout).strip().splitlines()
    return "" if p.returncode == 0 else f"[error] {(err or ['?'])[-1][:200]}"


def correr_stt(mid, r):
    motor = r.get("motor", "whisper")
    if motor == "audiocpp":
        wh = audiocpp()
        if not wh:
            print("no encuentro audiocpp_cli (corre compilar_generativos.sh)")
            return 2
    else:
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
                    if motor == "audiocpp":
                        hip = transcribir_audiocpp(wh, r["familia"], modelo, wav,
                                                   None if r.get("sin_idioma") else a["idioma"],
                                                   os.path.join(carpeta, f"{aid}.salida.txt"))
                    else:
                        p = subprocess.run([wh, "-m", modelo, "-f", wav, "-l", a["idioma"], "-nt", "-np", "-t", HILOS],
                                           capture_output=True, text=True, timeout=600)
                        hip = p.stdout.strip()
                except subprocess.TimeoutExpired:
                    hip = ""
            seg = time.time() - t0
            with open(os.path.join(carpeta, f"{aid}.txt"), "w") as tf:
                tf.write(f"REFERENCIA: {a['texto']}\nTRANSCRIPCIÓN: {hip}\n")
            if hip.startswith("[error]"):          # el motor falló: no es un WER, es una falla
                anotar(w, mid, "voz-a-texto", f"audio.cpp {r.get('familia', '')}", aid, 0.0, seg, vram.pico,
                       f"no transcribió: {hip[8:][:150]}")
                f.flush()
                print(f"  {aid:12s} FALLÓ  {hip[:80]}")
                continue
            e = wer(a["texto"], hip)
            rt = duracion_wav(wav) / seg if seg else 0
            motor_txt = f"audio.cpp {r['familia']}" if motor == "audiocpp" else f"whisper.cpp {HILOS} hilos"
            anotar(w, mid, "voz-a-texto", motor_txt, aid, max(0.0, 1 - e), seg, vram.pico,
                   f"WER {e * 100:.0f}% · {rt:.1f}x tiempo real · «{hip[:60]}»", os.path.relpath(
                       os.path.join(carpeta, f"{aid}.txt"), SALIDAS))
            f.flush()
            print(f"  {aid:12s} WER {e * 100:5.1f}%  {seg:5.1f}s  «{hip[:50]}»")
    finally:
        f.close()
    return 0


# ---------------------------------------------------------------- texto a voz y efectos (audio.cpp)

def whisper_juez():
    """El Whisper con el que se califica la voz generada: el mejor que ya esté descargado."""
    wh = binario(WHISPER_BIN, "whisper-cli", "main")
    if not wh:
        return None, None
    for mid in ("whisper-large-v3-turbo-q5", "whisper-large-v3-turbo", "whisper-medium-q5", "whisper-small"):
        repo, archivo, _ = CATALOGO[mid]["archivos"][0]
        if os.path.exists(ruta_local(repo, archivo)):
            return wh, (mid, ruta_local(repo, archivo))
    return wh, None


def correr_tts(mid, r):
    cli = audiocpp()
    if not cli:
        print("no encuentro audiocpp_cli (corre compilar_generativos.sh)")
        return 2
    repo, archivo, _ = r["archivos"][0]
    modelo = ruta_local(repo, archivo)
    if not os.path.exists(modelo):
        print(f"falta {modelo}")
        return 2
    textos = json.load(open(os.path.join(AQUI, "audios", "textos.json")))
    vistos, frases = set(), {}
    for aid, a in textos.items():            # las frases en español, sin repetir texto
        if a["idioma"] == "es" and a["texto"] not in vistos:
            vistos.add(a["texto"])
            frases[aid] = a["texto"]
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    opciones = r.get("opciones", [])
    config = f"audio.cpp {r['familia']} " + " ".join(opciones[i + 1] for i in range(0, len(opciones) - 1, 2))
    generados = []
    for i, (aid, texto) in enumerate(frases.items(), 1):          # 1) generar (se mide solo esto)
        estado(f"{i}/{len(frases)} voz:{aid}")
        wav = os.path.join(carpeta, f"{aid}.wav")
        if os.path.exists(wav):
            os.remove(wav)
        log = os.path.join(carpeta, f"{aid}.log")
        cmd = [cli, "--task", "tts", "--family", r["familia"], "--model", modelo, "--backend", "cuda",
               "--text", texto, "--out", wav, "--threads", HILOS] + opciones
        t0 = time.time()
        with VramPico() as vram, open(log, "w") as lf:
            try:
                rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=900).returncode
            except subprocess.TimeoutExpired:
                rc = "tiempo"
        generados.append((aid, texto, wav, rc, time.time() - t0, vram.pico, log))
        print(f"  {aid:12s} {time.time() - t0:6.1f}s  {'ok' if os.path.exists(wav) else 'FALLÓ'}")
    wh, juez = whisper_juez()                                     # 2) Whisper lo transcribe de regreso
    f, w = abrir_csv()
    try:
        for aid, texto, wav, rc, seg, vram, log in generados:
            if rc != 0 or not os.path.exists(wav) or duracion_audio(wav) <= 0:
                err = error_de_log(open(log, errors="ignore").read(), rc)
                anotar(w, mid, "texto-a-voz", config, aid, 0.0, seg, vram, f"no generó: {err[:90]}")
                continue
            dur = duracion_audio(wav)
            rt = dur / seg if seg else 0
            rel = os.path.relpath(wav, SALIDAS)
            if not juez:
                anotar(w, mid, "texto-a-voz", config, aid, None, seg, vram,
                       f"sin Whisper para calificar · {dur:.1f}s de audio · {rt:.1f}x tiempo real", rel)
                continue
            estado(f"juez de voz: {aid}")
            p = subprocess.run([wh, "-m", juez[1], "-f", a_16k(wav), "-l", "es", "-nt", "-np", "-t", HILOS],
                               capture_output=True, text=True, timeout=600)
            hip = p.stdout.strip()
            e = wer(texto, hip)
            with open(os.path.join(carpeta, f"{aid}.txt"), "w") as tf:
                tf.write(f"TEXTO: {texto}\nWHISPER ENTENDIÓ: {hip}\n")
            anotar(w, mid, "texto-a-voz", config, aid, max(0.0, 1 - e), seg, vram,
                   f"WER {e * 100:.0f}% · {rt:.1f}x tiempo real · {dur:.1f}s de audio · «{hip[:60]}»", rel)
            f.flush()
            print(f"  {aid:12s} WER {e * 100:5.1f}%  «{hip[:50]}»")
    finally:
        f.close()
    return 0


def correr_efectos(mid, r):
    cli = audiocpp()
    if not cli:
        print("no encuentro audiocpp_cli (corre compilar_generativos.sh)")
        return 2
    repo, archivo, _ = r["archivos"][0]
    modelo = ruta_local(repo, archivo)
    if not os.path.exists(modelo):
        print(f"falta {modelo}")
        return 2
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    config = f"audio.cpp {r['familia']} {SFX_SEGUNDOS}s semilla 42"
    f, w = abrir_csv()
    try:
        for i, (pid, prompt) in enumerate(SFX_PROMPTS.items(), 1):
            estado(f"{i}/{len(SFX_PROMPTS)} efecto:{pid}")
            wav = os.path.join(carpeta, f"{pid}.wav")
            if os.path.exists(wav):
                os.remove(wav)
            log = os.path.join(carpeta, f"{pid}.log")
            cmd = [cli, "--task", "gen", "--family", r["familia"], "--model", modelo, "--backend", "cuda",
                   "--text", prompt, "--duration-seconds", str(SFX_SEGUNDOS), "--seed", "42", "--out", wav,
                   "--threads", HILOS]
            t0 = time.time()
            with VramPico() as vram, open(log, "w") as lf:
                try:
                    rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=900).returncode
                except subprocess.TimeoutExpired:
                    rc = "tiempo"
            seg = time.time() - t0
            if rc != 0 or not os.path.exists(wav):
                anotar(w, mid, "efectos", config, pid, 0.0, seg, vram.pico,
                       f"no generó: {error_de_log(open(log, errors='ignore').read(), rc)[:90]}")
            else:
                dur = duracion_audio(wav)
                anotar(w, mid, "efectos", config, pid, None, seg, vram.pico,
                       f"para escuchar · {dur:.1f}s de audio · {dur / seg if seg else 0:.1f}x tiempo real",
                       os.path.relpath(wav, SALIDAS))
            f.flush()
            print(f"  {pid:10s} {seg:6.1f}s  {'ok' if os.path.exists(wav) else 'FALLÓ'}")
    finally:
        f.close()
    return 0


def nivel_audio(ruta):
    """Volumen RMS (0-1) de un .wav PCM16 o float32, leyendo una muestra salteada. Casi 0 = silencio."""
    import struct
    try:
        with open(ruta, "rb") as f:
            if f.read(4) != b"RIFF":
                return None
            f.read(8)
            fmt_tag, bits = 1, 16
            while True:
                h = f.read(8)
                if len(h) < 8:
                    return None
                cid, tam = h[:4], struct.unpack("<I", h[4:])[0]
                if cid == b"fmt ":
                    fmt = f.read(tam)
                    fmt_tag, bits = struct.unpack("<H", fmt[:2])[0], struct.unpack("<H", fmt[14:16])[0]
                    continue
                if cid == b"data":
                    datos = f.read(min(tam, 8_000_000))
                    break
                f.seek(tam + (tam & 1), 1)
        if fmt_tag == 3 and bits == 32:
            n = len(datos) // 4
            muestras = struct.unpack(f"<{n}f", datos[:n * 4])
        elif bits == 16:
            n = len(datos) // 2
            muestras = [x / 32768 for x in struct.unpack(f"<{n}h", datos[:n * 2])]
        else:
            return None
        paso = max(1, len(muestras) // 50000)
        sel = muestras[::paso]
        return (sum(x * x for x in sel) / len(sel)) ** 0.5 if sel else 0.0
    except Exception:
        return None


def palabras_reconocidas(letra, oido):
    """Qué fracción de las palabras de la letra (sin [etiquetas], de 3+ letras) aparece en lo que oyó Whisper."""
    limpia = re.sub(r"\[[^\]]*\]", " ", letra)
    quiere = {w for w in re.findall(r"[a-z]+", _norm(limpia)) if len(w) >= 3}
    oyo = set(re.findall(r"[a-z]+", _norm(oido)))
    return (len(quiere & oyo) / len(quiere)) if quiere else 0.0


def args_musica(r, p):
    """Parámetros de audio.cpp según la familia (cada una nombra distinto la letra y el estilo)."""
    fam, seg = r["familia"], str(p["segundos"])
    if fam == "ace_step":
        a = ["--text", p["texto"], "--lyrics", p.get("letra") or "[Instrumental]", "--duration-seconds", seg,
             "--seed", "42", "--session-option", "mem_saver=true"]
        return a + (["--language", p["idioma"]] if p.get("idioma") else [])
    if fam == "heartmula":
        return ["--lyrics", p.get("letra") or "[instrumental]", "--request-option", f"tags={p.get('tags', p['texto'])}",
                "--duration-seconds", seg, "--seed", "42", "--session-option", "mem_saver=true"]
    return ["--text", p["texto"], "--duration-seconds", seg, "--seed", "42"]


def correr_musica(mid, r):
    cli = audiocpp()
    if not cli:
        print("no encuentro audiocpp_cli (corre compilar_generativos.sh)")
        return 2
    repo, archivo, _ = r["archivos"][0]
    modelo = ruta_local(repo, archivo)
    if not os.path.exists(modelo):
        print(f"falta {modelo}")
        return 2
    carpeta = os.path.join(SALIDAS, mid)
    os.makedirs(carpeta, exist_ok=True)
    pruebas = [k for k in r.get("pruebas", MUSICA) if k in MUSICA]
    saltar = ya_probadas(mid) if solo_faltantes(mid) else set()
    config = f"audio.cpp {r['familia']} semilla 42"
    hechos = []
    for i, pid in enumerate(pruebas, 1):                                  # 1) generar (se mide solo esto)
        if pid in saltar:
            continue
        p = MUSICA[pid]
        estado(f"{i}/{len(pruebas)} música:{pid}")
        wav = os.path.join(carpeta, f"{pid}.wav")
        if os.path.exists(wav):
            os.remove(wav)
        log = os.path.join(carpeta, f"{pid}.log")
        cmd = [cli, "--task", "gen", "--family", r["familia"], "--model", modelo, "--backend", "cuda",
               "--out", wav, "--threads", HILOS] + args_musica(r, p)
        t0 = time.time()
        with VramPico() as vram, open(log, "w") as lf:
            try:
                rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=2400).returncode
            except subprocess.TimeoutExpired:
                rc = "tiempo"
        hechos.append((pid, p, wav, rc, time.time() - t0, vram.pico, log))
        print(f"  {pid:12s} {time.time() - t0:7.1f}s  {'ok' if os.path.exists(wav) else 'FALLÓ'}")
    wh, juez = whisper_juez()                                             # 2) revisar
    f, w = abrir_csv()
    try:
        for pid, p, wav, rc, seg, vram, log in hechos:
            if rc != 0 or not os.path.exists(wav) or duracion_audio(wav) <= 0:
                anotar(w, mid, "musica", config, pid, 0.0, seg, vram,
                       f"no generó: {error_de_log(open(log, errors='ignore').read(), rc)[:90]}")
                continue
            dur, rms = duracion_audio(wav), nivel_audio(wav)
            rel = os.path.relpath(wav, SALIDAS)
            base = f"{dur:.0f}s de audio (pidió {p['segundos']}) · {dur / seg if seg else 0:.2f}x tiempo real"
            if rms is not None and rms < 0.003:
                anotar(w, mid, "musica", config, pid, 0.0, seg, vram, f"salió silencio · {base}", rel)
            elif p.get("letra") and juez:
                estado(f"juez de letra: {pid}")
                o = subprocess.run([wh, "-m", juez[1], "-f", a_16k(wav), "-l", p["idioma"], "-nt", "-np", "-t", HILOS],
                                   capture_output=True, text=True, timeout=900)
                oido = o.stdout.strip()
                fr = palabras_reconocidas(p["letra"], oido)
                with open(os.path.join(carpeta, f"{pid}.txt"), "w") as tf:
                    tf.write(f"LETRA:\n{p['letra']}\n\nWHISPER OYÓ:\n{oido}\n")
                anotar(w, mid, "musica", config, pid, fr, seg, vram,
                       f"letra: {fr * 100:.0f}% de las palabras se entienden · {base} · «{oido[:50]}»", rel)
            else:
                anotar(w, mid, "musica", config, pid, None, seg, vram, f"para escuchar · {base}", rel)
            f.flush()
    finally:
        f.close()
    quitar_faltante(mid)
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
    pendientes = [x for x in filas if x["tipo"] in ("imagen", "video") and x["puntaje"] == "" and x["archivo"]]
    print(f"juez: {juez} · {len(pendientes)} imágenes")
    for i, x in enumerate(pendientes, 1):
        estado(f"{i}/{len(pendientes)} juez:{x['modelo']}:{x['prueba']}")
        p = TODOS_PROMPTS.get(x["prueba"])
        ruta = os.path.join(SALIDAS, x["archivo"])
        if not p or not os.path.exists(ruta):
            continue
        try:
            d = sacar_json(preguntar_imagen(url, ruta, p["pregunta"]))
        except Exception as e:
            x["detalle"] = f"el juez falló: {str(e)[:60]} · " + re.sub(r"^el juez[^·]*·\s*", "", x["detalle"])
            continue
        if not isinstance(d, dict):
            x["puntaje"], x["detalle"] = "", "el juez no devolvió JSON · " + re.sub(r"^el juez[^·]*·\s*", "", x["detalle"])
            continue
        checks, nombres = p["revisar"](d), list(p["nombres"])
        if x["tipo"] == "video" and "movimiento: ?" not in x["detalle"]:      # un video congelado no cuenta
            checks.append("movimiento: sí" in x["detalle"])
            nombres.append("se mueve")
        falla = [n for n, ok in zip(nombres, checks) if not ok and not n.startswith("(")]
        x["puntaje"] = round(sum(checks) / len(checks), 3)
        base = re.sub(r"pendiente de juez|el juez (falló|no devolvió JSON)[^·]*", "", x["detalle"]).strip(" ·")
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
        correr = {"imagen": correr_imagen, "video": correr_video, "voz-a-texto": correr_stt,
                  "texto-a-voz": correr_tts, "efectos": correr_efectos, "musica": correr_musica}.get(r["tipo"])
        return correr(a[1], r) if correr else 2
    if a[:1] == ["--completar"]:
        return completar()
    if a[:1] == ["--revisar-planas"]:
        return revisar_planas()
    if a[:1] == ["--juzgar"] and len(a) > 1:
        return juzgar(a[1], a[2] if len(a) > 2 else "?")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
