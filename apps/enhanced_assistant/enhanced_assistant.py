import os
import json
import logging
import argparse
import torch
import numpy as np
from datetime import datetime
import shutil
import glob
# Use AutoTokenizer directly for text-only Gemma
from transformers import AutoTokenizer, AutoModelForCausalLM 
from sklearn.metrics.pairwise import cosine_similarity
import faiss
from sentence_transformers import SentenceTransformer
import time

# Configure logging
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    datefmt="%Y-%m-%d %H:%M:%S"
)

# File to save chat logs
CHAT_LOG_FILE = "my_personal_chats.json"
# Directory for fine-tuned models
PERSONAL_MODEL_DIR = "./my_personal_assistant_gemma"
# Directory for backed up fine-tuned models
BACKUP_MODELS_DIR = "./my_personal_assistant_gemma_backups"
# Directory for downloaded models
MODELS_DIR = "./models"
# Max number of past conversations to include in context
MAX_CONTEXT_CONVERSATIONS = 2 # Reduced for better performance

class PersonalAssistant:
    # Update default model name
    def __init__(self, model_name="google/gemma-3-1b-it", use_custom=False, 
                 download_dir="models", enable_memory=True, 
                 quantize=True, max_memory_entries=10, auto_latest=True,
                 max_new_tokens=120, temperature=0.7):
        """
        Initialize the personal assistant with the specified model.
        
        Args:
            model_name: The name of the base model to use (default: Gemma 3 1B IT)
            use_custom: Whether to use a fine-tuned model
            download_dir: Directory to download models to
            enable_memory: Whether to use enhanced memory features
            quantize: Whether to use 8-bit quantization for better CPU performance
            max_memory_entries: Maximum number of entries to search in memory retrieval
            auto_latest: Automatically use the latest fine-tuned model if available
            max_new_tokens: Maximum number of tokens to generate in responses
            temperature: Temperature for generation (higher = more creative)
        """
        # Set up performance monitoring
        self.start_time = datetime.now()
        
        # Store initialization parameters
        self.model_name = model_name
        self.use_custom = use_custom or (auto_latest and self._find_latest_model())
        self.custom_model_path = self._find_latest_model() if auto_latest else PERSONAL_MODEL_DIR
        self.download_dir = download_dir
        self.enable_memory = enable_memory
        self.quantize = quantize
        self.max_memory_entries = max_memory_entries
        self.max_new_tokens = max_new_tokens
        self.temperature = temperature
        
        # Load chat logs
        self.chat_logs = self.load_chat_logs()
        
        # Setup a timer for garbage collection to prevent memory leaks
        self.last_gc_time = time.time()
        
        # Initialize models
        self.model, self.tokenizer = self.load_model() 
        
        # Initialize memory components if enabled
        if enable_memory:
            try:
                logging.info("Loading memory encoder...")
                self.memory_encoder = SentenceTransformer('all-MiniLM-L6-v2')
                logging.info("Memory encoder loaded successfully")
                # Create memory index
                self.init_memory_index()
            except Exception as e:
                logging.error(f"Error loading memory encoder: {e}")
                self.enable_memory = False
                logging.warning("Advanced memory features disabled")
        
        # Track performance
        load_time = (datetime.now() - self.start_time).total_seconds()
        logging.info(f"Assistant initialized in {load_time:.2f} seconds")
        
        # Run garbage collection to clean up memory
        self._run_controlled_gc()

    def _find_latest_model(self):
        """Find the latest fine-tuned model version if available"""
        # First check if main model directory exists
        if os.path.exists(PERSONAL_MODEL_DIR):
            # Check if there are any versioned models
            versioned_models = glob.glob(f"{PERSONAL_MODEL_DIR}_v*")
            if versioned_models:
                # Extract version numbers and find the latest
                latest_version = max([int(path.split('_v')[-1]) for path in versioned_models])
                latest_model_path = f"{PERSONAL_MODEL_DIR}_v{latest_version}"
                logging.info(f"Found latest fine-tuned model: {latest_model_path}")
                return latest_model_path
            # If no versioned models but main directory exists, return it
            logging.info(f"Found fine-tuned model: {PERSONAL_MODEL_DIR}")
            return PERSONAL_MODEL_DIR
        return None

    def load_model(self):
        """Load Gemma model and tokenizer with optimizations for CPU performance"""
        try:
            # Ensure models directory exists
            os.makedirs(self.download_dir, exist_ok=True)
            
            # Set absolute path for the cache directory
            cache_dir = os.path.abspath(self.download_dir)
            logging.info(f"Using cache directory: {cache_dir}")
            
            # Use the identified custom model path if available
            custom_model_path = self.custom_model_path if self.use_custom else None
            
            # Implement basic caching to avoid reloading if the model path hasn't changed
            if hasattr(self, '_cached_model_path') and self._cached_model_path == custom_model_path and hasattr(self, '_cached_model') and hasattr(self, '_cached_tokenizer'):
                logging.info(f"Using cached model from previous load")
                return self._cached_model, self._cached_tokenizer
            
            if self.use_custom and custom_model_path and os.path.exists(custom_model_path):
                logging.info(f"Loading custom fine-tuned model from {custom_model_path}...")
                
                # Check if we have a config.json with base model information
                config_path = os.path.join(custom_model_path, "config.json")
                base_model_name = self.model_name
                base_model_cache_dir = cache_dir
                
                # Try to load the saved config info
                if os.path.exists(config_path):
                    try:
                        with open(config_path, "r") as f:
                            saved_config = json.load(f)
                            if "base_model_name_or_path" in saved_config:
                                base_model_name = saved_config["base_model_name_or_path"]
                                logging.info(f"Using base model from config: {base_model_name}")
                            if "base_model_cache_dir" in saved_config:
                                base_model_cache_dir = saved_config["base_model_cache_dir"]
                                logging.info(f"Using base model cache dir from config: {base_model_cache_dir}")
                    except Exception as e:
                        logging.warning(f"Error loading saved config: {e}")
                
                # Load tokenizer from the custom directory
                tokenizer = AutoTokenizer.from_pretrained(custom_model_path)
                
                # Check if we can use quantization
                cuda_available = torch.cuda.is_available()
                can_use_quantization = cuda_available and self.quantize
                
                try:
                    logging.info(f"Loading base model {base_model_name} with cache dir {base_model_cache_dir}...")
                    
                    # First load the base model
                    if can_use_quantization:
                        from transformers import BitsAndBytesConfig
                        logging.info("Loading with 8-bit quantization")
                        quantization_config = BitsAndBytesConfig(
                            load_in_8bit=True,
                            llm_int8_enable_fp32_cpu_offload=True
                        )
                        base_model = AutoModelForCausalLM.from_pretrained(
                            base_model_name,
                            cache_dir=base_model_cache_dir,
                            device_map="auto",
                            quantization_config=quantization_config,
                            use_cache=True,
                            low_cpu_mem_usage=True
                        )
                    else:
                        logging.info("Loading without quantization")
                        base_model = AutoModelForCausalLM.from_pretrained(
                            base_model_name,
                            cache_dir=base_model_cache_dir,
                            device_map="auto" if cuda_available else "cpu",
                            torch_dtype=torch.bfloat16 if cuda_available else torch.float32,
                            use_cache=True,
                            low_cpu_mem_usage=True
                        )
                    
                    # Now load the PeftModel with the adapter weights
                    from peft import PeftModel
                    logging.info(f"Loading adapter weights from {custom_model_path}...")
                    model = PeftModel.from_pretrained(
                        base_model,
                        custom_model_path,
                        is_trainable=False,
                        device_map="auto" if cuda_available else "cpu"
                    ).eval()
                    logging.info("Successfully loaded model with adapter weights")
                    
                except Exception as e:
                    logging.warning(f"Error loading with adapter approach: {e}")
                    # Fallback to standard loading
                    logging.info("Falling back to standard loading method...")
                    
                    if can_use_quantization:
                        try:
                            from transformers import BitsAndBytesConfig
                            logging.info("Loading with 8-bit quantization for faster GPU inference")
                            quantization_config = BitsAndBytesConfig(
                                load_in_8bit=True,
                                llm_int8_enable_fp32_cpu_offload=True
                            )
                            model = AutoModelForCausalLM.from_pretrained(
                                custom_model_path,
                                device_map="auto",
                                quantization_config=quantization_config,
                                use_cache=True,  # Enable KV caching for faster generation
                                low_cpu_mem_usage=True  # Reduce memory usage during loading
                            ).eval()
                        except (ImportError, RuntimeError) as e:
                            logging.warning(f"Quantization failed: {e}. Falling back to standard loading.")
                            model = AutoModelForCausalLM.from_pretrained(
                                custom_model_path,
                                device_map="auto" if cuda_available else "cpu",
                                torch_dtype=torch.bfloat16 if cuda_available else torch.float32,
                                use_cache=True,
                                low_cpu_mem_usage=True
                            ).eval()
                    else:
                        logging.info("Loading without quantization (CPU mode or quantization disabled)")
                        model = AutoModelForCausalLM.from_pretrained(
                            custom_model_path,
                            device_map="cpu",
                            torch_dtype=torch.float32,
                            use_cache=True,
                            low_cpu_mem_usage=True
                        ).eval()
            else:
                if self.use_custom:
                    if custom_model_path:
                        logging.warning(f"Custom model directory {custom_model_path} not found. Loading base model {self.model_name}.")
                    else:
                        logging.warning(f"No fine-tuned model found. Loading base model {self.model_name}.")
                    
                logging.info(f"Loading base model {self.model_name}...")
                # Ensure progress bars are enabled
                os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "0"
                
                # Load tokenizer with the specified cache directory
                logging.info(f"Loading tokenizer for {self.model_name}...")
                tokenizer = AutoTokenizer.from_pretrained(
                    self.model_name, 
                    cache_dir=cache_dir
                )
                
                # Explicitly set pad_token if it's None (good practice for some models)
                if tokenizer.pad_token is None:
                    tokenizer.pad_token = tokenizer.eos_token
                    logging.info(f"Set tokenizer pad_token to eos_token ({tokenizer.eos_token})")
                
                logging.info(f"Loading model {self.model_name}... ")
                
                # Check if we can use quantization
                cuda_available = torch.cuda.is_available()
                can_use_quantization = cuda_available and self.quantize
                
                if can_use_quantization:
                    try:
                        from transformers import BitsAndBytesConfig
                        logging.info("Loading with 8-bit quantization for faster GPU inference")
                        quantization_config = BitsAndBytesConfig(
                            load_in_8bit=True,
                            llm_int8_enable_fp32_cpu_offload=True
                        )
                        model = AutoModelForCausalLM.from_pretrained(
                            self.model_name, 
                            cache_dir=cache_dir,
                            device_map="auto",
                            quantization_config=quantization_config,
                            use_cache=True,
                            low_cpu_mem_usage=True
                        ).eval()
                    except (ImportError, RuntimeError) as e:
                        logging.warning(f"Quantization failed: {e}. Falling back to standard loading.")
                        model = AutoModelForCausalLM.from_pretrained(
                            self.model_name, 
                            cache_dir=cache_dir,
                            device_map="auto" if cuda_available else "cpu",
                            torch_dtype=torch.bfloat16 if cuda_available else torch.float32,
                            use_cache=True,
                            low_cpu_mem_usage=True
                        ).eval()
                else:
                    logging.info("Loading without quantization (CPU mode or quantization disabled)")
                    model = AutoModelForCausalLM.from_pretrained(
                        self.model_name, 
                        cache_dir=cache_dir,
                        device_map="cpu",
                        torch_dtype=torch.float32,
                        use_cache=True,
                        low_cpu_mem_usage=True
                    ).eval()
                
            # Enable more efficient attention mechanisms if possible
            try:
                # Set lower memory usage and efficient attention mechanisms
                model.config.use_cache = True
                # If flash attention is available, use it
                if hasattr(model.config, "attention_implementation") and cuda_available:
                    model.config.attention_implementation = "flash_attention_2"
            except Exception as e:
                logging.warning(f"Could not enable all performance optimizations: {e}")
            
            # Store the loaded model path and objects for caching
            self._cached_model_path = custom_model_path
            self._cached_model = model
            self._cached_tokenizer = tokenizer
                
            logging.info("Model and tokenizer loaded successfully!")
            # Return tokenizer 
            return model, tokenizer 
            
        except Exception as e:
            logging.error(f"Error loading model: {e}")
            # Provide more context for common errors
            if "authenticated" in str(e).lower() or "gated" in str(e).lower():
                 print("\nError: You might need to log in to Hugging Face and accept the model's terms.")
                 print("Try running: huggingface-cli login")
            if "out of memory" in str(e).lower():
                 print("\nError: Ran out of memory. This model requires significant RAM/VRAM.")
                 print("Try closing other applications or using a smaller model.")
            if "bitsandbytes" in str(e).lower():
                print("\nError: The bitsandbytes library is required for quantization.")
                print("Install it with: pip install bitsandbytes")
                print("If on Windows, note that bitsandbytes requires CUDA. Run with --no_quantize flag instead.")
            raise

    def load_chat_logs(self):
        """
        Loads existing chat logs from a JSON file.
        Returns an empty list if the file does not exist or is corrupted.
        """
        if not os.path.exists(CHAT_LOG_FILE):
            logging.info(f"Chat log file '{CHAT_LOG_FILE}' not found. Starting fresh.")
            return []
        try:
            with open(CHAT_LOG_FILE, "r") as f:
                logs = json.load(f)
                logging.info(f"Successfully loaded {len(logs)} existing chat logs.")
                return logs
        except (json.JSONDecodeError, IOError) as e:
            logging.error(f"Error loading chat logs from '{CHAT_LOG_FILE}': {e}")
            return []

    def save_chat_logs(self):
        """
        Saves the complete chat log list to a JSON file.
        Uses a try/except block to catch any IO issues.
        """
        try:
            with open(CHAT_LOG_FILE, "w") as f:
                json.dump(self.chat_logs, f, indent=2)
            logging.info("Chat logs saved successfully.")
        except IOError as e:
            logging.error(f"Error saving chat logs to '{CHAT_LOG_FILE}': {e}")

    def append_chat_log(self, user_input, assistant_response):
        """
        Appends a new chat entry to the logs.
        """
        self.chat_logs.append({
            "timestamp": datetime.now().isoformat(),
            "user": user_input,
            "assistant": assistant_response
        })
        self.save_chat_logs()
        
        # Update memory index if enabled
        if self.enable_memory and hasattr(self, 'memory_encoder'):
            self.update_memory_index(user_input, assistant_response)

    def init_memory_index(self):
        """Initialize the FAISS index for conversation memory"""
        # Get dimension of embeddings
        embedding_dim = self.memory_encoder.get_sentence_embedding_dimension()
        # Create FAISS index
        self.index = faiss.IndexFlatL2(embedding_dim)
        self.conversation_texts = []
        
        # Add existing conversations to memory - limit to recent ones for performance
        if self.chat_logs:
            # Only use the most recent logs for better performance
            recent_logs = self.chat_logs[-self.max_memory_entries:] if len(self.chat_logs) > self.max_memory_entries else self.chat_logs
            for i, log in enumerate(recent_logs):
                conversation = f"User: {log['user']}\nAssistant: {log['assistant']}"
                self.conversation_texts.append(conversation)
            
            # Create embeddings
            if self.conversation_texts:
                embeddings = self.memory_encoder.encode(self.conversation_texts)
                self.index.add(np.array(embeddings).astype('float32'))
                logging.info(f"Initialized memory index with {len(self.conversation_texts)} conversations")

    def update_memory_index(self, user_input, assistant_response):
        """Add a new conversation to the memory index"""
        conversation = f"User: {user_input}\nAssistant: {assistant_response}"
        self.conversation_texts.append(conversation)
        
        # Limit the size of memory for better performance
        if len(self.conversation_texts) > self.max_memory_entries:
            # Remove oldest conversation
            self.conversation_texts.pop(0)
            # Rebuild index (simple approach)
            # For larger datasets, more efficient index updates would be needed
            self.index = faiss.IndexFlatL2(self.memory_encoder.get_sentence_embedding_dimension())
            embeddings = self.memory_encoder.encode(self.conversation_texts)
            self.index.add(np.array(embeddings).astype('float32'))
        else:
            # Just add the new embedding
            embedding = self.memory_encoder.encode([conversation])
            self.index.add(np.array(embedding).astype('float32'))

    def retrieve_relevant_memories(self, query, k=2):  # Reduced k for performance
        """Retrieve the most relevant past conversations"""
        if not self.enable_memory or not hasattr(self, 'memory_encoder') or len(self.conversation_texts) == 0:
            return []
            
        query_embedding = self.memory_encoder.encode([query])
        distances, indices = self.index.search(np.array(query_embedding).astype('float32'), min(k, len(self.conversation_texts)))
        
        relevant_conversations = [self.conversation_texts[idx] for idx in indices[0]]
        return relevant_conversations

    def get_enhanced_context(self, user_input):
        """
        Create a message list context for Gemma, including:
        1. System prompt
        2. Relevant past conversations (semantic context)
        3. Recent conversations (temporal context)
        4. Current user input
        """
        messages = [
            {"role": "system", "content": "You are a helpful and friendly personal assistant. Respond conversationally."} 
        ]
        
        added_indices = set()
        relevant_memories_data = []

        # Add relevant memories first (if enabled), but limit for better performance
        if self.enable_memory and hasattr(self, 'memory_encoder'):
            relevant_memories = self.retrieve_relevant_memories(user_input, k=2)  # Reduced from 3 to 2
            # Map memories back to original log entries to preserve order and roles
            for memory_text in reversed(relevant_memories): # Prioritize most relevant
                for idx, log in enumerate(reversed(self.chat_logs[-self.max_memory_entries:])): # Only search recent entries
                    log_index = len(self.chat_logs) - min(self.max_memory_entries, len(self.chat_logs)) + idx
                    conversation = f"User: {log['user']}\nAssistant: {log['assistant']}"
                    if conversation == memory_text and log_index not in added_indices:
                        relevant_memories_data.append(log)
                        added_indices.add(log_index)
                        break # Found the match for this memory
            
            # Add relevant memories to messages, keeping conversational turns
            for log in reversed(relevant_memories_data): # Add oldest relevant first
                messages.append({"role": "user", "content": log["user"]})
                messages.append({"role": "assistant", "content": log["assistant"]})

        # Add recent conversations (avoiding duplicates already added from memory)
        # Reduced MAX_CONTEXT_CONVERSATIONS for performance
        if len(self.chat_logs) > 0:
            recent_logs = self.chat_logs[-MAX_CONTEXT_CONVERSATIONS:]
            for idx, log in enumerate(recent_logs):
                log_index = len(self.chat_logs) - MAX_CONTEXT_CONVERSATIONS + idx
                if log_index not in added_indices:
                    messages.append({"role": "user", "content": log["user"]})
                    messages.append({"role": "assistant", "content": log["assistant"]})
                    added_indices.add(log_index) # Mark as added

        # Add current user input
        messages.append({"role": "user", "content": user_input})
        
        logging.info(f"Constructed context with {len(messages)} messages.")
        return messages

    def generate_response(self, user_input, messages, show_thinking=True):
        """
        Generate a response to the user input with optimized parameters and streaming
        
        Args:
            user_input: The user's input text
            messages: The full message context
            show_thinking: Whether to show a thinking indicator during generation
            
        Returns:
            The generated response text
        """
        try:
            # Apply the chat template using the tokenizer
            inputs = self.tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_dict=True,
                return_tensors="pt"
            ).to(self.model.device)
            
            input_length = inputs["input_ids"].shape[1]
            
            # Show thinking indicator if enabled
            if show_thinking:
                print("Assistant: [thinking...]", end="\r", flush=True)

            # Optimize generation parameters based on system capabilities
            use_gpu = torch.cuda.is_available()
            
            # Set generation parameters
            generation_params = {
                "max_new_tokens": self.max_new_tokens,
                "do_sample": True,  # Enable sampling for more diverse outputs
                "temperature": self.temperature,
                "top_k": 50,  # Limit to top 50 tokens at each step
                "top_p": 0.92,  # Nucleus sampling - consider tokens with top 92% probability mass
                "repetition_penalty": 1.1,  # Slight penalty for repetition
                "pad_token_id": self.tokenizer.eos_token_id,
                "eos_token_id": self.tokenizer.eos_token_id,
                "use_cache": True  # Enable KV caching for faster generation
            }
            
            # More aggressive sampling for creative questions
            creative_keywords = ["creative", "imagine", "story", "fiction", "pretend", "idea"]
            if any(keyword in user_input.lower() for keyword in creative_keywords):
                generation_params["temperature"] = 0.8
                generation_params["top_p"] = 0.95
            
            # Generate a response using Gemma with optimized parameters
            with torch.inference_mode():  # Use inference mode for efficiency
                outputs = self.model.generate(
                    **inputs,
                    **generation_params
                )
            
            # Decode only the generated part
            generated_ids = outputs[0][input_length:]
            assistant_response = self.tokenizer.decode(
                generated_ids,
                skip_special_tokens=True
            ).strip()

            # Fallback if response is empty
            if not assistant_response:
                assistant_response = "I can help with that. Could you please provide more details?"
            
            # Clear the thinking indicator if shown
            if show_thinking:
                print(" " * 30, end="\r")  # Clear the thinking message
                
            return assistant_response
            
        except Exception as e:
            logging.error(f"Error generating response: {e}")
            return f"I'm sorry, I encountered a problem generating a response. Error: {str(e)}"

    def chat(self):
        """
        Run the chat loop with the personal assistant using Gemma chat templates.
        """
        print("\n" + "="*50)
        print(f"🤖 Personal Assistant ({self.model_name}) is ready!")
        if self.use_custom:
            print(f"Using fine-tuned model from: {self.custom_model_path}")
        print("Type 'exit' to end conversation, 'memory' to toggle memory features,")
        print("or 'train' to attempt fine-tuning (experimental)." ) # Updated message
        print("Type 'install_libraries' to install required packages for fine-tuning.")
        print("Type 'model_info' to see information about the loaded model.")
        print("="*50 + "\n")
        
        current_conversation = [] # Store history for non-memory mode
        response_cache = {}  # Simple response cache to avoid regenerating identical prompts
        
        try:
            while True:
                user_input = input("You: ")
                
                # Exit on empty input
                if not user_input.strip():
                    print("Please type something or 'exit' to end the conversation.")
                    continue
                
                # Normalize user input for better cache matching
                normalized_input = user_input.strip().lower()
                
                # Check for special commands
                if normalized_input == "exit" or normalized_input == "quit":
                    print("Goodbye! Your conversations have been saved.")
                    break
                    
                elif normalized_input == "memory":
                    self.enable_memory = not self.enable_memory
                    status = "ON" if self.enable_memory else "OFF"
                    print(f"Memory features turned {status}. Context handling will adapt.")
                    current_conversation = [] # Reset simple history on mode change
                    continue
                    
                elif normalized_input == "train":
                    print("Starting fine-tuning process...")
                    self.fine_tune() # Will now print a warning
                    continue
                    
                elif normalized_input == "fastmode":
                    # New command to toggle quantization for faster response
                    self.quantize = not self.quantize
                    status = "ON" if self.quantize else "OFF"
                    print(f"Fast mode is now {status}. Please wait while model is reloaded...")
                    try:
                        # Reload the model with new settings
                        self.model, self.tokenizer = self.load_model()
                        print("Model reloaded successfully with new performance settings!")
                    except Exception as e:
                        print(f"Error reloading model: {e}")
                    continue
                    
                elif normalized_input == "install_libraries":
                    print("Installing required libraries for fine-tuning...")
                    try:
                        import subprocess
                        subprocess.run([
                            "pip", "install", "-q", 
                            "peft", "trl", "datasets", "bitsandbytes", "accelerate"
                        ], check=True)
                        print("Libraries installed successfully! You can now use the 'train' command.")
                    except Exception as e:
                        print(f"Error installing libraries: {e}")
                        print("Please manually install: pip install peft trl datasets bitsandbytes accelerate")
                    continue
                    
                elif normalized_input == "model_info":
                    # New command to show info about the loaded model
                    print("\n--- Model Information ---")
                    if self.use_custom:
                        print(f"Using fine-tuned model: {self.custom_model_path}")
                        # List all available model versions
                        versioned_models = glob.glob(f"{PERSONAL_MODEL_DIR}_v*")
                        if versioned_models:
                            print("Available model versions:")
                            for model_path in sorted(versioned_models):
                                print(f" - {os.path.basename(model_path)}")
                        elif os.path.exists(PERSONAL_MODEL_DIR):
                            print("Only base fine-tuned model available (no versioned backups)")
                    else:
                        print(f"Using base model: {self.model_name}")
                        
                    # Show model parameters
                    params_count = sum(p.numel() for p in self.model.parameters())
                    print(f"Model parameters: {params_count:,}")
                    print(f"Running on: {'CUDA GPU' if torch.cuda.is_available() else 'CPU'}")
                    print(f"Quantization: {'Enabled' if self.quantize else 'Disabled'}")
                    print(f"Memory features: {'Enabled' if self.enable_memory else 'Disabled'}")
                    print(f"Context conversations: {MAX_CONTEXT_CONVERSATIONS}")
                    print(f"Max memory entries: {self.max_memory_entries}")
                    print("-------------------------\n")
                    continue
                    
                elif normalized_input == "clear" or normalized_input == "reset":
                    # Clear conversation history
                    current_conversation = []
                    if not self.enable_memory:
                        current_conversation.append({"role": "system", "content": "You are a helpful assistant."})
                    print("Conversation history cleared.")
                    continue
                
                try:
                    # Check response cache first
                    cache_key = f"{normalized_input}_{self.enable_memory}"
                    if cache_key in response_cache:
                        assistant_response = response_cache[cache_key]
                        print(f"Assistant: {assistant_response}")
                        continue
                    
                    # Prepare messages for the chat template
                    if self.enable_memory:
                        # Use enhanced context with RAG
                        messages = self.get_enhanced_context(user_input)
                        logging.info("Using enhanced context with memory integration")
                    else:
                        # Use simple rolling history when memory is off
                        if not current_conversation:
                            current_conversation.append({"role": "system", "content": "You are a helpful assistant."}) 
                        current_conversation.append({"role": "user", "content": user_input})
                        messages = current_conversation
                        logging.info("Using simple rolling conversation history")

                    # Generate response with the optimized method
                    assistant_response = self.generate_response(user_input, messages)
                    
                    # Print the response
                    print(f"Assistant: {assistant_response}")
                    
                    # Cache the response if it's not too long (avoid caching complex queries)
                    if len(user_input) < 100:
                        response_cache[cache_key] = assistant_response
                        
                        # Limit cache size to prevent memory growth
                        if len(response_cache) > 50:
                            # Remove oldest entries
                            keys_to_remove = list(response_cache.keys())[:-30]
                            for key in keys_to_remove:
                                del response_cache[key]

                    # Update simple history if memory is off
                    if not self.enable_memory:
                        current_conversation.append({"role": "assistant", "content": assistant_response})
                        # Optional: Trim simple history to prevent it growing too large
                        if len(current_conversation) > (MAX_CONTEXT_CONVERSATIONS * 2 + 1): # Keep roughly N turns + system prompt
                           current_conversation = [current_conversation[0]] + current_conversation[-MAX_CONTEXT_CONVERSATIONS*2:]

                    # Log the conversation regardless of mode
                    self.append_chat_log(user_input, assistant_response)
                    
                except Exception as e:
                    logging.error(f"Error generating response: {e}")
                    print("Assistant: I'm sorry, I encountered a problem generating a response.")
                    # Still log the error for future improvements
                    self.append_chat_log(user_input, "[Error occurred generating response]")
                
        except KeyboardInterrupt:
            print("\nConversation interrupted. Goodbye!")
        except Exception as e:
            logging.error(f"Unexpected error in chat loop: {e}")
            print(f"\nAn unexpected error occurred: {e}")
            print("The assistant will now exit. Your conversations have been saved.")

    def fine_tune(self):
        """Fine-tune Gemma model on a provided dataset"""
        try:
            # Check if required packages are installed
            from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
            from transformers import TrainingArguments, DataCollatorForLanguageModeling
            from trl import SFTTrainer
            import torch
            import json
        except ImportError as e:
            logging.error(f"Fine-tuning requires additional packages. Error: {e}")
            print("\nError: Fine-tuning requires additional packages. Please install them with:")
            print("pip install -U peft trl datasets wandb")
            return False
        
        try:
            # Ensure models directory exists
            os.makedirs(self.download_dir, exist_ok=True)
            
            # Set absolute path for the cache directory
            cache_dir = os.path.abspath(self.download_dir)
            
            # Create a fixed output directory based on base model name
            model_name_safe = self.model_name.replace("/", "_")
            output_dir = os.path.join("fine_tuned_models", model_name_safe)
            
            # Handle case where model already exists - create versioned backup
            if os.path.exists(output_dir) and os.path.isdir(output_dir):
                # Get current timestamp for backup folder name
                timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_dir = f"{output_dir}_backup_{timestamp}"
                logging.info(f"Existing model found. Creating backup at {backup_dir}")
                shutil.copytree(output_dir, backup_dir)
            
            # Create the output directory
            os.makedirs(output_dir, exist_ok=True)
            
            # Check dataset exists
            if not os.path.exists(dataset_path):
                logging.error(f"Dataset file not found: {dataset_path}")
                print(f"Error: Dataset file {dataset_path} not found.")
                return False
            
            # Load dataset
            logging.info(f"Loading dataset from {dataset_path}")
            with open(dataset_path, 'r', encoding='utf-8') as f:
                conversations = json.load(f)
                
            # Create a Dataset object
            from datasets import Dataset
            formatted_data = []
            
            # Format the conversations
            for conv in conversations:
                if "conversations" in conv:
                    # Format for fine-tuning: concatenate all messages with appropriate tokens
                    formatted_text = ""
                    
                    for message in conv["conversations"]:
                        if message["role"].lower() == "user":
                            formatted_text += f"<|user|>\n{message['content']}\n"
                        elif message["role"].lower() in ["assistant", "ai", "bot"]:
                            formatted_text += f"<|assistant|>\n{message['content']}\n"
                            
                    if formatted_text:  # Only add if we have content
                        formatted_data.append({"text": formatted_text})
            
            if not formatted_data:
                logging.error("No valid conversations found in dataset")
                print("Error: No valid conversations found in dataset.")
                return False
                
            # Create Dataset object
            dataset = Dataset.from_list(formatted_data)
            logging.info(f"Created dataset with {len(dataset)} examples")
            
            # Load tokenizer and model with the specified cache directory
            logging.info(f"Loading tokenizer for {self.model_name}...")
            tokenizer = AutoTokenizer.from_pretrained(
                self.model_name, 
                cache_dir=cache_dir
            )
            
            # Ensure the tokenizer has pad_token set
            if tokenizer.pad_token is None:
                tokenizer.pad_token = tokenizer.eos_token
                logging.info("Set tokenizer pad_token to eos_token")
            
            # Check if CUDA is available and print info
            cuda_available = torch.cuda.is_available()
            if cuda_available:
                device_count = torch.cuda.device_count()
                device_name = torch.cuda.get_device_name(0) if device_count > 0 else "Unknown"
                logging.info(f"CUDA available: {cuda_available}, Devices: {device_count}, Name: {device_name}")
            else:
                logging.warning("CUDA not available. Fine-tuning on CPU will be very slow.")
                print("Warning: CUDA not available. Fine-tuning on CPU will be very slow.")
            
            # Model loading - with quantization if specified and CUDA is available
            can_use_quantization = cuda_available and self.quantize
            
            if can_use_quantization:
                try:
                    from transformers import BitsAndBytesConfig
                    logging.info("Loading with 8-bit quantization for memory-efficient training")
                    quantization_config = BitsAndBytesConfig(
                        load_in_8bit=True,
                        llm_int8_enable_fp32_cpu_offload=True
                    )
                    model = AutoModelForCausalLM.from_pretrained(
                        self.model_name,
                        cache_dir=cache_dir,
                        quantization_config=quantization_config,
                        device_map="auto",
                        torch_dtype=torch.bfloat16,
                        use_cache=False  # Turn off KV cache for training
                    )
                    # Prepare model for training
                    model = prepare_model_for_kbit_training(model)
                except Exception as e:
                    logging.warning(f"Quantization failed: {e}. Falling back to standard loading.")
                    model = AutoModelForCausalLM.from_pretrained(
                        self.model_name,
                        cache_dir=cache_dir,
                        device_map="auto" if cuda_available else "cpu",
                        torch_dtype=torch.bfloat16 if cuda_available else torch.float32,
                        use_cache=False  # Turn off KV cache for training
                    )
            else:
                logging.info("Loading without quantization")
                model = AutoModelForCausalLM.from_pretrained(
                    self.model_name,
                    cache_dir=cache_dir,
                    device_map="auto" if cuda_available else "cpu",
                    torch_dtype=torch.bfloat16 if cuda_available else torch.float32,
                    use_cache=False  # Turn off KV cache for training
                )
            
            # Configure LoRA for efficient fine-tuning
            lora_config = LoraConfig(
                r=8,                  # Attention dimension
                lora_alpha=16,        # Alpha parameter for LoRA scaling
                lora_dropout=0.05,    # Dropout probability for LoRA
                bias="none",
                task_type="CAUSAL_LM",
                target_modules=["q_proj", "k_proj", "v_proj", "o_proj"]
            )
            
            # Get PEFT model
            model = get_peft_model(model, lora_config)
            
            # Print number of trainable parameters
            trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
            all_params = sum(p.numel() for p in model.parameters())
            
            logging.info(f"Trainable parameters: {trainable_params:,} ({trainable_params/all_params:.2%} of {all_params:,} total)")
            
            # Set up training arguments
            args = TrainingArguments(
                output_dir=output_dir,
                num_train_epochs=1,              # A single epoch is often sufficient for small datasets
                per_device_train_batch_size=1,   # Adjusted for memory constraints
                gradient_accumulation_steps=4,   # Accumulate gradients to simulate larger batch size
                save_steps=100,                  # Save checkpoints every 100 steps
                logging_steps=10,                # Log metrics every 10 steps
                learning_rate=1e-4,              # Lower learning rate for fine-tuning
                warmup_steps=5,                  # Warm-up steps for learning rate scheduler
                fp16=cuda_available,             # Use mixed precision if CUDA is available
                optim="adamw_torch",             # Use AdamW optimizer
                weight_decay=0.01,               # L2 regularization
                lr_scheduler_type="cosine",      # Cosine learning rate scheduler
                seed=42,                         # Random seed for reproducibility
                remove_unused_columns=False,     # Keep all columns
                push_to_hub=False,               # Don't push to Hugging Face Hub
                no_cuda=not cuda_available,      # Use CUDA if available
                report_to="none",                # Disable Wandb reporting
            )
            
            # Initialize the SFT Trainer with compatible parameters
            trainer = SFTTrainer(
                model=model,
                tokenizer=tokenizer,
                args=args,
                train_dataset=dataset,
                dataset_text_field="text",
                max_seq_length=512,
                packing=True
            )
            
            # Train the model
            logging.info("Starting fine-tuning...")
            print("Starting fine-tuning... This may take a while.")
            trainer.train()
            
            # Save adapter model
            logging.info(f"Saving adapter model to {output_dir}")
            trainer.save_model(output_dir)
            
            # Save tokenizer for convenience
            tokenizer.save_pretrained(output_dir)
            
            # Save additional config information for proper reloading
            config_info = {
                "base_model_name_or_path": self.model_name,
                "base_model_cache_dir": cache_dir,
                "fine_tuned_date": datetime.datetime.now().isoformat(),
                "fine_tuned_by": "enhanced_assistant"
            }
            
            with open(os.path.join(output_dir, "config.json"), "w") as f:
                json.dump(config_info, f, indent=2)
            
            # Set this as the current active model
            self.use_custom = True
            self.custom_model_path = output_dir
            
            # Clear the cached model path to force reload
            if hasattr(self, '_cached_model_path'):
                delattr(self, '_cached_model_path')
            
            # Reload model and tokenizer
            logging.info("Reloading model with adaptations...")
            self.model, self.tokenizer = self.load_model()
            
            logging.info("Fine-tuning completed successfully!")
            print(f"Fine-tuning completed! Model saved to {output_dir}")
            print("The assistant will now use your fine-tuned model.")
            
            return True
        
        except Exception as e:
            logging.error(f"Error during fine-tuning: {e}")
            print(f"\nError during fine-tuning: {str(e)}")
            # Provide more context for common errors
            if "out of memory" in str(e).lower():
                print("\nYou ran out of memory. Try these options:")
                print("1. Close other applications to free up memory")
                print("2. Try with --quantize flag if using a GPU")
                print("3. Use a smaller batch size by modifying the code")
                print("4. Use a smaller model like 'google/gemma-2b-it'")
            
            if "peft" in str(e).lower():
                print("\nThere seems to be an issue with the PEFT library.")
                print("Make sure you have the latest version installed:")
                print("pip install -U peft==0.5.0 trl==0.7.2 transformers==4.33.2 accelerate==0.23.0")
            
            return False

    def _run_controlled_gc(self, force=False):
        """
        Run garbage collection in a controlled manner to free memory.
        Only runs if enough time has passed since last collection or if forced.
        """
        current_time = time.time()
        time_since_last_gc = current_time - self.last_gc_time
        
        # Run GC every 5 minutes or when forced
        if force or time_since_last_gc > 300:  # 300 seconds = 5 minutes
            import gc
            logging.info("Running garbage collection to free memory...")
            # Get memory before
            try:
                import psutil
                process = psutil.Process()
                before_mem = process.memory_info().rss / (1024 * 1024)  # MB
            except ImportError:
                before_mem = None
                
            # Run garbage collection
            gc.collect()
            
            # Log memory after
            try:
                if before_mem is not None:
                    after_mem = process.memory_info().rss / (1024 * 1024)  # MB
                    freed = before_mem - after_mem if before_mem > after_mem else 0
                    logging.info(f"Memory usage: {after_mem:.1f} MB (freed {freed:.1f} MB)")
            except:
                pass
                
            self.last_gc_time = current_time
            return True
        return False
        
    def _recover_from_error(self, error_msg):
        """
        Attempt to recover from common errors by freeing memory and/or reloading the model.
        Returns True if recovery was successful, False otherwise.
        """
        logging.warning(f"Attempting to recover from error: {error_msg}")
        
        # Try garbage collection first
        self._run_controlled_gc(force=True)
        
        # Check for memory-related errors
        if "memory" in str(error_msg).lower() or "cuda" in str(error_msg).lower():
            try:
                logging.warning("Memory issue detected, attempting to reload model...")
                # Force clear CUDA cache if possible
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                
                # Delete model and tokenizer references to free memory
                del self.model
                del self.tokenizer
                if hasattr(self, '_cached_model'):
                    del self._cached_model
                if hasattr(self, '_cached_tokenizer'):
                    del self._cached_tokenizer
                
                # Run garbage collection again
                self._run_controlled_gc(force=True)
                
                # Reload model with more conservative settings
                self.quantize = False  # Disable quantization to reduce memory usage
                self.model, self.tokenizer = self.load_model()
                
                logging.info("Model successfully reloaded after error")
                return True
            except Exception as e:
                logging.error(f"Recovery attempt failed: {e}")
                return False
                
        return False

