"""Generate one WAV per approved line, entirely on the production computer."""

import argparse
import json
import os
import random
import wave
from pathlib import Path

os.environ.update(
    HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false"
)
import numpy as np


def reference(file):
    with wave.open(str(file), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, 24000):
            raise ValueError("参考音需要 24 kHz 单声道 PCM WAV")
        x = (
            np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype("float32")
            / 32768
        )
    if not 3 <= len(x) / 24000 <= 20:
        raise ValueError("请在参考录音中截取连续、清楚的 3 至 20 秒，推荐 6 至 12 秒")
    if np.sqrt(np.mean(x * x)) < 0.004 or np.mean(np.abs(x) > 0.997) > 0.02:
        raise ValueError("参考音太轻或严重削波，请用正常音量在安静处重录")
    return x


def save_wav(path, samples, rate):
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not len(x) or not np.isfinite(x).all():
        raise ValueError("配音结果异常，请重新生成")
    x -= x.mean()
    voiced = np.flatnonzero(np.abs(x) > 0.006)
    if len(voiced) < rate * 0.015:
        raise ValueError("没有清晰人声，请核对参考音与逐字稿")
    first = max(0, voiced[0] - int(0.05 * rate))
    last = voiced[-1] + 1
    x = x[first : last + int(0.12 * rate)].copy()
    x[:100] *= np.linspace(0, 1, 100)
    x[-200:] *= np.linspace(1, 0, 200)
    x *= min(0.90 / np.abs(x).max(), 0.10 / np.sqrt(np.mean(x**2)))
    # Leave a short breath between separately generated sentences.
    x = np.pad(x, (0, int(0.26 * rate) - (len(x) - (last - first))))
    path = Path(path)
    tmp = path.with_suffix(".pending")
    with wave.open(str(tmp), "wb") as out:
        out.setparams((1, 2, int(rate), 0, "NONE", "uncompressed"))
        out.writeframes((x * 32767).astype("<i2").tobytes())
    tmp.replace(path)


def synthesize(job):
    sample = reference(job["reference"])
    transcript = job["reference_text"].strip()
    if not transcript:
        raise ValueError("需要所选参考录音的准确逐字稿")
    base = Path(job["models"])
    mac = job["engine"] == "mlx"
    if mac:
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model

        model = load_model(str(base / "qwen-mlx"))
    else:
        import torch
        from qwen_tts import Qwen3TTSModel

        cuda = torch.cuda.is_available()
        dtype = (
            (torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16)
            if cuda
            else torch.float32
        )
        model = Qwen3TTSModel.from_pretrained(
            str(base / "qwen-torch"),
            device_map="cuda:0" if cuda else "cpu",
            dtype=dtype,
            attn_implementation="sdpa",
        )
        prompt = model.create_voice_clone_prompt(
            ref_audio=(sample, 24000), ref_text=transcript
        )
    for line in job["lines"]:
        text = line["text"].strip()
        seed = line["seed"]
        random.seed(seed)
        np.random.seed(seed)
        tokens = max(68, int(len(text) * 5.8 + 35))
        if mac:
            mx.random.seed(seed)
            parts = list(
                model.generate(
                    text=text,
                    lang_code="chinese",
                    ref_audio=job["reference"],
                    ref_text=transcript,
                    temperature=0.65,
                    top_p=0.92,
                    top_k=40,
                    repetition_penalty=1.08,
                    max_tokens=tokens,
                )
            )
            if not parts:
                raise ValueError("本句没有生成音频，请重试")
            x = np.concatenate([np.asarray(s.audio).reshape(-1) for s in parts])
            rate = parts[0].sample_rate
        else:
            torch.manual_seed(seed)
            wavs, rate = model.generate_voice_clone(
                text=text,
                language="Chinese",
                voice_clone_prompt=prompt,
                max_new_tokens=tokens,
            )
            x = np.array(wavs[0], copy=True)
        save_wav(line["output"], x, rate)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("job", type=Path)
    synthesize(json.loads(p.parse_args().job.read_text(encoding="utf-8")))
