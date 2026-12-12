import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, LogitsProcessorList, RepetitionPenaltyLogitsProcessor
import argparse
import time

# Add PEFT imports for LoRA
try:
    from peft import PeftModel, PeftConfig
    PEFT_AVAILABLE = True
except ImportError:
    PEFT_AVAILABLE = False
    print("PEFT library not found. Fine-tuned LoRA models may not load correctly.")
    print("Install with: pip install peft")

# Parse command line arguments
parser = argparse.ArgumentParser(description='Phi-1.5 Chat with option to use fine-tuned model')
parser.add_argument('--use-base-model', action='store_true', 
                   help='Use the base model even if a fine-tuned version exists')
parser.add_argument('--optimize', action='store_true',
                   help='Apply 8-bit quantization for faster inference (requires bitsandbytes)')
args = parser.parse_args()

# Set device appropriately
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"Using device: {device}")

# Define folder paths
model_folder = "models"
fine_tuned_folder = "fine_tuned_model"
local_phi_folder = os.path.join(model_folder, "phi_1_5")
has_adapter_config = os.path.exists(os.path.join(fine_tuned_folder, "adapter_config.json"))

# First, check if we should use the fine-tuned model
if os.path.exists(fine_tuned_folder) and not args.use_base_model:
    print("Loading fine-tuned Phi-1.5 model...")
    model_path = fine_tuned_folder
# Then check if we have the local Phi-1.5 model
elif os.path.exists(local_phi_folder):
    print(f"Loading local Phi-1.5 model from {local_phi_folder}...")
    model_path = local_phi_folder
else:
    print("Loading Phi-1.5 model from HuggingFace...")
    model_path = "microsoft/phi-1_5"

# Function to load the model with specified path
def load_model(path, optimize=False):
    try:
        is_lora_model = os.path.exists(os.path.join(path, "adapter_config.json")) if os.path.isdir(path) else False
        base_path = local_phi_folder if os.path.exists(local_phi_folder) else "microsoft/phi-1_5"
        
        # If it's a LoRA model and PEFT is available
        if is_lora_model and PEFT_AVAILABLE:
            print(f"Loading LoRA fine-tuned model from {path}...")
            
            # First check if there's a merged model available (pytorch_model.bin)
            if os.path.exists(os.path.join(path, "pytorch_model.bin")) and not os.path.exists(os.path.join(path, "adapter_model.bin")):
                print("Found merged model, loading directly...")
                if optimize and device == torch.device("cuda"):
                    try:
                        import bitsandbytes as bnb
                        from transformers import BitsAndBytesConfig
                        
                        print(f"Loading with 8-bit quantization...")
                        quantization_config = BitsAndBytesConfig(
                            load_in_8bit=True,
                            llm_int8_threshold=6.0
                        )
                        model = AutoModelForCausalLM.from_pretrained(
                            path, 
                            quantization_config=quantization_config,
                            device_map="auto",
                            trust_remote_code=True
                        )
                        return model
                    except ImportError:
                        print("Quantization requested but bitsandbytes not installed.")
                        model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True)
                        model.to(device)
                        return model
                else:
                    model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True)
                    model.to(device)
                    return model
            
            # Otherwise, load base model and apply LoRA adapter
            # Load the base model first
            if optimize and device == torch.device("cuda"):
                try:
                    import bitsandbytes as bnb
                    from transformers import BitsAndBytesConfig
                    
                    print(f"Loading base model with 8-bit quantization...")
                    quantization_config = BitsAndBytesConfig(
                        load_in_8bit=True,
                        llm_int8_threshold=6.0
                    )
                    base_model = AutoModelForCausalLM.from_pretrained(
                        base_path, 
                        quantization_config=quantization_config,
                        device_map="auto",
                        trust_remote_code=True
                    )
                except ImportError:
                    print("Quantization requested but bitsandbytes not installed.")
                    base_model = AutoModelForCausalLM.from_pretrained(base_path, trust_remote_code=True)
                    base_model.to(device)
            else:
                base_model = AutoModelForCausalLM.from_pretrained(base_path, trust_remote_code=True)
                base_model.to(device)
            
            # Load LoRA adapter
            try:
                print(f"Loading LoRA adapter from {path}...")
                
                # Check if we have adapter_model.bin
                if os.path.exists(os.path.join(path, "adapter_model.bin")):
                    peft_model = PeftModel.from_pretrained(base_model, path)
                    
                    # Optionally merge weights for better performance
                    if optimize:
                        print("Merging adapter weights with base model for optimized inference...")
                        merged_model = peft_model.merge_and_unload()
                        return merged_model
                    
                    print("Successfully loaded LoRA adapter!")
                    return peft_model
                else:
                    print("No adapter model found, loading as regular model...")
                    model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True)
                    model.to(device)
                    return model
            except Exception as lora_error:
                print(f"Error loading LoRA adapter: {str(lora_error)}")
                print("Falling back to base model...")
                return base_model
        else:
            # Regular model loading (not LoRA)
            if optimize and device == torch.device("cuda"):
                try:
                    # Try to import bitsandbytes for quantization
                    import bitsandbytes as bnb
                    from transformers import BitsAndBytesConfig
                    
                    print(f"Loading {path} with 8-bit quantization...")
                    quantization_config = BitsAndBytesConfig(
                        load_in_8bit=True,
                        llm_int8_threshold=6.0
                    )
                    return AutoModelForCausalLM.from_pretrained(
                        path, 
                        quantization_config=quantization_config,
                        device_map="auto",
                        trust_remote_code=True
                    )
                except ImportError:
                    print("Quantization requested but bitsandbytes not installed.")
                    print("Install with: pip install bitsandbytes")
                    loaded_model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True)
                    loaded_model.to(device)
                    return loaded_model
            else:
                loaded_model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True)
                loaded_model.to(device)
                return loaded_model
    except Exception as e:
        print(f"Error loading model from {path}: {str(e)}")
        if path != local_phi_folder and os.path.exists(local_phi_folder):
            print(f"Falling back to local Phi-1.5 model at {local_phi_folder}...")
            return load_model(local_phi_folder, optimize)
        elif path != "microsoft/phi-1_5":
            print("Falling back to HuggingFace model...")
            return load_model("microsoft/phi-1_5", optimize)
        else:
            raise e

