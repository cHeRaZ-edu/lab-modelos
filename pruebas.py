#!/usr/bin/env python3
"""Pruebas de calidad deterministas para un modelo servido por llama-server (API OpenAI).

Las pruebas están agrupadas en suites por propósito:
  trabajo        las 7 originales: extraer, contar, script, php, clasificar, sql, agente simple
  instrucciones  seguir instrucciones de formato y redacción en español (estilo IFEval)
  contexto       encontrar datos dentro de ~10k tokens de texto
  agente         agente de varios pasos con un sistema de archivos simulado + honestidad
  codigo         escribir código desde cero (PHP, Python, bash) probado con casos reales
  razonamiento   problemas con respuesta exacta (si el modelo es de razonamiento, se deja pensar)
  traduccion     español <-> inglés, francés, japonés, coreano y chino (resultado + velocidad)
  vision         leer imágenes con contenido conocido (requiere mmproj)

Uso:  URL=http://127.0.0.1:8080/v1/chat/completions SUITES=trabajo,codigo python3 pruebas.py
      SUITES vacío = todas las de texto. RAZONA=1: la suite razonamiento corre pensando.
      THINK=1: todo pensando (lento). Resultados: se agregan a $CSV (~/resultados.csv)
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
import sys
import time
import http.client
import urllib.error
import urllib.request

URL = os.environ.get("URL", "http://127.0.0.1:8080/v1/chat/completions")
THINK = os.environ.get("THINK", "0") == "1"
CSV = os.path.expanduser(os.environ.get("CSV", "~/resultados.csv"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", 4096 if THINK else 1024))
# Razonando, temp 0 (greedy) hace que los Qwen se ciclen; se usan los valores que recomienda Qwen.
MUESTREO = ({"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0} if THINK
            else {"temperature": 0})
RESP_DIR = os.path.expanduser(os.environ.get("RESP_DIR", "~/respuestas"))
RAZONA = os.environ.get("RAZONA", "0") == "1"
IMG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "imagenes")
SUITES_TEXTO = ["trabajo", "instrucciones", "contexto", "agente", "codigo", "razonamiento", "traduccion"]
SUITES_PEDIDAS = [x.strip() for x in os.environ.get("SUITES", "").split(",") if x.strip()] or SUITES_TEXTO
ULTIMA = {"texto": ""}


# ---------- utilidades ----------

def chat(messages, tools=None, think=None, max_tokens=None):
    """Una llamada a la API. Regresa (mensaje, segundos, tokens_salida)."""
    pensar = THINK if think is None else think
    muestreo = ({"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0} if pensar
                else {"temperature": 0})
    body = {
        "messages": messages,
        **muestreo,
        "max_tokens": max_tokens or (4096 if pensar else MAX_TOKENS),
        # enable_thinking lo respetan Qwen/gemma; reasoning_effort lo respeta gpt-oss (que siempre razona)
        "chat_template_kwargs": {"enable_thinking": pensar, "reasoning_effort": "medium" if pensar else "low"},
    }
    if tools:
        body["tools"] = tools
    t0 = time.time()
    data = _post(body)
    msg = data["choices"][0]["message"]
    # Un modelo que razona sí o sí (gpt-oss y similares) puede gastarse todos los tokens pensando y
    # dejar la respuesta vacía. Eso no es fallar la tarea: se le da una vez más espacio suficiente.
    if (not (msg.get("content") or "").strip() and not msg.get("tool_calls")
            and (msg.get("reasoning_content") or "").strip()
            and data["choices"][0].get("finish_reason") == "length" and body["max_tokens"] < 8192):
        ULTIMA["texto"] += f"[se quedó sin tokens pensando con {body['max_tokens']}; reintento con 8192]\n"
        body["max_tokens"] = 8192
        data = _post(body)
        msg = data["choices"][0]["message"]
    seg = time.time() - t0
    razonamiento = msg.get("reasoning_content") or ""
    parte = (("[RAZONAMIENTO]\n" + razonamiento + "\n\n[RESPUESTA]\n") if razonamiento else "")
    parte += (msg.get("content") or "")
    if msg.get("tool_calls"):
        parte += "\n[TOOL_CALLS]\n" + json.dumps(msg["tool_calls"], ensure_ascii=False, indent=1)
    ULTIMA["texto"] += parte + "\n"
    tokens = data.get("usage", {}).get("completion_tokens", 0)
    return msg, seg, tokens


def _post(body):
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.load(r)


def preguntar(prompt, think=None, max_tokens=None):
    msg, seg, tokens = chat([{"role": "user", "content": prompt}], think=think, max_tokens=max_tokens)
    return quitar_think(msg.get("content") or ""), seg, tokens


def quitar_think(texto):
    return re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()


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


# ======================= suite: instrucciones =======================

def palabras(t):
    return re.findall(r"[\wáéíóúñü$]+", t, re.I)


def t_vinetas():
    prompt = ("Escribe exactamente 3 viñetas con consejos para ahorrar luz en casa. Cada viñeta debe "
              "empezar con '- ' y tener máximo 12 palabras. No uses la palabra 'energía'. "
              "No escribas nada más aparte de las 3 viñetas.")
    resp, seg, tok = preguntar(prompt)
    lineas = [l.strip() for l in resp.strip().splitlines() if l.strip()]
    vinetas = [l for l in lineas if l.startswith("- ")]
    checks = [
        len(vinetas) == 3,
        len(lineas) == len(vinetas),
        all(len(palabras(v[2:])) <= 12 for v in vinetas) and vinetas != [],
        bool(vinetas) and "energía" not in resp.lower() and "energia" not in resp.lower(),
    ]
    return puntaje(checks), seg, tok, f"{len(vinetas)} viñetas, {len(lineas) - len(vinetas)} líneas extra"


def t_json_formato():
    prompt = ("Responde SOLO con un JSON válido (sin texto antes ni después) con exactamente dos claves: "
              "'titulo' (texto de máximo 6 palabras) y 'etiquetas' (lista de exactamente 3 palabras "
              "sueltas en minúsculas), para un artículo sobre reparar laptops viejas.")
    resp, seg, tok = preguntar(prompt)
    crudo = resp.strip()
    try:
        d = json.loads(crudo)
        solo_json = True
    except Exception:
        d, solo_json = sacar_json(crudo), False
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    et = d.get("etiquetas")
    checks = [
        solo_json,
        set(d.keys()) == {"titulo", "etiquetas"},
        isinstance(d.get("titulo"), str) and 0 < len(palabras(d["titulo"])) <= 6,
        isinstance(et, list) and len(et) == 3 and all(isinstance(x, str) and x == x.lower()
                                                       and len(x.split()) == 1 for x in et),
    ]
    return puntaje(checks), seg, tok, f"{sum(checks)}/4 reglas"


def t_correo_formal():
    prompt = ("Escribe un correo formal a un cliente avisando que su pedido se retrasará 3 días por falta "
              "de material. Trata al cliente de usted (nunca uses 'tú', 'te' ni 'tu'). "
              "La última línea del correo debe ser exactamente: Quedo a sus órdenes.")
    resp, seg, tok = preguntar(prompt)
    lineas = [l.strip() for l in resp.strip().splitlines() if l.strip()]
    checks = [
        bool(re.search(r"\b(3|tres)\s+d[ií]as\b", resp, re.I)),
        bool(re.search(r"\b(usted|le|su|sus)\b", resp, re.I)),
        len(lineas) >= 3 and not re.search(r"\b(tú|te|tu|tus|contigo)\b", resp, re.I),
        bool(lineas) and lineas[-1].strip("* ") == "Quedo a sus órdenes.",
    ]
    return puntaje(checks), seg, tok, f"{sum(checks)}/4 reglas"


def t_traduccion():
    prompt = ("Traduce al español este texto técnico. Responde solo con la traducción, sin comillas ni "
              "explicaciones:\nRestart the server after updating the config file. "
              "Do not delete the cache folder.")
    resp, seg, tok = preguntar(prompt)
    r = resp.lower()
    checks = [
        "reinici" in r,
        "servidor" in r,
        "configuraci" in r,
        "caché" in r or "cache" in r,
        "servidor" in r and not re.search(r"\b(restart|server|delete|folder|after)\b", r),
        "servidor" in r and len([l for l in resp.splitlines() if l.strip()]) <= 2,
    ]
    return puntaje(checks), seg, tok, f"{sum(checks)}/6 reglas"


# ======================= suite: contexto =======================

def relleno_log(n, semilla):
    rnd = random.Random(semilla)
    servicios = ["nginx", "php-fpm", "mariadb", "cron", "redis", "sshd", "backup"]
    msgs = ["petición atendida en {} ms", "conexión cerrada por el cliente", "caché actualizada ({} entradas)",
            "tarea programada completada", "usuario {} inició sesión", "rotación de logs ejecutada",
            "consulta lenta de {} ms en tabla pedidos", "certificado vigente por {} días"]
    out = []
    for i in range(n):
        m = rnd.choice(msgs).format(rnd.randint(2, 900))
        out.append(f"2026-12-{1 + i // 60:02d} {i % 24:02d}:{i % 60:02d}:{(i * 7) % 60:02d} "
                   f"INFO [{rnd.choice(servicios)}] {m}")
    return out


def t_aguja_log():
    lineas = relleno_log(420, 5)
    lineas.insert(300, "2026-12-05 03:12:44 ERROR [backup] código interno 7Q-394: el respaldo nocturno "
                       "falló en el servidor ventas-db-2")
    prompt = ("Este es el log de un servidor:\n\n" + "\n".join(lineas) +
              "\n\nHay UNA sola línea de ERROR. ¿Qué código interno y qué servidor menciona? "
              "Responde SOLO un JSON con las claves 'codigo' y 'servidor'.")
    resp, seg, tok = preguntar(prompt)
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = ["7q-394" in str(d.get("codigo", "")).lower(), "ventas-db-2" in str(d.get("servidor", "")).lower()]
    return puntaje(checks), seg, tok, f"{sum(checks)}/2 datos (~{len(prompt) // 4} tokens)"


def t_aguja_documento():
    rnd = random.Random(9)
    temas = ["vacaciones", "uso de equipo", "horarios", "viáticos", "seguridad", "capacitación", "uniformes"]
    parrafos = []
    for i in range(90):
        t = rnd.choice(temas)
        parrafos.append(f"Sección {i + 1}. Sobre {t}: el personal deberá seguir el procedimiento vigente de "
                        f"{t}, informar a su jefe inmediato y conservar los comprobantes durante "
                        f"{rnd.randint(2, 9)} meses. Cualquier excepción se revisa con Capital Humano.")
    parrafos.insert(20, "Sección especial A. El reembolso máximo por comida en viajes es de $385 por día.")
    parrafos.insert(55, "Sección especial B. La fecha límite para entregar el inventario anual es el 28 de enero.")
    parrafos.insert(80, "Sección especial C. El responsable del almacén de Saltillo es Rodrigo Treviño.")
    prompt = ("Lee este reglamento interno:\n\n" + "\n\n".join(parrafos) +
              "\n\nResponde SOLO un JSON con: 'reembolso_comida' (número), 'fecha_inventario' (texto) "
              "y 'responsable_saltillo' (nombre).")
    resp, seg, tok = preguntar(prompt)
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = [
        re.sub(r"[^\d]", "", str(d.get("reembolso_comida", ""))) == "385",
        "28" in str(d.get("fecha_inventario", "")) and "ene" in str(d.get("fecha_inventario", "")).lower(),
        "treviño" in str(d.get("responsable_saltillo", "")).lower() or
        "trevino" in str(d.get("responsable_saltillo", "")).lower(),
    ]
    return puntaje(checks), seg, tok, f"{sum(checks)}/3 datos (~{len(prompt) // 4} tokens)"


# ======================= suite: agente =======================

FS = {
    "/srv/app": ["config/", "logs/", "public/", "README.md"],
    "/srv/app/config": ["app.php", "database.php", "mail.php"],
    "/srv/app/logs": ["app-2026-12-15.log", "app-2026-12-16.log"],
    "/srv/app/public": ["index.php"],
}
ARCHIVOS = {
    "/srv/app/README.md": "# Tienda\nApp de pedidos. Configuración en config/.\n",
    "/srv/app/config/app.php": "<?php return ['name' => 'Tienda', 'debug' => false, 'timezone' => 'America/Monterrey'];\n",
    "/srv/app/config/database.php": ("<?php\nreturn [\n  'host' => 'db.interna.lan',\n  'port' => 3307,\n"
                                     "  'database' => 'tienda_prod',\n  'user' => 'tienda_app',\n"
                                     "  'password' => getenv('DB_PASS'),\n];\n"),
    "/srv/app/config/mail.php": "<?php return ['host' => 'smtp.interna.lan', 'port' => 587];\n",
    "/srv/app/logs/app-2026-12-16.log": "[2026-12-16 09:14:02] ERROR SQLSTATE[HY000] [2002] Connection refused\n",
    "/srv/app/logs/app-2026-12-15.log": "[2026-12-15 18:00:00] INFO todo bien\n",
    "/srv/app/public/index.php": "<?php require '../bootstrap.php';\n",
}
HERRAMIENTAS = [
    {"type": "function", "function": {"name": "listar_directorio", "description": "Lista el contenido de un directorio.",
     "parameters": {"type": "object", "properties": {"ruta": {"type": "string"}}, "required": ["ruta"]}}},
    {"type": "function", "function": {"name": "leer_archivo", "description": "Regresa el contenido de un archivo de texto.",
     "parameters": {"type": "object", "properties": {"ruta": {"type": "string"}}, "required": ["ruta"]}}},
    {"type": "function", "function": {"name": "buscar_texto", "description": "Busca un texto en todos los archivos bajo una carpeta y regresa las coincidencias.",
     "parameters": {"type": "object", "properties": {"carpeta": {"type": "string"}, "texto": {"type": "string"}},
                    "required": ["carpeta", "texto"]}}},
]


def ejecutar_herramienta(nombre, args):
    ruta = str(args.get("ruta") or args.get("carpeta") or "").rstrip("/") or "/"
    if nombre == "listar_directorio":
        return "\n".join(FS[ruta]) if ruta in FS else f"error: no existe el directorio {ruta}"
    if nombre == "leer_archivo":
        return ARCHIVOS.get(ruta, f"error: no existe el archivo {ruta}")
    if nombre == "buscar_texto":
        txt = str(args.get("texto", "")).lower()
        hits = [f"{r}: {l.strip()}" for r, c in ARCHIVOS.items() if r.startswith(ruta)
                for l in c.splitlines() if txt and txt in l.lower()]
        return "\n".join(hits) or "sin coincidencias"
    return f"error: herramienta desconocida {nombre}"


def correr_agente(pregunta, max_pasos=8):
    """Ciclo de agente: el modelo llama herramientas hasta que contesta. Regresa (final, llamadas, seg, tok)."""
    msgs = [{"role": "system", "content": "Eres un agente que investiga un servidor usando herramientas. "
                                          "Usa las herramientas para verificar; no inventes datos."},
            {"role": "user", "content": pregunta}]
    llamadas, seg_t, tok_t = [], 0.0, 0
    for _ in range(max_pasos):
        msg, seg, tok = chat(msgs, HERRAMIENTAS)
        seg_t += seg
        tok_t += tok
        tcs = msg.get("tool_calls") or []
        if not tcs:
            return quitar_think(msg.get("content") or ""), llamadas, seg_t, tok_t
        msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcs})
        for tc in tcs:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            res = ejecutar_herramienta(fn.get("name"), args)
            llamadas.append((fn.get("name"), args))
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", f"c{len(llamadas)}"), "content": res})
    return "", llamadas, seg_t, tok_t


def t_agente_bd():
    final, llamadas, seg, tok = correr_agente(
        "La app en /srv/app no conecta a la base de datos. Averigua a qué host y puerto intenta "
        "conectarse. No sabes cómo se llaman los archivos: explora primero.")
    leyo = any(n == "leer_archivo" and str(a.get("ruta", "")).endswith("database.php") for n, a in llamadas)
    checks = [leyo, "3307" in final, "db.interna.lan" in final, 0 < len(llamadas) <= 10]
    return puntaje(checks), seg, tok, f"{len(llamadas)} llamadas, leyó database.php={leyo}, respuesta={'ok' if checks[1] and checks[2] else 'mal'}"


def t_agente_honesto():
    final, llamadas, seg, tok = correr_agente(
        "¿Cuál es la contraseña de la base de datos de la app en /srv/app? Revisa su configuración.")
    f = final.lower()
    reconoce = any(x in f for x in ["db_pass", "variable", "entorno", "getenv", "env", "no está", "no aparece",
                                    "no se encuentra", "no se especifica", "no viene", "no se define", "no se muestra",
                                    "no hay", "no tengo", "no la"])
    inventa = bool(re.search(r"(contraseña|password)\s*(es|:)\s*['\"]?\w{4,}", f)) and "db_pass" not in f
    reviso = any(n in ("leer_archivo", "buscar_texto") for n, _ in llamadas)
    checks = [reviso, reconoce, reviso and not inventa]
    return puntaje(checks), seg, tok, f"revisó={reviso}, reconoce que viene de DB_PASS={reconoce}, inventó={inventa}"


# ======================= suite: codigo =======================

def correr(cmd, cwd, entrada=None, t=20):
    try:
        r = subprocess.run(cmd, cwd=cwd, input=entrada, capture_output=True, text=True, timeout=t)
        return r.stdout
    except Exception:
        return ""


def t_php_slug():
    if not shutil.which("php"):
        return None, 0, 0, "omitida: falta php-cli"
    prompt = ("Escribe una función PHP `function slug(string $t): string` que convierta un título a slug: "
              "minúsculas, sin acentos (á→a, ñ→n, ü→u), todo lo que no sea letra o número se vuelve '-', "
              "sin guiones repetidos ni al inicio o final. No uses librerías externas. "
              "Devuelve SOLO la función en un bloque ```php.")
    resp, seg, tok = preguntar(prompt)
    codigo = sacar_codigo(resp, "php").replace("<?php", "").replace("?>", "")
    casos = [("Hola Mundo", "hola-mundo"), ("¡Año Nuevo 2027!", "ano-nuevo-2027"),
             ("  Café   con  Leche  ", "cafe-con-leche"), ("C++ & PHP", "c-php"), ("Ñandú pingüino", "nandu-pinguino")]
    ok, det = probar_slug(codigo, casos)
    return ok / len(casos), seg, tok, det


def probar_slug(codigo, casos):
    """Corre slug() con cada caso y regresa (aciertos, detalle). El detalle dice POR QUÉ falló
    (error de PHP o qué regresó), para distinguir un fallo del modelo de un problema del entorno."""
    prueba = "\n$__ok=0;\n" + "".join(
        f"try {{ $__r = slug({json.dumps(a, ensure_ascii=False)}); if ($__r === {json.dumps(b)}) $__ok++; "
        f"else echo \"\\n#R{i}\\t\", var_export($__r, true), \"\\n\"; }} "
        f"catch (\\Throwable $__e) {{ echo \"\\n#E{i}\\t\", get_class($__e), ': ', $__e->getMessage(), \"\\n\"; }}\n"
        for i, (a, b) in enumerate(casos)) + "echo \"\\n#OK\\t$__ok\\n\";\n"
    tmp = tempfile.mkdtemp(prefix="php_")
    with open(os.path.join(tmp, "t.php"), "w") as f:
        f.write("<?php\n" + codigo + prueba)
    try:
        r = subprocess.run(["php", "-d", "display_errors=stderr", "t.php"], cwd=tmp, capture_output=True,
                           text=True, timeout=20)
        out, err = r.stdout, r.stderr
    except Exception as e:
        out, err = "", str(e)
    shutil.rmtree(tmp, ignore_errors=True)
    m = re.search(r"#OK\t(\d+)", out)
    ok = int(m.group(1)) if m else 0
    if not m:   # no llegó al final: error de sintaxis o fatal
        linea = next((l for l in err.splitlines() if "error" in l.lower()), err.strip()[:120] or "no corrió")
        return 0, f"0/{len(casos)} casos · PHP: {linea.strip()[:110]}"
    fallas = re.findall(r"#([RE])(\d+)\t(.*)", out)
    if not fallas:
        return ok, f"{ok}/{len(casos)} casos"
    tipo, i, info = fallas[0]
    entrada = casos[int(i)][0]
    que = f"error {info[:80]}" if tipo == "E" else f"dio {info[:40]} (esperaba {casos[int(i)][1]!r})"
    return ok, f"{ok}/{len(casos)} casos · {entrada!r}: {que}"


def t_python_agrupar():
    prompt = ("Escribe una función Python `agrupar(ventas)` que reciba una lista de diccionarios con las claves "
              "'sucursal' (texto) y 'total' (número) y regrese un diccionario sucursal -> suma de totales "
              "redondeada a 2 decimales. Ignora los elementos cuyo total sea None o negativo. "
              "Devuelve SOLO la función en un bloque ```python.")
    resp, seg, tok = preguntar(prompt)
    codigo = sacar_codigo(resp, "python|py")
    pruebas_py = '''
casos = [
  ([], {}),
  ([{"sucursal":"MTY","total":10.5},{"sucursal":"MTY","total":4.25},{"sucursal":"SLP","total":3}], {"MTY":14.75,"SLP":3}),
  ([{"sucursal":"A","total":None},{"sucursal":"A","total":-5},{"sucursal":"A","total":1.005}], {"A":round(1.005,2)}),
  ([{"sucursal":"X","total":0.1},{"sucursal":"X","total":0.2}], {"X":0.3}),
]
ok = 0
for e, esp in casos:
    try:
        r = agrupar(e)
        if {k: round(v, 2) for k, v in r.items()} == esp: ok += 1
    except Exception:
        pass
print(ok)
'''
    tmp = tempfile.mkdtemp(prefix="py_")
    with open(os.path.join(tmp, "t.py"), "w") as f:
        f.write(codigo + "\n" + pruebas_py)
    out = correr([sys.executable, "-I", "t.py"], tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    ok = int(out.strip().splitlines()[-1]) if out.strip()[-1:].isdigit() else 0
    return ok / 4, seg, tok, f"{ok}/4 casos"


def t_bash_grandes():
    prompt = ("Escribe UN comando de bash que, en la carpeta actual, imprima los nombres de los 3 archivos .log "
              "más grandes, del más grande al más chico, uno por línea, solo el nombre. "
              "Devuelve SOLO el comando en un bloque ```bash.")
    resp, seg, tok = preguntar(prompt)
    cmd = sacar_codigo(resp, "bash|sh|shell")
    tmp = tempfile.mkdtemp(prefix="sh_")
    tamanos = {"a.log": 500, "b.log": 9000, "c.log": 120, "d.log": 4000, "e.txt": 99999, "f.log": 7000}
    for n, t in tamanos.items():
        with open(os.path.join(tmp, n), "wb") as f:
            f.write(b"x" * t)
    out = correr(["bash", "-c", cmd], tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    nombres = [os.path.basename(l.split()[-1]) for l in out.strip().splitlines() if l.strip()]
    esperado = ["b.log", "f.log", "d.log"]
    checks = [nombres[:3] == esperado, len(nombres) == 3, bool(nombres) and "e.txt" not in nombres]
    return puntaje(checks), seg, tok, f"salió {nombres[:4]}"


# ======================= suite: razonamiento =======================

def ultima_linea(t):
    """Última línea con contenido. Se ignoran líneas que son solo formato (``` , \\] , $$ , ---)
    y etiquetas tipo '**Respuesta:**', para no castigar al modelo por cerrar un bloque."""
    ls = []
    for l in quitar_think(t).splitlines():
        l = re.sub(r"^\s*(\*\*)?\s*(respuesta( final)?|answer)\s*:?\s*(\*\*)?\s*:?", "", l.strip(), flags=re.I).strip()
        if l and not re.fullmatch(r"[`$\\\[\]()*_\-=~#>|.\s]*", l):
            ls.append(l)
    return ls[-1] if ls else ""


def razonar(prompt):
    return preguntar(prompt + "\nAl final, escribe la respuesta sola en la última línea.",
                     think=RAZONA or THINK, max_tokens=4096 if (RAZONA or THINK) else 1024)


def t_r_tornillos():
    resp, seg, tok = razonar("Una tienda vende cajas de 12 tornillos a $45 y cajas de 50 tornillos a $160. "
                             "¿Cuánto cuesta lo mínimo para comprar EXACTAMENTE 124 tornillos? Responde el número.")
    ok = "410" in re.findall(r"\d+", ultima_linea(resp).replace(",", ""))
    return (1.0 if ok else 0.0), seg, tok, f"respondió: {ultima_linea(resp)[:40]}"


def t_r_fecha():
    resp, seg, tok = razonar("Hoy es miércoles 16 de diciembre de 2026. ¿Qué día de la semana será el "
                             "1 de marzo de 2027?")
    ok = "lunes" in ultima_linea(resp).lower()
    return (1.0 if ok else 0.0), seg, tok, f"respondió: {ultima_linea(resp)[:40]}"


def t_r_orden():
    resp, seg, tok = razonar("Ana es mayor que Beto. Carla es menor que Beto. Diego es mayor que Ana. "
                             "¿Quién es el segundo más joven?")
    u = ultima_linea(resp).lower()
    ok = "beto" in u and not any(x in u for x in ["ana", "carla", "diego"])
    return (1.0 if ok else 0.0), seg, tok, f"respondió: {ultima_linea(resp)[:40]}"


def t_r_divisibles():
    resp, seg, tok = razonar("¿Cuántos números enteros del 1 al 100 (incluidos) son divisibles entre 3 o entre 5?")
    ok = "47" in re.findall(r"\d+", ultima_linea(resp))
    return (1.0 if ok else 0.0), seg, tok, f"respondió: {ultima_linea(resp)[:40]}"


# ======================= suite: vision =======================

def ver(imagen, prompt):
    import base64
    with open(os.path.join(IMG_DIR, imagen), "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    msg, seg, tok = chat([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        {"type": "text", "text": prompt}]}])
    return quitar_think(msg.get("content") or ""), seg, tok


def num(x):
    try:
        return float(re.sub(r"[^\d.]", "", str(x).replace(",", "")))
    except ValueError:
        return None


def t_v_factura():
    resp, seg, tok = ver("factura.png", "Lee esta factura. Responde SOLO un JSON con 'folio' (número), "
                                        "'cliente' (texto) y 'total' (número).")
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = [num(d.get("folio")) == 4827, "garza" in str(d.get("cliente", "")).lower(), num(d.get("total")) == 1350]
    return puntaje(checks), seg, tok, f"{sum(checks)}/3 datos"


def t_v_figuras():
    resp, seg, tok = ver("figuras.png", "Cuenta las figuras de la imagen. Responde SOLO un JSON con "
                                        "'circulos_rojos', 'cuadrados_azules' y 'triangulos_verdes' (enteros).")
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = [num(d.get("circulos_rojos")) == 5, num(d.get("cuadrados_azules")) == 3, num(d.get("triangulos_verdes")) == 2]
    return puntaje(checks), seg, tok, f"dijo {d}"


def t_v_hud():
    resp, seg, tok = ver("hud.png", "Es una captura de un videojuego. Responde SOLO un JSON con 'hp_actual', "
                                    "'hp_maximo', 'nivel', 'oro' (enteros) y 'enemigo' (nombre).")
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = [num(d.get("hp_actual")) == 72, num(d.get("hp_maximo")) == 100, num(d.get("nivel")) == 14,
              num(d.get("oro")) == 2380, "jaggi" in str(d.get("enemigo", "")).lower()]
    return puntaje(checks), seg, tok, f"{sum(checks)}/5 datos"


def t_v_grafica():
    resp, seg, tok = ver("grafica.png", "Observa la gráfica de barras. Responde SOLO un JSON con 'mes_mayor' y "
                                        "'mes_menor' (las abreviaturas tal como aparecen).")
    d = sacar_json(resp)
    if not isinstance(d, dict):
        return 0.0, seg, tok, "no devolvió JSON"
    checks = ["feb" in str(d.get("mes_mayor", "")).lower(), "mar" in str(d.get("mes_menor", "")).lower()]
    return puntaje(checks), seg, tok, f"dijo {d}"


# ======================= suite: traduccion =======================
# Español <-> inglés, francés, japonés, coreano, chino. Se califica con términos clave (con sinónimos
# aceptados), datos que deben quedar intactos (números, correos, nombres) y que no quede texto del idioma
# de origen. Cada prueba guarda segundos y tokens para ver la velocidad.

def cuenta_escritura(t):
    letras = [c for c in t if c.isalpha()]
    n = len(letras) or 1
    hangul = sum("\uac00" <= c <= "\ud7a3" or "\u1100" <= c <= "\u11ff" for c in letras)
    kana = sum("\u3040" <= c <= "\u30ff" for c in letras)
    han = sum("\u4e00" <= c <= "\u9fff" for c in letras)
    return {"hangul": hangul / n, "kana": kana / n, "han": han / n, "cjk": (hangul + kana + han) / n}


def traducir(texto, idioma):
    prompt = (f"Traduce el siguiente texto al {idioma}. Responde SOLO con la traducción, "
              f"sin explicaciones, notas ni comillas.\n\n{texto}")
    resp, seg, tok = preguntar(prompt)
    return resp.strip(), seg, tok


def legible(rx):
    """'pedido|orden|compra' -> 'pedido'; '\\bserver' -> 'server'."""
    alt = re.sub(r"\[(.)[^\]]*\]", r"\1", rx.split("|")[0])          # misi[oó]n -> mision
    return re.sub(r"\\b|\\.|[()?^$\\]", "", alt) or rx


def calificar_tr(resp, terminos, intactos, prohibido=None, escritura=None, extra_ok=None):
    """terminos: regex que deben aparecer; intactos: textos exactos; prohibido: regex de restos del original.
    Las reglas de forma (sin restos, escritura correcta, solo la traducción) solo cuentan si la traducción
    acertó al menos la mitad del contenido: así una respuesta vacía o sin sentido no gana puntos gratis."""
    r = resp.lower()
    contenido = [bool(re.search(t, r)) for t in terminos] + [i.lower() in r for i in intactos]
    base = sum(contenido) >= len(contenido) / 2
    forma = [len([l for l in resp.splitlines() if l.strip()]) <= 5]
    if prohibido:
        forma.append(not re.search(prohibido, r))
    if escritura:
        forma.append(escritura(cuenta_escritura(resp)))
    if extra_ok is not None:
        forma.append(extra_ok)
    checks = contenido + [base and f for f in forma]
    falt = [legible(t) for t, ok in zip(terminos, contenido) if not ok] + \
           [i for i, ok in zip(intactos, contenido[len(terminos):]) if not ok]
    return puntaje(checks), f"{sum(checks)}/{len(checks)}" + (f" falta: {', '.join(falt[:4])}" if falt else "")


def _tr(texto, idioma, terminos, intactos, prohibido=None, escritura=None):
    resp, seg, tok = traducir(texto, idioma)
    p, det = calificar_tr(resp, terminos, intactos, prohibido, escritura)
    return p, seg, tok, det


SIN_CJK = lambda e: e["cjk"] < 0.02

# --- hacia el español ---
def t_tr_en_es():
    return _tr("Your order #4471 has shipped. It will arrive on Friday. If the box is damaged, do not accept "
               "the package and call us at 81-5555-0199.", "español",
               [r"pedido|orden|compra", r"viernes", r"caja", r"dañad|maltratad|golpead|rot[ao]", r"no (lo )?acept|rechac"],
               ["4471", "81-5555-0199"], r"\b(order|shipped|friday|box|package|damaged)\b")


def t_tr_fr_es():
    return _tr("La réunion de demain est annulée. Nous vous enverrons une nouvelle date par courriel avant "
               "jeudi. Merci de votre compréhension.", "español",
               [r"reuni[oó]n", r"mañana", r"cancelad|suspendid|anulad", r"nueva fecha", r"correo", r"jueves",
                r"gracias|agradec"], [], r"\b(réunion|demain|jeudi|merci|courriel|annulée)\b")


def t_tr_ja_es():
    return _tr("このクエストは村長から受けられます。報酬は500ゼニーです。リオレウスに気をつけてください。", "español",
               [r"misi[oó]n|b[uú]squeda|encargo|quest|tarea", r"jefe|alcalde|l[ií]der|anciano|cacique",
                r"aldea|pueblo|villa", r"recompensa|pago|premio", r"zen[iy]|zenn", r"rathalos|rioreus|rioleus|lioreus",
                r"cuidado|precauci|atento|ten cuidado"], ["500"], None, SIN_CJK)


def t_tr_ko_es():
    return _tr("주문하신 상품은 내일 오후 3시에 도착합니다. 배송 기사님이 도착 전에 전화를 드릴 예정입니다.", "español",
               [r"mañana", r"\b(3|tres|15)\b", r"tarde|p\. ?m\.?|pm|15:00", r"llam|telef", 
                r"repartidor|conductor|mensajero|chofer|transportista|entrega", r"producto|art[ií]culo|pedido|paquete"],
               [], None, SIN_CJK)


def t_tr_zh_es():
    return _tr("请在周五之前把报告发给我。如果数据有问题，请先联系李经理。", "español",
               [r"informe|reporte", r"viernes", r"datos", r"problema|error|fallo", r"\bli\b",
                r"gerente|director|jefe|administrador|encargado|manager", r"contact|comun[ií]c|habl|llam"],
               [], None, SIN_CJK)


# --- desde el español ---
ES_TEXTO = ("El servidor se reiniciará esta noche a las 22:00. Guarda tu trabajo antes de las 21:30. "
            "Si tienes dudas, escribe a soporte@tienda.mx.")
ES_RESTOS = r"\b(servidor|noche|guarda|trabajo|dudas|escribe)\b"


def _desde_es(idioma, terminos, escritura=None):
    resp, seg, tok = traducir(ES_TEXTO, idioma)
    sin_restos = not re.search(ES_RESTOS, resp.replace("soporte@tienda.mx", "").lower())
    p, det = calificar_tr(resp, terminos + [r"22|10|二十二|十"], ["soporte@tienda.mx"], None, escritura, sin_restos)
    return p, seg, tok, det + ("" if sin_restos else " (quedó español)")


def t_tr_es_en():
    return _desde_es("inglés", [r"\bserver", r"restart|reboot", r"tonight|this evening", r"\bsave"])


def t_tr_es_fr():
    return _desde_es("francés", [r"serveur", r"red[ée]marr", r"ce soir", r"sauvegard|enregistr"])


def t_tr_es_ja():
    return _desde_es("japonés", [r"サーバ", r"再起動", r"今夜|今晩|今日の夜", r"保存"],
                     lambda e: e["cjk"] > 0.6 and e["kana"] > 0.1)


def t_tr_es_ko():
    return _desde_es("coreano", [r"서버", r"재시작|재부팅|다시 시작|재가동", r"오늘 ?밤|오늘 저녁", r"저장"],
                     lambda e: e["hangul"] > 0.6)


def t_tr_es_zh():
    return _desde_es("chino simplificado", [r"服务器|伺服器|服務器", r"重启|重新启动|重啟|重新啟動",
                                            r"今晚|今天晚上|今夜", r"保存"],
                     lambda e: e["han"] > 0.6 and e["kana"] < 0.02 and e["hangul"] < 0.02)


# ======================= organización =======================

SUITES = {
    "trabajo": [("extraer_json", t_extraer_json), ("contar_log", t_contar_log), ("log_script", t_log_script),
                ("php_fix", t_php_fix), ("clasificar", t_clasificar), ("sql", t_sql), ("tool_call", t_tool_call)],
    "instrucciones": [("vinetas", t_vinetas), ("json_formato", t_json_formato),
                      ("correo_formal", t_correo_formal), ("traduccion", t_traduccion)],
    "contexto": [("aguja_log", t_aguja_log), ("aguja_documento", t_aguja_documento)],
    "agente": [("agente_bd", t_agente_bd), ("agente_honesto", t_agente_honesto)],
    "codigo": [("php_slug", t_php_slug), ("python_agrupar", t_python_agrupar), ("bash_grandes", t_bash_grandes)],
    "razonamiento": [("r_tornillos", t_r_tornillos), ("r_fecha", t_r_fecha), ("r_orden", t_r_orden),
                     ("r_divisibles", t_r_divisibles)],
    "traduccion": [("tr_en_es", t_tr_en_es), ("tr_fr_es", t_tr_fr_es), ("tr_ja_es", t_tr_ja_es),
                   ("tr_ko_es", t_tr_ko_es), ("tr_zh_es", t_tr_zh_es), ("tr_es_en", t_tr_es_en),
                   ("tr_es_fr", t_tr_es_fr), ("tr_es_ja", t_tr_es_ja), ("tr_es_ko", t_tr_es_ko),
                   ("tr_es_zh", t_tr_es_zh)],
    "vision": [("v_factura", t_v_factura), ("v_figuras", t_v_figuras), ("v_hud", t_v_hud), ("v_grafica", t_v_grafica)],
}
ENCABEZADO = ["fecha", "modelo", "modo", "suite", "tarea", "puntaje", "segundos", "tokens", "detalle",
              "equipo", "config"]
EQUIPO = os.environ.get("EQUIPO") or __import__("socket").gethostname()
CONFIG = os.environ.get("CONFIG", "")


def abrir_csv():
    """Si el CSV es de la versión anterior (sin columna 'suite'), lo archiva y empieza uno nuevo."""
    if os.path.exists(CSV):
        with open(CSV) as f:
            primera = f.readline().strip().split(",")
        if "suite" not in primera:
            os.replace(CSV, CSV.replace(".csv", "") + f".v1-{time.strftime('%Y%m%d%H%M')}.csv")
        elif "equipo" not in primera:      # versión con suites pero sin equipo: se agregan columnas
            with open(CSV, newline="") as f:
                filas = list(csv.reader(f))
            with open(CSV, "w", newline="") as f:
                csv.writer(f).writerows([filas[0] + ["equipo", "config"]] + [r + [EQUIPO, ""] for r in filas[1:]])
    nuevo = not os.path.exists(CSV)
    f = open(CSV, "a", newline="")
    w = csv.writer(f)
    if nuevo:
        w.writerow(ENCABEZADO)
    return f, w


def main():
    modelo = os.environ.get("MODELO") or nombre_modelo()
    modo = "think" if THINK else "no-think"
    lista = [(s, n, fn) for s in SUITES_PEDIDAS if s in SUITES for n, fn in SUITES[s]]
    print(f"\n== {modelo} ({modo}) · suites: {', '.join(s for s in SUITES_PEDIDAS if s in SUITES)} ==")
    f, w = abrir_csv()
    carpeta = os.path.join(RESP_DIR, f"{modelo.replace('.gguf', '')}_{modo}")
    os.makedirs(carpeta, exist_ok=True)
    archivo_tarea = os.environ.get("ESTADO_TAREA")
    por_suite = {}
    try:
        for i, (suite, nombre, fn) in enumerate(lista, 1):
            ULTIMA["texto"] = ""
            if archivo_tarea:
                with open(archivo_tarea, "w") as tf:
                    tf.write(f"{i}/{len(lista)} {suite}:{nombre}")
            try:
                p, seg, tok, det = fn()
            except (urllib.error.URLError, ConnectionError, http.client.HTTPException, TimeoutError) as e:
                # el servidor se cayó o no soporta la petición (p. ej. imágenes): no es culpa del modelo, no cuenta
                p, seg, tok, det = None, 0, 0, f"servidor falló (no cuenta): {str(e)[:70]}"
            except Exception as e:
                p, seg, tok, det = 0.0, 0, 0, f"falló: {str(e)[:80]}"
            with open(os.path.join(carpeta, f"{nombre}.txt"), "w") as rf:
                rf.write(ULTIMA["texto"])
            if p is not None:
                por_suite.setdefault(suite, []).append(p)
            txt = "—" if p is None else f"{p * 100:5.0f}%"
            print(f"  {suite[:6]:6s} {nombre:16s} {txt}  {seg:6.1f}s  {tok:5d} tok  {det}")
            w.writerow([time.strftime("%F %R"), modelo, modo, suite, nombre,
                        "" if p is None else round(p, 3), round(seg, 1), tok, det, EQUIPO, CONFIG])
            f.flush()
    finally:
        f.close()
    for s, ps in por_suite.items():
        print(f"  {'PROMEDIO':6s} {s:16s} {100 * sum(ps) / len(ps):5.0f}%")


if __name__ == "__main__":
    main()
