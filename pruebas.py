#!/usr/bin/env python3
"""Pruebas de calidad deterministas para un modelo servido por llama-server (API OpenAI).

Uso:  URL=http://127.0.0.1:8080/v1/chat/completions python3 pruebas.py
      THINK=1 para dejar que el modelo razone (si su plantilla lo soporta).
Resultados: se imprimen y se agregan a ~/resultados.csv
"""
import csv
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.request

URL = os.environ.get("URL", "http://127.0.0.1:8080/v1/chat/completions")
THINK = os.environ.get("THINK", "0") == "1"
CSV = os.path.expanduser(os.environ.get("CSV", "~/resultados.csv"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", 4096 if THINK else 1024))
# Razonando, temp 0 (greedy) hace que los Qwen se ciclen; se usan los valores que recomienda Qwen.
MUESTREO = ({"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0} if THINK
            else {"temperature": 0})
RESP_DIR = os.path.expanduser(os.environ.get("RESP_DIR", "~/respuestas"))
ULTIMA = {"texto": ""}


# ---------- utilidades ----------

def chat(messages, tools=None):
    """Una llamada a la API. Regresa (mensaje, segundos, tokens_salida)."""
    body = {
        "messages": messages,
        **MUESTREO,
        "max_tokens": MAX_TOKENS,
        "chat_template_kwargs": {"enable_thinking": THINK},
    }
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=900) as r:
        data = json.load(r)
    seg = time.time() - t0
    msg = data["choices"][0]["message"]
    razonamiento = msg.get("reasoning_content") or ""
    parte = (("[RAZONAMIENTO]\n" + razonamiento + "\n\n[RESPUESTA]\n") if razonamiento else "")
    parte += (msg.get("content") or "")
    if msg.get("tool_calls"):
        parte += "\n[TOOL_CALLS]\n" + json.dumps(msg["tool_calls"], ensure_ascii=False, indent=1)
    ULTIMA["texto"] += parte + "\n"
    tokens = data.get("usage", {}).get("completion_tokens", 0)
    return msg, seg, tokens


def preguntar(prompt):
    msg, seg, tokens = chat([{"role": "user", "content": prompt}])
    return msg.get("content") or "", seg, tokens


def nombre_modelo():
    base = URL.split("/v1/")[0]
    try:
        with urllib.request.urlopen(base + "/v1/models", timeout=10) as r:
            mid = json.load(r)["data"][0]["id"]
        return os.path.basename(mid)
    except Exception:
        return "desconocido"


def sacar_json(texto):
    texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
    m = re.search(r"```(?:json)?\s*(.*?)```", texto, flags=re.S)
    if m:
        texto = m.group(1)
    ini = min([i for i in (texto.find("{"), texto.find("[")) if i != -1], default=-1)
    if ini == -1:
        return None
    fin = max(texto.rfind("}"), texto.rfind("]"))
    try:
        return json.loads(texto[ini:fin + 1])
    except Exception:
        return None


def sacar_codigo(texto, lenguaje):
    texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
    m = re.search(r"```(?:" + lenguaje + r")?\s*(.*?)```", texto, flags=re.S | re.I)
    return (m.group(1) if m else texto).strip()


def puntaje(checks):
    return sum(1 for c in checks if c) / len(checks)


# ---------- tareas ----------

def t_extraer_json():
    prompt = (
        "Extrae los datos de este correo y devuelve SOLO un JSON con las claves: "
        "nombre, empresa, correo, telefono (solo dígitos), "
        "productos (lista de objetos {cantidad: entero, descripcion: texto}), "
        "fecha_limite (formato YYYY-MM-DD, el año es 2026).\n\n"
        "Correo:\n"
        "Hola, soy Laura Méndez de Ferretería El Tornillo. Necesito cotizar 12 cajas de "
        "tornillos de 3/8 y 5 rollos de cable calibre 12. Mi correo es "
        "laura.mendez@eltornillo.mx y mi teléfono 81 2345 6789. Lo necesito antes del "
        "23 de diciembre. Facturar a nombre de Ferretería El Tornillo SA de CV."
    )
    resp, seg, tok = preguntar(prompt)
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON válido"
    prods = d.get("productos") or []
    cants = sorted(int(p.get("cantidad", -1)) for p in prods if isinstance(p, dict)
                   and str(p.get("cantidad", "")).lstrip("-").isdigit())
    checks = [
        str(d.get("nombre", "")).strip() == "Laura Méndez",
        "tornillo" in str(d.get("empresa", "")).lower(),
        str(d.get("correo", "")).strip() == "laura.mendez@eltornillo.mx",
        re.sub(r"\D", "", str(d.get("telefono", ""))) == "8123456789",
        len(prods) == 2,
        cants == [5, 12],
        str(d.get("fecha_limite", "")).strip() == "2026-12-23",
    ]
    return puntaje(checks), seg, tok, f"{sum(checks)}/{len(checks)} campos"


def generar_log():
    rnd = random.Random(2)
    ips = ["10.0.0.5", "10.0.0.8", "192.168.1.20", "172.16.0.3"]
    rutas = ["/", "/login", "/api/pedidos", "/img/logo.png", "/admin"]
    lineas, conteo, errores_ip = [], {"200": 0, "404": 0, "500": 0}, {}
    for i in range(40):
        ip, ruta = rnd.choice(ips), rnd.choice(rutas)
        cod = rnd.choices(["200", "404", "500"], weights=[6, 2, 2])[0]
        conteo[cod] += 1
        if cod == "500":
            errores_ip[ip] = errores_ip.get(ip, 0) + 1
        lineas.append(f'{ip} - - [16/Dec/2026:10:{i:02d}:00 -0600] "GET {ruta} HTTP/1.1" {cod} 512 "-" "Mozilla/5.0"')
    top = sorted(errores_ip.items(), key=lambda x: -x[1])
    ip_top = top[0][0] if top and (len(top) == 1 or top[0][1] > top[1][1]) else None
    return lineas, conteo, ip_top


def t_contar_log():
    lineas, conteo, ip_top = generar_log()
    prompt = (
        "Cuenta las peticiones de este log de nginx por código de estado y di qué IP tiene "
        "más errores 500. Devuelve SOLO un JSON con las claves \"200\", \"404\", \"500\" "
        "(enteros) e \"ip_mas_500\" (texto).\n\n" + "\n".join(lineas)
    )
    resp, seg, tok = preguntar(prompt)
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON válido"
    checks = [str(d.get(k)) == str(v) for k, v in conteo.items()]
    if ip_top:
        checks.append(str(d.get("ip_mas_500", "")).strip() == ip_top)
    real = ", ".join(f"{k}={v}" for k, v in conteo.items())
    return puntaje(checks), seg, tok, f"{sum(checks)}/{len(checks)} (real: {real}, ip={ip_top})"


def t_php_fix():
    if not shutil.which("php"):
        return None, 0, 0, "omitida: falta php-cli"
    prompt = (
        "Esta función PHP debe ordenar los números, quitar el menor y el mayor, y regresar "
        "el promedio del resto. Si hay menos de 3 números debe regresar 0.0. Tiene errores. "
        "Corrígela y devuelve SOLO el código de la función en un bloque ```php.\n\n"
        "```php\n"
        "function promedio_sin_extremos(array $nums): float {\n"
        "    sort($nums);\n"
        "    $recortado = array_slice($nums, 1, count($nums) - 1);\n"
        "    return array_sum($recortado) / count($recortado);\n"
        "}\n```"
    )
    resp, seg, tok = preguntar(prompt)
    codigo = sacar_codigo(resp, "php").replace("<?php", "").replace("?>", "")
    pruebas = (
        "\n$c = [[[1,2,3,4,100], 3.0], [[5,5,5], 5.0], [[1,2], 0.0], [[], 0.0], [[10,1,4,7], 5.5]];\n"
        "$ok = 0; foreach ($c as [$in, $esp]) { try { if (abs(promedio_sin_extremos($in) - $esp) < 1e-9) $ok++; }"
        " catch (\\Throwable $e) {} }\necho $ok;\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".php", delete=False) as f:
        f.write("<?php\n" + codigo + pruebas)
        ruta = f.name
    try:
        out = subprocess.run(["php", ruta], capture_output=True, text=True, timeout=20)
        ok = int(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else 0
    except Exception:
        ok = 0
    finally:
        os.unlink(ruta)
    return ok / 5, seg, tok, f"{ok}/5 casos de prueba"


def t_clasificar():
    esperado = {
        "cancion_final.mp3": "audio", "podcast_ep3.ogg": "audio",
        "clase_01.mp4": "video", "trailer.mkv": "video",
        "factura_dic.pdf": "documento", "notas.txt": "documento", "reporte.xlsx": "documento",
        "logo.png": "imagen", "foto_viaje.jpg": "imagen",
        "index.php": "codigo", "app.js": "codigo", "main.py": "codigo",
    }
    archivos = list(esperado)
    random.Random(7).shuffle(archivos)
    prompt = (
        "Clasifica cada archivo en una de estas categorías: audio, video, documento, imagen, "
        "codigo. Devuelve SOLO un JSON donde cada clave es el nombre del archivo y el valor "
        "su categoría.\n\n" + "\n".join(archivos)
    )
    resp, seg, tok = preguntar(prompt)
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON válido"
    checks = [str(d.get(a, "")).strip().lower() == c for a, c in esperado.items()]
    return puntaje(checks), seg, tok, f"{sum(checks)}/{len(checks)} archivos"


def t_sql():
    filas = [
        (1, "Monterrey", "2026-12-02", 1500.0, "aprobada"),
        (2, "Monterrey", "2026-12-10", 500.0, "rechazada"),
        (3, "San Luis Potosí", "2026-12-05", 2200.0, "aprobada"),
        (4, "Saltillo", "2026-11-28", 900.0, "aprobada"),
        (5, "Saltillo", "2026-12-15", 300.0, "aprobada"),
        (6, "San Luis Potosí", "2026-12-20", 100.0, "aprobada"),
        (7, "Monterrey", "2027-01-03", 4000.0, "aprobada"),
        (8, "Saltillo", "2026-12-31", 700.0, "pendiente"),
    ]
    prompt = (
        "Hay una tabla que se llama exactamente `requisiciones`, con las columnas: id INTEGER, "
        "sucursal TEXT, fecha TEXT con formato 'YYYY-MM-DD', total REAL, estado TEXT. "
        "Escribe UNA consulta SQL que regrese sucursal y la suma de "
        "total (como total_aprobado) solo de requisiciones con estado 'aprobada' de diciembre "
        "de 2026, ordenada de mayor a menor total_aprobado. Usa SQL estándar, sin funciones "
        "de fecha. Devuelve SOLO la consulta en un bloque ```sql."
    )
    resp, seg, tok = preguntar(prompt)
    consulta = sacar_codigo(resp, "sql").rstrip(";")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE requisiciones(id INTEGER, sucursal TEXT, fecha TEXT, total REAL, estado TEXT)")
    db.executemany("INSERT INTO requisiciones VALUES (?,?,?,?,?)", filas)
    esperado = [("San Luis Potosí", 2300.0), ("Monterrey", 1500.0), ("Saltillo", 300.0)]
    try:
        res = [(r[0], round(float(r[1]), 2)) for r in db.execute(consulta).fetchall()]
    except Exception as e:
        return 0.0, seg, tok, f"error al ejecutar: {str(e)[:60]}"
    ok = res == esperado
    return (1.0 if ok else 0.0), seg, tok, "correcta" if ok else f"resultado: {res}"


def t_log_script():
    """En vez de contar él, el modelo escribe el comando que cuenta. Se ejecuta de verdad."""
    lineas, conteo, _ = generar_log()
    muestra = "\n".join(lineas[:5])
    prompt = (
        "Tengo un archivo access.log de nginx con líneas como estas:\n\n" + muestra + "\n\n"
        "Escribe UN solo comando de bash (puedes usar awk, grep, cut, sort, uniq) que imprima "
        "cuántas peticiones hay por cada código de estado HTTP, una línea por código. "
        "Devuelve SOLO el comando en un bloque ```bash."
    )
    resp, seg, tok = preguntar(prompt)
    cmd = sacar_codigo(resp, "bash|sh|shell")
    cmd = "\n".join(l for l in cmd.splitlines() if not l.strip().startswith("$ ")) or cmd
    tmp = tempfile.mkdtemp(prefix="logtest_")
    try:
        with open(os.path.join(tmp, "access.log"), "w") as f:
            f.write("\n".join(lineas) + "\n")
        out = subprocess.run(["bash", "-c", cmd], cwd=tmp, capture_output=True,
                             text=True, timeout=15).stdout
    except Exception as e:
        return 0.0, seg, tok, f"error al ejecutar: {str(e)[:60]}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    nums_por_linea = [set(re.findall(r"\d+", l)) for l in out.splitlines()]
    checks = [any({cod, str(n)} <= s for s in nums_por_linea) for cod, n in conteo.items()]
    return puntaje(checks), seg, tok, f"{sum(checks)}/{len(checks)} códigos bien contados"


def t_tool_call():
    """Prueba de agente: debe llamar la herramienta correcta, con el argumento correcto,
    y luego usar el resultado para contestar."""
    tools = [
        {"type": "function", "function": {
            "name": "listar_directorio",
            "description": "Lista los archivos de un directorio.",
            "parameters": {"type": "object", "properties": {
                "ruta": {"type": "string", "description": "Ruta absoluta del directorio"}},
                "required": ["ruta"]}}},
        {"type": "function", "function": {
            "name": "leer_archivo",
            "description": "Regresa el contenido de un archivo de texto.",
            "parameters": {"type": "object", "properties": {
                "ruta": {"type": "string", "description": "Ruta absoluta del archivo"}},
                "required": ["ruta"]}}},
    ]
    ruta = "/var/www/tienda/config/database.php"
    msgs = [{"role": "user", "content":
             f"¿Cómo se llama la base de datos que usa la app? Está configurada en {ruta}. "
             "Usa las herramientas para averiguarlo y contesta solo con el nombre."}]
    msg, seg1, tok1 = chat(msgs, tools)
    llamadas = msg.get("tool_calls") or []
    llamada = llamadas[0] if llamadas else {}
    fn = llamada.get("function", {})
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except Exception:
        args = {}
    c_nombre = fn.get("name") == "leer_archivo"
    c_arg = str(args.get("ruta", "")).strip() == ruta
    c_final = False
    seg2 = tok2 = 0
    if c_nombre:
        contenido = ("<?php\nreturn [\n  'host' => '127.0.0.1',\n  'user' => 'tienda_app',\n"
                     "  'password' => getenv('DB_PASS'),\n  'database' => 'tienda_prod_2026',\n];\n")
        msgs += [
            {"role": "assistant", "content": msg.get("content") or "", "tool_calls": [llamada]},
            {"role": "tool", "tool_call_id": llamada.get("id", "call_0"), "content": contenido},
        ]
        msg2, seg2, tok2 = chat(msgs, tools)
        c_final = "tienda_prod_2026" in (msg2.get("content") or "")
    checks = [c_nombre, c_arg, c_final]
    det = f"herramienta={'ok' if c_nombre else fn.get('name')}, ruta={'ok' if c_arg else 'mal'}, respuesta={'ok' if c_final else 'mal'}"
    return puntaje(checks), seg1 + seg2, tok1 + tok2, det


TAREAS = [
    ("extraer_json", t_extraer_json),
    ("contar_log", t_contar_log),
    ("log_script", t_log_script),
    ("php_fix", t_php_fix),
    ("clasificar", t_clasificar),
    ("sql", t_sql),
    ("tool_call", t_tool_call),
]


def main():
    modelo = os.environ.get("MODELO") or nombre_modelo()
    modo = "think" if THINK else "no-think"
    print(f"\n== {modelo} ({modo}) ==")
    nuevo = not os.path.exists(CSV)
    with open(CSV, "a", newline="") as f:
        w = csv.writer(f)
        if nuevo:
            w.writerow(["fecha", "modelo", "modo", "tarea", "puntaje", "segundos", "tokens", "detalle"])
        carpeta = os.path.join(RESP_DIR, f"{modelo.replace('.gguf', '')}_{modo}")
        os.makedirs(carpeta, exist_ok=True)
        total, n = 0.0, 0
        archivo_tarea = os.environ.get("ESTADO_TAREA")
        for i, (nombre, fn) in enumerate(TAREAS, 1):
            ULTIMA["texto"] = ""
            if archivo_tarea:
                with open(archivo_tarea, "w") as tf:
                    tf.write(f"{i}/{len(TAREAS)} {nombre}")
            try:
                p, seg, tok, det = fn()
            except Exception as e:
                p, seg, tok, det = 0.0, 0, 0, f"falló: {str(e)[:80]}"
            with open(os.path.join(carpeta, f"{nombre}.txt"), "w") as rf:
                rf.write(ULTIMA["texto"])
            if p is not None:
                total += p
                n += 1
            txt = "—" if p is None else f"{p * 100:5.0f}%"
            print(f"  {nombre:14s} {txt}  {seg:6.1f}s  {tok:5d} tok  {det}")
            w.writerow([time.strftime("%F %R"), modelo, modo, nombre,
                        "" if p is None else round(p, 3), round(seg, 1), tok, det])
        if n:
            print(f"  {'PROMEDIO':14s} {total / n * 100:5.0f}%")


if __name__ == "__main__":
    main()
