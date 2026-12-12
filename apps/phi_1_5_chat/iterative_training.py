import os
import torch
import json
from transformers import AutoModelForCausalLM, AutoTokenizer, get_scheduler
import argparse
import shutil
import time
import random
import numpy as np
from tqdm import tqdm

# Add PEFT imports for LoRA
from peft import (
    LoraConfig, 
    get_peft_model, 
    prepare_model_for_kbit_training,
    TaskType,
    PeftModel
)
from transformers import BitsAndBytesConfig

# Optional imports for faster training
try:
    from torch.cuda.amp import autocast, GradScaler
    AMP_AVAILABLE = torch.cuda.is_available()
except:
    AMP_AVAILABLE = False

# Define directory paths
BASE_MODEL_DIR = "models"
FINE_TUNED_DIR = "fine_tuned_model"
TRAINING_HISTORY_DIR = "training_iterations"
TRAINING_DATA_FILE = "training_data.jsonl"
ARCHIVE_FOLDER = "training_archives"
LORA_ADAPTERS_DIR = "lora_adapters"
LOCAL_PHI_FOLDER = os.path.join(BASE_MODEL_DIR, "phi_1_5")

# Create directories if they don't exist
for dir_path in [TRAINING_HISTORY_DIR, ARCHIVE_FOLDER, LORA_ADAPTERS_DIR]:
    if not os.path.exists(dir_path):
        os.makedirs(dir_path)

