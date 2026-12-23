"""Local 25 fps MuseTalk 1.5 portrait inference for approved short intros.

Uses the official MuseTalk checkpoints, Whisper Tiny and SD VAE. A frontal
face crop and feathered mouth patch replace the full pose/segmentation stack.
Keep one visible speaker in frame, facing the camera, with a neutral mouth.
"""

import argparse
import json
import math
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import is_zipfile

os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import cv2
import imageio_ffmpeg
import numpy as np
import soundfile as sf
import torch
from PIL import Image, ImageOps, UnidentifiedImageError
from scipy.signal import resample_poly

FPS = 25
SR = 16000


def sound_features(wav, folder):
    """Each frame sees 10 audio instants × 5 Whisper layers, in time order."""
    from transformers import WhisperFeatureExtractor, WhisperModel

    samples, rate = sf.read(wav, dtype="float32", always_2d=True)
    if not 0.24 <= len(samples) / rate <= 30:
        raise ValueError("数字人单句支持 0.24 到 30 秒，建议开场只用 3 到 6 秒")
    mono = samples.mean(axis=1)
    if not np.isfinite(mono).all() or np.max(np.abs(mono)) < 0.001:
        raise ValueError("未检测到有效人声，请检查配音")
    if rate != SR:
        mono = resample_poly(mono, SR, rate)
    processor = WhisperFeatureExtractor.from_pretrained(folder, local_files_only=True)
    encoder = WhisperModel.from_pretrained(folder, local_files_only=True).eval().encoder
    inputs = processor(mono, sampling_rate=SR, return_tensors="pt").input_features
    layers = encoder(inputs, output_hidden_states=True).hidden_states
    hidden = torch.stack(layers, dim=2)[0, : len(mono) // 320]
    padded = torch.nn.functional.pad(hidden, (0, 0, 0, 0, 4, 8))
    frames = math.ceil(len(mono) / 640)
    features = torch.stack(
        [padded[2 * i : 2 * i + 10].flatten(0, 1) for i in range(frames)]
    )
    _, tokens, width = features.shape
    phase = torch.arange(tokens)[:, None] / (
        10000 ** (torch.arange(0, width, 2) / width)
    )
    return features + torch.stack((phase.sin(), phase.cos()), dim=2).flatten(1)


def load_models(root, device):
    from accelerate import init_empty_weights
    from diffusers import AutoencoderKL, UNet2DConditionModel

    folder = root / "face/musetalkV15"
    config = json.loads((folder / "musetalk.json").read_text(encoding="utf-8"))
    with init_empty_weights():
        net = UNet2DConditionModel.from_config(config)
    path = folder / "unet.pth"
    weights = torch.load(
        path, map_location="cpu", weights_only=True, mmap=is_zipfile(path)
    )
    net.load_state_dict(weights, assign=True)
    del weights
    dtype = torch.float32 if device == "cpu" else torch.float16
    net.eval().to(device=device, dtype=dtype)
    vae = AutoencoderKL.from_pretrained(root / "vae", local_files_only=True).eval()
    # SD's VAE may overflow at half precision on some devices.
    return net, vae.to(device)


def locate(rgb, detector, previous=None):
    h, w = rgb.shape[:2]
    scale = min(1.0, 800 / max(h, w))
    small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY))
    rects = detector.detectMultiScale(
        gray, scaleFactor=1.08, minNeighbors=6, minSize=(55, 55)
    )
    if len(rects) != 1:
        raise ValueError(
            "需要一张清晰、无遮挡的单人正脸。请换用靠近镜头的正面照片或短片"
        )
    box = np.array(rects[0], dtype=float) / scale
    if previous is not None:
        if np.linalg.norm(previous[:2] - box[:2]) > box[2] * 0.28:
            raise ValueError("检测到大幅移动或切镜，请换用稳定正面镜头")
        box = previous * 0.6 + box * 0.4
    x, y, size, _ = box
    if size < 110 or y + 1.03 * size > h:
        raise ValueError("请使用脸部更清晰、下巴完整的正面素材")
    # Nose bridge near the center and a small margin below the chin.
    xy = (x + size * 0.08, y, x + size * 0.92, min(h, y + size * 1.05))
    return tuple(round(v) for v in xy), box


def face_frames(path):
    try:
        photo = Image.open(path)
    except UnidentifiedImageError:
        photo = None
    if photo:
        with photo:
            image = ImageOps.exif_transpose(photo).convert("RGB")
            image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
            rgb = np.array(image)
            while True:
                yield rgb, True
    else:
        video = imageio_ffmpeg.read_frames(
            str(path),
            input_params=[
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
            ],
            output_params=[
                "-vf",
                "fps=25,scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            ],
        )
        try:
            w, h = next(video)["size"]
            for raw in video:
                yield np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3), False
        finally:
            video.close()


