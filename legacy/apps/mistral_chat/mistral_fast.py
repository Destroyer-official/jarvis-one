from transformers import AutoModelForCausalLM, AutoTokenizer
import torch
import os
import argparse

# Parse command line arguments
parser = argparse.ArgumentParser(description="Fast Mistral-7B chatbot")
parser.add_argument("--context-size", type=int, default=1024, help="Context size for the model")
args = parser.parse_args()

# Create directory for logs
os.makedirs("logs", exist_ok=True)

print("Initializing Fast Mistral-7B chatbot...")

# Path to local model files
MODEL_PATH = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b"
print(f"Loading model from: {MODEL_PATH}")

# Setup tokenizer from local files
tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH)

# Set the Mistral chat template
MISTRAL_TEMPLATE = """<s>{% for message in messages %}
{% if message['role'] == 'user' %}
[INST] {{ message['content'] }} [/INST]
{% elif message['role'] == 'assistant' %}
{{ message['content'] }}
{% elif message['role'] == 'system' %}
[INST] {{ message['content'] }} [/INST]
{% endif %}
{% endfor %}"""

tokenizer.chat_template = MISTRAL_TEMPLATE

# Load model with maximum optimizations
print("Loading model with optimizations...")
model = AutoModelForCausalLM.from_pretrained(
    MODEL_PATH,
    device_map="cpu",
    low_cpu_mem_usage=True,
    torch_dtype=torch.float32,
    max_memory={0: "4GB"},
    offload_folder="offload_folder"
)

# Set model to evaluation mode
model.eval()
print("Model loaded successfully!")

# System message (kept short for efficiency)
SYSTEM_PROMPT = "You are a helpful AI assistant. Give brief, accurate responses."

# Chat history
chat_history = []

# Format prompt
def format_prompt(user_message, chat_history=None):
    messages = []
    messages.append({"role": "system", "content": SYSTEM_PROMPT})
    
    if chat_history:
        # Only include last 2 exchanges for faster responses
        if len(chat_history) > 4:
            chat_history = chat_history[-4:]
        for message in chat_history:
            messages.append(message)
    
    messages.append({"role": "user", "content": user_message})
    
    formatted = tokenizer.apply_chat_template(
        messages, 
        tokenize=False, 
        add_generation_prompt=True
    )
    
    return formatted

print("Mistral-7B chatbot ready! Type 'exit' to quit or 'reset' to clear history.\n")

# Chat loop
while True:
    try:
        user_input = input("You: ")
        
        if user_input.lower() in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
        
        if user_input.lower() == "reset":
            chat_history = []
            print("Conversation history cleared.")
            continue
            
        if not user_input.strip():
            print("Please enter a message.")
            continue

        # Format the prompt
        prompt = format_prompt(user_input, chat_history)
        
        # Generate response
        with torch.no_grad():
            inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
            
            # Faster generation settings
            outputs = model.generate(
                input_ids=inputs["input_ids"],
                attention_mask=inputs["attention_mask"],
                max_new_tokens=128,  # Reduced for faster responses
                temperature=0.7,
                top_p=0.9,
                do_sample=True,
                pad_token_id=tokenizer.eos_token_id
            )
            
            response_tokens = outputs[0][inputs["input_ids"].shape[1]:]
            response = tokenizer.decode(response_tokens, skip_special_tokens=True)
            
        print(f"Bot: {response}")
        
        # Update chat history
        chat_history.append({"role": "user", "content": user_input})
        chat_history.append({"role": "assistant", "content": response})
        
        # Keep history short
        if len(chat_history) > 6:
            chat_history = chat_history[-6:]
            
    except KeyboardInterrupt:
        print("\nExiting chatbot...")
        break
    except Exception as e:
        print(f"An error occurred: {e}")
        continue 