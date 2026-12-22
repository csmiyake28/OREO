"""Qwen3-TTS 1.7B-Base speech module with auto CUDA/CPU, audio prep, and auto-ICL.

Usage in transcribe.py:
    import speech
    speech.warmup()                                  # Preload model & voice once
    speech.stream_speech(reply)                      # Play reply directly
    speech.generate_speech(reply, "output.wav")      # Save reply to WAV

Requirements:
    pip install -U qwen-tts soundfile sounddevice faster-whisper
"""
import os
import re
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel
from transformers.utils import logging as hf_logging

# Hide harmless Hugging Face generation notices (e.g., pad_token_id:2150)
hf_logging.set_verbosity_error()

# Use all CPU cores if falling back to CPU
torch.set_num_threads(os.cpu_count() or 4)

HERE = Path(__file__).resolve().parent

current_dir = Path.cwd()

voice_sample_path = current_dir / "voice_choice"

choice = "voice_sample (2).wav"  # Default voice sample filename; change as needed

VOICE_SAMPLE = voice_sample_path / choice  # Rename or point to your clean sample
PREPARED_VOICE_SAMPLE = HERE / "_voice_sample_prepared.wav"

# Optional: paste the exact words spoken in VOICE_SAMPLE for maximum accuracy.
# Leave blank ("") to auto-transcribe VOICE_SAMPLE once at startup via faster-whisper.
VOICE_REF_TEXT = ""

DEFAULT_MODEL_ID = os.environ.get("QWEN_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-Base")
MAX_REF_SECONDS = 15.0  # Qwen3-TTS quality peaks at 10-15s; >20-30s risks hangs


def change_choice(int):
    """Return the voice sample filename based on the user's choice."""
    if int == 1:
        return "voice_sample (2).wav"
    elif int == 2:
        return "voice_sample (3).wav"
    elif int == 3:
        return "voice_sample (4).wav"
    else:
        raise ValueError("Invalid choice. Please select 1, 2, or 3.")

def get_device() -> str:
    """Return 'cuda:0' if CUDA is available, otherwise 'cpu'."""
    override = os.environ.get("SPEECH_DEVICE", "").strip().lower()
    if override == "cpu":
        return "cpu"
    if override.startswith("cuda"):
        if torch.cuda.is_available():
            return "cuda:0"
        print("[speech] SPEECH_DEVICE=cuda requested, but CUDA is unavailable. Using CPU.")
        return "cpu"
    return "cuda:0" if torch.cuda.is_available() else "cpu"


def _prepare_reference_audio(src_path: Path) -> Path:
    """Convert reference WAV to mono, cap at 15s, and append 0.5s clean silence."""
    data, sr = sf.read(str(src_path), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)

    max_samples = int(sr * MAX_REF_SECONDS)
    if len(data) > max_samples:
        print(
            f"[speech] Trimming reference audio from {len(data) / sr:.1f}s to {MAX_REF_SECONDS:.0f}s."
        )
        data = data[:max_samples]

    # Appending 0.5s silence prevents Qwen3-TTS ICL mode from echoing the clip's last word
    pad = np.zeros(int(sr * 0.5), dtype=np.float32)
    prepared = np.clip(np.concatenate([data, pad]), -1.0, 1.0)
    sf.write(str(PREPARED_VOICE_SAMPLE), prepared, sr, subtype="PCM_16")
    return PREPARED_VOICE_SAMPLE


def _resolve_ref_text(wav_path: Path) -> str:
    """Return manual VOICE_REF_TEXT, or auto-transcribe the reference clip once."""
    if VOICE_REF_TEXT.strip():
        return VOICE_REF_TEXT.strip()

    try:
        from faster_whisper import WhisperModel

        print("[speech] Auto-transcribing reference voice sample for full ICL mode...", flush=True)
        asr = WhisperModel("base", device="cpu", compute_type="int8")
        segments, _ = asr.transcribe(str(wav_path), beam_size=5)
        transcript = " ".join(seg.text.strip() for seg in segments).strip()
        if transcript:
            print(f"[speech] Reference transcript: {transcript}", flush=True)
            return transcript
    except Exception as exc:
        print(f"[speech] Auto-transcribe skipped ({exc}); using x-vector-only mode.", flush=True)

    return ""


