#!/usr/bin/env python3
"""Busca en Hugging Face modelos GGUF nuevos para la Dell (GTX 1050 4GB + 24GB RAM).

No depende de una lista fija: revisa los repos recientes de publicadores confiables, elige el
archivo con la mejor cuantización que quepa y evita duplicados y modelos ya probados.
- Densos: hasta MAX_GB_DENSO (los que pasan de ~3.3 GB se reparten GPU+RAM, más lentos).
- MoE (p. ej. 35B-A3B): hasta MAX_GB_MOE, porque solo activan unos pocos B por token.

Uso:  python3 descubrir.py            -> agrega candidatos a cola.txt
      python3 descubrir.py --dry-run  -> solo muestra lo que agregaría
      python3 descubrir.py --json     -> lista de candidatos en JSON (para el panel)
"""
import fnmatch
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

LAB = os.path.expanduser("~/lab")
COLA = os.path.join(LAB, "cola.txt")
HECHOS = os.path.join(LAB, "hechos.txt")
BENCH = os.path.join(LAB, "bench.csv")

# ---- configuración ----
AUTORES = [
    "unsloth", "bartowski", "ggml-org", "lmstudio-community",
    "LiquidAI", "prism-ml", "Qwen", "google", "ibm-granite", "mistralai",
    "microsoft", "HuggingFaceTB", "nvidia", "openbmb", "allenai", "Nanbeige",
]
DIAS = 60                # solo repos creados en los últimos N días
# límites según la máquina (lab.sh los exporta desde equipo.py; estos son los de la Dell si se corre suelto)
MAX_GB_DENSO = float(os.environ.get("MAX_GB_DENSO") or 6.0)   # densos: ~1.5x la VRAM
MAX_GB_MOE = float(os.environ.get("MAX_GB_MOE") or 20.0)      # MoE: ~85% de la RAM
MIN_GB = 0.3
MAX_NUEVOS = 4           # cuántos candidatos agregar por corrida
POR_AUTOR = 40
QUANTS = ["Q4_K_M", "UD-Q4_K_XL", "Q4_K_S", "IQ4_XS", "MXFP4", "Q4_0", "Q2_0", "Q3_K_M", "IQ3_M"]
EXCLUIR = re.compile(
    r"image|omni|med|medical|bio|legal|finance|embed|rerank|guard|tts|asr|whisper|speech|audio|ocr|diffusion|"
    r"-base\b|base-gguf|abliterat|uncensor|heretic|nsfw|roleplay|rp-|draft|mtp|eagle",
    re.I)
