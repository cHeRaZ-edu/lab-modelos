#!/usr/bin/env python3
"""Fichas de modelos: de dónde viene cada uno (linaje), para qué lo hicieron y qué es.

Saca los datos del model card de Hugging Face y los guarda en fichas.json:
- linaje: GGUF -> modelo original -> modelo base (p. ej. Bonsai 2 9B <- Qwen3.5-9B)
- tipos: chat, visión, audio, código, razonamiento, agente, médico... (según tags y nombre)
- propósito: los primeros párrafos del model card del modelo original
- licencia, arquitectura, parámetros, contexto, fecha

Uso:  python3 fichas.py           -> crea fichas para lo que está en cola/hechos y aún no tiene
      python3 fichas.py --todas   -> rehace todas
      python3 fichas.py --mapa    -> solo actualiza qué archivo .gguf es de qué repo (sin red)
      python3 fichas.py AUTOR/REPO -> imprime la ficha de un repo (sin guardar)
"""
import fnmatch
import json
import os
import re
import sys
import time
import urllib.request

LAB = os.path.expanduser("~/lab")
COLA = os.path.join(LAB, "cola.txt")
HECHOS = os.path.join(LAB, "hechos.txt")
BENCH = os.path.join(LAB, "bench.csv")
FICHAS = os.path.join(LAB, "fichas.json")
HF = "https://huggingface.co"

