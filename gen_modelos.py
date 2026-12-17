#!/usr/bin/env python3
"""Catálogo de modelos GENERATIVOS (imagen y voz) que sabe probar el lab.

Cada receta dice qué archivos bajar de Hugging Face, con qué rol, y con qué parámetros se corre.
Los archivos se confirmaron contra los repos (dic 2026); ninguno pide aceptar licencia.

Uso (lo llama generativos.sh):
  python3 gen_modelos.py --lista            -> id, tipo, GB, VRAM mínima, nombre (para el panel)
  python3 gen_modelos.py --archivos ID      -> "repo|archivo" por línea (para descargar)
  python3 gen_modelos.py --json             -> el catálogo completo
"""
import json
import sys

# Codificador de texto que comparten Z-Image y FLUX.2 klein (probado con los dos en stable-diffusion.cpp)
QWEN_TE = ("unsloth/Qwen3-4B-Instruct-2507-GGUF", "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "llm")
VAE_FLUX1 = ("Comfy-Org/z_image_turbo", "split_files/vae/ae.safetensors", "vae")
VAE_FLUX2 = ("Comfy-Org/flux2-klein-4B", "split_files/vae/flux2-vae.safetensors", "vae")
BAJA_VRAM = ["--diffusion-fa", "--offload-to-cpu"]      # recomendados por sd.cpp para 4 GB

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
        "archivos": [("leejet/FLUX.2-klein-4B-GGUF", "flux-2-klein-4b-Q4_0.gguf", "diffusion"), QWEN_TE, VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "4"] + BAJA_VRAM, "gb": 5.3, "vram_min": 4,
        "nota": "4 pasos: el más rápido de los modernos. Licencia Apache 2.0.",
    },
    "flux2-klein-4b-q8": {
        "tipo": "imagen", "nombre": "FLUX.2 klein 4B · Q8_0", "de": "Black Forest Labs",
        "archivos": [("leejet/FLUX.2-klein-4B-GGUF", "flux-2-klein-4b-Q8_0.gguf", "diffusion"), QWEN_TE, VAE_FLUX2],
        "args": ["--cfg-scale", "1.0", "--steps", "4"] + BAJA_VRAM, "gb": 7.1, "vram_min": 6,
        "nota": "Calidad casi completa de klein; para la 3060.",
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
}

# Lo que se pone en la cola la primera vez, según la VRAM de la máquina
COLA_BASE = ["whisper-small", "whisper-large-v3-turbo-q5", "flux2-klein-4b-q4", "z-image-turbo-q3", "sdxl-turbo"]
COLA_6GB = ["whisper-large-v3-turbo", "flux2-klein-4b-q8", "z-image-turbo-q4"]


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
    elif a[:1] == ["--json"]:
        print(json.dumps(CATALOGO, ensure_ascii=False))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
