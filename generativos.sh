#!/usr/bin/env bash
# Laboratorio de GENERATIVOS: imagen y video (stable-diffusion.cpp), voz a texto (whisper.cpp / audio.cpp),
# texto a voz y efectos de sonido (audio.cpp).
# Por cada receta de cola_gen.txt: descarga -> apaga el servicio de inferencia -> genera -> anota tiempos/VRAM.
# Al final levanta un modelo de visión como juez, califica las imágenes y regresa el servicio.
# Comparte el candado con lab.sh: nunca corren los dos a la vez (pelearían por la GPU).
set -uo pipefail
LAB="$HOME/lab"
eval "$(LAB="$LAB" python3 "$LAB/equipo.py" --env)" || { echo "equipo.py falló"; exit 1; }
export LAB EQUIPO SD_BIN WHISPER_BIN AUDIOCPP_BIN GEN_RES GEN_MODELS
COLA="$LAB/cola_gen.txt"
HECHOS="$LAB/hechos_gen.txt"
LOG="$LAB/gen.log"
ESTADO="$LAB/estado_gen.json"
TAREA="$LAB/.tarea_gen"
SERVICIO_PARADO=0; JUEZ_PID=""; FASE="iniciando"; MODELO=""; IDX=0; TOTAL=0
mkdir -p "$LAB/logs" "$GEN_MODELS"; touch "$HECHOS" "$LOG"

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
estado() {
  local t=""; [ -f "$TAREA" ] && t="$(tr -d '"\\' < "$TAREA")"
  printf '{"corriendo": %s, "fase": "%s", "modelo": "%s", "tarea": "%s", "idx": %s, "total": %s, "actualizado": %s}\n' \
    "${1:-true}" "$FASE" "$MODELO" "$t" "$IDX" "$TOTAL" "$(date +%s)" > "$ESTADO.tmp" && mv "$ESTADO.tmp" "$ESTADO"
}
fase() { FASE="$1"; estado; }

terminar() {
  [ -n "$JUEZ_PID" ] && { kill "$JUEZ_PID" 2>/dev/null; wait "$JUEZ_PID" 2>/dev/null; }
  if [ "$SERVICIO_PARADO" = 1 ]; then "$LAB/servicio.sh" iniciar && log "servicio de inferencia reactivado"; fi
  rm -f "$TAREA"; FASE="terminado"; MODELO=""; estado false
}
trap terminar EXIT
trap 'log "corrida detenida"; exit 130' INT TERM

# Comparte el candado con lab.sh. Si el lab de texto está corriendo, espera su turno (no se sale).
exec 9>"$LAB/.lock"
if ! flock -n 9; then
  FASE="esperando a que termine el lab de texto"; estado; log "$FASE"
  flock 9
  log "turno de generativos"
fi

parar_servicio() {
  [ "$SERVICIO_PARADO" = 1 ] && return 0
  if "$LAB/servicio.sh" activo; then
    "$LAB/servicio.sh" parar || { log "ERROR: no puedo parar el servicio de inferencia"; exit 1; }
    SERVICIO_PARADO=1; sleep 3
  fi
}

# primera vez: cola según la VRAM de la máquina
if [ ! -f "$COLA" ]; then
  vram="$(awk "BEGIN{print $GPU_MAX_GB / 0.84}")"
  { echo "# Recetas de gen_modelos.py (una por línea). Ver: python3 ~/lab/gen_modelos.py --lista"
    python3 "$LAB/gen_modelos.py" --cola-inicial "$vram"; } > "$COLA"
fi

mapfile -t PEND < <(grep -vE '^[[:space:]]*(#|$)' "$COLA" | awk '{print $1}' | while read -r id; do
  grep -qxF "$id" "$HECHOS" || echo "$id"; done)
