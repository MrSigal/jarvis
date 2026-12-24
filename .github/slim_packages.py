"""Build server only, before PyInstaller: fetch the shared wake-word models and drop big files Sigi never uses."""
import os
import shutil
import sys
from pathlib import Path

if not os.environ.get("GITHUB_ACTIONS"):
    sys.exit("only for the build server: it deletes files from the installed packages")

import openwakeword                      # noqa: E402
import openwakeword.utils                # noqa: E402

openwakeword.utils.download_models(model_names=["none"])       # just the small shared models
models = Path(openwakeword.__file__).parent / "resources" / "models"
NEEDED = {"melspectrogram.onnx", "embedding_model.onnx", "silero_vad.onnx",
          "melspectrogram.tflite", "embedding_model.tflite"}   # unused, but without them it downloads them at every start
for f in models.iterdir():
    if f.name not in NEEDED:
        f.unlink()
missing = NEEDED - {f.name for f in models.iterdir()}
if missing:
    sys.exit(f"missing models: {missing}")

site = models.parents[2]
sr = site / "speech_recognition"
shutil.rmtree(sr / "pocketsphinx-data", ignore_errors=True)    # offline English recogniser, 37 MB
for f in sr.glob("flac-*"):
    if f.name != "flac-win32.exe":
        f.unlink()
for name in ("docs", "examples", "tests"):
    shutil.rmtree(site / "pygame" / name, ignore_errors=True)
print("ready:", ", ".join(sorted(NEEDED)))
