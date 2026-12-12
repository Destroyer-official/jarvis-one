# Mistral-7B Chatbot

A simple command-line chatbot using the Mistral-7B language model.

## Quick Start

Just double-click the `run_mistral.bat` file to automatically:
1. Install all required dependencies
2. Launch the chatbot

## Manual Setup

If you prefer to set things up manually:

1. Install the required packages:
   ```
   pip install transformers torch accelerate
   ```

2. Run the chatbot:
   ```
   python mistral_transformers_gguf.py
   ```

## Command-line Options

You can customize the chatbot with the following command-line option:

- `--context-size N`: Set the context size for the model (default: 2048)

Example:
```
python mistral_transformers_gguf.py --context-size 4096
```

## Chatbot Commands

While using the chatbot, you can use the following commands:

- `exit`, `quit`, or `bye`: Exit the chatbot
- `reset`: Clear the conversation history
- `help`: Display available commands

## Troubleshooting

1. **Memory issues**: Try reducing the context size with `--context-size 1024`
2. **Slow responses**: This is normal as the model is running on CPU. For faster responses, a GPU is recommended.
3. **Installation errors**: Make sure you have the latest pip version: `python -m pip install --upgrade pip`

## Model Information

This chatbot uses the Mistral-7B model with the following files:
- Model weights from `models/mistral-7b` directory
- Supports both CPU and GPU inference

## Advanced Usage

For developers wanting to modify the chatbot, the key files are:
- `mistral_transformers_gguf.py` - The main chatbot code
- `requirements_transformers.txt` - The required packages 