# (etiqueta, patrón buscado en tags + pipeline + nombres)
TIPOS = [
    ("visión", r"image-text-to-text|vision|(^|[-_/ ])vl([-_ ]|$)|vlm|multimodal|video-text"),
    ("audio", r"audio|speech|asr|tts|any-to-any|omni"),
    ("imagen", r"text-to-image|image-generation|diffusion"),
    ("código", r"code|coder|coding|programming"),
    ("razonamiento", r"reasoning|thinking|(^|[-_ ])r1([-_ ]|$)"),
    ("agente", r"agent|tool[-_ ]?use|function[-_ ]?calling|tool[-_ ]?calling"),
    ("médico", r"medical|medgemma|clinical|biomed|(^|[-_/])med"),
    ("matemáticas", r"(^|[-_ ])math"),
    ("traducción", r"translat|traduc|multilingual|nllb|madlad|seamless|(^|[-_ ])mt([-_ ]|$)"),
    ("embeddings", r"embedding|sentence-similarity|feature-extraction|rerank"),
    ("en dispositivo", r"on-device|edge|mobile|executorch"),
]


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lab-modelos/1.0"})
    if os.environ.get("HF_TOKEN"):
        req.add_header("Authorization", f"Bearer {os.environ['HF_TOKEN']}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lab-modelos/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def info(repo):
    return get_json(f"{HF}/api/models/{repo}")


def bases(inf):
    """[(relación, repo)] según los tags base_model:REL:REPO y el cardData."""
    salida = []
    for t in inf.get("tags", []):
        m = re.match(r"^base_model:([a-z_]+):(.+/.+)$", t)
        if m:
            salida.append((m.group(1), m.group(2)))
    bm = (inf.get("cardData") or {}).get("base_model")
    for r in ([bm] if isinstance(bm, str) else (bm or [])):
        if isinstance(r, str) and "/" in r and r not in [x[1] for x in salida]:
            salida.append(("base", r))
    orden = {"quantized": 0, "finetune": 1, "distillation": 2, "base": 3, "merge": 4, "adapter": 5}
    return sorted(salida, key=lambda x: orden.get(x[0], 9))


def linaje(repo, inf0, maximo=5):
    cadena = [{"repo": repo, "rel": "este"}]
    vistos, inf = {repo}, inf0
    for _ in range(maximo):
        bs = [b for b in bases(inf) if b[1] not in vistos]
        if not bs:
            break
        rel, sig = bs[0]
        cadena.append({"repo": sig, "rel": rel})
        vistos.add(sig)
        try:
            inf = info(sig)
        except Exception:
            break
    return cadena


def limpiar_readme(texto, maximo=700):
    texto = re.sub(r"^---\n.*?\n---\n", "", texto, flags=re.S)            # front matter
    texto = re.sub(r"<[^>]+>", " ", texto)                                 # html
    texto = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", texto)                     # imágenes
    texto = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", texto)                 # links -> texto
    parrafos = []
    for bloque in re.split(r"\n\s*\n", texto):
        b = bloque.strip()
        if not b or b.startswith(("#", "|", "```", ">", "-", "*", "<")) or len(b) < 60:
            continue
        if re.search(r"(huggingface\.co|discord|license|citation|@misc|ollama run|pip install)", b, re.I):
            continue
        parrafos.append(re.sub(r"\s+", " ", b))
        if sum(len(p) for p in parrafos) >= maximo:
            break
    s = " ".join(parrafos)
    return (s[:maximo].rsplit(" ", 1)[0] + "…") if len(s) > maximo else s


def tipos_de(texto):
    t = texto.lower()
    encontrados = [nombre for nombre, pat in TIPOS if re.search(pat, t)]
    if not set(encontrados) & {"imagen", "embeddings"}:
        encontrados.insert(0, "chat")
    return encontrados


def ficha(repo):
    i0 = info(repo)
    cadena = linaje(repo, i0)
    # el "modelo" es el que hizo el creador: si este repo es un GGUF, su primer ancestro
    es_gguf = repo.lower().endswith("gguf") or "gguf" in i0.get("tags", [])
    modelo, inf_modelo = repo, i0
    if es_gguf and len(cadena) > 1:
        modelo = cadena[1]["repo"]
        try:
            inf_modelo = info(modelo)
        except Exception:
            inf_modelo = {}
    tags = set(i0.get("tags", [])) | set(inf_modelo.get("tags", [])) | \
        set((inf_modelo.get("cardData") or {}).get("tags") or [])
    tags = {t for t in tags if not t.startswith(("base_model:", "region:", "endpoints", "dataset:"))}
    pipeline = inf_modelo.get("pipeline_tag") or i0.get("pipeline_tag") or ""
    texto_tipos = " ".join(sorted(tags) + [pipeline, repo, modelo])
    desc = ""
    for r in (modelo, repo):
        try:
            desc = limpiar_readme(get_text(f"{HF}/{r}/raw/main/README.md"))
        except Exception:
            desc = ""
        if desc:
            break
    gg = i0.get("gguf") or {}
    params = gg.get("total") or (inf_modelo.get("safetensors") or {}).get("total")
    lic = (inf_modelo.get("cardData") or {}).get("license") or (i0.get("cardData") or {}).get("license") or \
        next((t.split(":", 1)[1] for t in tags if t.startswith("license:")), "")
    raiz = cadena[-1]["repo"]
    # de qué modelo de OTRO creador deriva (p. ej. Bonsai de PrismML <- Qwen de Alibaba)
    autor = modelo.split("/")[0].lower()
    idx = next((i for i, p in enumerate(cadena) if p["repo"] == modelo), 0)
    deriva = next((p for p in cadena[idx + 1:] if p["repo"].split("/")[0].lower() != autor), None)
    return {
        "repo": repo,
        "modelo": modelo,
        "autor": modelo.split("/")[0],
        "raiz": raiz,
        "deriva_de": deriva["repo"] if deriva else "",
        "deriva_rel": deriva["rel"] if deriva else "",
        "linaje": cadena,
        "tipos": tipos_de(texto_tipos),
        "pipeline": pipeline,
        "licencia": lic,
        "arquitectura": gg.get("architecture") or "",
        "params_b": round(params / 1e9, 2) if params else None,
        "contexto": gg.get("context_length"),
        "creado": (inf_modelo.get("createdAt") or i0.get("createdAt") or "")[:10],
        "descripcion": desc,
        "url": f"{HF}/{modelo}",
        "actualizado": time.strftime("%F %R"),
    }


SUITES_TEXTO = ["trabajo", "instrucciones", "contexto", "agente", "codigo", "razonamiento", "traduccion"]
# tipos que estas pruebas NO pueden medir: se marcan "no evaluado" en vez de descartar el modelo
NO_EVALUABLE = ["audio", "médico", "imagen", "embeddings", "matemáticas"]
ESPECIALIDAD = {"visión": "vision", "código": "codigo", "razonamiento": "razonamiento",
                "agente": "agente", "matemáticas": "razonamiento", "traducción": "traduccion"}


def suites_para(tipos):
    """Qué suites le tocan a un modelo según su ficha. Todo modelo de chat hace las de texto;
    uno de embeddings no conversa, así que no le toca ninguna aunque traiga otras etiquetas."""
    tipos = tipos or ["chat"]
    if "embeddings" in tipos or "chat" not in tipos:
        return []
    suites = list(SUITES_TEXTO)
    if "visión" in tipos:
        suites.append("vision")
    return suites


def ficha_de_repo(repo):
    """La ficha guardada o, si no hay, la pide en el momento (sin fallar si no hay red)."""
    d = leer_fichas()
    if repo in d["por_repo"]:
        return d["por_repo"][repo]
    try:
        f = ficha(repo)
        d["por_repo"][repo] = f
        guardar(d)
        return f
    except Exception:
        return {}


def leer_fichas():
    try:
        with open(FICHAS) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("por_repo", {})
    d.setdefault("archivos", {})
    return d


def guardar(d):
    tmp = FICHAS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FICHAS)


