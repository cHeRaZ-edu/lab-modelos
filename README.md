# lab-modelos

Laboratorio desatendido para probar modelos de lenguaje locales (GGUF / llama.cpp) en una máquina modesta.
Pensado para una Dell Inspiron 5577 con **GTX 1050 4 GB + 24 GB de RAM**, pero sirve en cualquier Linux con llama.cpp.

- Cada noche (o cuando quieras) toma los modelos de la cola, los descarga, mide su velocidad y les corre
  7 pruebas con calificación automática (sin otro LLM de juez).
- Los candidatos llegan solos: búsqueda en Hugging Face, cualquier `.gguf` que dejes en `~/models`, o a mano.
- Modelos de hasta 3.3 GB van completos a la GPU; los más grandes (MoE tipo 35B-A3B) se reparten GPU + RAM.
- Panel web en el puerto **8090** para ver qué está probando, resultados, cola y hardware.
- **Ficha de cada modelo** (desde su model card en Hugging Face): para qué lo hicieron, de qué modelo deriva
  (p. ej. Bonsai 2 9B ← Qwen3.5-9B), tipo (chat, visión, código, agente…), licencia, arquitectura y parámetros.
  Un modelo que reprueba estas pruebas no es "malo": puede estar hecho para otra cosa (visión, audio, medicina).

## Pruebas

| Tarea | Qué mide | Cómo se califica |
|---|---|---|
| `extraer_json` | Sacar datos de un correo de cotización | 7 campos exactos |
| `contar_log` | Contar un log de nginx "a ojo" | números exactos |
| `log_script` | Escribir el comando awk que cuenta el log | se ejecuta de verdad |
| `php_fix` | Corregir una función PHP con bugs | 5 casos en `php` real |
| `clasificar` | Clasificar 12 archivos por tipo | 12 aciertos |
| `sql` | Consulta de requisiciones | se ejecuta en SQLite |
| `tool_call` | Agente en 2 pasos (elegir herramienta, ruta, usar resultado) | 3 checks |

## Archivos

| Archivo | Qué hace |
|---|---|
| `lab.sh` | La corrida: cola → descarga → servidor → velocidad → pruebas → reporte |
| `pruebas.py` | Las 7 pruebas contra un llama-server (API OpenAI) |
| `velocidad.py` | Mide prompt y generación (t/s) en el servidor |
| `descubrir.py` | Busca GGUF nuevos en Hugging Face y los agrega a la cola |
| `reporte.py` | Genera `REPORTE.md` y el resumen corto |
| `fichas.py` | Linaje, propósito y tipo de cada modelo desde Hugging Face (`fichas.json`) |
| `panel.py` | Panel web (solo Python estándar) |
| `instalar.sh` | sudoers limitado, timer nocturno y servicio del panel |
| `cola.ejemplo.txt` | Cola inicial (se copia a `cola.txt`) |
| `PARA-OPENCODE.md` | Instrucciones para que un agente use el lab |

Los datos de cada máquina (`cola.txt`, resultados, logs, respuestas) no van al repo (ver `.gitignore`).

## Requisitos

- llama.cpp compilado en `~/llama.cpp/build/bin` (con CUDA si hay GPU NVIDIA)
- Servicio `llama-server` de systemd (el modelo "de producción"; se detiene mientras se prueba)
- CLI de Hugging Face en `~/.venvs/hf`: `python3 -m venv ~/.venvs/hf && ~/.venvs/hf/bin/pip install "huggingface_hub[cli]"`
- `php-cli`, `jq`, `curl`

## Instalación

```bash
git clone https://github.com/cHeRaZ-edu/lab-modelos ~/lab
sudo ~/lab/instalar.sh
```

Si ya tienes una carpeta `~/lab` con datos, conviértela en el repo sin perderlos:

```bash
cd ~/lab
git init -b main
git remote add origin https://github.com/cHeRaZ-edu/lab-modelos
git fetch origin
git reset --hard origin/main      # reemplaza los scripts; cola.txt y resultados se quedan
sudo ./instalar.sh
```

## Uso

- Panel: `http://IP-DE-LA-MAQUINA:8090`, con botón "Correr ahora", cola, ranking y "Copiar resumen".
- Formato de `cola.txt`: `repo_hf | archivo_o_patrón | flags_extra`, por ejemplo
  `unsloth/Qwen3.5-4B-GGUF | Qwen3.5-4B-Q4_K_M.gguf |`.
- Actualizar: `cd ~/lab && git pull && sudo systemctl restart lab-panel`.
- Ajustes: variables al inicio de `lab.sh` (tamaño GPU, contexto, tiempo máximo) y de `descubrir.py`
  (publicadores, tamaños máximos, candidatos por noche).

> El panel no tiene contraseña: úsalo solo en tu red local o por Tailscale.
