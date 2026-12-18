#!/usr/bin/env bash
# Vuelta automática del laboratorio. lab-ciclo.timer la despierta cada hora y aquí se decide si ya toca:
#   - cada CICLO_HORAS horas (equipo.conf; p. ej. 2 en la Dell, 3 en el giga)
#   - solo dentro de CICLO_HORARIO si se define (p. ej. "22-8" = de 10 pm a 8 am; vacío = a cualquier hora)
#   - se salta la vuelta si la GPU está ocupada (> CICLO_GPU_OCUPADA % de uso: estás jugando o chateando)
#     o si ya hay una corrida; en esos casos reintenta a la hora siguiente
# Las vueltas se ALTERNAN: una de chat (lab de texto; con AUTO_DESCUBRIR busca modelos nuevos) y la siguiente de
# generativos (lo que falte del catálogo). Si al que le toca no tiene nada pendiente, la vuelta se usa para el otro.
# Uso a mano:  ~/lab/ciclo.sh --ya [texto|gen]   (una vuelta ahora, sin esperar ni revisar la hora)
set -uo pipefail
LAB="$(cd "$(dirname "$0")" && pwd)"
cd "$LAB"
eval "$(python3 "$LAB/equipo.py" --env)"
LOG="$LAB/ciclo.log"
ULTIMO="$LAB/.ultimo_ciclo"
log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
HORAS="${CICLO_HORAS:-3}"
YA=0; [ "${1:-}" = "--ya" ] && YA=1
FORZADO="${2:-}"
TIPO_F="$LAB/.ultimo_tipo"

if [ "$YA" = 0 ]; then
  ultimo="$(cat "$ULTIMO" 2>/dev/null || echo 0)"
  # margen de 10 min para que el tick de la hora no se pierda por segundos
  if [ $(( $(date +%s) - ultimo )) -lt $(( HORAS * 3600 - 600 )) ]; then exit 0; fi
  if [ -n "${CICLO_HORARIO:-}" ]; then
    h=$(date +%-H); a=${CICLO_HORARIO%-*}; b=${CICLO_HORARIO#*-}
    if [ "$a" -le "$b" ]; then dentro=$(( h >= a && h < b )); else dentro=$(( h >= a || h < b )); fi
    if [ "$dentro" = 0 ]; then exit 0; fi
  fi
fi

if systemctl is-active -q lab-modelos || systemctl is-active -q lab-generativos; then
  log "ya hay una corrida en curso; reintento en una hora"; exit 0
fi

# ¿la está usando alguien? promedio de 30 s de uso de GPU
if command -v nvidia-smi >/dev/null; then
  suma=0
  for _ in 1 2 3 4 5 6; do
    u="$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')"
    suma=$(( suma + ${u:-0} )); sleep 5
  done
  uso=$(( suma / 6 ))
  if [ "$YA" = 0 ] && [ "$uso" -gt "${CICLO_GPU_OCUPADA:-25}" ]; then
    log "GPU ocupada (${uso}% de uso): salto esta vuelta, reintento en una hora"; exit 0
  fi
fi

# ¿qué hay pendiente de cada tipo?
pend_texto() {
  python3 - "$LAB" <<'EOF'
import os, sys
lab = sys.argv[1]
leer = lambda n: [l.strip() for l in open(os.path.join(lab, n)) if l.strip() and not l.startswith("#")] \
    if os.path.exists(os.path.join(lab, n)) else []
hechos = set(leer("hechos.txt"))
print(sum(1 for l in leer("cola.txt") if "|".join(x.strip() for x in l.split("|")[:2]) not in hechos))
EOF
}
pend_gen() {
  vram="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')"
  python3 "$LAB/gen_modelos.py" --nuevos $(( ${vram:-4096} / 1024 )) >> "$LAB/cola_gen.txt" 2>>"$LOG"
  python3 "$LAB/gen_pruebas.py" --completar >> "$LOG" 2>&1
  python3 - "$LAB" <<'EOF'
import os, sys
lab = sys.argv[1]
leer = lambda n: [l.split()[0] for l in open(os.path.join(lab, n)) if l.strip() and not l.startswith("#")] \
    if os.path.exists(os.path.join(lab, n)) else []
print(len(set(leer("cola_gen.txt")) - set(leer("hechos_gen.txt"))))
EOF
}
correr_texto() {
  echo texto > "$TIPO_F"
  log "chat (lab de texto): inicia ($1)"
  sudo -n systemctl start lab-modelos || log "texto: no pude iniciarlo (¿falta correr sudo ~/lab/instalar.sh?)"
  log "chat (lab de texto): terminó"
}
correr_gen() {
  echo gen > "$TIPO_F"
  log "generativos: inicia ($1)"
  sudo -n systemctl start lab-generativos || log "generativos: no pude iniciarlo (¿falta correr sudo ~/lab/instalar.sh?)"
  log "generativos: terminó"
}

date +%s > "$ULTIMO"
ultimo_tipo="$(cat "$TIPO_F" 2>/dev/null || echo gen)"
toca="${FORZADO:-$([ "$ultimo_tipo" = texto ] && echo gen || echo texto)}"
log "== vuelta (cada ${HORAS} h) · le toca a: $([ "$toca" = texto ] && echo chat || echo generativos)"
pt="$(pend_texto)"; pg="$(pend_gen)"
# el de texto también tiene trabajo si AUTO_DESCUBRIR=1 (al arrancar busca modelos nuevos en Hugging Face)
hay_texto=$(( ${pt:-0} > 0 || ${AUTO_DESCUBRIR:-0} == 1 ))
if [ "$toca" = texto ]; then
  if [ "$hay_texto" = 1 ]; then correr_texto "${pt} en cola$([ "${AUTO_DESCUBRIR:-0}" = 1 ] && echo ' + búsqueda de nuevos')"
  elif [ "${pg:-0}" -gt 0 ]; then correr_gen "al chat no le quedaba nada: ${pg} generativos pendientes"
  else log "nada pendiente en ninguno de los dos"; fi
else
  if [ "${pg:-0}" -gt 0 ]; then correr_gen "${pg} pendiente(s)"
  elif [ "$hay_texto" = 1 ]; then correr_texto "generativos no tenía nada: ${pt} en cola"
  else log "nada pendiente en ninguno de los dos"; fi
fi
log "== fin de la vuelta"
