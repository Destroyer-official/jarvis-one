from transformers import AutoModelForCausalLM, AutoTokenizer
import torch
import os
import argparse
from tqdm import tqdm

# Parse command line arguments
parser = argparse.ArgumentParser(description="Run Mistral-7B chatbot with various options")
parser.add_argument("--low-memory", action="store_true", help="Load the model with lower memory usage (slower but uses less RAM)")
args = parser.parse_args()

# Create directory for logs
os.makedirs("logs", exist_ok=True)

print("Initializing Mistral-7B chatbot from local files...")

# Path to local model files
MODEL_DIR = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"
print(f"Loading model from: {MODEL_DIR}")

# Setup tokenizer from local files
tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)

# Load model from local files without GPU-specific optimizations
print("Loading model on CPU. This may take several minutes...")
print("(The model is large, please be patient)")

if args.low_memory:
    print("Using low-memory mode. This will be slower but use less RAM.")
    # Low memory mode loads model parameters as needed
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR,
        device_map="cpu",
        low_cpu_mem_usage=True,
        offload_folder="offload_folder",  # Temporary folder for offloading
    )
else:
    # Standard CPU mode
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR,
        device_map="cpu", 
        torch_dtype=torch.float32
    )

print("Model loaded successfully!")

# Set model to evaluation mode for inference
model.eval()

# Define chat template for Mistral-7B
def format_prompt(user_message, chat_history=None):
    messages = []
    
    # Add system message
    system_message = "You are a helpful, accurate and friendly AI assistant that can solve math problems correctly."
    messages.append({"role": "system", "content": system_message})
    
    # Add chat history
    if chat_history:
        for message in chat_history:
            messages.append(message)
    
    # Add user message
    messages.append({"role": "user", "content": user_message})
    
    # Format for Mistral
    formatted = tokenizer.apply_chat_template(
        messages, 
        tokenize=False, 
        add_generation_prompt=True
    )
    
    return formatted

# Chat history
chat_history = []

# Print ready message
print("Mistral-7B chatbot is ready! Type 'exit' to quit or 'reset' to clear conversation history.\n")

# Chat loop
while True:
    try:
        # Get user input
        user_input = input("You: ")
        
        # Handle special commands
        if user_input.lower() in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
        
        if user_input.lower() == "reset":
            chat_history = []
            print("Conversation history cleared.")
            continue
            
        if user_input.lower() == "help":
            print("""
Mistral-7B Chatbot Commands:
----------------------------
exit, quit, bye - Exit the chatbot
reset - Clear conversation history
help - Display this help message
            """)
            continue
        
        # Skip empty messages
        if not user_input.strip():
            print("Please enter a message.")
            continue

        # Format the prompt
        prompt = format_prompt(user_input, chat_history)
        
        # Generate response
        with torch.no_grad():
            # Tokenize prompt
            inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
            
            # Generate response with parameters adjusted for CPU
            outputs = model.generate(
                input_ids=inputs["input_ids"],
                attention_mask=inputs["attention_mask"],
                max_new_tokens=256,  # Reduced from 512 to be faster on CPU
                temperature=0.7,
                top_p=0.9,
                do_sample=True,
                pad_token_id=tokenizer.eos_token_id
            )
            
            # Get only the newly generated tokens (exclude the prompt)
            response_tokens = outputs[0][inputs["input_ids"].shape[1]:]
            response = tokenizer.decode(response_tokens, skip_special_tokens=True)
            
        # Print response
        print(f"Bot: {response}")
        
        # Update chat history
        chat_history.append({"role": "user", "content": user_input})
        chat_history.append({"role": "assistant", "content": response})
        
        # Prevent chat history from getting too long (keep last 10 messages)
        if len(chat_history) > 10:
            chat_history = chat_history[-10:]
            
        # Log the conversation
        try:
            with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                f.write(f"You: {user_input}\nBot: {response}\n\n")
        except Exception as e:
            print(f"Warning: Could not log conversation: {e}")
            
    except KeyboardInterrupt:
        print("\nExiting chatbot...")
        break
    except Exception as e:
        print(f"An error occurred: {e}")
        print("Let's continue...")
        continue 