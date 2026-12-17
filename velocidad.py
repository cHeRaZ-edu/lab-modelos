#!/usr/bin/env python3
"""Mide velocidad real de un llama-server: ~600 tokens de prompt y 128 de generación.
Uso: python3 velocidad.py http://127.0.0.1:8081   -> imprime "prompt_t/s generación_t/s"
"""
import json
import sys
import urllib.request

base = sys.argv[1].rstrip("/")
texto = "El servidor registra eventos de acceso, errores y tiempos de respuesta. " * 50
body = {"prompt": texto + "\nResume lo anterior.", "n_predict": 128, "ignore_eos": True,
        "cache_prompt": False, "temperature": 0}
try:
    req = urllib.request.Request(base + "/completion", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        t = json.load(r).get("timings", {})
    pp, tg = t.get("prompt_per_second"), t.get("predicted_per_second")
    print(f"{pp:.1f}" if pp else "NA", f"{tg:.1f}" if tg else "NA")
except Exception:
    print("NA NA")
