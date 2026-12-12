import requests
import zipfile
import os

def download_file(url, local_filename):
    """Download a file from a URL to a local path."""
    with requests.get(url, stream=True) as r:
        r.raise_for_status()
        with open(local_filename, 'wb') as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)
    return local_filename

def extract_zip(zip_path, extract_to):
    """Extract a zip file to a specified directory."""
    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
        zip_ref.extractall(extract_to)

def download_vosk_model():
    """Download and extract the Vosk small English model if not already present."""
    model_url = "https://alphacephei.com/vosk/models/vosk-model-hi-0.22.zip"
    zip_path = "vosk-model-hi-0.22.zip"
    extract_dir = "vosk_models"
    model_dir = os.path.join(extract_dir, "vosk-model-hi-0.22.zip")
    
    if not os.path.exists(model_dir):
        if not os.path.exists(extract_dir):
            os.makedirs(extract_dir)
        download_file(model_url, zip_path)
        extract_zip(zip_path, extract_dir)
        os.remove(zip_path)  # Optional: remove the zip file after extraction
    return model_dir

def download_piper_model():
    """Download the Piper model files (ONNX and JSON) if not already present."""
    onnx_url = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium/en_US-lessac-medium.onnx"
    json_url = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json"
    model_dir = "piper_models"
    onnx_path = os.path.join(model_dir, "en_US-lessac-medium.onnx")
    json_path = os.path.join(model_dir, "en_US-lessac-medium.onnx.json")
    
    if not os.path.exists(model_dir):
        os.makedirs(model_dir)
    if not os.path.exists(onnx_path):
        download_file(onnx_url, onnx_path)
    if not os.path.exists(json_path):
        download_file(json_url, json_path)
    return onnx_path, json_path

# Download models
vosk_model_path = download_vosk_model()
piper_onnx_path, piper_json_path = download_piper_model()

print(f"Vosk model downloaded to: {vosk_model_path}")
print(f"Piper model downloaded to: {piper_onnx_path} and {piper_json_path}")