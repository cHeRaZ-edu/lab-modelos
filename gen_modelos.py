#!/usr/bin/env python3
"""Catálogo de modelos GENERATIVOS (imagen, video, voz y música) que sabe probar el lab.

Cada receta dice qué archivos bajar de Hugging Face, con qué rol, y con qué parámetros se corre.
Los archivos se confirmaron contra los repos (dic 2026); ninguno pide aceptar licencia.

Uso (lo llama generativos.sh):
  python3 gen_modelos.py --lista            -> id, tipo, GB, VRAM mínima, nombre (para el panel)
  python3 gen_modelos.py --archivos ID      -> "repo|archivo" por línea (para descargar)
  python3 gen_modelos.py --nuevos VRAM_GB   -> recetas nuevas que caben en esa VRAM (para agregarlas a la cola)
  python3 gen_modelos.py --json             -> el catálogo completo
"""
import json
import os
import sys

# Codificadores de texto según la guía de cada modelo en stable-diffusion.cpp (docs/models/*.md):
QWEN_TE = ("unsloth/Qwen3-4B-Instruct-2507-GGUF", "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "llm")   # Z-Image
QWEN3_4B_TE = ("unsloth/Qwen3-4B-GGUF", "Qwen3-4B-Q4_K_M.gguf", "llm")                            # FLUX.2 klein 4B
QWEN3VL_4B_TE = ("Qwen/Qwen3-VL-4B-Instruct-GGUF", "Qwen3VL-4B-Instruct-Q4_K_M.gguf", "llm")        # FLUX.3 klein
QWEN3VL_8B_TE = ("Qwen/Qwen3-VL-8B-Instruct-GGUF", "Qwen3VL-8B-Instruct-Q4_K_M.gguf", "llm")        # Qwen-Image 2.1
MINISTRAL_TE = ("unsloth/Ministral-3-3B-Instruct-2512-GGUF", "Ministral-3-3B-Instruct-2512-Q4_K_M.gguf", "llm")  # ERNIE
VAE_FLUX1 = ("Comfy-Org/z_image_turbo", "split_files/vae/ae.safetensors", "vae")
VAE_FLUX2 = ("Comfy-Org/flux2-klein-4B", "split_files/vae/flux2-vae.safetensors", "vae")
VAE_WAN21 = ("Comfy-Org/Wan_2.1_ComfyUI_repackaged", "split_files/vae/wan_2.1_vae.safetensors", "vae")
BAJA_VRAM = ["--diffusion-fa", "--offload-to-cpu"]      # recomendados por sd.cpp para 4 GB
AUDIOCPP = "audio-cpp/audio.cpp-gguf"                    # GGUF de audio.cpp (traen tokenizer/config adentro)

CATALOGO = {
    # ------------------------------ imagen ------------------------------
    "z-image-turbo-q3": {
        "tipo": "imagen", "nombre": "Z-Image Turbo 6B · Q3_K", "de": "Alibaba Tongyi",
        "archivos": [("leejet/Z-Image-Turbo-GGUF", "z_image_turbo-Q3_K.gguf", "diffusion"), QWEN_TE, VAE_FLUX1],
        "args": ["--cfg-scale", "1.0", "--steps", "8"] + BAJA_VRAM, "gb": 5.9, "vram_min": 4,
        "nota": "La variante para 4 GB que recomienda la guía de stable-diffusion.cpp. Bueno con texto dentro de la imagen.",
    },
    "z-image-turbo-q4": {
        "tipo": "imagen", "nombre": "Z-Image Turbo 6B · Q4_K", "de": "Alibaba Tongyi",
        "archivos": [("leejet/Z-Image-Turbo-GGUF", "z_image_turbo-Q4_K.gguf", "diffusion"), QWEN_TE, VAE_FLUX1],
        "args": ["--cfg-scale", "1.0", "--steps", "8"] + BAJA_VRAM, "gb": 6.7, "vram_min": 6,
        "nota": "Más calidad que Q3; pensado para la 3060.",
    },
    "z-image-turbo-q8": {
        "tipo": "imagen", "nombre": "Z-Image Turbo 6B · Q8_0", "de": "Alibaba Tongyi",
        "archivos": [("leejet/Z-Image-Turbo-GGUF", "z_image_turbo-Q8_0.gguf", "diffusion"), QWEN_TE, VAE_FLUX1],
        "args": ["--cfg-scale", "1.0", "--steps", "8"] + BAJA_VRAM, "gb": 9.4, "vram_min": 6,
        "nota": "Casi sin pérdida; en 6 GB depende del offload a RAM (experimento).",
    },
    "flux2-klein-4b-q4": {
        "tipo": "imagen", "nombre": "FLUX.2 klein 4B · Q4_0", "de": "Black Forest Labs",
        "archivos": [("leejet/FLUX.2-klein-4B-GGUF", "flux-2-klein-4b-Q4_0.gguf", "diffusion"), QWEN3_4B_TE, VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "4"] + BAJA_VRAM, "gb": 5.3, "vram_min": 4,
        "nota": "4 pasos: el más rápido de los modernos. Codificador Qwen3-4B base (el que pide su guía). Apache 2.0.",
    },
    "flux2-klein-4b-q8": {
        "tipo": "imagen", "nombre": "FLUX.2 klein 4B · Q8_0", "de": "Black Forest Labs",
        "archivos": [("leejet/FLUX.2-klein-4B-GGUF", "flux-2-klein-4b-Q8_0.gguf", "diffusion"), QWEN3_4B_TE, VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "4"] + BAJA_VRAM, "gb": 7.1, "vram_min": 6,
        "nota": "Calidad casi completa de klein; para la 3060.",
    },
    "flux3-klein-q4": {
        "tipo": "imagen", "nombre": "FLUX.3 Image klein 5.6B · Q4_K", "de": "Black Forest Labs",
        "archivos": [("leejet/flux-3-image-klein-GGUF", "flux3-image-klein-Q4_K.gguf", "diffusion"), QWEN3VL_4B_TE,
                     VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "16", "--sampling-method", "euler"] + BAJA_VRAM, "gb": 6.3,
        "vram_min": 6,
        "nota": "Oct 2026: genera y edita en el mismo modelo. 16 pasos. Licencia FLUX Kommunity (gratis bajo 5 MDD de ingresos).",
    },
    "qwen-image-2.1-turbo-q4": {
        "tipo": "imagen", "nombre": "Qwen-Image 2.1 Turbo 7B · Q4_K_M", "de": "Alibaba Qwen",
        "archivos": [("unsloth/Qwen-Image-2.1-Turbo-GGUF", "qwen-image-2.1-turbo-Q4_K_M.gguf", "diffusion"),
                     QWEN3VL_8B_TE, ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors", "vae")],
        "args": ["--sigmas", "qwen-image-2.1-turbo", "--steps", "8", "--cfg-scale", "1.0", "--sampling-method", "euler",
                 "--model-args", "qwen_image_2_1_prefix_cache_type=q8_0"] + BAJA_VRAM, "gb": 9.9, "vram_min": 6,
        "nota": "Sep 2026: el mejor para texto dentro de la imagen. 8 pasos. El codificador (Qwen3-VL 8B) va a RAM. "
                "Licencia de investigación de Qwen: revísala antes de uso comercial.",
    },
    "ernie-image-turbo-q4": {
        "tipo": "imagen", "nombre": "ERNIE-Image Turbo 8B · Q4_K_M", "de": "Baidu",
        "archivos": [("unsloth/ERNIE-Image-Turbo-GGUF", "ernie-image-turbo-Q4_K_M.gguf", "diffusion"), MINISTRAL_TE,
                     VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "8"] + BAJA_VRAM, "gb": 7.4, "vram_min": 4,
        "nota": "Su guía dice que corre en 4 GB. Fuerte en carteles y diseño con texto. 8 pasos.",
    },
    "krea2-turbo-q4": {
        "tipo": "imagen", "nombre": "Krea 2 Turbo · Q4_K_M", "de": "Krea",
        "archivos": [("realrebelai/KREA-2_GGUFs", "TURBO/Krea-2-Turbo-Q4_K_M.gguf", "diffusion"), QWEN3VL_4B_TE, VAE_WAN21],
        "args": ["--steps", "8", "--cfg-scale", "1.0", "--sampling-method", "euler", "--scheduler", "discrete"] + BAJA_VRAM,
        "gb": 10.0, "vram_min": 6,
        "nota": "Conocido por su estética. 8 pasos sin CFG (plantilla oficial de sd.cpp). Comparte el codificador "
                "Qwen3-VL-4B con FLUX.3 klein. Revisa su licencia antes de uso comercial.",
    },
    "sdxl-turbo": {
        "tipo": "imagen", "nombre": "SDXL Turbo (referencia clásica)", "de": "Stability AI",
        "archivos": [("stabilityai/sdxl-turbo", "sd_xl_turbo_1.0_fp16.safetensors", "modelo")],
        "args": ["--cfg-scale", "1.0", "--steps", "4", "--type", "q8_0", "--sampling-method", "euler_a"]
                + BAJA_VRAM, "gb": 6.9, "vram_min": 4,
        "nota": "Generación anterior (2023), para comparar. Se cuantiza a q8_0 al cargar. Licencia no comercial.",
    },
    # ------------------------------ voz a texto (Whisper) ------------------------------
    "whisper-small": {
        "tipo": "voz-a-texto", "nombre": "Whisper small", "de": "OpenAI",
        "archivos": [("ggerganov/whisper.cpp", "ggml-small.bin", "modelo")], "gb": 0.5, "vram_min": 1,
        "nota": "Ligero; referencia de velocidad.",
    },
    "whisper-medium-q5": {
        "tipo": "voz-a-texto", "nombre": "Whisper medium · q5_0", "de": "OpenAI",
        "archivos": [("ggerganov/whisper.cpp", "ggml-medium-q5_0.bin", "modelo")], "gb": 0.5, "vram_min": 2,
        "nota": "Punto medio.",
    },
    "whisper-large-v3-turbo-q5": {
        "tipo": "voz-a-texto", "nombre": "Whisper large-v3-turbo · q5_0", "de": "OpenAI",
        "archivos": [("ggerganov/whisper.cpp", "ggml-large-v3-turbo-q5_0.bin", "modelo")], "gb": 0.6, "vram_min": 2,
        "nota": "El más recomendado para tarjetas chicas: casi la calidad de large con mucha más velocidad.",
    },
    "whisper-large-v3-turbo": {
        "tipo": "voz-a-texto", "nombre": "Whisper large-v3-turbo · f16", "de": "OpenAI",
        "archivos": [("ggerganov/whisper.cpp", "ggml-large-v3-turbo.bin", "modelo")], "gb": 1.6, "vram_min": 3,
        "nota": "Sin cuantizar, para comparar contra q5_0.",
    },
    # ------------------------------ video (stable-diffusion.cpp) ------------------------------
    "wan2.2-ti2v-5b-q4": {
        "tipo": "video", "nombre": "Wan 2.2 TI2V 5B · Q4_K_M", "de": "Alibaba Wan",
        "archivos": [("QuantStack/Wan2.2-TI2V-5B-GGUF", "Wan2.2-TI2V-5B-Q4_K_M.gguf", "diffusion"),
                     ("Comfy-Org/Wan_2.2_ComfyUI_Repackaged", "split_files/vae/wan2.2_vae.safetensors", "vae"),
                     ("city96/umt5-xxl-encoder-gguf", "umt5-xxl-encoder-Q4_K_M.gguf", "t5")],
        "args": ["-M", "vid_gen", "--cfg-scale", "6.0", "--sampling-method", "euler", "--flow-shift", "3.0",
                 "--steps", "20", "--video-frames", "17", "--vae-tiling"] + BAJA_VRAM,
        "res": [512, 320], "gb": 8.5, "vram_min": 6,
        "nota": "Texto a video, 17 cuadros (~1 s) a 512x320. El codificador umt5 va a RAM. Experimento: puede tardar varios minutos.",
    },
    # ------------------------------ texto a voz (audio.cpp) ------------------------------
    "kokoro-82m": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "kokoro_tts", "nombre": "Kokoro 82M · q8 (multilingüe)",
        "de": "hexgrad", "archivos": [(AUDIOCPP, "Kokoro-82M-GGUF/kokoro-82m-multilingual-q8_0.gguf", "modelo")],
        "opciones": ["--language", "es", "--voice-id", "ef_dora"], "gb": 0.9, "vram_min": 1,
        "nota": "Diminuto y rapidísimo; voz española ef_dora. Apache 2.0. Candidato para el bot en la Dell.",
    },
    "supertonic-3": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "supertonic", "nombre": "Supertonic 3 · q8",
        "de": "Supertone", "archivos": [(AUDIOCPP, "Supertonic-3-GGUF/supertonic-3-q8_0.gguf", "modelo")],
        "opciones": ["--language", "es", "--voice-id", "F1"], "gb": 0.5, "vram_min": 1,
        "nota": "Hecho para correr en dispositivo; 31 idiomas. Licencia OpenRAIL-M.",
    },
    "qwen3-tts-1.7b": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "qwen3_tts", "nombre": "Qwen3-TTS 1.7B CustomVoice · q8",
        "de": "Alibaba Qwen",
        "archivos": [(AUDIOCPP, "Qwen3-TTS-12Hz-1.7B-CustomVoice-GGUF/qwen3-tts-12hz-1.7b-customvoice-q8_0.gguf", "modelo")],
        "opciones": ["--language", "es", "--voice-id", "serena"], "gb": 2.8, "vram_min": 4,
        "nota": "El de más calidad de los tres; 10 idiomas y voces predefinidas. Apache 2.0.",
    },
    "magpie-tts": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "magpie_tts", "nombre": "Magpie TTS Multilingual 357M · q8",
        "de": "NVIDIA",
        "archivos": [(AUDIOCPP, "MagpieTTS-Multilingual-357M-GGUF/magpie-tts-multilingual-357m-q8_0.gguf", "modelo")],
        "opciones": ["--language", "es", "--voice-id", "Sofia"], "gb": 1.6, "vram_min": 2,
        "nota": "Chico y multilingüe (13 idiomas), voces integradas.",
    },
    "libra-tts": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "libra_tts", "nombre": "Libra-TTS · q8",
        "de": "Libra", "archivos": [(AUDIOCPP, "Libra-TTS-GGUF/libra-tts-q8_0.gguf", "modelo")],
        "opciones": ["--language", "es", "--voice-id", "sofia"], "gb": 0.8, "vram_min": 2,
        "nota": "16 idiomas, voces integradas y estilos de habla.",
    },
    "kitten-tts2": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "kitten_tts2", "nombre": "Kitten TTS 2 · q8",
        "de": "KittenML", "archivos": [(AUDIOCPP, "KittenTTS2-GGUF/kitten-tts2-20261021-q8_0.gguf", "modelo")],
        "opciones": ["--voice-id", "Luna"], "gb": 3.3, "vram_min": 4,
        "nota": "Multilingüe nativo (16 idiomas, detecta el idioma del texto), voces integradas.",
    },
    "voxtral-tts": {
        "tipo": "texto-a-voz", "motor": "audiocpp", "familia": "voxtral_tts", "nombre": "Voxtral 4B TTS · q8",
        "de": "Mistral", "archivos": [(AUDIOCPP, "Voxtral-4B-TTS-2603-GGUF/voxtral-4b-tts-2603-q8_0.gguf", "modelo")],
        "opciones": ["--voice-id", "es_female"], "gb": 4.7, "vram_min": 6,
        "nota": "El TTS de Mistral: 9 idiomas con voces nativas (es_female / es_male). Revisa su licencia.",
    },
    # ------------------------------ voz a texto alternativos (audio.cpp) ------------------------------
    "qwen3-asr-1.7b": {
        "tipo": "voz-a-texto", "motor": "audiocpp", "familia": "qwen3_asr", "nombre": "Qwen3-ASR 1.7B · q8",
        "de": "Alibaba Qwen", "archivos": [(AUDIOCPP, "Qwen3-ASR-1.7B-GGUF/qwen3-asr-1.7b-q8_0.gguf", "modelo")],
        "gb": 2.5, "vram_min": 3, "nota": "Rival de Whisper (30 idiomas). Apache 2.0.",
    },
    "parakeet-tdt-0.6b-v3": {
        "tipo": "voz-a-texto", "motor": "audiocpp", "familia": "parakeet_tdt", "nombre": "Parakeet TDT 0.6B v3 · q8",
        "de": "NVIDIA", "archivos": [(AUDIOCPP, "Parakeet-TDT-0.6B-v3-GGUF/parakeet-tdt-0.6b-v3-q8_0.gguf", "modelo")],
        "sin_idioma": True,   # detecta el idioma solo: no acepta --language
        "gb": 0.9, "vram_min": 2, "nota": "Muy rápido; 25 idiomas europeos (incluye español). CC-BY-4.0.",
    },
    # ------------------------------ música (audio.cpp) ------------------------------
    "ace-step-1.5-turbo": {
        "tipo": "musica", "motor": "audiocpp", "familia": "ace_step", "nombre": "ACE-Step 1.5 Turbo · q8",
        "de": "ACE Studio / StepFun",
        "archivos": [(AUDIOCPP, "ACE-Step1.5-GGUF/turbo/ace-step-1.5-turbo-q8_0.gguf", "modelo")],
        "pruebas": ["cancion_es", "chiptune", "ambiente"], "gb": 6.2, "vram_min": 6,
        "nota": "Canciones con letra en más de 50 idiomas (español incluido) e instrumentales. Pesa 6.2 GB: "
                "en 6 GB de VRAM es experimento (corre con mem_saver).",
    },
    "heartmula": {
        "tipo": "musica", "motor": "audiocpp", "familia": "heartmula", "nombre": "HeartMuLa · q8",
        "de": "HeartMuLa", "archivos": [(AUDIOCPP, "HeartMuLa-GGUF/heartmula-q8_0.gguf", "modelo")],
        "pruebas": ["cancion_es"], "gb": 7.7, "vram_min": 6,
        "nota": "Canciones completas desde letra + etiquetas de estilo, multilingüe. Pesa 7.7 GB: experimento, puede no caber en 6 GB.",
    },
    "stable-audio-3-small-music": {
        "tipo": "musica", "motor": "audiocpp", "familia": "stable_audio", "nombre": "Stable Audio 3 Small Music · q8",
        "de": "Stability AI",
        "archivos": [(AUDIOCPP, "Stable-Audio-3-Small-Music-GGUF/stable-audio-3-small-music-q8_0.gguf", "modelo")],
        "pruebas": ["chiptune", "ambiente"], "gb": 1.7, "vram_min": 3,
        "nota": "Música instrumental desde texto (prompts en inglés). Licencia Stability Community.",
    },
    "stable-audio-3-medium": {
        "tipo": "musica", "motor": "audiocpp", "familia": "stable_audio", "nombre": "Stable Audio 3 Medium · q8",
        "de": "Stability AI",
        "archivos": [(AUDIOCPP, "Stable-Audio-3-Medium-GGUF/stable-audio-3-medium-q8_0.gguf", "modelo")],
        "pruebas": ["chiptune", "ambiente"], "gb": 3.6, "vram_min": 4,
        "nota": "Hermano mayor del Small: música y efectos con más calidad. Licencia Stability Community.",
    },
    # ------------------------------ efectos de sonido (audio.cpp) ------------------------------
    "stable-audio-3-sfx": {
        "tipo": "efectos", "motor": "audiocpp", "familia": "stable_audio", "nombre": "Stable Audio 3 Small SFX · q8",
        "de": "Stability AI", "archivos": [(AUDIOCPP, "Stable-Audio-3-Small-SFX-GGUF/stable-audio-3-small-sfx-q8_0.gguf", "modelo")],
        "gb": 1.7, "vram_min": 3,
        "nota": "Efectos de sonido desde texto (para juegos). Sin calificación automática: se escuchan en el panel. "
                "Licencia Stability Community.",
    },
}

