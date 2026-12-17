#!/usr/bin/env bash
# Laboratorio de modelos desatendido (Dell: GTX 1050 4GB + 24GB RAM).
# Por cada modelo pendiente (cola.txt + .gguf sueltos en ~/models):
#   descarga -> levanta llama-server -> mide velocidad -> suites de pruebas según su ficha -> REPORTE.md
#   (todos: trabajo, instrucciones, contexto, agente, código, razonamiento; visión si trae mmproj)
# Modelos de hasta GPU_MAX_GB van completos a la GPU; los más grandes se reparten GPU+RAM solos.
# Si agregas modelos a la cola mientras corre, los toma al terminar la vuelta actual.
set -u

LAB="$HOME/lab"
MODELS="$HOME/models"
HF="$HOME/.venvs/hf/bin/hf"
PY="$HOME/.venvs/hf/bin/python"
BIN="$HOME/llama.cpp/build/bin"
PORT=8081
CTX=16384
COLA="$LAB/cola.txt"
HECHOS="$LAB/hechos.txt"
BENCH="$LAB/bench.csv"
LOG="$LAB/lab.log"
ESTADO="$LAB/estado.json"
TAREA="$LAB/.tarea"

GPU_MAX_GB=3.3         # hasta este tamaño: todo en GPU (-ngl 99). Más grande: GPU + RAM automático
MIN_LIBRE_GB=15        # no descarga si quedan menos GB libres en disco
BORRAR_SI_MENOR=0      # borra el .gguf si su puntaje (%) queda abajo de esto. 0 = nunca
TIEMPO_MAX=120m        # tiempo máximo de pruebas por modelo (son ~26 pruebas)
ESPERA_CARGA=300       # segundos máximos para que cargue el servidor
AUTO_DESCUBRIR=1       # 1 = al iniciar busca candidatos nuevos en Hugging Face

mkdir -p "$LAB/logs" "$MODELS"
[ -f "$COLA" ] || cp "$LAB/cola.ejemplo.txt" "$COLA" 2>/dev/null
touch "$HECHOS" "$COLA"
[ -f "$BENCH" ] || echo "fecha,modelo,tamano_gb,pp512,tg128,vram_mib,ram_mib,modo" > "$BENCH"
exec 9>"$LAB/.lock"
flock -n 9 || { echo "Ya hay una corrida del laboratorio en curso."; exit 0; }

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

# mmproj (el "ojo" de los modelos de visión). Cada repo en su carpeta: unsloth usa el mismo nombre en todos.
dir_mmproj() { echo "$MODELS/mmproj/${1//\//__}"; }
buscar_mmproj() {
  local d f; d="$(dir_mmproj "$1")"; [ -d "$d" ] || return 0
  for pref in Q8_0 F16 BF16 ""; do
    f="$(find "$d" -iname "*mmproj*${pref}*.gguf" 2>/dev/null | sort | head -1)"
    [ -n "$f" ] && { echo "$f"; return 0; }
  done
}
bajar_mmproj() {  # baja SOLO el mmproj preferido (Q8_0 > F16 > BF16 > el que haya)
  local nombre
  nombre="$("$PY" - "$1" <<'PYX' 2>>"$LOG"
import sys
from huggingface_hub import list_repo_files
fs = [f for f in list_repo_files(sys.argv[1]) if "mmproj" in f.lower() and f.endswith(".gguf")]
for pref in ("Q8_0", "F16", "BF16", ""):
    m = [f for f in fs if pref.lower() in f.lower()]
    if m:
        print(sorted(m)[0]); break
PYX
)"
  [ -z "$nombre" ] && { log "el repo $1 no trae mmproj"; return 0; }
  log "bajando mmproj: $nombre"
  "$HF" download "$1" --include "$nombre" --local-dir "$(dir_mmproj "$1")" >>"$LOG" 2>&1 || log "no pude bajar el mmproj"
}

INICIO_CORRIDA=$(date +%s)
ESTADO_MODELO=""; ESTADO_FASE="iniciando"; ESTADO_IDX=0; ESTADO_TOTAL=0; INICIO_MODELO=0; ESTADO_SUITES=""
estado() {  # escribe estado.json para el panel
  local corriendo="${1:-true}"
  printf '{"corriendo": %s, "fase": "%s", "modelo": "%s", "suites": "%s", "idx": %s, "total": %s, "inicio_modelo": %s, "inicio_corrida": %s, "actualizado": %s}\n' \
    "$corriendo" "$ESTADO_FASE" "$ESTADO_MODELO" "$ESTADO_SUITES" "$ESTADO_IDX" "$ESTADO_TOTAL" \
    "$INICIO_MODELO" "$INICIO_CORRIDA" "$(date +%s)" > "$ESTADO.tmp" && mv "$ESTADO.tmp" "$ESTADO"
}
fase() { ESTADO_FASE="$1"; estado; }