def entradas():
    """[(repo, patrón)] de la cola y de lo ya probado (sin los 'local')."""
    salida = []
    for ruta in (COLA, HECHOS):
        if not os.path.exists(ruta):
            continue
        for l in open(ruta):
            l = l.strip()
            if not l or l.startswith("#"):
                continue
            p = [x.strip() for x in l.split("|")]
            if len(p) >= 2 and p[0] and p[0] != "local" and (p[0], p[1]) not in salida:
                salida.append((p[0], p[1]))
    return salida


def actualizar_mapa(d):
    archivos = set()
    if os.path.exists(BENCH):
        for l in list(open(BENCH))[1:]:
            p = l.split(",")
            if len(p) > 1:
                archivos.add(p[1])
    ents = entradas()
    for a in archivos:
        exacto = [repo for repo, pt in ents if os.path.basename(pt) == a]
        if exacto:
            d["archivos"][a] = exacto[0]
            continue
        # entre patrones que coinciden, gana el más específico (más letras fijas)
        cand = [(len(os.path.basename(pt).replace("*", "")), repo) for repo, pt in ents
                if fnmatch.fnmatch(a, os.path.basename(pt))]
        if cand:
            d["archivos"][a] = max(cand)[1]


def main():
    args = sys.argv[1:]
    if args[:1] == ["--suites"]:
        # uso en lab.sh:  read -r SUITES RAZONA < <(fichas.py --suites REPO)
        tipos = ficha_de_repo(args[1]).get("tipos") if len(args) > 1 and "/" in args[1] else None
        tipos = tipos or ["chat"]
        # "-" = no hay suites que le apliquen (embeddings, solo imagen): lab.sh lo salta sin descargarlo
        print(",".join(suites_para(tipos)) or "-", 1 if "razonamiento" in tipos else 0)
        return
    if args and "/" in args[0]:
        print(json.dumps(ficha(args[0]), ensure_ascii=False, indent=1))
        return
    d = leer_fichas()
    if "--mapa" not in args:
        todas = "--todas" in args
        for repo, _ in entradas():
            if repo in d["por_repo"] and not todas:
                continue
            try:
                d["por_repo"][repo] = ficha(repo)
                f = d["por_repo"][repo]
                print(f"  ficha: {repo} -> {', '.join(f['tipos'])} | origen {f['raiz']}")
            except Exception as e:
                print(f"  aviso: sin ficha para {repo}: {e}")
            time.sleep(0.3)
    actualizar_mapa(d)
    guardar(d)


if __name__ == "__main__":
    main()
