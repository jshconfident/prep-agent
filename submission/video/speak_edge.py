"""edge-tts 로 내레이션을 만든다.

주의: 내레이션 문장이 Microsoft 의 온라인 음성 서비스로 전송된다.
에이전트(Prep) 실행과는 관계없고, 영상 음성을 만들 때만 쓴다.

    uv run --no-project --with edge-tts --with imageio-ffmpeg --with numpy \
        python submission/video/speak_edge.py build/lines.json voice/edge

    --check    목소리가 목록에 있는지만 확인한다 (문장을 보내지 않음)
    --samples  첫 문장을 세 목소리로 만들어 build/sample_*.wav 로 저장한다
"""

import argparse
import asyncio
import json
import subprocess
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
import numpy as np

RATE = 44100
VOICES = ["ko-KR-HyunsuMultilingualNeural", "ko-KR-InJoonNeural", "ko-KR-SunHiNeural"]


async def speak(text: str, voice: str, speed: str, path: Path) -> float:
    mp3 = bytearray()
    async for part in edge_tts.Communicate(text, voice, rate=speed).stream():
        if part["type"] == "audio":
            mp3 += part["data"]
    raw = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-i", "-", "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"],
                         input=bytes(mp3), stdout=subprocess.PIPE, check=True).stdout
    wav = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    # 앞뒤 무음을 자르고 문장끼리 음량을 맞춘다.
    loud = np.flatnonzero(np.abs(wav) > 0.01)
    wav = wav[max(0, loud[0] - int(0.05 * RATE)): loud[-1] + int(0.12 * RATE)]
    wav = wav * (0.11 / np.sqrt(np.mean(wav[np.abs(wav) > 0.01] ** 2)))
    wav = wav * min(1.0, 0.95 / np.abs(wav).max())
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes((wav * 32767).astype("<i2").tobytes())
    return len(wav) / RATE


async def run(a) -> None:
    known = {v["ShortName"] for v in await edge_tts.list_voices()}
    found = [v for v in VOICES if v in known]
    voice = a.voice if a.voice in known else found[0]
    print("쓸 목소리:", voice, "/ 목록에 있는 후보:", ", ".join(found))
    if a.check:
        return
    lines = json.loads(Path(a.lines).read_text(encoding="utf-8"))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.samples:
        for v in found:
            await speak(lines[0]["text"], v, a.speed, Path(a.lines).parent / f"sample_{v.split('-')[-1]}.wav")
    for line in lines:
        print(f'{await speak(line["text"], voice, a.speed, out / line["name"]):4.1f}초 | {line["text"]}', flush=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("lines", nargs="?")
    p.add_argument("out", nargs="?")
    p.add_argument("--voice", default=VOICES[0])
    p.add_argument("--speed", default="+5%")
    p.add_argument("--samples", action="store_true")
    p.add_argument("--check", action="store_true")
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
