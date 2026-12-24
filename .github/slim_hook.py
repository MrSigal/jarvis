# PyInstaller runtime hook. openWakeWord imports scikit-learn + scipy (about 100 MB) only for training
# a personal verifier, which Sigi never does. An empty stand-in lets us leave both out of the package.
import sys
import types

_name = "openwakeword.custom_verifier_model"
_stub = types.ModuleType(_name)
_stub.train_custom_verifier = None
sys.modules[_name] = _stub
