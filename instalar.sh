#!/usr/bin/env bash
# Instala el laboratorio: sudoers limitado, vuelta automática cada CICLO_HORAS (lab-ciclo.timer) y el panel (8090).
# Uso:  sudo ~/lab/instalar.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Córrelo con sudo: sudo $0"; exit 1; }
U="${SUDO_USER:?Córrelo con sudo desde tu usuario, no como root directo}"
H="$(getent passwd "$U" | cut -d: -f6)"
SC=/usr/bin/systemctl
# configuración de esta máquina (equipo.conf + automático): de aquí sale SERVICIO
eval "$(sudo -u "$U" -H env LAB="$H/lab" python3 "$H/lab/equipo.py" --env)"

# 1. El usuario puede controlar SOLO estos servicios sin contraseña (lo usan lab.sh y el panel)
REGLA="$SC start --no-block lab-modelos, $SC start lab-modelos, $SC stop lab-modelos, $SC start --no-block lab-generativos, $SC start lab-generativos, $SC stop lab-generativos"
[ -n "$SERVICIO" ] && REGLA="$SC start $SERVICIO, $SC stop $SERVICIO, $SC restart $SERVICIO, $REGLA"
cat > /etc/sudoers.d/llama-server <<EOF
$U ALL=(root) NOPASSWD: $REGLA
EOF
chmod 440 /etc/sudoers.d/llama-server
visudo -cf /etc/sudoers.d/llama-server

# 1b. Corrida de Generativos (imagen y voz): solo a mano desde el panel
cat > /etc/systemd/system/lab-generativos.service <<EOF
[Unit]
Description=Laboratorio de modelos generativos (imagen y voz)
After=network-online.target${SERVICIO:+ $SERVICIO.service}
Wants=network-online.target

[Service]
Type=oneshot
User=$U
WorkingDirectory=$H/lab
ExecStart=$H/lab/generativos.sh
TimeoutStartSec=infinity
KillMode=control-group
ExecStopPost=$H/lab/servicio.sh iniciar
EOF

# 2. Corrida del laboratorio + timer (02:40 cada noche; si estaba apagada, corre al prender)
cat > /etc/systemd/system/lab-modelos.service <<EOF
[Unit]
Description=Laboratorio de modelos (cola de pruebas)
After=network-online.target${SERVICIO:+ $SERVICIO.service}
Wants=network-online.target

[Service]
Type=oneshot
User=$U
WorkingDirectory=$H/lab
ExecStart=$H/lab/lab.sh
TimeoutStartSec=infinity
KillMode=control-group
# al detener (o si truena) se regresa el servicio de inferencia de esta máquina (systemd o Docker)
ExecStopPost=$H/lab/servicio.sh iniciar
EOF

cat > /etc/systemd/system/lab-modelos.timer <<EOF
[Unit]
Description=Corre la cola del laboratorio de modelos cada noche

[Timer]
OnCalendar=*-*-* 02:40
Persistent=true
RandomizedDelaySec=5m

[Install]
WantedBy=timers.target
EOF

# 2b. Vuelta automática: el timer despierta cada hora y ciclo.sh decide si ya toca (CICLO_HORAS, CICLO_HORARIO,
#     GPU libre). Sustituye al timer de las 02:40.
cat > /etc/systemd/system/lab-ciclo.service <<EOF
[Unit]
Description=Vuelta automática del laboratorio (texto + generativos)
After=network-online.target

[Service]
Type=oneshot
User=$U
WorkingDirectory=$H/lab
ExecStart=$H/lab/ciclo.sh
TimeoutStartSec=infinity
EOF

cat > /etc/systemd/system/lab-ciclo.timer <<EOF
[Unit]
Description=Revisa cada hora si toca una vuelta del laboratorio

[Timer]
OnCalendar=*-*-* *:40:00
RandomizedDelaySec=2m

[Install]
WantedBy=timers.target
EOF

# 3. Panel web
cat > /etc/systemd/system/lab-panel.service <<EOF
[Unit]
Description=Panel web del laboratorio de modelos (puerto 8090)
After=network-online.target

[Service]
User=$U
WorkingDirectory=$H/lab
ExecStart=/usr/bin/python3 $H/lab/panel.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

[ -f "$H/lab/cola.txt" ] || sudo -u "$U" cp "$H/lab/cola.ejemplo.txt" "$H/lab/cola.txt"
chmod +x "$H/lab/"*.sh "$H/lab/"*.py
systemctl daemon-reload
systemctl disable --now lab-modelos.timer 2>/dev/null || true
systemctl enable --now lab-ciclo.timer
systemctl enable lab-panel
systemctl restart lab-panel
if command -v ufw >/dev/null && grep -q "Status: active" <<< "$(ufw status)"; then
  ufw allow 8090/tcp >/dev/null && echo "ufw: puerto 8090 abierto"
fi
sleep 2
IP="$(hostname -I | awk '{print $1}')"
echo
sudo -u "$U" -H env LAB="$H/lab" python3 "$H/lab/equipo.py"
echo
echo "Listo."
echo "  Panel:            http://$IP:8090   (estado: $(systemctl is-active lab-panel))"
echo "  Vuelta automática: cada ${CICLO_HORAS:-3} h${CICLO_HORARIO:+ dentro de $CICLO_HORARIO h}, si la GPU está libre (log: ~/lab/ciclo.log)"
echo "  Correr ya:        desde el panel, botón 'Correr ahora'"