def encode(vae, rgb, rect, device):
    x, y, right, bottom = rect
    crop = cv2.resize(
        rgb[y:bottom, x:right], (256, 256), interpolation=cv2.INTER_LANCZOS4
    )
    tensor = torch.from_numpy(crop).permute(2, 0, 1).float().div_(127.5).sub_(1)
    pair = torch.stack((tensor, tensor))
    pair[0, :, 128:] = -1
    latent = vae.encode(pair.to(device)).latent_dist.mode()
    return latent.reshape(1, 8, 32, 32) * vae.config.scaling_factor


def blend(rgb, rect, patch):
    x, y, right, bottom = rect
    result = rgb.copy()
    roi = result[y:bottom, x:right]
    h, w = roi.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    distance = ((xx / w - 0.5) / 0.40) ** 2 + ((yy / h - 0.735) / 0.225) ** 2
    alpha = np.clip((1 - distance) / 0.64, 0, 1).astype(np.float32)[..., None]
    adjusted = cv2.resize(patch, (w, h), interpolation=cv2.INTER_CUBIC)
    roi[:] = np.rint(roi * (1 - alpha) + adjusted * alpha).astype(np.uint8)
    return result


@torch.inference_mode()
def run(face, audio, output, models):
    if output.exists():
        raise ValueError("输出文件已存在，请更换文件名")
    device = (
        "cuda"
        if torch.cuda.is_available()
        else "mps"
        if torch.backends.mps.is_available()
        else "cpu"
    )
    torch.set_num_threads(min(6, os.cpu_count() or 1))
    cv2.setNumThreads(2)
    detector = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_alt2.xml"
    )
    frames = face_frames(face)
    rgb, still = next(frames)
    rect, last = locate(rgb, detector)
    audio_features = sound_features(audio, models / "whisper")
    print(f"数字人口型 · {device} · {len(audio_features)} 帧", flush=True)
    net, vae = load_models(models, device)
    timestep = torch.zeros(1, device=device, dtype=torch.long)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        movie = Path(temp) / "avatar.mp4"
        height, width = (d - d % 2 for d in rgb.shape[:2])
        writer = imageio_ffmpeg.write_frames(
            str(movie),
            (width, height),
            fps=FPS,
            codec="libx264",
            macro_block_size=1,
            quality=None,
            output_params=[
                "-crf",
                "17",
                "-preset",
                "veryfast",
                "-movflags",
                "+faststart",
            ],
            audio_path=str(audio),
            audio_codec="aac",
        )
        writer.send(None)
        try:
            for i, feature in enumerate(audio_features):
                if i and not still:
                    try:
                        rgb, _ = next(frames)
                    except StopIteration:
                        raise ValueError(
                            "人像视频比配音短，请换更长视频或使用照片"
                        ) from None
                    rect, last = locate(rgb, detector, last)
                if i == 0 or not still:
                    latent = encode(vae, rgb, rect, device).to(dtype=net.dtype)
                hidden = feature[None].to(device=device, dtype=net.dtype)
                prediction = net(latent, timestep, encoder_hidden_states=hidden).sample
                decoded = vae.decode(
                    prediction.float() / vae.config.scaling_factor
                ).sample[0]
                if not torch.isfinite(decoded).all().item():
                    raise ValueError("模型输出异常，请检查显卡或推理环境")
                patch = (
                    decoded.permute(1, 2, 0)
                    .add(1)
                    .mul(127.5)
                    .clamp(0, 255)
                    .byte()
                    .cpu()
                    .numpy()
                )
                frame = blend(rgb, rect, patch)
                writer.send(np.ascontiguousarray(frame[:height, :width]))
                if (i + 1) % FPS == 0:
                    print(f"已合成 {i + 1}/{len(audio_features)} 帧", flush=True)
        finally:
            frames.close()
            writer.close()
        probe = cv2.VideoCapture(str(movie))
        count = int(probe.get(cv2.CAP_PROP_FRAME_COUNT))
        probe.release()
        if count != len(audio_features):
            raise ValueError("口型视频帧数不完整，请检查磁盘空间并重新生成")
        movie.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="根据已授权单人正脸和配音生成数字人口型"
    )
    for option in ("face", "audio", "output", "models"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    try:
        run(
            args.face.resolve(),
            args.audio.resolve(),
            args.output.resolve(),
            args.models.resolve(),
        )
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit(str(exc))
