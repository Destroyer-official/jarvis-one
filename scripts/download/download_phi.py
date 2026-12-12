#!/usr/bin/env python
"""
Download script for Microsoft Phi-1.5 model.
This script downloads Phi-1.5 model and saves it to the models directory.
"""

import os
import sys
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

def download_model():
    """Download the Phi-1.5 model and tokenizer from Hugging Face and save locally."""
    # Model details
    model_id = "microsoft/phi-1_5"
    
    # Create models directory if it doesn't exist
    model_folder = "phi_1_5"
    models_dir = 'models'
    model_path = os.path.join(models_dir, model_folder)
    
    # Ensure models directory exists
    if not os.path.exists(models_dir):
        os.makedirs(models_dir)
        print(f"Created models directory at {models_dir}")
    
    # Check if model already exists
    if os.path.exists(model_path):
        print(f"Model already exists at {model_path}")
        return model_path
    
    print(f"Downloading {model_id} to {model_path}...")
    print("Estimated RAM usage: ~5GB")
    
    # Try to download the model
    try:
        # Download tokenizer first
        print("Downloading tokenizer...")
        tokenizer = AutoTokenizer.from_pretrained(model_id)
        tokenizer.save_pretrained(model_path)
        print("Tokenizer downloaded successfully")
        
        # Download model
        print("Downloading model...")
        model = AutoModelForCausalLM.from_pretrained(
            model_id,
            device_map="cpu",
            trust_remote_code=True,
            low_cpu_mem_usage=True
        )
            
        # Save the model locally
        model.save_pretrained(model_path)
        print(f"Model downloaded and saved to {model_path}")
        
        return model_path
        
    except Exception as e:
        print(f"Error downloading model: {e}")
        print("Please check your internet connection and try again.")
        return None

def main():
    print("=== Phi-1.5 Model Downloader ===")
    print("This script will download the Microsoft Phi-1.5 model")
    print("and save it to the models/phi_1_5 directory.")
    print("The model is approximately 1.3 billion parameters and is CPU-friendly.")
    print("Requires about 5GB of RAM and 5GB of disk space.")
    
    # Ask for confirmation
    print("\nContinue with download? (y/n)")
    response = input().lower().strip()
    
    if response != 'y':
        print("Download cancelled.")
        return
    
    # Download the model
    model_path = download_model()
    
    if model_path:
        print("\n=== Download Complete ===")
        print(f"Model saved to: {model_path}")
        print("\nTo use the model, run: python chat_with_phi.py")
    else:
        print("\n=== Download Failed ===")
        print("Please check your internet connection and try again.")

if __name__ == "__main__":
    main() 