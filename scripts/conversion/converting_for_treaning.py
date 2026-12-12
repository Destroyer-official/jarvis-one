import torch
from transformers import LlamaForCausalLM, LlamaTokenizerFast
import convert_llama_weights_to_hf
import logging
import os
import argparse
import sys

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def main():
    try:
        # Set the base path to your local model folder (where tokenizer.model is located)
        base_model_path = "./models/original"
        # Convert relative output_dir to an absolute path
        output_dir = os.path.abspath(os.path.join(base_model_path, "converted"))

        # Configuration for model conversion
        args = argparse.Namespace(
            input_dir=base_model_path,
            model_size="7B",            # change if needed (e.g., "3B" for your case)
            output_dir=output_dir,
            num_shards=1,
            llama_version="3.2",
            push_to_hub=False,
            safe_serialization=True,
            special_tokens=None,
            instruct=False
        )

        # Prepare sys.argv for conversion
        sys.argv = [
            "convert_llama_weights_to_hf.py",
            "--input_dir", args.input_dir,
            "--model_size", args.model_size,
            "--output_dir", args.output_dir,
            "--num_shards", str(args.num_shards),
            "--llama_version", args.llama_version,
        ]
        if args.push_to_hub:
            sys.argv.append("--push_to_hub")
        if args.safe_serialization:
            sys.argv.append("--safe_serialization")
        if args.instruct:
            sys.argv.append("--instruct")

        # Convert the model weights to Hugging Face format
        logger.info("Starting model conversion...")
        convert_llama_weights_to_hf.main()
        logger.info("Model conversion completed successfully")

        # Load the tokenizer and model from the converted directory using absolute path
        converted_model_path = os.path.abspath(args.output_dir)
        logger.info(f"Loading model from {converted_model_path}")

        # Use the fast tokenizer and disable legacy behavior
        tokenizer = LlamaTokenizerFast.from_pretrained(converted_model_path, legacy=False)
        model = LlamaForCausalLM.from_pretrained(
            converted_model_path,
            torch_dtype=torch.float16,
            device_map="auto"
        )

        # Print which device is being used
        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"Running on device: {device}")

        # Test the model with a simple prompt
        prompt = "Hello, how are you today?"
        logger.info(f"Input prompt: {prompt}")

        input_ids = tokenizer.encode(prompt, return_tensors="pt").to(model.device)
        outputs = model.generate(input_ids, max_new_tokens=50, do_sample=True, temperature=0.7)
        response = tokenizer.decode(outputs[0], skip_special_tokens=True)

        logger.info(f"Response: {response}")

    except Exception as e:
        logger.error(f"An error occurred: {str(e)}")
        raise

if __name__ == "__main__":
    main()
