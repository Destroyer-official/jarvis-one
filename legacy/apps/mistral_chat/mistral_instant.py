import torch
import time
from transformers import LlamaTokenizer
import os
import threading

# Path to model files
MODEL_DIR = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"

print("Starting Mistral-7B Instant Response system...")
print("Loading tokenizer...")
tokenizer = LlamaTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)

# Global variable for model
model = None
is_model_loaded = False
loading_thread = None

# Pre-defined responses for instant feedback while model loads
QUICK_RESPONSES = {
    "hello": "Hello! How can I help you?",
    "hi": "Hi there! I'm here to assist.",
    "help": "I can answer questions or assist with tasks. What do you need?",
    "who are you": "I'm an AI assistant based on the Mistral-7B model.",
    "thanks": "You're welcome!",
    "thank you": "Happy to help!",
    "goodbye": "Goodbye! Feel free to chat again later.",
    "bye": "Bye! Have a great day!",
}

def load_model_in_background():
    """Loads the model in a separate thread"""
    global model, is_model_loaded
    
    print("Loading model in background... You can start chatting immediately!")
    print("(First few responses will be pre-defined until model loads)")
    
    # Import here to avoid slowing down initial script loading
    from transformers import LlamaForCausalLM
    
    try:
        # Load model with minimal settings
        model = LlamaForCausalLM.from_pretrained(
            MODEL_DIR,
            local_files_only=True,
            torch_dtype=torch.float16,
            device_map="cpu",
            low_cpu_mem_usage=True,
            max_memory={0: "1GB"},
        )
        model.eval()  # Set to evaluation mode
        is_model_loaded = True
        print("\nModel successfully loaded in background! Now using full model for responses.")
    except Exception as e:
        print(f"\nError loading model: {e}")

# Start loading model in background
loading_thread = threading.Thread(target=load_model_in_background)
loading_thread.daemon = True  # Thread will exit when main program exits
loading_thread.start()

print("\nMistral-7B Instant Chat ready! Type 'exit' to quit.\n")
print("Type your question and get an instant response while the model loads in background.")

# Chat loop
while True:
    try:
        start_time = time.time()
        user_input = input("You: ").strip().lower()
        
        if user_input in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
            
        if not user_input:
            continue
        
        # Use pre-defined responses if model not loaded or for common queries
        if not is_model_loaded or user_input in QUICK_RESPONSES:
            # Check for exact matches in quick responses
            if user_input in QUICK_RESPONSES:
                response = QUICK_RESPONSES[user_input]
            # Check for partial matches
            else:
                found = False
                for key, resp in QUICK_RESPONSES.items():
                    if key in user_input:
                        response = resp
                        found = True
                        break
                
                if not found and not is_model_loaded:
                    response = "I'm still loading. Please wait a moment or try a simpler query."
                elif not found and is_model_loaded:
                    # Use the model for non-predefined responses
                    prompt = f"<s>[INST] {user_input} [/INST]"
                    inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
                    
                    with torch.no_grad():
                        outputs = model.generate(
                            input_ids=inputs["input_ids"],
                            max_new_tokens=15,
                            do_sample=False,
                            num_beams=1
                        )
                        
                        full_response = tokenizer.decode(outputs[0], skip_special_tokens=True)
                        response = full_response.replace(prompt, "").strip()
        else:
            # Use the model
            prompt = f"<s>[INST] {user_input} [/INST]"
            inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
            
            with torch.no_grad():
                outputs = model.generate(
                    input_ids=inputs["input_ids"],
                    max_new_tokens=15,
                    do_sample=False,
                    num_beams=1
                )
                
                full_response = tokenizer.decode(outputs[0], skip_special_tokens=True)
                response = full_response.replace(prompt, "").strip()
        
        end_time = time.time()
        elapsed = end_time - start_time
        
        print(f"Bot: {response}")
        print(f"Response time: {elapsed:.2f} seconds")
        
    except KeyboardInterrupt:
        print("\nExiting...")
        break
    except Exception as e:
        print(f"Error: {e}")
        if not is_model_loaded:
            print("The model is still loading. Please try again in a moment.")
        continue 