"""Speech recognition for the final (accurate) pass, with faster-whisper."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16_000
FINAL_MODEL = "large-v3"
MODEL_REPOSITORIES = {"large-v3": "Systran/faster-whisper-large-v3"}
LANGUAGE_SWITCH_MIN_PROB = 0.6
LANGUAGE_CHECK_MIN_SECONDS = 1.0


@dataclass
class Word:
    word: str
    start: float
    end: float
    probability: float


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    language: str | None = None


class Transcriber(Protocol):
    model_name: str

    def transcribe(self, audio: np.ndarray, language: str | None) -> list[Segment]: ...


class WhisperTranscriber:
    """faster-whisper; model files are downloaded on first use into HF_HOME."""

    def __init__(self, model_name: str = FINAL_MODEL) -> None:
        self.model_name = model_name
        self._model = None

    def _get_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            model_path = MODEL_REPOSITORIES.get(self.model_name, self.model_name)
            self._model = WhisperModel(model_path, device="auto", compute_type="default")
        return self._model

    def transcribe(self, audio: np.ndarray, language: str | None) -> list[Segment]:
        segments, detected = self._run(audio, language)
        if language is None:
            segments = self._fix_language_per_line(audio, segments, detected)
        return segments

    def _run(self, audio: np.ndarray, language: str | None, offset: float = 0.0) -> tuple[list[Segment], str]:
        raw_segments, info = self._get_model().transcribe(
            audio,
            language=language,
            beam_size=5,
            word_timestamps=True,
            condition_on_previous_text=False,
        )
        used = str(info.language or language or "")
        segments = []
        for raw in raw_segments:
            text = str(raw.text).strip()
            if not text:
                continue
            segments.append(
                Segment(
                    start=float(raw.start) + offset,
                    end=float(raw.end) + offset,
                    text=text,
                    words=[
                        Word(
                            word=str(word.word),
                            start=float(word.start) + offset,
                            end=float(word.end) + offset,
                            probability=float(word.probability),
                        )
                        for word in (raw.words or [])
                    ],
                    avg_logprob=raw.avg_logprob,
                    no_speech_prob=raw.no_speech_prob,
                    language=used or None,
                )
            )
        return segments, used

    def _detect_language(self, audio: np.ndarray) -> tuple[str, float]:
        language, probability, _ = self._get_model().detect_language(audio)
        return str(language), float(probability)

    def _fix_language_per_line(self, audio: np.ndarray, segments: list[Segment], main: str) -> list[Segment]:
        out: list[Segment] = []
        for seg in segments:
            if seg.end - seg.start < LANGUAGE_CHECK_MIN_SECONDS:
                out.append(seg)
                continue
            lo = max(0, int((seg.start - 0.1) * SAMPLE_RATE))
            hi = min(audio.size, int((seg.end + 0.1) * SAMPLE_RATE))
            clip = audio[lo:hi]
            lang, prob = self._detect_language(clip)
            if lang == main or prob < LANGUAGE_SWITCH_MIN_PROB:
                out.append(seg)
                continue
            redone, _ = self._run(clip, lang, offset=lo / SAMPLE_RATE)
            out.extend(redone or [seg])
        return out


class TranscriptionWorker:
    """Runs jobs one at a time on a single dedicated thread."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="transcription")

    def submit(self, job: Callable[[], None]) -> Future[None]:
        return self._executor.submit(job)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


def pcm16_to_float32(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
