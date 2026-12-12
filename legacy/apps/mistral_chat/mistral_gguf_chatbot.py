import os
import argparse
from llama_cpp import Llama

# Parse command line arguments
parser = argparse.ArgumentParser(description="Run Mistral-7B chatbot using GGUF format")
parser.add_argument("--threads", type=int, default=4, help="Number of CPU threads to use")
parser.add_argument("--context-size", type=int, default=2048, help="Context size for the model")
args = parser.parse_args()

# Create directory for logs
os.makedirs("logs", exist_ok=True)

print("Initializing Mistral-7B chatbot from GGUF file...")

# Path to local GGUF model file
MODEL_PATH = "C:/Users/shant/OneDrive/Desktop/fast/models/mistral-7b/mistral-7b-instruct-v0.2.Q6_K.gguf"
print(f"Loading model from: {MODEL_PATH}")

# Initialize the model
print(f"Loading model with {args.threads} threads. This may take a moment...")
llm = Llama(
    model_path=MODEL_PATH,
    n_ctx=args.context_size,
    n_threads=args.threads,
    verbose=False
)

# System prompt
SYSTEM_PROMPT = "You are a helpful, accurate and friendly AI assistant that can solve math problems correctly."

# Chat history
chat_history = []

def format_chat_message(message, role):
    return {"role": role, "content": message}

# Print ready message
print(f"Mistral-7B chatbot is ready! Using {args.threads} CPU threads.")
print("Type 'exit' to quit or 'reset' to clear conversation history.\n")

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
Mistral-7B GGUF Chatbot Commands:
--------------------------------
exit, quit, bye - Exit the chatbot
reset - Clear conversation history
help - Display this help message
            """)
            continue
        
        # Skip empty messages
        if not user_input.strip():
            print("Please enter a message.")
            continue

        # Prepare messages for the model
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(chat_history)
        messages.append({"role": "user", "content": user_input})
        
        # Generate response
        response = llm.create_chat_completion(
            messages=messages,
            temperature=0.7,
            top_p=0.9,
            max_tokens=512,
        )
        
        # Extract the assistant's message
        assistant_message = response["choices"][0]["message"]["content"]
        
        # Print response
        print(f"Bot: {assistant_message}")
        
        # Update chat history
        chat_history.append({"role": "user", "content": user_input})
        chat_history.append({"role": "assistant", "content": assistant_message})
        
        # Prevent chat history from getting too long (keep last 10 messages)
        if len(chat_history) > 10:
            chat_history = chat_history[-10:]
            
        # Log the conversation
        try:
            with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                f.write(f"You: {user_input}\nBot: {assistant_message}\n\n")
        except Exception as e:
            print(f"Warning: Could not log conversation: {e}")
            
    except KeyboardInterrupt:
        print("\nExiting chatbot...")
        break
    except Exception as e:
        print(f"An error occurred: {e}")
        print("Let's continue...")
        continue 