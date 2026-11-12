"""Speech on Windows and Linux (and Intel Macs): faster-whisper and sherpa-onnx.

faster-whisper runs the same Whisper large-v3 weights as the MLX backend, converted
for CTranslate2: float16 on an NVIDIA GPU, int8 on the CPU. Speaker separation uses
sherpa-onnx with pyannote segmentation-3.0 and a CAM++ speaker embedding, on the CPU
everywhere. Models are downloaded on first use into the same models folder as the
MLX ones, and nothing is fetched again once they are there.
"""

import os
import tarfile
import tempfile
from pathlib import Path

import httpx
import numpy as np

from clinic_sidecar.diarizer import SpeakerTurn, renumber
from clinic_sidecar.transcriber import PerLineLanguage, Segment, Word

SHERPA_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SEGMENTATION = (
    f"{SHERPA_RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
)
EMBEDDING = (
    f"{SHERPA_RELEASES}/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
)
CLUSTER_THRESHOLD = 0.5


def cpu_threads() -> int:
    return int(os.environ.get("CLINIC_CPU_THREADS") or os.cpu_count() or 4)


class FasterWhisperTranscriber(PerLineLanguage):
    """Whisper through CTranslate2. `model` is a faster-whisper size ("large-v3",
    "large-v3-turbo") or a converted model folder."""

    def __init__(self, model: str, device: str, compute_type: str, beam_size: int = 5) -> None:
        self.model = model
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self.model_name = f"faster-whisper {model} ({device}, {compute_type})"
        self._whisper = None

    def _load(self):
        if self._whisper is None:
            from faster_whisper import WhisperModel  # imported here so it loads on the worker thread

            self._whisper = WhisperModel(
                self.model, device=self.device, compute_type=self.compute_type, cpu_threads=cpu_threads()
            )
        return self._whisper

    def _run(self, audio: np.ndarray, language: str | None, offset: float = 0.0) -> tuple[list[Segment], str]:
        raw, info = self._load().transcribe(
            audio,
            language=language,
            beam_size=self.beam_size,
            word_timestamps=True,
            # As in the MLX backend: no earlier text fed back, so silence is not filled with repeats.
            condition_on_previous_text=False,
        )
        used = info.language or language or ""
        segments: list[Segment] = []
        for seg in raw:  # a generator: decoding happens while iterating
            text = seg.text.strip()
            if not text:
                continue
            segments.append(
                Segment(
                    start=float(seg.start) + offset,
                    end=float(seg.end) + offset,
                    text=text,
                    words=[
                        Word(word=w.word, start=float(w.start) + offset, end=float(w.end) + offset,
                             probability=float(w.probability))
                        for w in (seg.words or [])
                    ],
                    avg_logprob=seg.avg_logprob,
                    no_speech_prob=seg.no_speech_prob,
                    language=used or None,
                )
            )
        return segments, used

    def _detect_language(self, audio: np.ndarray) -> tuple[str, float]:
        lang, prob, _ = self._load().detect_language(audio)
        return lang, float(prob)


class SherpaDiarizer:
    """Who spoke when, on the CPU of any platform."""

    model_name = "sherpa-onnx pyannote-3.0 + CAM++"

    def __init__(self, models_dir: Path) -> None:
        self.models_dir = models_dir / "sherpa-onnx"
        self._sd = None

    def _config(self, num_clusters: int = -1):
        import sherpa_onnx

        threads = cpu_threads()
        return sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(ensure_model(self.models_dir, *SEGMENTATION))
                ),
                num_threads=threads,
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(ensure_model(self.models_dir, *EMBEDDING)), num_threads=threads
            ),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_clusters, threshold=CLUSTER_THRESHOLD),
        )

    def _load(self):
        if self._sd is None:
            import sherpa_onnx

            config = self._config()
            if not config.validate():
                raise RuntimeError("sherpa-onnx diarization config is invalid; check the model files")
            self._sd = sherpa_onnx.OfflineSpeakerDiarization(config)
        return self._sd

    def diarize(self, audio: np.ndarray, max_speakers: int | None = None) -> list[SpeakerTurn]:
        sd = self._load()
        samples = np.ascontiguousarray(audio, dtype=np.float32)
        result = sd.process(samples).sort_by_start_time()
        found = len({s.speaker for s in result})
        if max_speakers and found > max_speakers:
            # More voices than people present: one person was split. Cluster again into
            # exactly as many voices as people consented.
            sd.set_config(self._config(num_clusters=max_speakers))
            try:
                result = sd.process(samples).sort_by_start_time()
            finally:
                sd.set_config(self._config())
        return renumber([SpeakerTurn(float(s.start), float(s.end), f"spk{s.speaker}") for s in result])


def ensure_model(root: Path, url: str, relative: str) -> Path:
    """The model file, downloaded (and unpacked, for .tar.bz2) the first time."""
    target = root / relative
    if target.exists():
        return target
    if os.environ.get("HF_HUB_OFFLINE") == "1" or os.environ.get("CLINIC_OFFLINE") == "1":
        raise RuntimeError(f"Model missing and downloads are switched off: put it at {target}")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        part = Path(tmp) / url.rsplit("/", 1)[1]
        with httpx.stream("GET", url, follow_redirects=True, timeout=120) as res:
            res.raise_for_status()
            with open(part, "wb") as f:
                for chunk in res.iter_bytes(1 << 20):
                    f.write(chunk)
        if part.name.endswith(".tar.bz2"):
            with tarfile.open(part, "r:bz2") as tar:
                tar.extractall(root, filter="data")
        else:
            part.replace(target)
    if not target.exists():
        raise RuntimeError(f"Download of {url} did not contain {relative}")
    return target

