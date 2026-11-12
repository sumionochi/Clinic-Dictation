import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clinic_sidecar import engines, platform_tools, serve
from clinic_sidecar.main import create_app
from clinic_sidecar.transcriber import SAMPLE_RATE, PerLineLanguage, Segment
from tests.test_recording import FakeDiarizer, FakeTranscriber

# ── Backend choice ───────────────────────────────────────────────────────────


def test_cpu_uses_int8_and_a_smaller_live_model(monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "faster-whisper")
    monkeypatch.setenv("CLINIC_DEVICE", "cpu")
    c = engines.choose()
    assert (c.device, c.compute_type, c.final_model, c.live_model, c.diarizer) == (
        "cpu", "int8", "large-v3", "large-v3-turbo", "sherpa-onnx"
    )


def test_gpu_uses_float16_and_the_full_model_live(monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "faster-whisper")
    monkeypatch.setenv("CLINIC_DEVICE", "cuda")
    c = engines.choose()
    assert (c.compute_type, c.final_model, c.live_model) == ("float16", "large-v3", "large-v3")


def test_auto_device_falls_back_to_cpu_without_a_gpu(monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "faster-whisper")
    monkeypatch.delenv("CLINIC_DEVICE", raising=False)
    monkeypatch.setattr(engines, "_cuda_devices", lambda: 0)
    assert engines.choose().device == "cpu"
    monkeypatch.setattr(engines, "_cuda_devices", lambda: 1)
    assert engines.choose().device == "cuda"


def test_overrides_and_unknown_backend(monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "faster-whisper")
    monkeypatch.setenv("CLINIC_DEVICE", "cpu")
    monkeypatch.setenv("CLINIC_LIVE_MODEL", "large-v3")
    monkeypatch.setenv("CLINIC_COMPUTE_TYPE", "int8_float32")
    c = engines.choose()
    assert (c.live_model, c.compute_type) == ("large-v3", "int8_float32")
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "vulkan")
    with pytest.raises(RuntimeError):
        engines.choose()


def test_offline_only_when_every_model_is_cached(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    config = engines.SpeechConfig("faster-whisper", "cpu", "large-v3", "large-v3-turbo", "int8", "sherpa-onnx")

    def cache(repo: str, weights: str) -> None:
        snap = tmp_path / "hub" / f"models--{repo.replace('/', '--')}" / "snapshots" / "abc"
        snap.mkdir(parents=True)
        (snap / weights).write_bytes(b"x")

    cache("Systran/faster-whisper-large-v3", "model.bin")
    assert not engines.go_offline_if_cached(config)
    cache("mobiuslabsgmbh/faster-whisper-large-v3-turbo", "model.bin")
    assert engines.go_offline_if_cached(config)


# ── Per-line language (shared by every backend) ──────────────────────────────


class ScriptedWhisper(PerLineLanguage):
    """German overall; the second line is English and only right when redone in English."""

    model_name = "scripted"

    def _run(self, audio, language, offset=0.0):
        if language == "en":
            return [Segment(offset, offset + audio.size / SAMPLE_RATE, "No allergies.", language="en")], "en"
        return [Segment(0.0, 2.0, "Haben Sie Allergien?"), Segment(2.0, 4.0, "Nein Allergien.")], "de"

    def _detect_language(self, audio):
        return ("en", 0.9) if audio.size < 3 * SAMPLE_RATE and self._second else ("de", 0.9)

    _second = False

    def _fix_language_per_line(self, audio, segments, main):
        out = []
        for i, seg in enumerate(segments):
            self._second = i == 1
            out += super()._fix_language_per_line(audio, [seg], main)
        return out


def test_a_line_in_another_language_is_redone_in_that_language() -> None:
    segments = ScriptedWhisper().transcribe(np.zeros(4 * SAMPLE_RATE, dtype=np.float32), None)
    assert [s.text for s in segments] == ["Haben Sie Allergien?", "No allergies."]
    assert ScriptedWhisper().transcribe(np.zeros(4 * SAMPLE_RATE, dtype=np.float32), "de")[1].text == "Nein Allergien."


# ── Tools ────────────────────────────────────────────────────────────────────


def test_tool_locations_can_be_set_by_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLINIC_TOOLS_DIR", str(tmp_path))
    monkeypatch.delenv("FHIR_VALIDATOR_JAR", raising=False)
    monkeypatch.delenv("CLINIC_VERAPDF", raising=False)
    assert platform_tools.validator_jar() == tmp_path / "validator_cli.jar"
    assert platform_tools.verapdf_path().parent == tmp_path / "verapdf"


# ── Server mode ──────────────────────────────────────────────────────────────


def test_keygen_stores_only_a_hash(tmp_path) -> None:
    keys = tmp_path / "keys.json"
    key = serve.keygen(keys, "station-04")
    assert key not in keys.read_text()
    assert list(serve.load_clients(keys).values()) == ["station-04"]
    with pytest.raises(SystemExit):
        serve.keygen(keys, "station-04")


def test_server_refuses_the_network_without_tls(tmp_path) -> None:
    keys = tmp_path / "keys.json"
    serve.keygen(keys, "station-04")
    with pytest.raises(SystemExit, match="TLS"):
        serve.main(["run", "--keys", str(keys), "--data-dir", str(tmp_path / "d"), "--host", "0.0.0.0"])


def test_each_workstation_key_works_and_is_logged(tmp_path) -> None:
    keys = tmp_path / "keys.json"
    key = serve.keygen(keys, "station-04")
    app = create_app(data_dir=tmp_path, clients=serve.load_clients(keys), dev=False, watch_parent=False,
                     transcriber=FakeTranscriber(), diarizer=FakeDiarizer())
    client = TestClient(app)
    assert client.get("/health", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert client.get("/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/health").status_code == 401
    log = [json.loads(line) for line in (tmp_path / "access.log").read_text().splitlines()]
    assert [(e["client"], e["status"]) for e in log] == [("station-04", 200), (None, 401), (None, 401)]


def test_health_reports_the_speech_backend(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_SPEECH_BACKEND", "faster-whisper")
    monkeypatch.setenv("CLINIC_DEVICE", "cpu")
    monkeypatch.setenv("HF_HOME", str(tmp_path / "models"))
    client = TestClient(create_app(token="t", data_dir=tmp_path), headers={"Authorization": "Bearer t"})
    speech = client.get("/health").json()["speech"]
    assert (speech["backend"], speech["device"], speech["live_model"]) == ("faster-whisper", "cpu", "large-v3-turbo")
