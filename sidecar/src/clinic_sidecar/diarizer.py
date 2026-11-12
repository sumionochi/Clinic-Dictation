# Adapted from TranscriptionSuite (https://github.com/homelab-00/TranscriptionSuite) —
# server/backend/core/sortformer_engine.py; the speaker-renumbering helper is retained.
"""Who spoke when, using pyannote.audio's local community diarization pipeline."""

import os
from dataclasses import dataclass
from typing import Protocol

import numpy as np

DIARIZATION_MODEL = "pyannote/speaker-diarization-community-1"
SAMPLE_RATE = 16_000


@dataclass
class SpeakerTurn:
    start: float
    end: float
    speaker: str  # "S1", "S2", … in order of first appearance


class Diarizer(Protocol):
    model_name: str

    def diarize(self, audio: np.ndarray) -> list[SpeakerTurn]: ...


class PyannoteDiarizer:
    def __init__(self, model_name: str = DIARIZATION_MODEL) -> None:
        self.model_name = model_name
        self._pipeline = None

    def diarize(self, audio: np.ndarray) -> list[SpeakerTurn]:
        if audio.size == 0:
            return []

        pipeline = self._get_pipeline()
        import torch

        waveform = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32)).unsqueeze(0)
        output = pipeline({"waveform": waveform, "sample_rate": SAMPLE_RATE})
        annotation = getattr(output, "exclusive_speaker_diarization", None)
        if annotation is None:
            annotation = output.speaker_diarization
        turns = [
            SpeakerTurn(float(segment.start), float(segment.end), str(speaker))
            for segment, _, speaker in annotation.itertracks(yield_label=True)
        ]
        return renumber(turns)

    def _get_pipeline(self):
        if self._pipeline is None:
            token = os.environ.get("HF_TOKEN")
            if not token:
                raise RuntimeError(
                    "Speaker diarization requires HF_TOKEN. Accept the model conditions for "
                    f"{self.model_name} on Hugging Face, then set a read token in HF_TOKEN."
                )
            from pyannote.audio import Pipeline

            self._pipeline = Pipeline.from_pretrained(self.model_name, token=token)
        return self._pipeline


def renumber(turns: list[SpeakerTurn]) -> list[SpeakerTurn]:
    """Name speakers S1, S2, … by when they first speak, so 'S1' is whoever opened
    the conversation, however the model happened to index them."""
    turns = sorted(turns, key=lambda t: t.start)
    names: dict[str, str] = {}
    for t in turns:
        names.setdefault(t.speaker, f"S{len(names) + 1}")
    return [SpeakerTurn(t.start, t.end, names[t.speaker]) for t in turns]
