#!/usr/bin/env bash
# Laboratorio de modelos desatendido. Se adapta a cada máquina con equipo.py / equipo.conf.
# Por cada modelo pendiente (cola.txt + .gguf sueltos en ~/models):
#   descarga -> levanta llama-server -> mide velocidad -> suites de pruebas según su ficha -> REPORTE.md
#   (todos: trabajo, instrucciones, contexto, agente, código, razonamiento; visión si trae mmproj)
# Modelos de hasta GPU_MAX_GB van completos a la GPU; los más grandes se reparten GPU+RAM solos.
# Si agregas modelos a la cola mientras corre, los toma al terminar la vuelta actual.
set -u

LAB="$HOME/lab"
# Configuración de ESTA máquina: equipo.conf > automático según el hardware > defectos (ver equipo.py).
# Define MODELS HF PY BIN PORT CTX KV FA GPU_MAX_GB MAX_GB_DENSO MAX_GB_MOE MIN_LIBRE_GB BORRAR_SI_MENOR
#         TIEMPO_MAX ESPERA_CARGA AUTO_DESCUBRIR EQUIPO SERVICIO_*
eval "$(LAB="$LAB" python3 "$LAB/equipo.py" --env)" || { echo "equipo.py falló"; exit 1; }
export MAX_GB_DENSO MAX_GB_MOE EQUIPO
COLA="$LAB/cola.txt"
HECHOS="$LAB/hechos.txt"
BENCH="$LAB/bench.csv"
LOG="$LAB/lab.log"
ESTADO="$LAB/estado.json"
TAREA="$LAB/.tarea"

mkdir -p "$LAB/logs" "$MODELS"
[ -f "$COLA" ] || cp "$LAB/cola.ejemplo.txt" "$COLA" 2>/dev/null
touch "$HECHOS" "$COLA"
LAB="$LAB" python3 "$LAB/equipo.py" --migrar 2>/dev/null
LAB="$LAB" python3 "$LAB/equipo.py" >/dev/null 2>&1 || true      # equipo.json para el panel y el reporte
[ -f "$BENCH" ] || echo "fecha,modelo,tamano_gb,pp512,tg128,vram_mib,ram_mib,modo,equipo,config" > "$BENCH"
exec 9>"$LAB/.lock"
flock -n 9 || { echo "Ya hay una corrida del laboratorio en curso."; exit 0; }

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

# Levanta llama-server para el modelo actual (usa variables de la función que llama). Deja ok=1 si respondió.
arrancar_servidor() {
  local capas="$1"
  # shellcheck disable=SC2086
  "$BIN/llama-server" -m "$archivo" $capas -fa "$FA" -c "$CTX" --parallel 1 \
    --cache-type-k "$KV" --cache-type-v "$KV" --jinja $extra "${mmproj_args[@]}" \
    --host 127.0.0.1 --port "$PORT" > "$LAB/logs/srv_${nombre%.gguf}.log" 2>&1 &
  SRV_PID=$!
  ok=0
  for _ in $(seq 1 $((ESPERA_CARGA / 2))); do
    curl -sf "localhost:$PORT/health" >/dev/null && { ok=1; return 0; }
    kill -0 "$SRV_PID" 2>/dev/null || break
    sleep 2
  done
  kill "$SRV_PID" 2>/dev/null; wait "$SRV_PID" 2>/dev/null; SRV_PID=""
}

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
SALTADOS=""; ESTADO_MODELO=""; ESTADO_FASE="iniciando"; ESTADO_IDX=0; ESTADO_TOTAL=0; INICIO_MODELO=0; ESTADO_SUITES=""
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
    "$LAB/servicio.sh" iniciar && log "servicio de inferencia reactivado"
  fi
  python3 "$LAB/reporte.py" >/dev/null 2>&1 && log "REPORTE.md actualizado"
  ESTADO_FASE="terminado"; ESTADO_MODELO=""; estado false
}
trap terminar EXIT
trap 'log "corrida detenida"; exit 130' INT TERM

