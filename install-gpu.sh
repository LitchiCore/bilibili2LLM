#!/bin/bash
set -eu
mkdir -p whisper-large-v3
cd whisper-large-v3
for file in config.json preprocessor_config.json tokenizer.json vocabulary.json model.bin; do
  if ! test -s "$file"; then
    curl --retry 3 -fLsS --max-time 600 -C - "https://huggingface.co/Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/$file" -o "$file.part"
    mv "$file.part" "$file"
  fi
done
echo '69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1  model.bin' | sha256sum -c -
cd ..
test -x .gpu/bin/python || uv venv .gpu --python /usr/bin/python3
uv pip sync --python .gpu/bin/python gpu.lock

