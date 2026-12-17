#!/usr/bin/env bash
# Compila stable-diffusion.cpp (imágenes) y whisper.cpp (voz a texto) con CUDA para la GPU de ESTA máquina.
# Son proyectos ggml como llama.cpp: no usan PyTorch, así que funcionan también en Pascal (GTX 1050).
# Uso: bash ~/lab/compilar_generativos.sh        (tarda 10-30 min; se puede volver a correr para actualizar)
set -euo pipefail
CC="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d '. ')"
NVCC="$(ls -d /usr/local/cuda-*/bin/nvcc 2>/dev/null | sort -V | tail -1)"
J="$(( $(nproc) > 2 ? $(nproc) - 2 : 1 ))"
[ -n "$CC" ] && [ -n "$NVCC" ] || { echo "no encuentro GPU NVIDIA o nvcc (CUDA toolkit)"; exit 1; }
echo "GPU compute $CC · $NVCC · $J hilos"

trae() {  # $1 repo  $2 carpeta
  if [ -d "$2/.git" ]; then git -C "$2" pull -q && git -C "$2" submodule update --init --recursive -q
  else git clone -q --recursive "$1" "$2"; fi
}

echo "== stable-diffusion.cpp =="
trae https://github.com/leejet/stable-diffusion.cpp "$HOME/sd.cpp"
cmake -S "$HOME/sd.cpp" -B "$HOME/sd.cpp/build" -DSD_CUDA=ON -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_CUDA_COMPILER="$NVCC" -DCMAKE_CUDA_ARCHITECTURES="$CC" >/dev/null
cmake --build "$HOME/sd.cpp/build" -j"$J" 2>&1 | tail -3

echo "== whisper.cpp =="
trae https://github.com/ggml-org/whisper.cpp "$HOME/whisper.cpp"
cmake -S "$HOME/whisper.cpp" -B "$HOME/whisper.cpp/build" -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_CUDA_COMPILER="$NVCC" -DCMAKE_CUDA_ARCHITECTURES="$CC" >/dev/null
cmake --build "$HOME/whisper.cpp/build" -j"$J" --target whisper-cli 2>&1 | tail -3

echo
ls -la "$HOME"/sd.cpp/build/bin/sd* "$HOME"/whisper.cpp/build/bin/whisper-cli 2>/dev/null
echo "listo"