SERVICIO_PARADO=0
SRV_PID=""
terminar() {
  [ -n "$SRV_PID" ] && kill "$SRV_PID" 2>/dev/null
  rm -f "$TAREA"
  if [ "$SERVICIO_PARADO" = 1 ]; then
    sudo -n systemctl start llama-server && log "servicio llama-server reactivado"
  fi
  python3 "$LAB/reporte.py" >/dev/null 2>&1 && log "REPORTE.md actualizado"
  ESTADO_FASE="terminado"; ESTADO_MODELO=""; estado false
}
trap terminar EXIT
trap 'log "corrida detenida"; exit 130' INT TERM

parar_servicio() {
  [ "$SERVICIO_PARADO" = 1 ] && return 0
  if systemctl is-active --quiet llama-server; then
    sudo -n systemctl stop llama-server || { log "ERROR: no puedo parar llama-server (falta la regla de sudoers)"; exit 1; }
    SERVICIO_PARADO=1
    sleep 3
  fi
}

buscar_gguf() {  # $1 = patrón (puede tener * o carpeta). Primer gguf válido.
  local f
  for f in "$MODELS"/$1; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in
      *mmproj*|*MTP*|*mtp-*|*-0000[2-9]-of-*) continue ;;
    esac
    echo "$f"
    return 0
  done
  return 1
}

limpia() { echo "${1:-}" | xargs; }

fuentes() {  # la cola + cualquier .gguf en ~/models que nunca se haya probado
  local f b pt en_cola patrones=()
  grep -vE '^[[:space:]]*(#|$)' "$COLA"
  while IFS='|' read -r _ pt _; do
    pt="$(limpia "$pt")"; [ -n "$pt" ] && patrones+=("$(basename "$pt")")
  done < <(grep -vE '^[[:space:]]*(#|$)' "$COLA")
  find "$MODELS" -maxdepth 2 -name '*.gguf' -print | sort | while read -r f; do
    b="$(basename "$f")"
    case "$b" in *mmproj*|*MTP*|*mtp-*|*-0000[2-9]-of-*) continue ;; esac
    grep -qiF ",$b," "$BENCH" && continue
    en_cola=0
    for pt in "${patrones[@]}"; do
      # shellcheck disable=SC2053
      [[ "$b" == $pt ]] && { en_cola=1; break; }
    done
    [ "$en_cola" = 1 ] && continue
    echo "local | ${f#"$MODELS"/} |"
  done
}

pendientes() {
  local l repo patron
  while IFS= read -r l; do
    IFS='|' read -r repo patron _ <<< "$l"
    repo="$(limpia "$repo")"; patron="$(limpia "$patron")"
    [ -z "$repo" ] && continue
    grep -qxF "$repo|$patron" "$HECHOS" && continue
    echo "$l"
  done < <(fuentes)
}

