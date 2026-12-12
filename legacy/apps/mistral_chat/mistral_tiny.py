import torch
import time
from transformers import LlamaForCausalLM, LlamaTokenizer
import os

print("Loading Mistral-7B in the fastest possible way...")

# Path to model files
MODEL_DIR = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"

# Load only the tokenizer
print("Loading tokenizer...")
tokenizer = LlamaTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)

# Set custom parameters to load model faster
print("Loading model with extreme speed optimizations...")
model = LlamaForCausalLM.from_pretrained(
    MODEL_DIR,
    local_files_only=True,
    torch_dtype=torch.float16,  # Use float16 for faster loading
    device_map="cpu",
    low_cpu_mem_usage=True,
    offload_folder="offload_folder",
    # Only load essential layers for basic functionality
    max_memory={0: "1GB"},
)

print("Model loaded! Ready for ultra-fast responses.\n")

# Chat loop
while True:
    try:
        start_time = time.time()
        user_input = input("You: ")
        
        if user_input.lower() in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
            
        if not user_input.strip():
            continue
        
        # Create minimal prompt - no template, just raw input for speed
        prompt = f"<s>[INST] {user_input} [/INST]"
        
        # Extremely minimal generation parameters
        inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
        with torch.no_grad():
            # Generate with minimum parameters and length
            outputs = model.generate(
                input_ids=inputs["input_ids"],
                max_new_tokens=15,  # Super short responses
                do_sample=False,    # Deterministic for speed
                num_beams=1,        # No beam search for speed
            )
            
            # Process response
            response = tokenizer.decode(outputs[0], skip_special_tokens=True)
            # Remove prompt from response
            if prompt in response:
                response = response.replace(prompt, "").strip()
        
        end_time = time.time()
        elapsed = end_time - start_time
        
        print(f"Bot: {response}")
        print(f"Response time: {elapsed:.2f} seconds")
        
    except KeyboardInterrupt:
        print("\nExiting...")
        break
    except Exception as e:
        print(f"Error: {e}")
        continue 