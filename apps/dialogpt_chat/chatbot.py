import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

# Configuration
MODEL_DIR = "./models/dialogpt"
LOGS_DIR = "./logs"
CONVERSATION_LOG_FILE = os.path.join(LOGS_DIR, "chat_history.txt")
MAX_HISTORY_TURNS = 1  # Minimal history for maximum speed
MAX_NEW_TOKENS = 25  # Very short responses for speed

class DialogGPTChatbot:
    """Ultra-fast implementation of DialoGPT chatbot for CPU inference."""
    
    def __init__(self):
        self.model = None
        self.tokenizer = None
        self.chat_history_ids = None
        self.history_turns = 0
        self._setup_dirs()
        self.initialize_model()
    
    def _setup_dirs(self):
        """Ensure all required directories exist."""
        os.makedirs(LOGS_DIR, exist_ok=True)
    
    def initialize_model(self):
        """Load model from local directory with optimizations."""
        print("Initializing ultra-fast chatbot...")
        
        try:
            # Load tokenizer
            self.tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
            
            # Set pad token
            if self.tokenizer.pad_token is None:
                self.tokenizer.pad_token = self.tokenizer.eos_token
            
            # Load model with optimizations for CPU
            self.model = AutoModelForCausalLM.from_pretrained(
                MODEL_DIR,
                torch_dtype=torch.float16,
                low_cpu_mem_usage=True
            )
            
            # Set model to evaluation mode
            self.model.eval()
            
            print("Model loaded successfully")
            
        except Exception as e:
            print(f"Error initializing model: {e}")
            raise
    
    def generate_response(self, user_input):
        """Generate an ultra-fast response to user input."""
        if not user_input.strip():
            return "Please enter a message."
            
        if self.model is None or self.tokenizer is None:
            return "Model not properly initialized. Please restart the application."
        
        try:
            # Encode the user input with minimal processing
            inputs = self.tokenizer(
                user_input + self.tokenizer.eos_token,
                return_tensors='pt',
                padding=True,
                truncation=True,
                max_length=100  # Limit input length
            )
            
            # Handle conversation history efficiently
            if self.chat_history_ids is not None:
                # Append to existing history
                bot_input_ids = torch.cat([self.chat_history_ids, inputs['input_ids']], dim=-1)
                # Update attention mask
                attention_mask = torch.cat([
                    torch.ones_like(self.chat_history_ids),
                    inputs['attention_mask']
                ], dim=-1)
            else:
                # No history yet
                bot_input_ids = inputs['input_ids']
                attention_mask = inputs['attention_mask']
            
            # Manage conversation history
            self._manage_history_length()
            
            # Generate response with ultra-optimized parameters
            response = self._generate_optimized_response(bot_input_ids, attention_mask)
            
            # Log the conversation
            self._log_conversation(user_input, response)
            
            return response
            
        except Exception as e:
            print(f"Error generating response: {e}")
            return "Sorry, I encountered an error. Please try again."
    
    def _manage_history_length(self):
        """Reset history frequently for speed."""
        self.history_turns += 1
        if self.history_turns >= MAX_HISTORY_TURNS:
            self.chat_history_ids = None
            self.history_turns = 0
    
    def _generate_optimized_response(self, input_ids, attention_mask):
        """Generate response using ultra-optimized parameters."""
        with torch.no_grad():  # Disable gradient calculation for speed
            self.chat_history_ids = self.model.generate(
                input_ids=input_ids,
                attention_mask=attention_mask,
                max_new_tokens=MAX_NEW_TOKENS,  # Only use max_new_tokens
                pad_token_id=self.tokenizer.eos_token_id,
                no_repeat_ngram_size=2,
                temperature=1.0,  # Highest temperature for fastest generation
                top_p=0.99,
                top_k=30,
                do_sample=True,
                num_beams=1,
                use_cache=True  # Enable KV cache for speed
            )
        
        # Decode and return the generated response
        response = self.tokenizer.decode(
            self.chat_history_ids[:, input_ids.shape[-1]:][0], 
            skip_special_tokens=True
        )
        
        return response
    
    def _log_conversation(self, user_input, response):
        """Log the conversation to a file."""
        try:
            with open(CONVERSATION_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"User: {user_input}\nBot: {response}\n\n")
        except Exception as e:
            print(f"Warning: Could not log conversation: {e}")
    
    def reset_conversation(self):
        """Reset the conversation history."""
        self.chat_history_ids = None
        self.history_turns = 0
        return "Conversation history cleared."


def main():
    """Main entry point for the chatbot application."""
    print("\n=== Ultra-Fast DialoGPT Chatbot ===\n")
    print("Initializing optimized chatbot...")
    chatbot = DialogGPTChatbot()
    print("\nChatbot ready! Type 'exit' to quit or 'reset' to clear conversation history.\n")
    
    while True:
        try:
            user_input = input("You: ")
            
            if user_input.lower() in ["exit", "quit", "bye"]:
                print("Goodbye!")
                break
            elif user_input.lower() == "reset":
                print(chatbot.reset_conversation())
                continue
                
            response = chatbot.generate_response(user_input)
            print(f"Bot: {response}")
            
        except KeyboardInterrupt:
            print("\nExiting chatbot...")
            break
        except Exception as e:
            print(f"An unexpected error occurred: {e}")


if __name__ == "__main__":
    main() 