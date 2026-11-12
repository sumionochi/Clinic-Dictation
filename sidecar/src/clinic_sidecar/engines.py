"""Which speech backend runs, chosen from the hardware and the environment.

- Apple Silicon: MLX on the Metal GPU (Whisper large-v3 + Sortformer), as before.
- NVIDIA GPU (Windows/Linux): faster-whisper large-v3 in float16; speakers on the CPU.
- CPU only: faster-whisper large-v3 in int8 for the final transcript and the smaller
  large-v3-turbo for the live pass, so the preview keeps up with the conversation.

Hospital IT can pin any choice with environment variables:
CLINIC_SPEECH_BACKEND (auto | mlx | faster-whisper), CLINIC_DEVICE (auto | cuda | cpu),
CLINIC_FINAL_MODEL, CLINIC_LIVE_MODEL, CLINIC_COMPUTE_TYPE, CLINIC_CPU_THREADS.
"""

import importlib.util
import os
import platform
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from clinic_sidecar.platform_tools import app_data_dir

# Hugging Face cache folders and weight files each backend needs, to switch Hugging Face
# to offline mode once they are on disk (so a consultation never causes network traffic).
CACHED_WEIGHTS = {
    "mlx-community/whisper-large-v3-mlx": "weights.npz",
    "mlx-community/diar_sortformer_4spk-v1-fp32": "model.safetensors",
    "large-v3": ("Systran/faster-whisper-large-v3", "model.bin"),
    "large-v3-turbo": ("mobiuslabsgmbh/faster-whisper-large-v3-turbo", "model.bin"),
}


@dataclass
class SpeechConfig:
    backend: str  # "mlx" | "faster-whisper"
    device: str  # "metal" | "cuda" | "cpu"
    final_model: str
    live_model: str
    compute_type: str | None
    diarizer: str  # "sortformer-mlx" | "sherpa-onnx"

    def describe(self) -> dict:
        return asdict(self)


def _apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def _load_pip_cuda() -> None:
    """With the `cuda` extra, CUDA's cuBLAS and cuDNN come as pip packages instead of a
    system install. Make their libraries findable before CTranslate2 loads them: a DLL
    directory on Windows, preloaded shared objects on Linux (LD_LIBRARY_PATH is read
    only at process start)."""
    try:
        import nvidia  # namespace package of nvidia-cublas-cu12 / nvidia-cudnn-cu12
    except ImportError:
        return
    roots = [Path(p) for p in getattr(nvidia, "__path__", [])]
    if sys.platform == "win32":
        for bin_dir in (d for root in roots for d in root.glob("*/bin")):
            os.add_dll_directory(str(bin_dir))
    elif sys.platform.startswith("linux"):
        import ctypes

        for lib in sorted(p for root in roots for p in root.glob("*/lib/lib*.so*")):
            try:
                ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass  # optional pieces that need other libraries; CTranslate2 only needs some


def _cuda_devices() -> int:
    _load_pip_cuda()
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count()
    except Exception:  # noqa: BLE001 - no CTranslate2 or no driver both mean "no GPU"
        return 0


def choose() -> SpeechConfig:
    backend = os.environ.get("CLINIC_SPEECH_BACKEND", "auto")
    if backend == "auto":
        backend = "mlx" if _apple_silicon() and importlib.util.find_spec("mlx_whisper") else "faster-whisper"
    if backend == "mlx":
        from clinic_sidecar.transcriber import FINAL_MODEL

        model = os.environ.get("CLINIC_FINAL_MODEL", FINAL_MODEL)
        return SpeechConfig("mlx", "metal", model, os.environ.get("CLINIC_LIVE_MODEL", model), None, "sortformer-mlx")
    if backend != "faster-whisper":
        raise RuntimeError(f"Unknown CLINIC_SPEECH_BACKEND {backend!r} (auto, mlx or faster-whisper)")

    device = os.environ.get("CLINIC_DEVICE", "auto")
    if device == "auto":
        device = "cuda" if _cuda_devices() > 0 else "cpu"
    compute = os.environ.get("CLINIC_COMPUTE_TYPE") or ("float16" if device == "cuda" else "int8")
    final = os.environ.get("CLINIC_FINAL_MODEL", "large-v3")
    live = os.environ.get("CLINIC_LIVE_MODEL") or (final if device == "cuda" else "large-v3-turbo")
    return SpeechConfig("faster-whisper", device, final, live, compute, "sherpa-onnx")


def models_dir() -> Path:
    return Path(os.environ.get("HF_HOME") or app_data_dir() / "models")


def go_offline_if_cached(config: SpeechConfig) -> bool:
    """Set HF_HUB_OFFLINE when every model the config needs is already on disk. Must run
    before huggingface_hub is imported, which reads the flag once."""
    names = {config.final_model, config.live_model}
    if config.diarizer == "sortformer-mlx":
        names.add("mlx-community/diar_sortformer_4spk-v1-fp32")
    hub = models_dir() / "hub"
    for name in names:
        entry = CACHED_WEIGHTS.get(name)
        if entry is None:
            return False  # a local folder or an unknown model: leave Hugging Face as configured
        repo, weights = entry if isinstance(entry, tuple) else (name, entry)
        snapshots = hub / f"models--{repo.replace('/', '--')}" / "snapshots"
        if not snapshots.is_dir() or not any((rev / weights).exists() for rev in snapshots.iterdir()):
            return False
    os.environ["HF_HUB_OFFLINE"] = "1"
    return True


def build(config: SpeechConfig):
    """(final transcriber, live transcriber, diarizer) for the config."""
    if config.backend == "mlx":
        from clinic_sidecar.diarizer import SortformerDiarizer
        from clinic_sidecar.transcriber import WhisperTranscriber

        final = WhisperTranscriber(config.final_model)
        live = final if config.live_model == config.final_model else WhisperTranscriber(config.live_model)
        return final, live, SortformerDiarizer()

    from clinic_sidecar.speech_portable import FasterWhisperTranscriber, SherpaDiarizer

    if config.device == "cuda":
        _load_pip_cuda()
    final = FasterWhisperTranscriber(config.final_model, config.device, config.compute_type or "int8")
    live = (
        final
        if config.live_model == config.final_model
        # Greedy decoding for the preview: it only has to keep up, the final pass is the record.
        else FasterWhisperTranscriber(config.live_model, config.device, config.compute_type or "int8", beam_size=1)
    )
    return final, live, SherpaDiarizer(models_dir())
