import os
import torch
import json
from transformers import LlamaForCausalLM, LlamaTokenizerFast

def patch_tokenizer_config(converted_dir):
    """
    Update the tokenizer_config.json file in the converted_dir so that:
      - "vocab_file" is set to the absolute path of 'tokenizer.model' located in the parent directory.
      - "tokenizer_class" is set to "LlamaTokenizer".
    """
    config_path = os.path.join(converted_dir, "tokenizer_config.json")
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Could not find {config_path}")

    with open(config_path, "r") as f:
        config = json.load(f)

    # The tokenizer.model file is in the parent directory of the converted folder.
    parent_dir = os.path.abspath(os.path.join(converted_dir, os.pardir))
    config["vocab_file"] = os.path.join(parent_dir, "tokenizer.model")

    # Update the tokenizer class to LlamaTokenizer (for clarity)
    config["tokenizer_class"] = "LlamaTokenizer"

    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)

    return config

def load_llama_model(model_dir):
    """
    Load the LLaMA model and tokenizer from the specified local directory.
    `model_dir` should be the converted directory (e.g., models/original/converted).
    """
    abs_model_dir = os.path.abspath(model_dir)
    # Patch the tokenizer configuration so that the vocab_file path is correct.
    patch_tokenizer_config(abs_model_dir)

    model = LlamaForCausalLM.from_pretrained(
        abs_model_dir,
        low_cpu_mem_usage=True,
        torch_dtype=torch.float16,
        device_map="auto"
    )
    # Use the fast tokenizer with legacy behavior disabled.
    tokenizer = LlamaTokenizerFast.from_pretrained(abs_model_dir, legacy=False)
    return model, tokenizer

def generate_response(model, tokenizer, prompt, max_new_tokens=256, temperature=0.7):
    """
    Generate a response from the LLaMA model based on the provided prompt.
    Uses max_new_tokens to specify how many tokens to generate beyond the input.
    """
    inputs = tokenizer(prompt, return_tensors="pt", truncation=True)
    input_ids = inputs.input_ids.to(model.device)
    # Create an attention mask if not provided (optional)
    if "attention_mask" in inputs:
        attention_mask = inputs.attention_mask.to(model.device)
    else:
        attention_mask = torch.ones_like(input_ids)

    with torch.inference_mode():  # Optimize inference for speed
        output_ids = model.generate(
            input_ids,
            attention_mask=attention_mask,
            max_new_tokens=max_new_tokens,
            temperature=temperature,
            do_sample=True,
            pad_token_id=tokenizer.eos_token_id
        )
    response = tokenizer.decode(output_ids[0], skip_special_tokens=True)
    return response