ES_MOE = re.compile(r"\d+(\.\d+)?b-a\d+(\.\d+)?b|[-_]moe\b|gpt-oss|mixtral", re.I)
API = "https://huggingface.co/api"


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lab-modelos/1.0"})
    tok = os.environ.get("HF_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def clave_modelo(repo):
    """Nombre base normalizado, para no probar el mismo modelo de dos publicadores."""
    nombre = repo.split("/")[-1].lower()
    nombre = re.sub(r"[-_.]?gguf$", "", nombre)
    nombre = re.sub(r"^(ibm-granite|google|qwen|mistralai|microsoft|liquidai|nvidia|openai|"
                    r"huggingfacetb|openbmb|allenai|nanbeige|meta-llama)[_-]", "", nombre)
    nombre = re.sub(r"[-_](it|instruct|chat)(?=[-_]|$)", "", nombre)
    nombre = re.sub(r"[-_](qat|imatrix|i1|lco)(?=[-_]|$)", "", nombre)
    nombre = re.sub(r"[-_](ud-)?(i?q\d(_[a-z0-9]+)*|mxfp4|f16|bf16)(?=[-_]|$)", "", nombre)
    return re.sub(r"[^a-z0-9.]", "", nombre)


def limite_gb(repo):
    return MAX_GB_MOE if ES_MOE.search(repo) else MAX_GB_DENSO


def ya_conocidos():
    claves, archivos = set(), set()
    for ruta in (COLA, HECHOS):
        if os.path.exists(ruta):
            for linea in open(ruta):
                linea = linea.strip()
                if not linea or linea.startswith("#"):
                    continue
                partes = [p.strip() for p in linea.split("|")]
                if partes[0] != "local":
                    claves.add(clave_modelo(partes[0]))
                if len(partes) > 1:
                    archivos.add(os.path.basename(partes[1]).lower())
    if os.path.exists(BENCH):
        for linea in list(open(BENCH))[1:]:
            partes = linea.split(",")
            if len(partes) > 1:
                archivos.add(partes[1].lower())
    return claves, archivos


def archivos_gguf(repo):
    """Lista [(ruta, GB)] de .gguf útiles del repo (sin mmproj, mtp ni partes extra)."""
    arbol = get_json(f"{API}/models/{repo}/tree/main?recursive=true")
    salida = []
    for f in arbol:
        ruta = f.get("path", "")
        if f.get("type") != "file" or not ruta.lower().endswith(".gguf"):
            continue
        base = os.path.basename(ruta).lower()
        if "mmproj" in base or "mtp" in base or "draft" in base or re.search(r"-\d{5}-of-\d{5}", base):
            continue
        tam = (f.get("lfs") or {}).get("size") or f.get("size") or 0
        salida.append((ruta, tam / 1024 ** 3))
    return salida


def elegir_archivo(repo):
    """Regresa (ruta, gb) del mejor .gguf que quepa, o None."""
    ggufs = archivos_gguf(repo)
    tope = limite_gb(repo)
    for q in QUANTS:
        for ruta, gb in ggufs:
            if re.search(r"(^|[-_.])" + re.escape(q) + r"([-_.]|$)", os.path.basename(ruta), re.I) \
                    and MIN_GB <= gb <= tope:
                return ruta, gb
    return None


def verificar(repo, patron):
    """Para el panel: ¿existe el repo y qué archivos coinciden con el patrón?"""
    ggufs = archivos_gguf(repo)
    coinciden = [{"archivo": r, "gb": round(g, 2)} for r, g in ggufs
                 if fnmatch.fnmatch(r, patron) or fnmatch.fnmatch(os.path.basename(r), patron)]
    sugerido = elegir_archivo(repo)
    return {
        "repo": repo,
        "moe": bool(ES_MOE.search(repo)),
        "coinciden": coinciden,
        "todos": [{"archivo": r, "gb": round(g, 2)} for r, g in ggufs][:40],
        "sugerido": {"archivo": sugerido[0], "gb": round(sugerido[1], 2)} if sugerido else None,
    }


def resolver(repo, patron):
    """Archivo exacto (ruta dentro del repo) que corresponde a un patrón con * DE ESE REPO.
    Así '*Q4_K_M*' nunca agarra un .gguf de otro modelo que ya esté en ~/models."""
    p = patron.lower()
    m = [(r, g) for r, g in archivos_gguf(repo)
         if fnmatch.fnmatch(r.lower(), p) or fnmatch.fnmatch(os.path.basename(r).lower(), p)]
    if not m:
        return None

    def orden(x):
        base = os.path.basename(x[0])
        for i, q in enumerate(QUANTS):
            if re.search(r"(^|[-_.])" + re.escape(q) + r"([-_.]|$)", base, re.I):
                return (i, x[1])
        return (len(QUANTS), x[1])
    return sorted(m, key=orden)[0][0]


def candidatos_repos():
    limite = datetime.now(timezone.utc) - timedelta(days=DIAS)
    vistos = {}
    for autor in AUTORES:
        q = urllib.parse.urlencode({"author": autor, "search": "gguf", "sort": "createdAt",
                                    "direction": "-1", "limit": POR_AUTOR})
        try:
            repos = get_json(f"{API}/models?{q}")
        except Exception as e:
            print(f"  aviso: no pude listar {autor}: {e}", file=sys.stderr)
            continue
        for r in repos:
            repo = r.get("id") or r.get("modelId")
            creado = r.get("createdAt") or ""
            if not repo or EXCLUIR.search(repo):
                continue
            try:
                if datetime.fromisoformat(creado.replace("Z", "+00:00")) < limite:
                    continue
            except ValueError:
                continue
            c = clave_modelo(repo)
            previo = vistos.get(c)
            if not previo or r.get("downloads", 0) > previo["downloads"]:
                vistos[c] = {"repo": repo, "downloads": r.get("downloads", 0), "creado": creado[:10]}
        time.sleep(0.3)
    return sorted(vistos.items(), key=lambda kv: -kv[1]["downloads"])


def lista_candidatos(maximo=MAX_NUEVOS):
    claves, archivos = ya_conocidos()
    nuevos = []
    for clave, info in candidatos_repos():
        if len(nuevos) >= maximo:
            break
        if clave in claves:
            continue
        try:
            elegido = elegir_archivo(info["repo"])
        except Exception as e:
            print(f"  aviso: no pude revisar {info['repo']}: {e}", file=sys.stderr)
            continue
        if not elegido:
            continue
        ruta, gb = elegido
        if os.path.basename(ruta).lower() in archivos:
            continue
        claves.add(clave)
        nuevos.append({"repo": info["repo"], "archivo": ruta, "gb": round(gb, 2),
                       "descargas": info["downloads"], "creado": info["creado"],
                       "moe": bool(ES_MOE.search(info["repo"]))})
    return nuevos


def agregar_a_cola(items, etiqueta="auto"):
    with open(COLA, "a") as f:
        f.write(f"\n# --- {etiqueta} {time.strftime('%F')} ---\n")
        for it in items:
            f.write(f"{it['repo']} | {it['archivo']} |\n")


def main():
    if len(sys.argv) >= 4 and sys.argv[1] == "--resolver":       # lo usa lab.sh
        r = resolver(sys.argv[2], sys.argv[3])
        if not r:
            sys.exit(1)
        print(r)
        return
    if "--json" in sys.argv:
        print(json.dumps(lista_candidatos(maximo=12), ensure_ascii=False))
        return
    dry = "--dry-run" in sys.argv
    print(f"[{time.strftime('%F %T')}] descubriendo candidatos (últimos {DIAS} días, "
          f"densos ≤ {MAX_GB_DENSO} GB, MoE ≤ {MAX_GB_MOE} GB)...")
    nuevos = lista_candidatos()
    for it in nuevos:
        tipo = "MoE" if it["moe"] else "denso"
        print(f"  + {it['repo']} | {it['archivo']} ({it['gb']:.2f} GB, {tipo}, "
              f"{it['descargas']} descargas, {it['creado']})")
    if not nuevos:
        print("  nada nuevo que agregar")
        return
    if dry:
        print("  (dry-run: no se escribió nada)")
        return
    agregar_a_cola(nuevos)
    print(f"  {len(nuevos)} agregados a cola.txt")


if __name__ == "__main__":
    main()
