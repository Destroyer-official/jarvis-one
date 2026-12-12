import importlib.util

for p in [
    "faster_whisper",
    "kokoro_onnx",
    "sounddevice",
    "soundfile",
    "onnxruntime",
    "openwakeword",
    "torch",
    "torchaudio",
    "numpy",
]:
    spec = importlib.util.find_spec(p)
    print(f"{p}: {'OK' if spec else 'MISSING'}")
