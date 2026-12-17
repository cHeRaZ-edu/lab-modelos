#!/usr/bin/env bash
# Compila con CUDA, para la GPU de ESTA máquina:
#   sd       stable-diffusion.cpp  (imágenes y video)
#   whisper  whisper.cpp           (voz a texto)
#   audio    audio.cpp             (texto a voz, efectos de sonido y más voz a texto)
# Son proyectos ggml como llama.cpp: no usan PyTorch, así que funcionan también en Pascal (GTX 1050).
# Uso: bash ~/lab/compilar_generativos.sh            (los tres; 10-40 min; se puede volver a correr para actualizar)
#      bash ~/lab/compilar_generativos.sh audio      (solo uno o varios: sd whisper audio)
set -euo pipefail
CC="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d '. ')"
NVCC="$(ls -d /usr/local/cuda-*/bin/nvcc 2>/dev/null | sort -V | tail -1)"
J="$(( $(nproc) > 2 ? $(nproc) - 2 : 1 ))"
[ -n "$CC" ] && [ -n "$NVCC" ] || { echo "no encuentro GPU NVIDIA o nvcc (CUDA toolkit)"; exit 1; }
QUE="${*:-sd whisper audio}"
echo "GPU compute $CC · $NVCC · $J hilos · compilar: $QUE"

trae() {  # $1 repo  $2 carpeta
  if [ -d "$2/.git" ]; then git -C "$2" pull -q && git -C "$2" submodule update --init --recursive -q
  else git clone -q --recursive "$1" "$2"; fi
}
quiere() { [[ " $QUE " == *" $1 "* ]]; }
FALLOS=""

if quiere sd; then
  echo "== stable-diffusion.cpp =="
  trae https://github.com/leejet/stable-diffusion.cpp "$HOME/sd.cpp"
  cmake -S "$HOME/sd.cpp" -B "$HOME/sd.cpp/build" -DSD_CUDA=ON -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_CUDA_COMPILER="$NVCC" -DCMAKE_CUDA_ARCHITECTURES="$CC" >/dev/null
  cmake --build "$HOME/sd.cpp/build" -j"$J" 2>&1 | tail -3 || FALLOS+=" sd"
fi

if quiere whisper; then
  echo "== whisper.cpp =="
  trae https://github.com/ggml-org/whisper.cpp "$HOME/whisper.cpp"
  cmake -S "$HOME/whisper.cpp" -B "$HOME/whisper.cpp/build" -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_CUDA_COMPILER="$NVCC" -DCMAKE_CUDA_ARCHITECTURES="$CC" >/dev/null
  cmake --build "$HOME/whisper.cpp/build" -j"$J" --target whisper-cli 2>&1 | tail -3 || FALLOS+=" whisper"
fi

if quiere audio; then
  echo "== audio.cpp =="
  trae https://github.com/0xShug0/audio.cpp "$HOME/audio.cpp"
  # su script busca nvcc en el PATH; pide GCC 13 o más nuevo (Ubuntu 24.04 ya lo trae)
  ( cd "$HOME/audio.cpp" && PATH="$(dirname "$NVCC"):$PATH" CUDACXX="$NVCC" \
      bash scripts/build_linux.sh --backend cuda --cuda-arch "$CC" --target audiocpp_cli 2>&1 | tail -5 ) \
    || FALLOS+=" audio"
fi

echo
ls -la "$HOME"/sd.cpp/build/bin/sd-cli "$HOME"/whisper.cpp/build/bin/whisper-cli \
       "$HOME"/audio.cpp/build/linux-cuda-release/bin/audiocpp_cli 2>/dev/null || true
[ -z "$FALLOS" ] && echo "listo" || { echo "falló:$FALLOS"; exit 1; }
