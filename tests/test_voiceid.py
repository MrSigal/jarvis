import wave

import pytest

np = pytest.importorskip("numpy")

from sigi import voiceid
from sigi.core import CFG, HERE
from sigi.voiceid import SAMPLE_RATE, VoiceID


def person(sign, seconds=1.0):
    return np.full(int(SAMPLE_RATE * seconds), 1000 * sign, np.int16)


@pytest.fixture
def lock(tmp_path, monkeypatch):
    monkeypatch.setitem(CFG, "only_my_voice", True)
    v = VoiceID(file=tmp_path / "voice.npy")

    def embed(x):
        x = np.asarray(x)
        if len(x) < SAMPLE_RATE * 0.5:
            return None
        return np.array([1, 0], np.float32) if x[0] > 0 else np.array([0, 1], np.float32)
    v.embed = embed
    return v


def test_open_until_enrolled(lock):
    assert not lock.enrolled and not lock.active
    assert lock.allowed(person(-1))


def test_enrol_lock_reload_forget(lock, tmp_path, monkeypatch):
    ok, why = lock.enroll([person(1)] * 3)
    assert ok and why == "" and lock.enrolled
    assert [p.name for p in tmp_path.iterdir()] == ["voice.npy"]
    assert lock.allowed(person(1)) and not lock.allowed(person(-1))
    assert lock.allowed(person(-1, 0.1))                     # too short to judge
    again = VoiceID(file=lock.file)
    assert again.enrolled
    monkeypatch.setitem(CFG, "only_my_voice", False)
    assert lock.allowed(person(-1))
    assert lock.forget() and not lock.enrolled and not list(tmp_path.iterdir())
    assert not VoiceID(file=lock.file).enrolled


def test_enrol_refuses_bad_recordings(lock):
    few = lock.enroll([person(1), person(1, 0.1)])
    assert not few and few.why == "few"
    mixed = lock.enroll([person(1), person(-1)])
    assert not mixed and mixed.why == "noisy"
    assert not lock.enrolled and not lock.file.exists()


def test_problems_never_lock_the_owner_out(lock):
    lock.enroll([person(1)] * 2)

    def broken(_):
        raise RuntimeError("no model")
    lock.embed = broken
    assert lock.allowed(person(-1))
    assert lock.enroll([person(1)] * 2).why == "error"
    lock.file.write_bytes(b"garbage")
    damaged = VoiceID(file=lock.file)
    assert not damaged.enrolled and damaged.allowed(person(-1))


def test_features_shape_and_input_kinds():
    x = (np.sin(np.arange(SAMPLE_RATE) * 0.1) * 8000).astype(np.int16)
    a = voiceid.fbank80(x)
    assert a.shape == (98, 80) and abs(a.mean()) < 1e-3
    assert np.allclose(a, voiceid.fbank80(x.tobytes()))
    assert np.allclose(a, voiceid.fbank80((x / 32767).astype(np.float32)), atol=0.05)
    assert voiceid.fbank80(x[:100]) is None


def test_real_model(tmp_path, monkeypatch):
    pytest.importorskip("onnxruntime")
    if not (HERE / "assets" / "speaker.onnx").exists():
        pytest.skip("model not here")
    monkeypatch.setitem(CFG, "only_my_voice", True)
    clips = []
    for name in ("test_call.wav", "test_other.wav"):
        with wave.open(str(HERE / "assets" / name)) as w:
            assert (w.getframerate(), w.getnchannels()) == (SAMPLE_RATE, 1)
            clips.append(np.frombuffer(w.readframes(w.getnframes()), np.int16))
    v = VoiceID(file=tmp_path / "voice.npy")
    me = clips[1]
    third = len(me) // 3
    result = v.enroll([me, me[:third * 2], me[third:]])
    assert result, result.why
    assert v.allowed(me) and v.allowed((me * 0.3).astype(np.int16))
    noise = np.random.default_rng(1).normal(0, 3000, SAMPLE_RATE * 2).astype(np.int16)
    assert not v.allowed(noise)
