# lab-modelos

Laboratorio desatendido para probar modelos de lenguaje locales (GGUF / llama.cpp) en una máquina modesta.
Pensado para una Dell Inspiron 5577 con **GTX 1050 4 GB + 24 GB de RAM**, pero sirve en cualquier Linux con llama.cpp.

- Cada noche (o cuando quieras) toma los modelos de la cola, los descarga, mide su velocidad y les corre
  suites de pruebas **según para qué está hecho cada modelo**, con calificación automática (sin otro LLM de juez).
- Los candidatos llegan solos: búsqueda en Hugging Face, cualquier `.gguf` que dejes en `~/models`, o a mano.
- Modelos de hasta 3.3 GB van completos a la GPU; los más grandes (MoE tipo 35B-A3B) se reparten GPU + RAM.
- Panel web en el puerto **8090** para ver qué está probando, resultados, cola y hardware.
- **Ficha de cada modelo** (desde su model card en Hugging Face): para qué lo hicieron, de qué modelo deriva
  (p. ej. Bonsai 2 9B ← Qwen3.5-9B), tipo (chat, visión, código, agente…), licencia, arquitectura y parámetros.
  Un modelo que reprueba estas pruebas no es "malo": puede estar hecho para otra cosa (visión, audio, medicina).

## Pruebas (por suites)

Cada modelo hace las suites que le tocan según su ficha. El puntaje **general** es el promedio de sus suites
(cada suite pesa igual). En el panel y en `REPORTE.md` se ve el perfil completo; ★ marca la suite que
corresponde a lo que el modelo dice ser (visión, código, agente, razonamiento). Lo que estas pruebas no pueden
medir (audio, medicina, embeddings) queda como **no evaluado**, no cuenta en contra.

| Suite | A quién | Pruebas | Cómo se califica |
|---|---|---|---|
| `trabajo` | todos los de chat | extraer JSON de un correo, contar un log de nginx, script awk, arreglar PHP, clasificar archivos, SQL, herramienta en 2 pasos | campos exactos / se ejecuta (php, sqlite, bash) |
| `instrucciones` | todos | 3 viñetas con límite de palabras, JSON con formato exacto, correo formal de "usted" con última línea fija, traducción técnica | reglas verificables (estilo IFEval) |
| `contexto` | todos | encontrar 1 error en un log de ~7k tokens; 3 datos escondidos en un reglamento largo | valores exactos |
| `agente` | todos | investigar `/srv/app` simulado en varios pasos para hallar host/puerto de la BD; decir de dónde sale la contraseña sin inventarla | herramientas usadas + respuesta + honestidad |
| `codigo` | todos | `slug()` en PHP, `agrupar()` en Python, bash de los 3 `.log` más grandes | se ejecutan con casos de prueba |
| `razonamiento` | todos (piensa si su ficha dice "razonamiento") | tornillos (costo mínimo), día de la semana, orden de edades, divisibles entre 3 o 5 | respuesta exacta en la última línea |
| `traduccion` | todos (★ si su ficha dice traducción/multilingüe) | español ↔ inglés, francés, japonés, coreano y chino, ida y vuelta (10 pruebas; incluye un diálogo de juego en japonés) | términos clave con sinónimos, datos intactos (números, correo, nombres), sin restos del idioma original, escritura correcta (hangul/kana/hanzi); se reporta también segundos y t/s |
| `vision` | los que su ficha dice "visión" (el lab baja su `mmproj` solo) | factura, contar figuras, HUD de videojuego, gráfica de barras (`imagenes/`) | valores exactos |

Correr suites a mano: `SUITES=codigo,vision URL=http://127.0.0.1:8080/v1/chat/completions python3 pruebas.py`

## Vuelta automática (cada 2–3 horas, alternando chat y generativos)

`lab-ciclo.timer` despierta cada hora y `ciclo.sh` decide si ya toca:

- Cada `CICLO_HORAS` horas (en `equipo.conf`; default 3). Una vuelta es de **chat** (lab de texto; con
  `AUTO_DESCUBRIR=1` busca modelos nuevos) y la siguiente de **generativos** (lo que falte del catálogo y las
  pruebas nuevas). Si al que le toca no tiene nada, la vuelta se usa para el otro.
- Se salta la vuelta si la GPU está en uso (más de `CICLO_GPU_OCUPADA`%, default 25: estás jugando o chateando)
  y reintenta a la hora siguiente. `CICLO_HORARIO="22-8"` la limita a ese horario.
