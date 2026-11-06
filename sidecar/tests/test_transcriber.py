import sys
from types import ModuleType, SimpleNamespace

import numpy as np

from clinic_sidecar.transcriber import FINAL_MODEL, WhisperTranscriber


class FakeWhisperModel:
    def __init__(self, results, detections=()):
        self.results = iter(results)
        self.detections = iter(detections)
        self.calls = []
        self.detection_calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        segments, language, probability = next(self.results)
        return iter(segments), SimpleNamespace(language=language, language_probability=probability)

    def detect_language(self, audio):
        self.detection_calls.append(audio.size)
        return next(self.detections)


def install_fake_model(monkeypatch, model, constructions):
    module = ModuleType("faster_whisper")

    def create_model(*args, **kwargs):
        constructions.append((args, kwargs))
        return model

    module.WhisperModel = create_model
    monkeypatch.setitem(sys.modules, "faster_whisper", module)


def test_faster_whisper_output_maps_to_sidecar_segments(monkeypatch) -> None:
    raw_word = SimpleNamespace(word=" Hallo", start=0.1, end=0.6, probability=0.95)
    raw_segment = SimpleNamespace(
        start=0.0,
        end=1.0,
        text=" Hallo ",
        words=[raw_word],
        avg_logprob=-0.1,
        no_speech_prob=0.02,
    )
    model = FakeWhisperModel([([raw_segment], "de", 0.99)])
    constructions = []
    install_fake_model(monkeypatch, model, constructions)
    transcriber = WhisperTranscriber()

    segments = transcriber.transcribe(np.zeros(16_000, dtype=np.float32), "de")

    assert transcriber.model_name == FINAL_MODEL == "large-v3"
    assert segments[0].text == "Hallo"
    assert segments[0].language == "de"
    assert segments[0].avg_logprob == -0.1
    assert segments[0].no_speech_prob == 0.02
    assert segments[0].words[0].word == " Hallo"
    assert segments[0].words[0].probability == 0.95
    assert model.calls[0]["language"] == "de"
    assert model.calls[0]["word_timestamps"] is True
    assert constructions == [(("Systran/faster-whisper-large-v3",), {"device": "auto", "compute_type": "default"})]


def test_auto_language_redoes_confident_mixed_language_segment(monkeypatch) -> None:
    initial = SimpleNamespace(
        start=1.0,
        end=2.2,
        text="Hello there",
        words=[],
        avg_logprob=-0.2,
        no_speech_prob=0.0,
    )
    translated = SimpleNamespace(
        start=0.1,
        end=1.1,
        text=" Hello there ",
        words=[],
        avg_logprob=-0.1,
        no_speech_prob=0.0,
    )
    model = FakeWhisperModel(
        [([initial], "de", 0.99), ([translated], "en", 0.99)],
        detections=[("en", 0.95, [("en", 0.95)])],
    )
    install_fake_model(monkeypatch, model, [])

    segments = WhisperTranscriber().transcribe(np.zeros(48_000, dtype=np.float32), None)

    assert len(segments) == 1
    assert segments[0].text == "Hello there"
    assert segments[0].language == "en"
    assert segments[0].start == 1.0
    assert [call["language"] for call in model.calls] == [None, "en"]
    assert model.detection_calls == [int(1.4 * 16_000)]