# Lo que se pone en la cola la primera vez, según la VRAM de la máquina
COLA_BASE = ["whisper-small", "whisper-large-v3-turbo-q5", "flux2-klein-4b-q4", "z-image-turbo-q3", "sdxl-turbo"]
COLA_6GB = ["whisper-large-v3-turbo", "flux2-klein-4b-q8", "z-image-turbo-q4"]
# Los que se agregaron en dic 2026 (para meterlos a una cola que ya existe: --nuevos VRAM_GB)
NUEVOS = ["kokoro-82m", "supertonic-3", "qwen3-tts-1.7b", "parakeet-tdt-0.6b-v3", "qwen3-asr-1.7b",
          "ernie-image-turbo-q4", "flux3-klein-q4", "qwen-image-2.1-turbo-q4", "stable-audio-3-sfx", "wan2.2-ti2v-5b-q4",
          "stable-audio-3-small-music", "stable-audio-3-medium", "ace-step-1.5-turbo", "heartmula",
          "libra-tts", "magpie-tts", "kitten-tts2", "voxtral-tts", "krea2-turbo-q4"]


def cola_inicial(vram_gb):
    return COLA_BASE + (COLA_6GB if vram_gb >= 5.5 else [])


def main():
    a = sys.argv[1:]
    if a[:1] == ["--archivos"] and len(a) > 1:
        r = CATALOGO.get(a[1])
        if not r:
            sys.exit(1)
        for repo, archivo, rol in r["archivos"]:
            print(f"{repo}|{archivo}|{rol}")
    elif a[:1] == ["--lista"]:
        for k, r in CATALOGO.items():
            print(f"{k}\t{r['tipo']}\t{r['gb']}\t{r['vram_min']}\t{r['nombre']}")
    elif a[:1] == ["--cola-inicial"] and len(a) > 1:
        print("\n".join(cola_inicial(float(a[1]))))
    elif a[:1] == ["--nuevos"] and len(a) > 1:
        # solo los que todavía no están en la cola ni probados, para poder correrlo las veces que sea
        lab = os.path.dirname(os.path.abspath(__file__))
        ya = set()
        for n in ("cola_gen.txt", "hechos_gen.txt"):
            if os.path.exists(os.path.join(lab, n)):
                ya |= {l.split()[0] for l in open(os.path.join(lab, n)) if l.strip() and not l.startswith("#")}
        print("\n".join(i for i in NUEVOS if CATALOGO[i]["vram_min"] <= float(a[1]) + 0.5 and i not in ya))
    elif a[:1] == ["--json"]:
        print(json.dumps(CATALOGO, ensure_ascii=False))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