parar_servicio() {
  [ "$SERVICIO_PARADO" = 1 ] && return 0
  if "$LAB/servicio.sh" activo; then
    "$LAB/servicio.sh" parar || { log "ERROR: no puedo parar el servicio de inferencia (revisa SERVICIO_PARAR / sudoers)"; exit 1; }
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
  local repo patron busca extra clave archivo nombre tam_gb modo ngl ok vram ram pp tg p libre suites razona mmproj mmproj_args config
  IFS='|' read -r repo patron extra <<< "$1"
  repo="$(limpia "$repo")"; patron="$(limpia "$patron")"; extra="$(limpia "${extra:-}")"
  clave="$repo|$patron"
  grep -qxF "$clave" "$HECHOS" && return 0     # lo quitaron desde el panel mientras corría
  [[ "$SALTADOS" == *"<$clave>"* ]] && return 0   # ya se saltó en esta corrida (se reintenta la próxima)
  INICIO_MODELO=$(date +%s); ESTADO_MODELO="$patron"; fase "preparando"
  log "=== $repo ($patron) ==="

  # ---- qué se le prueba: según su ficha (tipos de Hugging Face). Se decide ANTES de descargar ----
  read -r suites razona < <(python3 "$LAB/fichas.py" --suites "$repo" 2>/dev/null \
                            || echo "trabajo,instrucciones,contexto,agente,codigo,razonamiento,traduccion 0")
  if [ "$suites" = "-" ]; then
    log "SALTADO: su ficha dice que no es de chat (embeddings u otro): estas pruebas no aplican"
    echo "$clave" >> "$HECHOS"; return 0
  fi

  # Un patrón con * se resuelve contra los archivos de ESTE repo en Hugging Face. Si no, '*Q4_K_M*' agarraría
  # cualquier .gguf ya descargado de otro modelo (y se probaría el modelo equivocado).
  busca="$patron"
  if [ "$repo" != local ] && [[ "$patron" == *[\*\?\[]* ]]; then
    busca="$(python3 "$LAB/descubrir.py" --resolver "$repo" "$patron" 2>>"$LOG")"
    if [ -z "$busca" ]; then
      log "SALTADO por ahora: no pude confirmar qué archivo de $repo corresponde a '$patron' (¿sin red o sin coincidencias?)"
      SALTADOS+="<$clave>"; return 0
    fi
    log "patrón '$patron' → $busca"
  fi

  archivo="$(buscar_gguf "$busca")"
  if [ -z "$archivo" ]; then
    libre="$(df --output=avail -BG "$MODELS" | tail -1 | tr -dc '0-9')"
    if [ "${libre:-0}" -lt "$MIN_LIBRE_GB" ] && [ "${AUTO_LIMPIAR:-0}" = 1 ]; then
      log "poco disco (${libre}GB): limpiando modelos ya probados (limpiar.py, ${LIMPIAR_PCT:-35}%)"
      python3 "$LAB/limpiar.py" --aplicar --solo llm >> "$LOG" 2>&1 || log "aviso: limpiar.py falló"
      libre="$(df --output=avail -BG "$MODELS" | tail -1 | tr -dc '0-9')"
    fi
    if [ "${libre:-0}" -lt "$MIN_LIBRE_GB" ]; then
      log "SALTADO: solo quedan ${libre}GB libres (mínimo $MIN_LIBRE_GB). Libera con: python3 ~/lab/limpiar.py"; return 0
    fi
    fase "descargando"; log "descargando..."
    if ! "$HF" download "$repo" --include "$busca" --local-dir "$MODELS" >>"$LOG" 2>&1; then
      log "ERROR: falló la descarga de $repo"; echo "$clave" >> "$HECHOS"; return 0
    fi
    archivo="$(buscar_gguf "$busca")"
    if [ -z "$archivo" ]; then
      log "ERROR: descargó pero no encuentro un .gguf con '$busca'"; echo "$clave" >> "$HECHOS"; return 0
    fi
  fi
  nombre="$(basename "$archivo")"
  ESTADO_MODELO="$nombre"
  # de dónde salió (para que limpiar.py pueda borrarlo y "Repetir" lo vuelva a bajar igual)
  [ "$repo" != local ] && printf '%s\t%s\t%s\n' "$nombre" "$repo" "${archivo#"$MODELS"/}" >> "$LAB/origen.tsv"
  tam_gb="$(stat -L -c %s "$archivo" | awk '{printf "%.2f", $1/1073741824}')"
  if awk "BEGIN{exit !($GPU_MAX_GB <= 0)}"; then modo="CPU"; ngl="-ngl 0"
  elif awk "BEGIN{exit !($tam_gb <= $GPU_MAX_GB)}"; then modo="GPU"; ngl="-ngl 99"
  else modo="GPU+RAM"; ngl=""; fi
  log "archivo: $nombre (${tam_gb} GB) modo $modo"

  mmproj_args=()
  if [[ ",$suites," == *",vision,"* ]]; then
    mmproj="$(buscar_mmproj "$repo")"
    if [ -z "$mmproj" ] && [ "$repo" != local ]; then
      fase "bajando mmproj"; bajar_mmproj "$repo"; mmproj="$(buscar_mmproj "$repo")"
    fi
    if [ -n "$mmproj" ]; then
      mmproj_args=(--mmproj "$mmproj")
      # si modelo + mmproj no caben juntos en la GPU, el mmproj se queda en CPU (más lento pero no truena)
      [ "$modo" = CPU ] || awk "BEGIN{exit !($tam_gb + $(stat -L -c %s "$mmproj")/1073741824 > $GPU_MAX_GB)}" && mmproj_args+=(--no-mmproj-offload)
      log "visión: $(basename "$mmproj") ${mmproj_args[*]:2}"
    else
      log "sin mmproj: se omite la suite de visión"; suites="${suites/,vision/}"
    fi
  fi
  ESTADO_SUITES="$suites"
  # la configuración con la que corre queda en cada resultado (sin comas: va en CSV)
  config="$modo ctx$((CTX / 1024))k kv-$KV fa-$FA${extra:+ $extra}${mmproj_args[*]:+ +vision}"
  [[ " ${mmproj_args[*]} " == *" --no-mmproj-offload "* ]] && config+="(cpu)"
  config="${config//,/;}"
  log "suites: $suites$([ "$razona" = 1 ] && echo ' (razonamiento pensando)')"

  parar_servicio
  fase "cargando"
  arrancar_servidor "$ngl"
  if [ "$ok" != 1 ] && [ "$modo" = GPU ]; then
    # completo en GPU no cupo (el contexto y los buffers también ocupan VRAM): reintenta repartiendo con la RAM
    log "no cupo completo en GPU; reintentando en GPU+RAM"
    modo="GPU+RAM"; config="${config/#GPU /GPU+RAM }"
    arrancar_servidor ""
  fi
  vram="NA"; ram="NA"; pp="NA"; tg="NA"
  if [ "$ok" = 1 ]; then
    vram="$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')"; vram="${vram:-NA}"
    ram="$(ps -o rss= -p "$SRV_PID" | awk '{printf "%d", $1/1024}')"
    fase "midiendo velocidad"
    read -r pp tg < <(python3 "$LAB/velocidad.py" "http://127.0.0.1:$PORT" 2>/dev/null || echo "NA NA")
    log "arriba: VRAM ${vram} MiB, RAM ${ram} MiB, prompt ${pp} t/s, generación ${tg} t/s"
    fase "pruebas"
    MODELO="$nombre" URL="http://127.0.0.1:$PORT/v1/chat/completions" CSV="$LAB/resultados.csv" \
      RESP_DIR="$LAB/respuestas" ESTADO_TAREA="$TAREA" SUITES="$suites" RAZONA="$razona" \
      EQUIPO="$EQUIPO" CONFIG="$config" \
      timeout "$TIEMPO_MAX" python3 "$LAB/pruebas.py" >> "$LOG" 2>&1 || log "pruebas.py terminó con error o por tiempo"
    rm -f "$TAREA"
  else
    log "ERROR: el servidor no cargó. Últimas líneas:"
    tail -5 "$LAB/logs/srv_${nombre%.gguf}.log" | tee -a "$LOG"
  fi
  [ -n "$SRV_PID" ] && { kill "$SRV_PID" 2>/dev/null; wait "$SRV_PID" 2>/dev/null; }; SRV_PID=""

  echo "$(date '+%F %R'),$nombre,$tam_gb,$pp,$tg,$vram,$ram,$modo,$EQUIPO,$config" >> "$BENCH"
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
php -m 2>/dev/null | grep -qi '^mbstring$' || log "AVISO: falta php-mbstring (la prueba php_slug fallará): sudo apt install -y php-mbstring php-intl"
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
