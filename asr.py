"""Per-request GPU task. systemd passes a Unix stream as stdin/stdout."""
import json
from pathlib import Path
import sys
import os, subprocess, threading, time

import ctranslate2
from faster_whisper import WhisperModel
import numpy as np

RATE = 16000
MAX_BYTES = 300 * RATE * 2

def transcribe(raw):
    if not raw or len(raw) > MAX_BYTES or len(raw)%2:
        raise ValueError("Expected up to five minutes of mono PCM16")
    if "float16" not in ctranslate2.get_supported_compute_types("cuda"):
        raise RuntimeError("CUDA FP16 unavailable")
    model = WhisperModel(str(Path(__file__).resolve().parent / "whisper-large-v3"),
                         device="cuda", device_index=0, compute_type="float16",
                         local_files_only=True, cpu_threads=2, num_workers=1)
    if model.model.device != "cuda":
        raise RuntimeError("GPU required")
    samples = np.frombuffer(raw,dtype="<i2").astype(np.float32)/32768
    segments, info = model.transcribe(samples,beam_size=5,temperature=0,
        condition_on_previous_text=False,vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=550,speech_pad_ms=200),
        word_timestamps=False)
    rows = [[s.start,s.end,s.text.strip()] for s in segments if s.text.strip()]
    return dict(language=info.language,device=model.model.device,
                compute_type=model.model.compute_type,segments=rows)

from gpu_usage import monitor

if __name__=="__main__":
    raw = sys.stdin.buffer.read(MAX_BYTES+1)
    done=threading.Event()
    usage=[]
    started=time.monotonic()
    threading.Thread(target=monitor,args=(done,usage),daemon=True).start()
    result=transcribe(raw)
    done.set()
    result.update(gpu_peak_mib=max(usage,default=None),asr_seconds=round(time.monotonic()-started,3))
    print(json.dumps(result,ensure_ascii=False),flush=True)

