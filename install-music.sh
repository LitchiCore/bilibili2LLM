#!/bin/bash
set -eu
mkdir -p sense-models
cd sense-models
model(){
  if ! echo "$2  $1" | sha256sum -c - 2>/dev/null; then
    curl -fsSL --connect-timeout 10 --max-time 480 --retry 2 "https://huggingface.co/$3" -o "$1.part"
    echo "$2  $1.part" | sha256sum -c -
    mv "$1.part" "$1"
  fi
}
model demucs.onnx 1bd0abd2fa6e84bcf441fcc81e5e3a6049cf1c0f99d3da337c79d7d860b41576 Healthykid/htdemucs-onnx/resolve/1ef01bc955771d21af8c344fdfd1f38b14cabd3e/htdemucs_htd_core_L343980_f16w.onnx
model rmvpe.onnx 5370e71ac80af8b4b7c793d27efd51fd8bf962de3a7ede0766dac0befa3660fd lj1995/VoiceConversionWebUI/resolve/e6d0c1a17da07c33557852f9dfa2bd44cc75737d/rmvpe.onnx
