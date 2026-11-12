import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from clinic_sidecar.diarizer import DIARIZATION_MODEL, PyannoteDiarizer


class FakeTensor:
    def __init__(self, audio):
        self.audio = audio
        self.batch_dimensions = []

    def unsqueeze(self, dimension):
        self.batch_dimensions.append(dimension)
        return self


class FakeAnnotation:
    def __init__(self, turns):
        self.turns = turns
        self.yield_label = None

    def itertracks(self, *, yield_label):
        self.yield_label = yield_label
        return iter((turn, None, speaker) for turn, speaker in self.turns)


def install_fake_pipeline(monkeypatch, annotation, constructions):
    pipeline = lambda audio: SimpleNamespace(
        exclusive_speaker_diarization=annotation,
        speaker_diarization=FakeAnnotation([]),
    )
    pyannote = ModuleType("pyannote")
    audio_module = ModuleType("pyannote.audio")

    class FakePipeline:
        @staticmethod
        def from_pretrained(model_name, *, token):
            constructions.append((model_name, token))
            return pipeline

    audio_module.Pipeline = FakePipeline
    pyannote.audio = audio_module
    monkeypatch.setitem(sys.modules, "pyannote", pyannote)
    monkeypatch.setitem(sys.modules, "pyannote.audio", audio_module)

    torch = ModuleType("torch")
    tensors = []

    def from_numpy(audio):
        tensor = FakeTensor(audio)
        tensors.append(tensor)
        return tensor

    torch.from_numpy = from_numpy
    monkeypatch.setitem(sys.modules, "torch", torch)
    return tensors


def test_pyannote_output_is_mapped_and_speakers_are_renumbered(monkeypatch) -> None:
    monkeypatch.setenv("HF_TOKEN", "test-token")
    annotation = FakeAnnotation(
        [
            (SimpleNamespace(start=1.0, end=2.0), "SPEAKER_02"),
            (SimpleNamespace(start=0.0, end=0.8), "SPEAKER_01"),
        ]
    )
    constructions = []
    tensors = install_fake_pipeline(monkeypatch, annotation, constructions)
    diarizer = PyannoteDiarizer()

    turns = diarizer.diarize(np.zeros(16_000, dtype=np.float64))

    assert diarizer.model_name == DIARIZATION_MODEL
    assert [(turn.start, turn.end, turn.speaker) for turn in turns] == [
        (0.0, 0.8, "S1"),
        (1.0, 2.0, "S2"),
    ]
    assert annotation.yield_label is True
    assert tensors[0].audio.dtype == np.float32
    assert tensors[0].audio.flags.c_contiguous
    assert tensors[0].batch_dimensions == [0]
    assert constructions == [(DIARIZATION_MODEL, "test-token")]


def test_pyannote_falls_back_to_regular_diarization(monkeypatch) -> None:
    monkeypatch.setenv("HF_TOKEN", "test-token")
    annotation = FakeAnnotation([(SimpleNamespace(start=0.0, end=1.0), "SPEAKER_00")])
    constructions = []
    install_fake_pipeline(monkeypatch, annotation, constructions)

    class PipelineWithoutExclusive:
        def __call__(self, _audio):
            return SimpleNamespace(speaker_diarization=annotation)

    pyannote_audio = sys.modules["pyannote.audio"]
    pyannote_audio.Pipeline.from_pretrained = staticmethod(
        lambda _model_name, *, token: PipelineWithoutExclusive()
    )

    turns = PyannoteDiarizer().diarize(np.zeros(16_000, dtype=np.float32))

    assert [(turn.start, turn.end, turn.speaker) for turn in turns] == [(0.0, 1.0, "S1")]


def test_missing_hugging_face_token_is_reported(monkeypatch) -> None:
    monkeypatch.delenv("HF_TOKEN", raising=False)

    with pytest.raises(RuntimeError, match="HF_TOKEN"):
        PyannoteDiarizer().diarize(np.ones(1, dtype=np.float32))


def test_empty_audio_does_not_load_model(monkeypatch) -> None:
    monkeypatch.delenv("HF_TOKEN", raising=False)

    assert PyannoteDiarizer().diarize(np.array([], dtype=np.float32)) == []