TOTAL=${#PEND[@]}
log "=== generativos en $EQUIPO: $TOTAL pendiente(s) ==="

for id in "${PEND[@]}"; do
  IDX=$((IDX + 1)); MODELO="$id"
  log "=== $id ==="
  mapfile -t ARCH < <(python3 "$LAB/gen_modelos.py" --archivos "$id")
  [ ${#ARCH[@]} -gt 0 ] || { log "no está en el catálogo: $id"; continue; }
  fase "descargando"; ok=1
  for linea in "${ARCH[@]}"; do
    IFS='|' read -r repo archivo _ <<< "$linea"
    destino="$GEN_MODELS/${repo//\//__}"
    [ -f "$destino/$archivo" ] && continue
    libre=$(( $(df --output=avail -k "$HOME" | tail -1) / 1048576 ))
    if [ "$libre" -lt "$MIN_LIBRE_GB" ] && [ "${AUTO_LIMPIAR:-0}" = 1 ]; then
      log "poco disco (${libre} GB): limpiando generativos ya probados (limpiar.py, ${LIMPIAR_PCT:-35}%)"
      python3 "$LAB/limpiar.py" --aplicar --solo gen >> "$LOG" 2>&1 || log "aviso: limpiar.py falló"
      libre=$(( $(df --output=avail -k "$HOME" | tail -1) / 1048576 ))
    fi
    if [ "$libre" -lt "$MIN_LIBRE_GB" ]; then log "SALTADO: solo quedan ${libre} GB libres (libera con: python3 ~/lab/limpiar.py)"; ok=0; break; fi
    log "bajando $repo / $archivo"
    mkdir -p "$destino"
    "$HF" download "$repo" --include "$archivo" --local-dir "$destino" >>"$LOG" 2>&1 \
      && [ -f "$destino/$archivo" ] || { log "ERROR: no pude bajar $repo / $archivo"; ok=0; break; }
  done
  [ "$ok" = 1 ] || continue
  parar_servicio
  fase "generando"
  ESTADO_GEN="$TAREA" python3 "$LAB/gen_pruebas.py" --modelo "$id" 2>&1 | tee -a "$LOG"
  rc=${PIPESTATUS[0]}
  if [ "$rc" = 2 ]; then log "faltan los programas (bash ~/lab/compilar_generativos.sh) o archivos; no se marca como hecho"; continue; fi
  if [ "$rc" != 0 ]; then log "ERROR: la prueba de $id tronó (código $rc, ver arriba); no se marca como hecho"; continue; fi
  echo "$id" >> "$HECHOS"
done

# ---- juez: un modelo de visión califica las imágenes pendientes ----
python3 "$LAB/gen_pruebas.py" --revisar-planas 2>&1 | tee -a "$LOG"
if [ -f "$LAB/gen_resultados.csv" ] && grep -qE ',(imagen|video),.*,pendiente de juez' "$LAB/gen_resultados.csv"; then
  JUEZ="${GEN_JUEZ_MODELO:-$(find "$MODELS" -maxdepth 2 -name 'Qwen3.5-4B-Q4_K_M.gguf' 2>/dev/null | head -1)}"
  MMP="${GEN_JUEZ_MMPROJ:-$(find "$MODELS/mmproj" -path '*Qwen3.5-4B*' -name '*mmproj*.gguf' 2>/dev/null | sort | head -1)}"
  if [ -n "$JUEZ" ] && [ -f "$JUEZ" ] && [ -n "$MMP" ] && [ -f "$MMP" ]; then
    parar_servicio
    fase "juez"; MODELO="juez: $(basename "$JUEZ")"
    for capas in "-ngl 99" ""; do
      # shellcheck disable=SC2086
      "$BIN/llama-server" -m "$JUEZ" --mmproj "$MMP" $capas -c 8192 --jinja --host 127.0.0.1 --port "$PORT" \
        > "$LAB/logs/juez.log" 2>&1 &
      JUEZ_PID=$!
      for _ in $(seq 1 90); do curl -sf "localhost:$PORT/health" >/dev/null && break; kill -0 "$JUEZ_PID" 2>/dev/null || break; sleep 2; done
      curl -sf "localhost:$PORT/health" >/dev/null && break
      kill "$JUEZ_PID" 2>/dev/null; wait "$JUEZ_PID" 2>/dev/null; JUEZ_PID=""
    done
    if [ -n "$JUEZ_PID" ]; then
      ESTADO_GEN="$TAREA" python3 "$LAB/gen_pruebas.py" --juzgar "http://127.0.0.1:$PORT/v1/chat/completions" \
        "$(basename "$JUEZ")" 2>&1 | tee -a "$LOG"
      kill "$JUEZ_PID" 2>/dev/null; wait "$JUEZ_PID" 2>/dev/null; JUEZ_PID=""
    else
      log "ERROR: el juez no cargó (ver ~/lab/logs/juez.log)"
    fi
  else
    log "AVISO: no hay juez de visión (Qwen3.5-4B + su mmproj en ~/models). Las imágenes quedan sin calificar."
  fi
fi
log "=== generativos terminado ==="