- El panel muestra cuándo es la próxima y de qué tipo. Log: `~/lab/ciclo.log`.
- Una vuelta ya: `~/lab/ciclo.sh --ya` (o `--ya texto` / `--ya gen`). Apagar: `sudo systemctl disable --now lab-ciclo.timer`.

## Liberar espacio (sin perder resultados)

Botón **🧹 Liberar espacio** en el ranking (lab de texto) y en Resultados (generativos), o desde la terminal:

```bash
python3 ~/lab/limpiar.py              # solo muestra el plan, no borra nada
python3 ~/lab/limpiar.py --aplicar    # lo hace (--solo llm|gen, --pct 40)
```

- Borra **archivos** de modelos ya probados; los resultados, el ranking y la galería se quedan.
- Orden: no cargaron → menos de `LIMPIAR_UMBRAL` (90%) → **dominados** (otro de tamaño parecido saca igual o
  más y es igual o más rápido). Los no candidatos se van todos; de los dominados, solo hasta llegar a
  `LIMPIAR_PCT` (35%) del espacio de los probados. Los buenos nunca, salvo `--incluir-buenos`.
- Nunca toca: el modelo del servicio, el juez de imágenes, el Whisper que califica la voz, lo que está en cola,
  lo que no sabe de qué repo volver a bajar, ni lo que pongas en `~/lab/conservar.txt` (un nombre o patrón por línea).
- En el ranking, lo borrado sale con **☁ borrado**: **↻ Repetir** lo vuelve a poner en la cola con su repo y ruta
  exactos (de `borrados.tsv` / `origen.tsv`) y el lab lo descarga otra vez. En generativos igual: la receta del
  catálogo lo vuelve a bajar.
- `AUTO_LIMPIAR=1` en `equipo.conf`: si falta disco para descargar, el lab corre la limpieza solo antes de saltar.

## Generativos (imagen, video, voz, música y sonido)

