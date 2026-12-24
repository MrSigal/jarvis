"""Optional voice lock: Sigi answers only her owner. Runs fully on this PC; the voice print never leaves it."""

import os
import threading
from typing import NamedTuple

from sigi.core import CFG, DATA_DIR, HERE, log

SAMPLE_RATE = 16000
DENIED = "\x00denied"           # what the ears return instead of words when it was somebody else
THRESHOLD = 0.32
WAKE_SLACK = 0.07               # "היי סיגי" alone is very short, so it is judged more gently
SAME_PERSON = 0.30              # enrolment recordings must be at least this alike


class Result(NamedTuple):
    """`ok, why = enroll(...)` or simply `if enroll(...)`. why: "" | "few" | "noisy" | "error"."""
    ok: bool
    why: str = ""

    def __bool__(self):
        return self.ok


def _samples(audio):
    """int16 bytes, int16 array or float array (-1..1) -> flat float32 in int16 scale."""
    import numpy as np
    if isinstance(audio, (bytes, bytearray, memoryview)):
        audio = np.frombuffer(bytes(audio)[:len(audio) // 2 * 2], np.int16)
    audio = np.asarray(audio)
    scale = 32767.0 if audio.dtype.kind == "f" else 1.0
    return audio.reshape(-1).astype(np.float32) * scale


_banks = None


def _mel_banks(nfft=512, n_mels=80):
    global _banks
    if _banks is None:
        import numpy as np

        def mel(f):
            return 1127.0 * np.log(1 + f / 700.0)
        pts = np.linspace(mel(20.0), mel(SAMPLE_RATE / 2), n_mels + 2)[:, None]
        fm = mel(np.arange(nfft // 2 + 1) * SAMPLE_RATE / nfft)[None, :]
        lo, mid, hi = pts[:-2], pts[1:-1], pts[2:]
        _banks = np.maximum(0, np.minimum((fm - lo) / (mid - lo), (hi - fm) / (hi - mid))).astype(np.float32)
    return _banks


def fbank80(audio):
    """Kaldi-style 80-bin log-mel features (25 ms window, 10 ms step), mean-normalised. None if too short."""
    import numpy as np
    x = _samples(audio)
    size, step, nfft = 400, 160, 512
    if x.size < size:
        return None
    fr = np.lib.stride_tricks.sliding_window_view(x, size)[::step]
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1)
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / (size - 1))) ** 0.85
    spec = np.abs(np.fft.rfft(fr * win, nfft)) ** 2
    feats = np.log(np.maximum(spec @ _mel_banks().T, 1.19e-7))
    return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)


class VoiceID:
    DENIED = DENIED

    def __init__(self, file=None, model=None):
        self.file = file or DATA_DIR / "voice.npy"
        self.model = model or HERE / "assets" / "speaker.onnx"
        self._lock = threading.RLock()
        self._sess = self._print = None
        self._loaded = False

    # ---- the stored voice print
    def _profile(self):
        with self._lock:
            if not self._loaded:
                self._loaded = True
                try:
                    if self.file.exists():
                        import numpy as np
                        p = np.load(self.file, allow_pickle=False).astype(np.float32).reshape(-1)
                        n = float(np.linalg.norm(p))
                        if not 0.5 < n < 2:              # also catches nan
                            raise ValueError("damaged file")
                        self._print = p / n
                except Exception as e:
                    log.warning("voice print unreadable, the lock stays open: %s", e)
            return self._print

    @property
    def enrolled(self):
        return self._profile() is not None

    @property
    def active(self):
        return bool(CFG.get("only_my_voice")) and self.enrolled

    def forget(self):
        """Deletes the voice print from memory and from the disk."""
        with self._lock:
            self._print, self._loaded = None, True
            try:
                self.file.unlink(missing_ok=True)
                return True
            except OSError as e:
                log.warning("voice print not deleted: %s", e)
                return False

    # ---- the model
    def ready(self):
        """Loads the model (about 0.2 s). Call ahead of time when the lock is on."""
        with self._lock:
            if self._sess is None:
                import onnxruntime as ort
                opt = ort.SessionOptions()
                opt.intra_op_num_threads = 2
                self._sess = ort.InferenceSession(str(self.model), sess_options=opt, providers=["CPUExecutionProvider"])
            return self._sess

    def embed(self, audio):
        """Unit voice-print vector of a 16 kHz recording, or None if it is too short."""
        import numpy as np
        if audio is None:
            return None
        x = _samples(audio)[:SAMPLE_RATE * 10]
        if x.size < SAMPLE_RATE * 0.5 or not np.any(x):
            return None
        sess = self.ready()
        e = sess.run(None, {sess.get_inputs()[0].name: fbank80(x / 32767.0)[None]})[0][0]
        n = float(np.linalg.norm(e))
        return e / n if n > 0 else None

    def enroll(self, clips):
        """Learns the owner's voice from a few short recordings (3 or more is best)."""
        import numpy as np
        try:
            found = [e for e in map(self.embed, clips) if e is not None]
            if len(found) < 2:
                return Result(False, "few")
            alike = [float(a @ b) for i, a in enumerate(found) for b in found[i + 1:]]
            log.info("voice enrol: similarity %s", ["%.2f" % s for s in alike])
            if min(alike) < SAME_PERSON:                 # not one person, or too noisy
                return Result(False, "noisy")
            p = np.mean(found, axis=0)
            p = (p / np.linalg.norm(p)).astype(np.float32)
            with self._lock:
                part = self.file.with_suffix(".part")
                with open(part, "wb") as f:
                    np.save(f, p, allow_pickle=False)
                os.replace(part, self.file)
                self._print, self._loaded = p, True
            return Result(True)
        except Exception:
            log.exception("voice enrol failed")
            return Result(False, "error")

    def allowed(self, audio, wake=False):
        """Is this the owner? Any technical problem counts as yes: the lock must never shut the owner out."""
        if not self.active:
            return True
        try:
            e = self.embed(audio)
            if e is None:
                return True
            score = float(self._profile() @ e)
        except Exception as e:
            log.warning("voice lock check failed, letting it through: %s", e)
            return True
        need = THRESHOLD - (WAKE_SLACK if wake else 0.0)
        log.info("voice lock: %.2f (needs %.2f)", score, need)
        return score >= need


voice_id = VoiceID()
