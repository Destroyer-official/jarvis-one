from transformers import AutoModelForCausalLM, AutoTokenizer
import torch
import os
import time

print("Initializing Turbo Mistral-7B chatbot...")

# Path to local model files
MODEL_PATH = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"
print(f"Loading model from: {MODEL_PATH}")

# Setup tokenizer from local files
tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH)

# Set extremely minimal chat template
tokenizer.chat_template = "<s>[INST] {{ message }} [/INST]"

# Load model with extreme optimizations
print("Loading model with extreme performance optimizations...")
model = AutoModelForCausalLM.from_pretrained(
    MODEL_PATH,
    device_map="cpu",
    low_cpu_mem_usage=True,
    torch_dtype=torch.float32,
    max_memory={0: "4GB"},
    offload_folder="offload_folder",
    local_files_only=True
)

# Set model to evaluation mode
model.eval()
print("Model loaded successfully!")

# No chat history at all for maximum speed
print("Ultra-fast Mistral-7B ready! Type 'exit' to quit\n")

# Chat loop
while True:
    try:
        start_time = time.time()
        user_input = input("You: ")
        
        if user_input.lower() in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
            
        if not user_input.strip():
            print("Please enter a message.")
            continue

        # Ultra minimal prompt
        prompt = f"<s>[INST] {user_input} [/INST]"
        
        # Generate response with minimum possible tokens
        with torch.no_grad():
            inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
            
            # Fastest possible generation settings
            outputs = model.generate(
                input_ids=inputs["input_ids"],
                attention_mask=inputs["attention_mask"],
                max_new_tokens=30,  # Extremely short responses
                temperature=0.7,
                top_p=0.9,
                do_sample=True,
                pad_token_id=tokenizer.eos_token_id,
                num_beams=1  # No beam search for speed
            )
            
            response_tokens = outputs[0][inputs["input_ids"].shape[1]:]
            response = tokenizer.decode(response_tokens, skip_special_tokens=True)
            
        end_time = time.time()
        elapsed = end_time - start_time
        
        print(f"Bot: {response}")
        print(f"Response time: {elapsed:.2f} seconds")
            
    except KeyboardInterrupt:
        print("\nExiting chatbot...")
        break
    except Exception as e:
        print(f"An error occurred: {e}")
        continue 