probar() {  # $1 = línea de la cola
  local repo patron extra clave archivo nombre tam_gb modo ngl ok vram ram pp tg p libre suites razona mmproj mmproj_args
  IFS='|' read -r repo patron extra <<< "$1"
  repo="$(limpia "$repo")"; patron="$(limpia "$patron")"; extra="$(limpia "${extra:-}")"
  clave="$repo|$patron"
  grep -qxF "$clave" "$HECHOS" && return 0     # lo quitaron desde el panel mientras corría
  INICIO_MODELO=$(date +%s); ESTADO_MODELO="$patron"; fase "preparando"
  log "=== $repo ($patron) ==="

  archivo="$(buscar_gguf "$patron")"
  if [ -z "$archivo" ]; then
    libre="$(df --output=avail -BG "$MODELS" | tail -1 | tr -dc '0-9')"
    if [ "${libre:-0}" -lt "$MIN_LIBRE_GB" ]; then
      log "SALTADO: solo quedan ${libre}GB libres (mínimo $MIN_LIBRE_GB)"; return 0
    fi
    fase "descargando"; log "descargando..."
    if ! "$HF" download "$repo" --include "$patron" --local-dir "$MODELS" >>"$LOG" 2>&1; then
      log "ERROR: falló la descarga de $repo"; echo "$clave" >> "$HECHOS"; return 0
    fi
    archivo="$(buscar_gguf "$patron")"
    if [ -z "$archivo" ]; then
      log "ERROR: descargó pero no encuentro un .gguf con '$patron'"; echo "$clave" >> "$HECHOS"; return 0
    fi
  fi
  nombre="$(basename "$archivo")"
  ESTADO_MODELO="$nombre"
  tam_gb="$(stat -c %s "$archivo" | awk '{printf "%.2f", $1/1073741824}')"
  if awk "BEGIN{exit !($tam_gb <= $GPU_MAX_GB)}"; then modo="GPU"; ngl="-ngl 99"; else modo="GPU+RAM"; ngl=""; fi
  log "archivo: $nombre (${tam_gb} GB) modo $modo"

  # ---- qué se le prueba: según su ficha (tipos de Hugging Face) ----
  read -r suites razona < <(python3 "$LAB/fichas.py" --suites "$repo" 2>/dev/null \
                            || echo "trabajo,instrucciones,contexto,agente,codigo,razonamiento 0")
  mmproj_args=()
  if [[ ",$suites," == *",vision,"* ]]; then
    mmproj="$(buscar_mmproj "$repo")"
    if [ -z "$mmproj" ] && [ "$repo" != local ]; then
      fase "bajando mmproj"; bajar_mmproj "$repo"; mmproj="$(buscar_mmproj "$repo")"
    fi
    if [ -n "$mmproj" ]; then
      mmproj_args=(--mmproj "$mmproj")
      # si modelo + mmproj no caben juntos en la GPU, el mmproj se queda en CPU (más lento pero no truena)
      awk "BEGIN{exit !($tam_gb + $(stat -c %s "$mmproj")/1073741824 > $GPU_MAX_GB)}" && mmproj_args+=(--no-mmproj-offload)
      log "visión: $(basename "$mmproj") ${mmproj_args[*]:2}"
    else
      log "sin mmproj: se omite la suite de visión"; suites="${suites/,vision/}"
    fi
  fi
  ESTADO_SUITES="$suites"
  log "suites: $suites$([ "$razona" = 1 ] && echo ' (razonamiento pensando)')"

  parar_servicio
  fase "cargando"
  # shellcheck disable=SC2086
  "$BIN/llama-server" -m "$archivo" $ngl -fa on -c "$CTX" --parallel 1 \
    --cache-type-k q8_0 --cache-type-v q8_0 --jinja $extra "${mmproj_args[@]}" \
    --host 127.0.0.1 --port "$PORT" > "$LAB/logs/srv_${nombre%.gguf}.log" 2>&1 &
  SRV_PID=$!
  ok=0
  for _ in $(seq 1 $((ESPERA_CARGA / 2))); do
    curl -sf "localhost:$PORT/health" >/dev/null && { ok=1; break; }
    kill -0 "$SRV_PID" 2>/dev/null || break
    sleep 2
  done
  vram="NA"; ram="NA"; pp="NA"; tg="NA"
  if [ "$ok" = 1 ]; then
    vram="$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1 | tr -dc '0-9')"
    ram="$(ps -o rss= -p "$SRV_PID" | awk '{printf "%d", $1/1024}')"
    fase "midiendo velocidad"
    read -r pp tg < <(python3 "$LAB/velocidad.py" "http://127.0.0.1:$PORT" 2>/dev/null || echo "NA NA")
    log "arriba: VRAM ${vram} MiB, RAM ${ram} MiB, prompt ${pp} t/s, generación ${tg} t/s"
    fase "pruebas"
    MODELO="$nombre" URL="http://127.0.0.1:$PORT/v1/chat/completions" CSV="$LAB/resultados.csv" \
      RESP_DIR="$LAB/respuestas" ESTADO_TAREA="$TAREA" SUITES="$suites" RAZONA="$razona" \
      timeout "$TIEMPO_MAX" python3 "$LAB/pruebas.py" >> "$LOG" 2>&1 || log "pruebas.py terminó con error o por tiempo"
    rm -f "$TAREA"
  else
    log "ERROR: el servidor no cargó. Últimas líneas:"
    tail -5 "$LAB/logs/srv_${nombre%.gguf}.log" | tee -a "$LOG"
  fi
  kill "$SRV_PID" 2>/dev/null; wait "$SRV_PID" 2>/dev/null; SRV_PID=""

  echo "$(date '+%F %R'),$nombre,$tam_gb,$pp,$tg,$vram,$ram,$modo" >> "$BENCH"
  echo "$clave" >> "$HECHOS"
  python3 "$LAB/fichas.py" --mapa >/dev/null 2>&1
  python3 "$LAB/reporte.py" >/dev/null 2>&1

  if [ "$BORRAR_SI_MENOR" -gt 0 ]; then
    p="$(python3 "$LAB/reporte.py" puntaje "$nombre" 2>/dev/null || echo 0)"
    if [ "${p%.*}" -lt "$BORRAR_SI_MENOR" ]; then
      rm -f "$archivo" && log "borrado $nombre (puntaje $p% < $BORRAR_SI_MENOR%)"
    fi
  fi
  log "listo: $nombre"
}

estado
if [ "$AUTO_DESCUBRIR" = 1 ]; then
  fase "buscando candidatos"
  "$PY" "$LAB/descubrir.py" >> "$LOG" 2>&1 || log "aviso: descubrir.py falló (sigo con la cola actual)"
fi
fase "fichas de modelos"
python3 "$LAB/fichas.py" >> "$LOG" 2>&1 || log "aviso: fichas.py falló (sigo sin fichas nuevas)"

hubo=0
for _vuelta in 1 2 3 4 5; do          # repite por si agregaron modelos a la cola mientras corría
  mapfile -t TRABAJO < <(pendientes)
  [ "${#TRABAJO[@]}" = 0 ] && break
  hubo=1
  ESTADO_TOTAL=$((ESTADO_IDX + ${#TRABAJO[@]}))
  for linea in "${TRABAJO[@]}"; do
    ESTADO_IDX=$((ESTADO_IDX + 1))
    probar "$linea"
  done
done
[ "$hubo" = 0 ] && log "nada pendiente en la cola"
exit 0
