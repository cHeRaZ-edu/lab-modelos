#!/usr/bin/env python3
"""Rehace los audios de prueba de voz a texto (necesita espeak-ng y ffmpeg).
Son voces sintéticas: robóticas pero con texto EXACTO conocido, para medir errores de palabras."""
import json, os, subprocess
import numpy as np
AQUI = os.path.dirname(os.path.abspath(__file__))
AUDIOS = {
    "es_servidor":  {"idioma": "es", "voz": "es-419", "vel": 160, "texto": "El servidor de la tienda se reinicia todos los lunes por la noche."},
    "es_reporte":   {"idioma": "es", "voz": "es-419", "vel": 160, "texto": "Por favor envíame el reporte de ventas antes del viernes."},
    "es_rapido":    {"idioma": "es", "voz": "es-419", "vel": 230, "texto": "La cacería empieza en el bosque cuando el monstruo baja del volcán."},
    "es_ruido":     {"idioma": "es", "voz": "es", "vel": 160, "ruido_db": 10, "texto": "Necesitamos revisar la base de datos porque el sistema está muy lento."},
    "en_backup":    {"idioma": "en", "voz": "en-us", "vel": 160, "texto": "Please restart the database server after the backup finishes."},
}
for nombre, a in AUDIOS.items():
    crudo = os.path.join(AQUI, f"{nombre}.crudo.wav")
    final = os.path.join(AQUI, f"{nombre}.wav")
    subprocess.run(["espeak-ng", "-v", a["voz"], "-s", str(a["vel"]), "-w", crudo, a["texto"]], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", crudo, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", final], check=True)
    os.remove(crudo)
    if a.get("ruido_db"):
        import wave
        with wave.open(final) as w:
            p = w.getparams(); x = np.frombuffer(w.readframes(p.nframes), dtype=np.int16).astype(np.float32)
        rng = np.random.default_rng(7)
        potencia = np.mean(x ** 2) / (10 ** (a["ruido_db"] / 10))
        y = np.clip(x + rng.normal(0, np.sqrt(potencia), x.shape), -32768, 32767).astype(np.int16)
        with wave.open(final, "wb") as w:
            w.setparams(p); w.writeframes(y.tobytes())
with open(os.path.join(AQUI, "textos.json"), "w") as f:
    json.dump({k: {"idioma": v["idioma"], "texto": v["texto"]} for k, v in AUDIOS.items()}, f, ensure_ascii=False, indent=1)
print("listo")