def load_training_data():
    """Load training examples from the training data file in JSONL format."""
    if not os.path.exists(TRAINING_DATA_FILE):
        print(f"Training data file {TRAINING_DATA_FILE} not found. Please create it first.")
        return []
    
    examples = []
    try:
        # Try to parse as a JSON array or JSONL
        with open(TRAINING_DATA_FILE, 'r', encoding='utf-8') as f:
            content = f.read().strip()
            if content.startswith('[') and content.endswith(']'):
                # File is a JSON array
                data = json.loads(content)
                for item in data:
                    if "conversation" in item and item["conversation"].strip():
                        examples.append(item["conversation"])
            else:
                # File might be JSONL (one JSON object per line)
                with open(TRAINING_DATA_FILE, 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                            if "conversation" in item and item["conversation"].strip():
                                examples.append(item["conversation"])
                        except json.JSONDecodeError:
                            # If it's not valid JSON, treat as plain text
                            if line:
                                examples.append(line)
    except json.JSONDecodeError:
        # Fallback to plain text format if JSON parsing fails
        print("Warning: JSONL parsing failed. Falling back to plain text format.")
        with open(TRAINING_DATA_FILE, 'r', encoding='utf-8') as f:
            examples = [line.strip() for line in f.readlines() if line.strip()]
    
    # Clean up and validate examples
    valid_examples = []
    for example in examples:
        # Ensure each example contains both Human and Assistant parts
        if "Human:" in example and "Assistant:" in example:
            valid_examples.append(example)
        else:
            print(f"Warning: Skipping invalid example (missing Human or Assistant): {example[:50]}...")
    
    return valid_examples

def archive_training_data():
    """Archive the training data file after training."""
    if not os.path.exists(TRAINING_DATA_FILE):
        return
    
    # Create a timestamped backup
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    archive_file = os.path.join(ARCHIVE_FOLDER, f"training_data_{timestamp}.jsonl")
    
    # Copy to archive
    shutil.copy2(TRAINING_DATA_FILE, archive_file)
    
    # Clear the original file but preserve its structure for JSONL
    with open(TRAINING_DATA_FILE, 'w', encoding='utf-8') as f:
        f.write("[]")  # Empty JSON array
    
    print(f"Training data archived to {archive_file}")
    print("Original training data file cleared")

def backup_current_model():
    """Backup the current fine-tuned model if it exists."""
    if not os.path.exists(FINE_TUNED_DIR):
        return None
        
    # Create a permanent historical backup
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(TRAINING_HISTORY_DIR, f"model_iteration_{timestamp}")
    print(f"Creating backup of current model to {backup_dir}...")
    
    # Create the backup directory
    os.makedirs(backup_dir, exist_ok=True)
    
    # Copy the current model to the backup directory
    for item in os.listdir(FINE_TUNED_DIR):
        src = os.path.join(FINE_TUNED_DIR, item)
        dst = os.path.join(backup_dir, item)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    
    return backup_dir

def train_model_with_lora(
    continue_training=True, 
    max_epochs=3, 
    batch_size=1, 
    use_quantization=True,
    lora_rank=8,
    lora_alpha=32,
    lora_dropout=0.1,
    early_stopping=True, 
    patience=2,
    learning_rate=2e-4,
    max_length=512
):
    """Train the Phi-1.5 model using LoRA for parameter-efficient fine-tuning."""
    # Set device appropriately
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"Using device: {device}")
    
    # Configure mixed precision training
    use_amp = AMP_AVAILABLE and device.type == 'cuda'
    scaler = GradScaler() if use_amp else None
    
    # Load the base model with appropriate quantization settings
    print("Loading Phi-1.5 base model...")
    
    # Determine model path - use local model if available
    if os.path.exists(LOCAL_PHI_FOLDER):
        print(f"Using local Phi-1.5 model from {LOCAL_PHI_FOLDER}")
        model_id = LOCAL_PHI_FOLDER
    else:
        print("Local model not found. Will download from HuggingFace")
        model_id = "microsoft/phi-1_5"
    
    # Set up quantization config if using GPU
    quantization_config = None
    if use_quantization and device == torch.device("cuda"):
        try:
            print("Using 4-bit quantization for efficient training...")
            quantization_config = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_use_double_quant=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_compute_dtype=torch.float16
            )
        except ImportError:
            print("Quantization libraries not found. Install with: pip install bitsandbytes")
            print("Continuing without quantization.")
    
    # Load tokenizer with proper padding settings
    tokenizer = AutoTokenizer.from_pretrained(model_id, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
        print(f"Set padding token to {tokenizer.pad_token}")
    
    # Load model with or without quantization
    if quantization_config is not None:
        model = AutoModelForCausalLM.from_pretrained(
            model_id,
            quantization_config=quantization_config,
            device_map="auto",
            trust_remote_code=True
        )
        # Prepare model for k-bit training if quantized
        model = prepare_model_for_kbit_training(model)
    else:
        model = AutoModelForCausalLM.from_pretrained(
            model_id,
            trust_remote_code=True
        )
        model.to(device)
    
    # Configure LoRA for Phi-1.5
    target_modules = ["q_proj", "k_proj", "v_proj", "dense"]
    
    lora_config = LoraConfig(
        task_type=TaskType.CAUSAL_LM,
        r=lora_rank,
        lora_alpha=lora_alpha,
        lora_dropout=lora_dropout,
        target_modules=target_modules,
        bias="none"
    )
    
    # Load existing LoRA adapter if continuing training
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    lora_adapter_path = os.path.join(LORA_ADAPTERS_DIR, f"lora_adapter_{timestamp}")
    
    if continue_training and os.path.exists(FINE_TUNED_DIR) and os.path.exists(os.path.join(FINE_TUNED_DIR, "adapter_config.json")):
        try:
            print("Loading existing LoRA adapter from fine-tuned model...")
            model = PeftModel.from_pretrained(model, FINE_TUNED_DIR)
        except Exception as e:
            print(f"Error loading adapter: {e}")
            print("Creating new adapter instead...")
            model = get_peft_model(model, lora_config)
    else:
        print("Creating new LoRA adapter...")
        model = get_peft_model(model, lora_config)
    
    # Print model information
    trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total_params = sum(p.numel() for p in model.parameters())
    print(f"Trainable parameters: {trainable_params:,} ({100 * trainable_params / total_params:.2f}%)")
    
    # Load training examples
    examples = load_training_data()
    
    if not examples:
        print("No training examples found. Exiting.")
        return False
    
    print(f"Found {len(examples)} training examples")
    
    # If very few examples, use them all for training
    if len(examples) < 5:
        print("Very small dataset, using all examples for training")
        train_examples = examples
        val_examples = examples[:1]  # Use one example for validation
    else:
        # Split examples into training and validation sets
        random.shuffle(examples)
        val_size = max(1, int(len(examples) * 0.1))
        train_examples = examples[val_size:]
        val_examples = examples[:val_size]
    
    print(f"Training on {len(train_examples)} examples")
    print(f"Validating on {len(val_examples)} examples")
    
    # Simple tokenization function for individual examples
    def tokenize_function(text):
        return tokenizer(
            text, 
            padding="max_length",
            truncation=True,
            max_length=max_length,
            return_tensors="pt"
        )
    
    # Process batches directly
    train_batches = []
    for i in range(0, len(train_examples), batch_size):
        batch_texts = train_examples[i:i + batch_size]
        inputs_list = []
        
        for text in batch_texts:
            inputs = tokenize_function(text)
            inputs["labels"] = inputs["input_ids"].clone()
            # Move to device immediately
            inputs = {k: v.to(device) for k, v in inputs.items()}
            inputs_list.append(inputs)
        
        train_batches.append(inputs_list)
    
    # Process validation set
    val_inputs = []
    for text in val_examples:
        inputs = tokenize_function(text)
        inputs["labels"] = inputs["input_ids"].clone()
        inputs = {k: v.to(device) for k, v in inputs.items()}
        val_inputs.append(inputs)
    
    # Setup optimizer
    optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate)
    
    # Switch to training mode
    model.train()
    
    # Training loop with multiple epochs
    best_loss = float('inf')
    no_improvement_count = 0
    
    print(f"\nStarting LoRA training with max {max_epochs} epochs...")
    
    for epoch in range(max_epochs):
        print(f"\nEpoch {epoch+1}/{max_epochs}")
        
        # Shuffle batches at each epoch
        random.shuffle(train_batches)
        total_loss = 0
        batch_count = 0
        
        # Progress through batches
        for batch_idx, inputs_list in enumerate(tqdm(train_batches, desc=f"Epoch {epoch+1}")):
            batch_loss = 0
            
            # Process each example in the batch
            for inputs in inputs_list:
                # Forward pass
                outputs = model(**inputs)
                loss = outputs.loss / len(inputs_list)
                
                # Backward pass with gradient accumulation
                loss.backward()
                batch_loss += loss.item()
            
            # Update weights
            optimizer.step()
            optimizer.zero_grad()
            
            total_loss += batch_loss
            batch_count += 1
            
            # Print progress occasionally
            if (batch_idx + 1) % max(1, len(train_batches) // 5) == 0:
                avg_loss = total_loss / batch_count
                print(f"\nProgress: {batch_idx+1}/{len(train_batches)} batches | Avg Loss: {avg_loss:.4f}")
        
        # Calculate average loss for the epoch
        avg_epoch_loss = total_loss / max(1, batch_count)
        print(f"Epoch {epoch+1} completed. Average loss: {avg_epoch_loss:.4f}")
        
        # Evaluate on validation set
        model.eval()
        val_loss = 0
        
        with torch.no_grad():
            for inputs in val_inputs:
                outputs = model(**inputs)
                val_loss += outputs.loss.item()
        
        val_loss = val_loss / max(1, len(val_inputs))
        print(f"Validation loss: {val_loss:.4f}")
        
        # Test generating a simple response
        try:
            print("\nTesting model generation...")
            with torch.no_grad():
                test_input = "Human: How are you today?\nAssistant:"
                inputs = tokenizer(test_input, return_tensors="pt").to(device)
                outputs = model.generate(
                    inputs.input_ids,
                    max_length=100,
                    temperature=0.7,
                    do_sample=True,
                    top_p=0.9,
                    top_k=50
                )
                generated_text = tokenizer.decode(outputs[0], skip_special_tokens=True)
                print(f"Test generation: {generated_text}")
        except Exception as e:
            print(f"Error during test generation: {e}")
        
        # Switch back to training mode
        model.train()
        
        # Early stopping check
        if early_stopping:
            if val_loss < best_loss:
                best_loss = val_loss
                no_improvement_count = 0
                
                # Save the best model as we go
                print("Loss improved - saving current best model...")
                best_model_path = os.path.join(LORA_ADAPTERS_DIR, "lora_adapter_best")
                try:
                    # Ensure the directory exists
                    os.makedirs(best_model_path, exist_ok=True)
                    model.save_pretrained(best_model_path)
                    print(f"Best model saved to {best_model_path}")
                except Exception as e:
                    print(f"Error saving best model: {e}")
            else:
                no_improvement_count += 1
                print(f"No improvement in loss for {no_improvement_count}/{patience} epochs")
                if no_improvement_count >= patience:
                    print(f"Early stopping triggered after {epoch+1} epochs")
                    break
    
    # Save the final adapter
    print(f"\nSaving LoRA adapter to {lora_adapter_path}...")
    try:
        os.makedirs(lora_adapter_path, exist_ok=True)
        model.save_pretrained(lora_adapter_path)
    except Exception as e:
        print(f"Error saving adapter: {e}")
    
    # Use the best adapter if it exists
    best_model_path = os.path.join(LORA_ADAPTERS_DIR, "lora_adapter_best")
    if os.path.exists(best_model_path):
        print("Loading best adapter for final model...")
        try:
            # Load a fresh model and apply the best adapter
            if quantization_config is not None:
                base_model = AutoModelForCausalLM.from_pretrained(
                    model_id,
                    quantization_config=quantization_config,
                    device_map="auto",
                    trust_remote_code=True
                )
            else:
                base_model = AutoModelForCausalLM.from_pretrained(
                    model_id,
                    trust_remote_code=True
                )
                base_model.to(device)
            
            # Apply the best adapter
            model = PeftModel.from_pretrained(base_model, best_model_path)
        except Exception as e:
            print(f"Error loading best adapter: {e}")
            print("Continuing with current model...")
    
    # Save model safely with proper merging
    try:
        print("Attempting to merge adapter with base model...")
        merged_model = model.merge_and_unload()
        print("Merge successful!")
    except Exception as e:
        print(f"Error merging model: {e}")
        print("Using original adapter model instead...")
        merged_model = model
    
    # Create output directory if it doesn't exist
    if os.path.exists(FINE_TUNED_DIR):
        print(f"Removing old model from {FINE_TUNED_DIR}...")
        shutil.rmtree(FINE_TUNED_DIR)
    
    os.makedirs(FINE_TUNED_DIR, exist_ok=True)
    
    # Save the final model
    print(f"\nSaving model to {FINE_TUNED_DIR}...")
    tokenizer.save_pretrained(FINE_TUNED_DIR)
    
    try:
        merged_model.save_pretrained(FINE_TUNED_DIR)
        print("Model saved successfully")
    except Exception as e:
        print(f"Error saving model: {e}")
        print("Saving model state dict directly...")
        torch.save(merged_model.state_dict(), os.path.join(FINE_TUNED_DIR, "pytorch_model.bin"))
    
    # Archive training data
    archive_training_data()
    
    print("\nTraining complete!")
    print(f"Final best validation loss: {best_loss:.4f}")
    print("You can now use the fine-tuned model with: python main.py")
    
    return True

def iterative_training_workflow(
    continue_training=True, 
    max_epochs=3, 
    batch_size=1, 
    use_quantization=True,
    lora_rank=8,
    lora_alpha=32,
    lora_dropout=0.1,
    early_stopping=True, 
    patience=2,
    learning_rate=2e-4
):
    """Execute the full iterative training workflow with LoRA for Phi-1.5."""
    # Step 1: Check if a fine-tuned model already exists
    has_existing_model = os.path.exists(FINE_TUNED_DIR)
    
    # Step 2: Create backup if needed
    if has_existing_model:
        backup_dir = backup_current_model()
        if backup_dir:
            print(f"Current model backed up to: {backup_dir}")
    
    # Step 3: Run LoRA training
    print("\n=== Starting New LoRA Training Cycle ===\n")
    if not train_model_with_lora(
        continue_training=continue_training,
        max_epochs=max_epochs,
        batch_size=batch_size, 
        use_quantization=use_quantization,
        lora_rank=lora_rank,
        lora_alpha=lora_alpha,
        lora_dropout=lora_dropout,
        early_stopping=early_stopping,
        patience=patience,
        learning_rate=learning_rate
    ):
        print("Training process failed. Workflow aborted.")
        return
    
    # Step 4: Summarize
    print("\n=== Training Iteration Summary ===")
    print(f"New model saved to: {FINE_TUNED_DIR}")
    print(f"LoRA adapter saved to: {LORA_ADAPTERS_DIR}")
    print("Training data archived and cleared for next iteration")
    print("\nAdd new examples to training_data.jsonl and run this script again for another training iteration.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Phi-1.5 LoRA Training Workflow")
    
    parser.add_argument("--force", action="store_true", 
                       help="Force start workflow without confirmation")
    parser.add_argument("--use-base-model", action="store_true", 
                       help="Start training from the base model instead of continuing from previous fine-tuning")
    
    # Performance-related arguments
    parser.add_argument("--fast", action="store_true", 
                       help="Use fastest settings (1 epoch, quantization, batch size 4, early stopping)")
    parser.add_argument("--epochs", type=int, default=3, 
                       help="Number of training epochs")
    parser.add_argument("--batch-size", type=int, default=1, 
                       help="Batch size for training")
    parser.add_argument("--no-quantization", action="store_true", 
                       help="Disable 4-bit quantization (uses more memory but might be more stable)")
    parser.add_argument("--no-early-stopping", action="store_true", 
                       help="Disable early stopping")
    parser.add_argument("--patience", type=int, default=2, 
                       help="Early stopping patience (epochs with no improvement)")
    
    # LoRA specific arguments
    parser.add_argument("--lora-rank", type=int, default=8, 
                       help="Rank for LoRA adapter (higher = more capacity, more memory)")
    parser.add_argument("--lora-alpha", type=int, default=32, 
                       help="Alpha parameter for LoRA")
    parser.add_argument("--lora-dropout", type=float, default=0.1, 
                       help="Dropout probability for LoRA layers")
    
    # Learning rate
    parser.add_argument("--learning-rate", type=float, default=2e-4,
                       help="Learning rate for training")
    
    args = parser.parse_args()
    
    # Apply fast preset if requested
    if args.fast:
        args.epochs = 1
        args.batch_size = 4
        args.lora_rank = 4  # Smaller rank for faster training
    
    if args.force:
        iterative_training_workflow(
            continue_training=not args.use_base_model,
            max_epochs=args.epochs,
            batch_size=args.batch_size,
            use_quantization=not args.no_quantization,
            lora_rank=args.lora_rank,
            lora_alpha=args.lora_alpha,
            lora_dropout=args.lora_dropout,
            early_stopping=not args.no_early_stopping,
            patience=args.patience,
            learning_rate=args.learning_rate
        )
    else:
        print("=== Phi-1.5 LoRA Training Workflow ===")
        print("This script will:")
        print("1. Backup your current fine-tuned model (if it exists)")
        print("2. Train the Phi-1.5 model using LoRA - Parameter-Efficient Fine-Tuning")
        print("3. Save the model and prepare for the next training iteration")
        
        # Show LoRA settings
        print("\n=== LoRA Configuration ===")
        print(f"LoRA rank: {args.lora_rank} (higher = more capacity)")
        print(f"LoRA alpha: {args.lora_alpha}")
        print(f"LoRA dropout: {args.lora_dropout}")
        
        # Show performance settings
        print("\n=== Performance Settings ===")
        if args.fast:
            print("Using FAST MODE: 1 epoch, batch size 4, 4-bit quantization, rank 4")
        else:
            print(f"Training epochs: {args.epochs}")
            print(f"Batch size: {args.batch_size}")
            print(f"4-bit Quantization: {'Disabled' if args.no_quantization else 'Enabled'}")
            print(f"Early stopping: {'Disabled' if args.no_early_stopping else f'Enabled (patience={args.patience})'}")
            print(f"Learning rate: {args.learning_rate}")
        
        if args.use_base_model:
            print("\nStarting fresh from the base model (ignoring any previous fine-tuning)")
        else:
            print("\nContinuing training from the previously fine-tuned model (if available)")
            
        print("\nMake sure you have added examples to training_data.jsonl before continuing.")
        print("IMPORTANT: You need to install the following packages:")
        print("  pip install peft bitsandbytes accelerate transformers")
        print("\nStart the workflow? (y/n)")
        
        if input().lower().strip() == 'y':
            iterative_training_workflow(
                continue_training=not args.use_base_model,
                max_epochs=args.epochs,
                batch_size=args.batch_size,
                use_quantization=not args.no_quantization,
                lora_rank=args.lora_rank,
                lora_alpha=args.lora_alpha,
                lora_dropout=args.lora_dropout,
                early_stopping=not args.no_early_stopping,
                patience=args.patience,
                learning_rate=args.learning_rate
            )
        else:
            print("Workflow cancelled.") 