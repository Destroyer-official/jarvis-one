import os
import time
import torch

print("Loading Mistral-7B GGUF minimal version...")

# Path to GGUF model file
MODEL_PATH = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b/mistral-7b-instruct-v0.2.Q6_K.gguf"
MODEL_DIR = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"

try:
    # Try to use CTransformers which is much faster for GGUF files
    from ctransformers import AutoModelForCausalLM as CTAutoModelForCausalLM
    
    print("Using CTransformers backend for GGUF - faster responses")
    model = CTAutoModelForCausalLM.from_pretrained(
        MODEL_PATH,
        model_type="mistral",
        lib="avx2",  # Use CPU optimizations
        gpu_layers=0,  # No GPU
        max_new_tokens=30  # Fixed for better performance
    )
    
    def generate_response(prompt):
        return model(prompt, max_new_tokens=30)
    
except (ImportError, Exception) as e:
    print(f"Falling back to Transformers for local files: {e}")
    
    # Import here to avoid errors if ctransformers installation fails
    from transformers import AutoModelForCausalLM, AutoTokenizer
    
    # Tokenizer setup - use local files only
    print("Loading tokenizer from local files...")
    tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)
    
    print("Loading model from local files...")
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR, 
        device_map="cpu",
        torch_dtype=torch.float32,
        low_cpu_mem_usage=True,
        local_files_only=True  # Ensure we use only local files
    )
    
    def generate_response(prompt):
        inputs = tokenizer(prompt, return_tensors="pt")
        with torch.no_grad():
            outputs = model.generate(
                input_ids=inputs["input_ids"],
                attention_mask=inputs["attention_mask"],
                max_new_tokens=30,
                do_sample=True
            )
        response = tokenizer.decode(outputs[0], skip_special_tokens=True)
        # Try to remove the prompt from the response
        if prompt in response:
            return response.replace(prompt, "").strip()
        return response.strip()

print("Model loaded!")
print("Type your questions (or 'exit' to quit):")

while True:
    user_input = input("\nYou: ")
    
    if user_input.lower() in ["exit", "quit", "bye"]:
        print("Goodbye!")
        break
        
    if not user_input.strip():
        continue
    
    start_time = time.time()
    
    # Create a minimal prompt
    prompt = f"<s>[INST] {user_input} [/INST]"
    
    # Generate and time the response
    response = generate_response(prompt)
    
    end_time = time.time()
    elapsed = end_time - start_time
    
    print(f"Bot: {response}")
    print(f"Response time: {elapsed:.2f} seconds") 