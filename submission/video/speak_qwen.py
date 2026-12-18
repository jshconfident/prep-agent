"""Qwen3-TTS 로 내레이션을 만든다. 대본을 외부 음성 서비스로 보내지 않는다(GPU 필요).

문장마다 음성을 만든 뒤 Whisper 로 다시 받아 적어 대본과 비교하고,
다르게 들리면 다시 만들어 가장 정확한 것을 쓴다.

    python speak_qwen.py build/lines.json voice/

lines.json 은 `make_video.py --lines-only` 가 만든다. 필요한 패키지:
torch(CUDA), torchaudio, qwen-tts, soundfile, faster-whisper
"""

import argparse
import difflib
import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import torchaudio.functional as AF
from faster_whisper import WhisperModel
from qwen_tts import Qwen3TTSModel

RATE = 44100
STYLE = "차분하고 또렷한 제품 소개 영상 내레이션. 자연스럽고 친근하게, 문장 끝을 늘이지 않고 말한다."


def norm(s: str) -> str:
    """받아쓰기 표기 차이(프랩, AI 등)는 틀린 발음으로 세지 않는다."""
    s = s.lower().replace("프랩", "프렙").replace("에이아이", "ai").replace("에이피아이", "api")
    return re.sub(r"[^0-9a-z가-힣]", "", s)


def clean(wav: np.ndarray, sr: int) -> np.ndarray:
    """앞뒤 무음을 자르고 문장끼리 음량을 맞춘 뒤 44.1kHz 로 바꾼다."""
    loud = np.flatnonzero(np.abs(wav) > 0.01)
    wav = wav[max(0, loud[0] - int(0.05 * sr)): loud[-1] + int(0.12 * sr)]
    voiced = wav[np.abs(wav) > 0.01]
    wav = wav * (0.11 / np.sqrt(np.mean(voiced ** 2)))
    wav = wav * min(1.0, 0.95 / np.abs(wav).max())
    return AF.resample(torch.from_numpy(wav.astype(np.float32)), sr, RATE).numpy()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("lines")
    p.add_argument("out")
    p.add_argument("--speaker", default="Sohee")
    p.add_argument("--takes", type=int, default=4)
    p.add_argument("--good", type=float, default=0.95, help="이만큼 같게 들리면 더 뽑지 않는다")
    p.add_argument("--seed", type=int, default=100)
    a = p.parse_args()
    lines = json.loads(Path(a.lines).read_text(encoding="utf-8"))
    Path(a.out).mkdir(exist_ok=True)
    tts = Qwen3TTSModel.from_pretrained("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", device_map="cuda:0",
                                        dtype=torch.bfloat16, attn_implementation="sdpa")
    ear = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8")
    for line in lines:
        text, best = line["text"], None
        for take in range(a.takes):
            torch.manual_seed(a.seed + take)
            wavs, sr = tts.generate_custom_voice(text=text, language="Korean", speaker=a.speaker, instruct=STYLE)
            wav = clean(np.asarray(wavs[0], dtype=np.float32), sr)
            wav16 = AF.resample(torch.from_numpy(wav), RATE, 16000).numpy()
            heard = "".join(s.text for s in ear.transcribe(wav16, language="ko")[0]).strip()
            same = difflib.SequenceMatcher(None, norm(text), norm(heard)).ratio()
            if best is None or same > best[0]:
                best = (same, wav, heard)
            if same >= a.good:
                break
        same, wav, heard = best
        sf.write(Path(a.out) / line["name"], wav, RATE, subtype="PCM_16")
        print(f"{same:.2f} {len(wav) / RATE:4.1f}초 | {text}\n     들린 말: {heard}", flush=True)


if __name__ == "__main__":
    main()
