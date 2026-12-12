#!/usr/bin/env python
"""
Model downloader for Microsoft Phi-1.5 from Hugging Face.
"""

import os
import sys
import shutil
import argparse
from huggingface_hub import snapshot_download

def download_model(model_id="microsoft/phi-1_5", output_folder=None):
    """
    Download the Phi-1.5 model from Hugging Face and save it locally.
    
    Args:
        model_id (str): The HuggingFace model ID (default: "microsoft/phi-1_5").
        output_folder (str, optional): Custom folder name. If None, derived from model id.
        
    Returns:
        str or None: Local path to the downloaded model or None on failure.
    """
    # Derive output folder name from the model id if not provided
    if output_folder is None:
        output_folder = model_id.split('/')[-1].replace("-", "_").lower()
    
    models_dir = "models"
    model_path = os.path.join(models_dir, output_folder)
    
    # Create the main models directory if it doesn't exist
    if not os.path.exists(models_dir):
        os.makedirs(models_dir)
        print(f"Created models directory at {models_dir}")
    
    # Check if the model folder already exists
    if os.path.exists(model_path):
        print(f"Model folder already exists at {model_path}")
        return model_path

    print(f"Downloading {model_id} to {model_path}...")
    try:
        # Download the model repository using snapshot_download
        snapshot_download(repo_id=model_id, local_dir=model_path)
        print(f"Model downloaded and saved to {model_path}")
        return model_path
    except Exception as e:
        print(f"Error downloading model: {e}")
        return None

def main():
    parser = argparse.ArgumentParser(description="Download Phi-1.5 model from Hugging Face")
    parser.add_argument(
        "--model",
        type=str,
        default="microsoft/phi-1_5",
        help="HuggingFace model ID to download (default: 'microsoft/phi-1_5')"
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Custom output folder name (default: derived from model id)"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-download by removing existing folder"
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Automatically confirm download (non-interactive)"
    )
    
    args = parser.parse_args()
    
    output_folder = args.output or args.model.split('/')[-1].replace("-", "_").lower()
    model_path = os.path.join("models", output_folder)
    
    if os.path.exists(model_path) and args.force:
        print(f"Force flag enabled. Removing existing folder at {model_path}...")
        try:
            shutil.rmtree(model_path)
        except Exception as e:
            print(f"Error removing folder: {e}")
            sys.exit(1)
    elif os.path.exists(model_path) and not args.force:
        print(f"Model already exists at {model_path}. Use --force to re-download.")
        sys.exit(0)
    
    if not args.yes:
        response = input(f"This will download '{args.model}' to '{model_path}'. Continue? (y/n): ").lower().strip()
        if response != "y":
            print("Download cancelled.")
            sys.exit(0)
    
    downloaded_path = download_model(args.model, output_folder)
    if downloaded_path:
        print("\n=== Download Complete ===")
        print(f"Model saved to: {downloaded_path}")
        print("To use the model, point your code to the above directory.")
    else:
        print("\n=== Download Failed ===")
        sys.exit(1)

if __name__ == "__main__":
    main()
