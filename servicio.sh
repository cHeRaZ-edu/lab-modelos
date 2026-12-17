#!/usr/bin/env bash
# Controla el servicio de inferencia de ESTA máquina según equipo.conf (systemd, Docker, lo que sea).
# Uso: servicio.sh parar | iniciar | activo
LAB="${LAB:-$HOME/lab}"
eval "$(python3 "$LAB/equipo.py" --env)" || exit 1
case "${1:-}" in
  parar)   [ -n "$SERVICIO_PARAR" ]   && eval "$SERVICIO_PARAR" ;;
  iniciar) [ -n "$SERVICIO_INICIAR" ] && eval "$SERVICIO_INICIAR" ;;
  activo)  [ -n "$SERVICIO_ACTIVO" ]  && eval "$SERVICIO_ACTIVO" >/dev/null 2>&1 ;;
  *) echo "uso: $0 parar|iniciar|activo"; exit 2 ;;
esac