# Load the tokenizer
print(f"Loading tokenizer from {model_path}...")
tokenizer = AutoTokenizer.from_pretrained(model_path, trust_remote_code=True)
if tokenizer.pad_token is None:
    tokenizer.pad_token = tokenizer.eos_token
    print("Set padding token to EOS token")

# Load the model
print(f"Loading model from {model_path}...")
model = load_model(model_path, args.optimize)
print("Model loaded successfully!")

# Initialize chat history variable (used to store previous exchanges)
chat_history = ""

# Function to ensure input doesn't exceed model's max length
def prepare_input(text, history="", max_length=512):
    """Prepare input for the model with the conversation format."""
    # Combine history with current input
    if history:
        prompt = f"{history}\nHuman: {text}\nAssistant:"
    else:
        prompt = f"Human: {text}\nAssistant:"
    
    # Tokenize
    inputs = tokenizer(prompt, return_tensors="pt", truncation=True, max_length=max_length).to(device)
    return inputs, prompt

print("\nPhi-1.5 Chat Interface (type 'exit' or 'quit' to end)")
print("For faster responses, try: python main.py --optimize")
print("If you want to train the model on your own examples, run: python iterative_training.py\n")

while True:
    user_input = input("Human: ")
    
    # Exit condition
    if user_input.lower() in ["exit", "quit"]:
        print("Exiting chat. Goodbye!")
        break
    
    # Prepare input with conversation history
    inputs, full_prompt = prepare_input(user_input, chat_history)
    
    print("Generating response...")
    start_time = time.time()
    
    # Set up generation parameters
    repetition_penalty = RepetitionPenaltyLogitsProcessor(penalty=1.2)
    processors = LogitsProcessorList([repetition_penalty])
    
    generation_params = {
        'input_ids': inputs.input_ids,
        'max_length': inputs.input_ids.size(1) + 150,
        'do_sample': True,
        'top_p': 0.9,
        'top_k': 50,
        'temperature': 0.7,
        'pad_token_id': tokenizer.eos_token_id,
        'repetition_penalty': 1.2,
        'logits_processor': processors,
    }
    
    # Generate response
    try:
        outputs = model.generate(**generation_params)
        
        # Decode the response
        response = tokenizer.decode(outputs[0], skip_special_tokens=True)
        
        # Extract just the assistant's response
        assistant_response = response.split("Assistant:")[-1].strip()
        
        # Print generation time
        end_time = time.time()
        print(f"[Response time: {end_time - start_time:.2f}s]")
        
        # Print the response
        print(f"Assistant: {assistant_response}")
        
        # Update chat history for context
        if len(chat_history) > 0:
            chat_history += f"\nHuman: {user_input}\nAssistant: {assistant_response}"
        else:
            chat_history = f"Human: {user_input}\nAssistant: {assistant_response}"
        
        # Trim history if it gets too long
        if len(chat_history.split()) > 1024:
            # Keep only the last 2-3 exchanges
            history_parts = chat_history.split("Human: ")
            if len(history_parts) > 3:
                chat_history = "Human: ".join(history_parts[-3:])
                
    except Exception as e:
        print(f"Error during generation: {str(e)}")
        print("Continuing with a fresh conversation...")
        chat_history = "" 