def main():
    parser = argparse.ArgumentParser(description="Enhanced Personal AI Assistant with Gemma") # Updated description
    # Updated default model
    parser.add_argument("--model", default="google/gemma-3-1b-it", 
                      help="Model to use (Hugging Face ID)")
    parser.add_argument("--custom_model", action="store_true",
                      help="Use custom fine-tuned model from ./my_personal_assistant_gemma")
    parser.add_argument("--download_dir", default="models",
                      help="Directory to download/cache models (default: 'models')")
    parser.add_argument("--no_memory", action="store_true",
                      help="Disable enhanced FAISS/SentenceTransformer memory features")
    parser.add_argument("--no_quantize", action="store_true",
                      help="Disable 8-bit quantization (REQUIRED for Windows/CPU-only systems)")
    parser.add_argument("--max_memory", type=int, default=10,
                      help="Maximum number of conversations to keep in memory (default: 10)")
    parser.add_argument("--no_auto_model", action="store_true",
                      help="Don't automatically use the latest fine-tuned model")
    args = parser.parse_args()
    
    print("--- Personal Assistant Initializing ---")
    print(f"Model: {PERSONAL_MODEL_DIR if args.custom_model else args.model}")
    print(f"Custom Model Flag: {args.custom_model}")
    print(f"Auto-use latest model: {not args.no_auto_model}")
    print(f"Cache Directory: {args.download_dir}")
    print(f"Enhanced Memory Enabled: {not args.no_memory}")
    print(f"Quantization Enabled: {not args.no_quantize}")
    print(f"Max Memory Entries: {args.max_memory}")
    print("--------------------------------------")
    
    # Check if running on CPU and quantization is enabled - warn the user
    if not torch.cuda.is_available() and not args.no_quantize:
        print("\nWARNING: You are running on CPU with quantization enabled.")
        print("This may fail on Windows/CPU-only systems.")
        print("If the assistant fails to start, try running with the --no_quantize flag:\n")
        print("python enhanced_assistant.py --no_quantize\n")
    
    try:
        # Initialize the personal assistant
        assistant = PersonalAssistant(
            model_name=args.model,
            use_custom=args.custom_model, 
            download_dir=args.download_dir,
            enable_memory=not args.no_memory,
            quantize=not args.no_quantize,
            max_memory_entries=args.max_memory,
            auto_latest=not args.no_auto_model
        )
        
        # Run the chat loop
        assistant.chat()
    except Exception as e:
        logging.error(f"Critical error during assistant execution: {e}")
        import traceback
        traceback.print_exc()
        print("\nA critical error occurred. Please check the logs above.")
        print("Ensure you have accepted the model terms on Hugging Face and have sufficient system resources.")
        
        # Provide specific advice for common errors
        if "CUDA" in str(e) or "GPU" in str(e) or "bitsandbytes" in str(e):
            print("\nImportant: You appear to be running on a CPU-only system.")
            print("Please try running with the --no_quantize flag:")
            print("python enhanced_assistant.py --no_quantize")

if __name__ == "__main__":
    main()