@lru_cache(maxsize=1)
def _load_qwen_and_voice():
    """Load Qwen3-TTS 1.7B-Base once and precompute the reusable voice clone prompt."""
    if not VOICE_SAMPLE.is_file():
        raise FileNotFoundError(f"Put your clean voice sample here: {VOICE_SAMPLE}")

    device = get_device()
    t0 = time.perf_counter()

    if device.startswith("cuda"):
        gpu_name = torch.cuda.get_device_name(0)
        # Never use float16 on RTX 20-series / Turing (causes NaN crashes)
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float32
        print(f"[speech] Loading {DEFAULT_MODEL_ID} on CUDA ({gpu_name}, {dtype})...", flush=True)
    else:
        dtype = torch.float32
        print(f"[speech] Loading {DEFAULT_MODEL_ID} on CPU (expect slow generation)...", flush=True)

    load_kwargs = {"device_map": device, "dtype": dtype}
    if device.startswith("cuda"):
        try:
            import flash_attn  # noqa: F401
            load_kwargs["attn_implementation"] = "flash_attention_2"
        except ImportError:
            load_kwargs["attn_implementation"] = "sdpa"

    model = Qwen3TTSModel.from_pretrained(DEFAULT_MODEL_ID, **load_kwargs)

    prepared_wav = _prepare_reference_audio(VOICE_SAMPLE)
    ref_text = _resolve_ref_text(prepared_wav)
    use_x_vector_only = not bool(ref_text)

    with torch.inference_mode():
        voice_prompt = model.create_voice_clone_prompt(
            ref_audio=str(prepared_wav),
            ref_text=ref_text or None,
            x_vector_only_mode=use_x_vector_only,
        )

    mode_label = "x-vector-only" if use_x_vector_only else "full ICL"
    print(f"[speech] Ready in {time.perf_counter() - t0:.1f}s ({mode_label} mode).", flush=True)
    return model, voice_prompt, device


def warmup() -> str:
    """Preload the 1.7B-Base model and voice clone prompt at startup."""
    _, _, device = _load_qwen_and_voice()
    return device


def _clean_text_for_tts(text: str) -> str:
    """Strip markdown and replace em-dashes so Qwen3-TTS reads cleanly."""
    cleaned = text.replace("—", ", ").replace("–", ", ")
    cleaned = re.sub(r"[*_`#]+", "", cleaned)
    return " ".join(cleaned.split())


def _synthesize(
    text: str,
    language: str = "English",
    temperature: float = 0.75,
) -> tuple[np.ndarray, int]:
    """Run Qwen3-TTS 1.7B-Base inference and return (float32_audio, sample_rate)."""
    model, voice_prompt, device = _load_qwen_and_voice()
    clean_text = _clean_text_for_tts(text)

    # Cap tokens proportionally (~12 tokens/sec) to prevent runaway silence loops
    max_tokens = min(1024, max(160, len(clean_text) * 3))

    t0 = time.perf_counter()
    print(f"[speech] Generating on {device}...", flush=True)
    with torch.inference_mode():
        wavs, sr = model.generate_voice_clone(
            text=clean_text,
            language=language,
            voice_clone_prompt=voice_prompt,
            max_new_tokens=max_tokens,
            do_sample=True,
            top_k=50,
            top_p=1.0,
            temperature=temperature,
            repetition_penalty=1.05,
        )
    print(f"[speech] Generated in {time.perf_counter() - t0:.1f}s", flush=True)

    audio = np.asarray(wavs[0], dtype=np.float32)
    return np.clip(audio, -1.0, 1.0), sr


def generate_speech(
    text: str,
    output_file: str,
    language: str = "English",
    temperature: float = 0.75,
) -> str:
    """Generate speech from text and save to a WAV file."""
    if not text or not text.strip():
        raise ValueError("text must not be empty")

    audio, sr = _synthesize(text, language=language, temperature=temperature)
    destination = Path(output_file).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(destination), audio, sr, subtype="PCM_16")
    return str(destination)


def stream_speech(
    text: str,
    language: str = "English",
    temperature: float = 0.75,
) -> None:
    """Generate and play speech directly through the default speaker."""
    if not text or not text.strip():
        raise ValueError("text must not be empty")

    import sounddevice as sd

    audio, sr = _synthesize(text, language=language, temperature=temperature)
    sd.play(audio, samplerate=sr)
    sd.wait()


