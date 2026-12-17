# Laboratorio de modelos en la Dell (server1050ti)

Pega esta sección en ~/AGENTS.md del agente-server.

## Laboratorio de modelos (Dell: GTX 1050 4GB + 24GB RAM)
- La Dell prueba modelos sola: cada noche a las 02:40 (timer `lab-modelos`) o cuando Edu pica
  "Correr ahora" en el panel. Tú no corres pruebas: lees resultados y administras la cola.
- Panel web (para Edu): Dell http://192.168.50.175:8090 · gigaserver http://192.168.50.158:8090 (cuando esté prendido).
  Cada máquina prueba con su propio hardware; la sección "Comparar equipos" junta ambos. `GET /api/comparar` da lo mismo en JSON.
- API del panel (úsala tú, es barata en tokens):
  - Resumen compacto:  `curl -s http://192.168.50.175:8090/api/resumen | jq -r .texto`
  - Estado completo:   `curl -s http://192.168.50.175:8090/api/estado | jq '{lab, pendientes: [.pendientes[].archivo], gpu, ram}'`
  - Verificar un repo: `curl -s "http://192.168.50.175:8090/api/verificar?repo=AUTOR/REPO-GGUF&archivo=*Q4_K_M*.gguf" | jq`
  - Agregar a la cola (pídele OK a Edu antes):
    `curl -s -X POST http://192.168.50.175:8090/api/cola/agregar -H 'Content-Type: application/json' -d '{"repo":"AUTOR/REPO-GGUF","archivo":"ARCHIVO.gguf"}'`
- Los candidatos también llegan solos: `descubrir.py` busca cada noche en Hugging Face (densos ≤ 6 GB,
  MoE ≤ 20 GB) y cualquier .gguf que Edu deje en ~/models de la Dell entra a la cola.
- Archivos ≤ 3.3 GB corren completos en GPU; más grandes se reparten GPU + RAM (más lentos).
- Las pruebas van por suites (trabajo, instrucciones, contexto, agente, código, razonamiento, visión) y a cada
  modelo le tocan según su ficha. No descartes un modelo por su puntaje general: mira su perfil por suite,
  la ★ (su especialidad) y lo "no evaluado".
- Al resumirle a Edu: los mejores por suite que le importe, su velocidad (gen t/s), si van en GPU o GPU+RAM, y en qué
  fallaron. Compara contra el modelo del servicio actual (marcado "servicio" en el panel).
- No cambies el modelo del servicio `llama-server` ni borres modelos sin preguntarle a Edu.