Pestaña **Generativos** del panel. Usa [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) para
imágenes y video, [whisper.cpp](https://github.com/ggml-org/whisper.cpp) para voz a texto y
[audio.cpp](https://github.com/0xShug0/audio.cpp) para texto a voz, efectos de sonido y otros modelos de voz a texto.
Los tres son ggml como llama.cpp (GGUF, CUDA, sin PyTorch), así que funcionan también en la GTX 1050.

1. Compilar una vez por máquina: `bash ~/lab/compilar_generativos.sh` (10–40 min; `... audio` compila solo audio.cpp).
2. `sudo ~/lab/instalar.sh` otra vez (agrega el servicio `lab-generativos` y su permiso).
3. En el panel → Generativos → **▶ Correr generativos**.

| Tipo | Prueba | Calificación |
|---|---|---|
| Imagen | 9 prompts verificables (3 manzanas rojas en plato azul, letrero "LAB 2026", gato negro con paraguas amarillo, coche rojo a la izquierda y bici verde a la derecha, dragón rojo en pixel art, cubo rojo encima de esfera azul, 5 globos azules, letrero neón "CAFE ABIERTO", moneda dorada tipo ícono), semilla 42, misma resolución (`GEN_RES`, 512) | un modelo de visión (Qwen3.5-4B + mmproj, si está en `~/models`) contesta preguntas neutras sin ver el prompt; se compara con lo pedido. Imagen de un solo color = falló |
| Video | "gato negro caminando sobre una mesa de madera", 17 cuadros a 512x320 | el mismo juez revisa el cuadro de en medio + se exige movimiento entre el primer y el último cuadro. En el panel se ve como GIF |
| Voz a texto | 5 audios en `audios/` (español normal, rápido, con ruido, e inglés), voz sintética con texto exacto | 100 − % de palabras equivocadas (WER); velocidad en "x tiempo real" |
| Texto a voz | dice los 4 textos en español de `audios/` | el mejor Whisper descargado los transcribe de regreso: 100 − % de palabras que no entendió. Los WAV se escuchan en el panel |
| Música | canción pop latina con letra en español (escrita para el lab), chiptune de jefe de videojuego y ambiente de bosque | canción: % de palabras de la letra que Whisper entiende; instrumentales: para escuchar (sí se marca como falla si sale silencio) |
| Efectos | espada contra escudo, pasos en grava, explosión lejana (4 s, semilla 42) | sin calificación automática: se escuchan en el panel |

- Catálogo de modelos: `python3 gen_modelos.py --lista` (Z-Image Turbo, FLUX.2/FLUX.3 klein, Qwen-Image 2.1 Turbo,
  ERNIE-Image Turbo, Krea 2 Turbo, SDXL Turbo, Wan 2.2 5B, Whisper, Qwen3-ASR, Parakeet, Kokoro, Supertonic 3,
  Qwen3-TTS, Magpie TTS, Libra-TTS, Kitten TTS 2, Voxtral TTS,
  ACE-Step 1.5, HeartMuLa, Stable Audio 3 Small/Medium, Stable Audio SFX). La primera cola se arma según la VRAM de la máquina; se agrega o quita desde el panel.
  Para meter los nuevos a una cola que ya existe: `python3 gen_modelos.py --nuevos 6 >> cola_gen.txt` (solo imprime
  los que no están ni en la cola ni probados).
- Cuando se agregan pruebas nuevas (p. ej. más prompts de imagen): `python3 gen_pruebas.py --completar` vuelve a
  encolar los modelos ya probados y esos corren **solo** las pruebas que les faltan. También recupera los
  que quedaron marcados como hechos sin ningún resultado (porque la prueba tronó).
- Los modelos van en `~/models-gen` (aparte de `~/models`, para que el lab de texto no los tome).
- Comparte el candado con el lab de texto: nunca corren los dos a la vez.
- Los parámetros de `sd-cli` se adaptan solos a la versión compilada (p. ej. `--diffusion-fa` → `--flash-attn on`).

## Varias máquinas (perfil por equipo)

El lab se adapta solo a cada máquina: `equipo.py` detecta GPU, VRAM, CPU, RAM, CUDA y la versión de llama.cpp, y
calcula qué cabe completo en GPU (84% de la VRAM), qué tamaños buscar y si todo va a CPU. Lo que quieras fijar va en
`equipo.conf` (copia de `equipo.ejemplo.conf`, no va al repo): nombre del equipo, contexto, KV, y **cómo parar y
reanudar el servicio de inferencia** de esa máquina (systemd en la Dell, Docker en el gigaserver).

- Cada resultado guarda **equipo** y **config** (`GPU ctx16k kv-q8_0 fa-on +vision(cpu)`…): el mismo modelo con otra
  configuración sale como fila aparte (base para buscar la configuración óptima).
- `python3 ~/lab/equipo.py` muestra el perfil y de dónde sale cada valor (auto / equipo.conf / defecto).
- Con `EQUIPOS="giga=http://192.168.50.158:8090"` en `equipo.conf`, el panel muestra **Comparar equipos**: el mismo
  modelo en cada máquina (puntaje o la suite elegida, t/s y configuración). Si una máquina está apagada se usa la última
  copia guardada en `~/lab/otros/`.
- Las máquinas son independientes: pueden correr al mismo tiempo (solo comparten el internet para descargas).

## Archivos

| Archivo | Qué hace |
|---|---|
| `lab.sh` | La corrida: cola → descarga → servidor → velocidad → pruebas → reporte |
| `pruebas.py` | Las suites de pruebas contra un llama-server (API OpenAI) |
| `imagenes/` | Imágenes de la suite de visión (`generar.py` las rehace) |
| `velocidad.py` | Mide prompt y generación (t/s) en el servidor |
| `descubrir.py` | Busca GGUF nuevos en Hugging Face y los agrega a la cola |
| `reporte.py` | Genera `REPORTE.md` y el resumen corto |
| `fichas.py` | Linaje, propósito y tipo de cada modelo desde Hugging Face (`fichas.json`) |
| `panel.py` | Panel web (solo Python estándar) |
| `generativos.sh`, `gen_modelos.py`, `gen_pruebas.py`, `gen_reporte.py` | Lab de generativos: orquestador, catálogo, pruebas y resumen |
| `compilar_generativos.sh` | Compila stable-diffusion.cpp y whisper.cpp para la GPU de la máquina |
| `audios/` | Audios de prueba de voz a texto (`generar.py` los rehace con espeak-ng) |
| `equipo.py` | Perfil de la máquina: detección de hardware + `equipo.conf` |
| `servicio.sh` | Para/reanuda el servicio de inferencia de la máquina (systemd, Docker…) |
| `equipo.ejemplo.conf` | Plantilla de `equipo.conf` con ejemplos para la Dell y el gigaserver |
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
