# finetune.py (Updated and Improved)

from transformers import (
    LlamaForCausalLM,
    LlamaTokenizerFast,
    Trainer,
    TrainingArguments,
    DataCollatorForLanguageModeling,
)
from datasets import load_dataset
import torch
import os
import json
from llm_utils import load_llama_model  # Reuse your loading function
from app_utils import load_config

def finetune_llama(config_path="config.json", finetune_data_path="finetune_data.jsonl"):
    """
    Fine-tunes the LLaMA model using the Hugging Face Trainer.
    """

    config = load_config(config_path)
    if config is None:
        return

    model_dir = config.get("model_path", "Models")

    model, tokenizer = load_llama_model(model_dir)  # Reuse loading function
    if model is None or tokenizer is None:
        return

    # --- Dataset Loading and Preparation ---
    try:
        dataset = load_dataset("json", data_files=finetune_data_path, split="train")
        print(f"Dataset loaded: {len(dataset)} examples")
    except Exception as e:
        print(f"Error loading dataset: {e}")
        print("Make sure the 'finetune_data.jsonl' file exists and is correctly formatted.")
        return

    def tokenize_function(examples):
        return tokenizer(examples["text"], padding="max_length", truncation=True, max_length=config.get("max_length", 256))

    tokenized_datasets = dataset.map(tokenize_function, batched=True)

    # --- Training Setup ---
    output_dir = "./finetuned_model"  # Change this to your desired output
    logging_dir = "./logs"  # For TensorBoard logs (optional)

    training_args = TrainingArguments(
        output_dir=output_dir,
        overwrite_output_dir=True,  # Overwrite if the output directory exists
        num_train_epochs=3,          # Number of training epochs (adjust)
        per_device_train_batch_size=4, # Batch size per GPU (adjust based on your GPU)
        gradient_accumulation_steps=4, # Gradient accumulation (simulate larger batch)
        save_steps=100,              # Save checkpoints every N steps
        save_total_limit=2,          # Keep only the last N checkpoints
        logging_dir=logging_dir,        # Logging directory for TensorBoard
        logging_steps=10,              # Log metrics every N steps
        learning_rate=2e-5,            # Learning rate (adjust)
        weight_decay=0.01,              # Weight decay (regularization)
        warmup_steps=500,             # Warmup steps (adjust)
        fp16=True,                  # Use mixed-precision (if supported)
        dataloader_num_workers=0,   # often avoids issues on Windows
        report_to="tensorboard",       # Use TensorBoard for visualization
        evaluation_strategy="no",      # No evaluation during training
        # Add bf16 for A100
        bf16 = True if torch.cuda.is_available() and torch.cuda.get_device_capability()[0] >= 8 else False
    )


    # Data collator for language modeling
    data_collator = DataCollatorForLanguageModeling(tokenizer=tokenizer, mlm=False)

    # --- Trainer Initialization and Training ---
    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=tokenized_datasets,
        data_collator=data_collator,
    )

    try:
        trainer.train()
    except Exception as e:
        print(f"Error during training: {e}")
        return

    # --- Save Model and Tokenizer ---
    trainer.save_model(output_dir)
    tokenizer.save_pretrained(output_dir)
    print(f"Fine-tuned model saved to {output_dir}")

if __name__ == "__main__":
    finetune_llama()
