#!/bin/bash
set -eu
test -x .sense/bin/python || uv venv .sense --python /usr/bin/python3
uv pip sync --python .sense/bin/python sense.lock
(cd .sense/lib/python3.14/site-packages/rapidocr/models && sha256sum -c - <<'OCR'
090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f  PP-OCRv6_det_small.onnx
6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884  PP-OCRv6_rec_small.onnx
OCR
)
mkdir -p sense-models
cd sense-models
verify() {
sha256sum -c - <<'SUM'
220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079  segmentation.onnx
53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b  speaker.onnx
1510041dce24a2e9e84ec546807ac408ae496da6d1ed41bc3ccba649623f8e19  yamnet.onnx
cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2  yamnet_class_map.csv
SUM
}
if verify 2>/dev/null; then exit 0; fi
base=https://github.com/k2-fsa/sherpa-onnx/releases/download
curl -fLsS --retry 2 "$base/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2" -o seg.tar.bz2
tar -xOjf seg.tar.bz2 sherpa-onnx-pyannote-segmentation-3-0/model.onnx > segmentation.onnx
curl -fsSL --retry 2 "$base/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx" -o speaker.onnx
for f in yamnet.onnx yamnet_class_map.csv; do curl -fsSL --retry 2 "https://huggingface.co/zeropointnine/yamnet-onnx/resolve/ac2ca3bd45d12ec1f19f1144205ea529b4e9dedf/$f" -o "$f"; done
verify
