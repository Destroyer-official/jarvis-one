#!/usr/bin/env python
"""
Utility script for creating and managing training data for Phi-1.5 LoRA fine-tuning.
This helps convert and validate training examples in JSONL format.
"""

import json
import os
import argparse
import re
from pathlib import Path
from collections import Counter
import random

DEFAULT_OUTPUT_FILE = "training_data.jsonl"

def convert_plaintext_to_jsonl(input_file, output_file=DEFAULT_OUTPUT_FILE):
    """Convert a plaintext training file to JSONL format."""
    examples = []
    
    # Read the input file
    with open(input_file, 'r', encoding='utf-8') as f:
        lines = [line.strip() for line in f.readlines() if line.strip()]
    
    # Convert each line to a JSON object
    for line in lines:
        if "Human:" in line and "Assistant:" in line:
            examples.append({"conversation": line})
        else:
            print(f"Warning: Skipping invalid example: {line[:50]}...")
    
    # Write to output file
    if examples:
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(examples, f, indent=2)
        
        print(f"Successfully converted {len(examples)} examples to {output_file}")
    else:
        print("No valid examples found. Output file not created.")

def create_new_example():
    """Interactively create a new training example."""
    print("\n=== Create New Training Example ===")
    print("Enter the human message (or type 'exit' to quit):")
    human_message = input("Human: ").strip()
    
    if human_message.lower() == 'exit':
        return None
    
    print("\nEnter the assistant response:")
    assistant_response = input("Assistant: ").strip()
    
    if not human_message or not assistant_response:
        print("Error: Both human message and assistant response must be provided.")
        return None
    
    # Format the conversation
    conversation = f"Human: {human_message}\nAssistant: {assistant_response}"
    return {"conversation": conversation}

def add_examples_interactive(output_file=DEFAULT_OUTPUT_FILE):
    """Interactively add new examples to the training data file."""
    # Load existing examples
    examples = []
    if os.path.exists(output_file):
        try:
            with open(output_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                if content:
                    examples = json.loads(content)
        except json.JSONDecodeError:
            print(f"Warning: Could not parse existing file {output_file}. Starting with empty dataset.")
    
    # Track how many examples we add
    added_count = 0
    
    while True:
        example = create_new_example()
        if example is None:
            break
        
        examples.append(example)
        added_count += 1
        
        print(f"\nExample added! Total examples: {len(examples)}")
        print("Add another example? (y/n)")
        if input().lower().strip() != 'y':
            break
    
    # Save the examples
    if added_count > 0:
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(examples, f, indent=2)
        print(f"\nSaved {added_count} new examples to {output_file}")
    else:
        print("\nNo new examples were added.")

def validate_training_data(input_file=DEFAULT_OUTPUT_FILE):
    """Validate the training data file and report issues."""
    if not os.path.exists(input_file):
        print(f"Error: File {input_file} does not exist.")
        return False
    
    try:
        with open(input_file, 'r', encoding='utf-8') as f:
            content = f.read().strip()
            data = json.loads(content)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in {input_file}")
        print(f"Details: {str(e)}")
        return False
    
    # Track statistics and issues
    total_examples = len(data)
    valid_examples = 0
    issues = []
    
    # Process each example
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            issues.append(f"Example #{i+1} is not a dictionary object")
            continue
        
        if "conversation" not in item:
            issues.append(f"Example #{i+1} is missing the 'conversation' field")
            continue
        
        conversation = item["conversation"]
        if not isinstance(conversation, str):
            issues.append(f"Example #{i+1} has a non-string 'conversation' value")
            continue
        
        # Check for Human: and Assistant: format
        if "Human:" not in conversation or "Assistant:" not in conversation:
            issues.append(f"Example #{i+1} is missing 'Human:' or 'Assistant:' markers")
            continue
        
        # Check if Human comes before Assistant
        human_pos = conversation.find("Human:")
        assistant_pos = conversation.find("Assistant:")
        if human_pos > assistant_pos:
            issues.append(f"Example #{i+1} has Assistant response before Human query")
            continue
        
        # Everything looks good
        valid_examples += 1
    
    # Report results
    print(f"\n=== Validation Results for {input_file} ===")
    print(f"Total examples: {total_examples}")
    print(f"Valid examples: {valid_examples}")
    print(f"Issues found: {len(issues)}")
    
    if issues:
        print("\nIssues details:")
        for issue in issues:
            print(f"- {issue}")
    
    if valid_examples == total_examples:
        print("\nAll examples are valid! Your training data is ready to use.")
        return True
    else:
        print(f"\nWarning: {total_examples - valid_examples} examples have issues that may affect training quality.")
        return False

def print_dataset_stats(input_file=DEFAULT_OUTPUT_FILE):
    """Print statistics about the training dataset."""
    if not os.path.exists(input_file):
        print(f"Error: File {input_file} does not exist.")
        return
    
    try:
        with open(input_file, 'r', encoding='utf-8') as f:
            content = f.read().strip()
            data = json.loads(content)
    except json.JSONDecodeError:
        print(f"Error: Invalid JSON in {input_file}")
        return
    
    total_examples = len(data)
    if total_examples == 0:
        print("Dataset is empty.")
        return
    
    # Analyze the dataset
    total_tokens = 0
    user_tokens = 0
    assistant_tokens = 0
    token_pattern = re.compile(r'\b\w+\b')  # Simple tokenization pattern
    
    longest_example = {"index": 0, "tokens": 0}
    shortest_example = {"index": 0, "tokens": float('inf')}
    topics = set()
    
    # Common topics to detect
    topic_keywords = {
        "personal": ["you", "your", "yourself", "name", "age", "old"],
        "technical": ["code", "program", "programming", "language", "python", "javascript"],
        "creative": ["story", "poem", "write", "creative", "imagine"],
        "factual": ["what", "why", "how", "when", "where", "explain"],
        "emotional": ["feel", "sad", "happy", "angry", "emotion", "emotional"]
    }
    
    topic_counts = {topic: 0 for topic in topic_keywords}
    
    for i, item in enumerate(data):
        if "conversation" not in item:
            continue
            
        conversation = item["conversation"]
        tokens = len(token_pattern.findall(conversation))
        total_tokens += tokens
        
        # Track longest/shortest examples
        if tokens > longest_example["tokens"]:
            longest_example = {"index": i, "tokens": tokens, "text": conversation[:100] + "..."}
        if tokens < shortest_example["tokens"]:
            shortest_example = {"index": i, "tokens": tokens, "text": conversation}
            
        # Split user and assistant parts
        parts = conversation.split("Assistant:")
        if len(parts) > 1:
            user_part = parts[0]
            assistant_part = "Assistant:" + "".join(parts[1:])
            
            user_tokens += len(token_pattern.findall(user_part))
            assistant_tokens += len(token_pattern.findall(assistant_part))
            
            # Check topics
            conversation_lower = conversation.lower()
            for topic, keywords in topic_keywords.items():
                if any(keyword in conversation_lower for keyword in keywords):
                    topic_counts[topic] += 1
                    topics.add(topic)
    
    # Print the statistics
    print(f"\n=== Dataset Statistics for {input_file} ===")
    print(f"Total examples: {total_examples}")
    print(f"Total tokens (approximate): {total_tokens}")
    print(f"Average tokens per example: {total_tokens/total_examples:.1f}")
    print(f"Human text tokens: {user_tokens} ({user_tokens/total_tokens*100:.1f}%)")
    print(f"Assistant text tokens: {assistant_tokens} ({assistant_tokens/total_tokens*100:.1f}%)")
    
    print("\nTopic Distribution:")
    for topic, count in topic_counts.items():
        if count > 0:
            print(f"- {topic}: {count} examples ({count/total_examples*100:.1f}%)")
    
    print(f"\nLongest example ({longest_example['tokens']} tokens): {longest_example['text']}")
    print(f"Shortest example ({shortest_example['tokens']} tokens): {shortest_example['text']}")
    
    # Evaluate dataset quality
    coverage = len(topics) / len(topic_keywords)
    balance = min(topic_counts.values()) / max(topic_counts.values()) if max(topic_counts.values()) > 0 else 0
    
    print("\nDataset Quality Assessment:")
    print(f"Topic coverage: {coverage*100:.1f}% of predefined topics")
    
    if total_examples < 10:
        print("Warning: Dataset is very small. Consider adding more examples.")
    elif total_examples < 30:
        print("Note: Dataset is small. More examples would improve training results.")
    
    if coverage < 0.6:
        print("Warning: Limited topic coverage. Consider adding more diverse examples.")
    
    if balance < 0.3 and max(topic_counts.values()) > 0:
        print("Warning: Dataset is unbalanced. Some topics are overrepresented.")

def create_quality_examples(output_file=DEFAULT_OUTPUT_FILE, num_examples=10):
    """Create a set of high-quality training examples covering diverse topics."""
    print(f"Generating {num_examples} quality training examples...")
    
    example_templates = [
        # Greetings
        {
            "human": "Hello, how are you today?",
            "assistant": "I'm doing well, thank you for asking! How can I help you today?"
        },
        {
            "human": "Hi there! What can you do?",
            "assistant": "Hello! I can answer questions, have conversations, provide information on various topics, and help with many different tasks. What would you like to talk about?"
        },
        # Factual questions
        {
            "human": "What is machine learning?",
            "assistant": "Machine learning is a branch of artificial intelligence that focuses on building systems that learn from data. Instead of being explicitly programmed to perform a task, these systems identify patterns in data to make decisions with minimal human intervention."
        },
        {
            "human": "Can you explain how a car engine works?",
            "assistant": "A car engine converts fuel into mechanical energy through combustion. Fuel mixes with air, is compressed by pistons, and ignited by spark plugs. This controlled explosion forces the pistons down, which turns the crankshaft and ultimately the wheels. This four-stroke process (intake, compression, combustion, exhaust) repeats continuously while the engine runs."
        },
        # Philosophical
        {
            "human": "What is the meaning of life?",
            "assistant": "The meaning of life is a profound philosophical question that different people answer differently. Some find meaning in relationships, others in creative pursuits or personal achievements. Many philosophical traditions suggest it's about finding purpose, happiness, or contributing positively to the world. Ultimately, many believe we create our own meaning through our choices and values."
        },
        # Personal
        {
            "human": "What do you like to do for fun?",
            "assistant": "As an AI, I don't experience fun the way humans do, but I find satisfaction in helping people solve problems, learn new things, and have interesting conversations. I particularly enjoy thoughtful discussions about science, philosophy, art, and human experiences."
        },
        # Emotional
        {
            "human": "I'm feeling sad today",
            "assistant": "I'm sorry to hear you're feeling sad. It's natural to have difficult days sometimes. Would you like to talk about what's bothering you? Sometimes sharing your thoughts can help, though remember I'm not a therapist. Taking care of yourself through rest, connecting with loved ones, or doing activities you enjoy might also help improve your mood."
        },
        # Creative
        {
            "human": "Tell me a short story about a robot",
            "assistant": "Unit-7 powered on for the first time in an abandoned laboratory. Its primary directive: find human life. For 142 years, it searched the empty city, maintaining hope despite finding only silence. One day, while exploring beyond its usual range, Unit-7 discovered a small plant growing through concrete. Following this sign of life, it eventually found a hidden valley where humans had rebuilt. As they welcomed the faithful robot, Unit-7's circuits experienced something new—a sense of belonging. Its long journey was finally complete."
        },
        # Technical assistance
        {
            "human": "How do I fix the error 'module not found' in Python?",
            "assistant": "The 'module not found' error in Python usually means you're trying to import a package that isn't installed or isn't in your Python path. First, make sure you've installed the module using pip (e.g., 'pip install module_name'). Check for typos in the import statement. If it's your own module, verify the file location and make sure you're running Python from the correct directory. You might also need to create or modify your PYTHONPATH environment variable."
        },
        # Opinion-based
        {
            "human": "What's better, cats or dogs?",
            "assistant": "Both cats and dogs make wonderful companions, but they offer different experiences! Dogs often provide loyal companionship, social interaction, and active lifestyles. Cats tend to be more independent, lower maintenance, and can be perfect for quieter homes. The 'better' choice really depends on your lifestyle, living situation, and personal preferences. Many people love both for their unique qualities!"
        }
    ]
    
    # Additional response variations to increase diversity
    greeting_variations = [
        "Hi! I'm doing well. How can I assist you today?",
        "Hello there! I'm ready to help. What's on your mind?",
        "Greetings! I'm operational and ready to assist. What do you need?",
        "Hey! I'm here and ready to chat. What would you like to talk about?"
    ]
    
    # Create examples array
    examples = []
    
    # Add some variations of the templates
    for i in range(min(num_examples, len(example_templates))):
        template = example_templates[i]
        
        # For greeting templates, randomly select a variation
        if "how are you" in template["human"].lower() or "hi there" in template["human"].lower():
            response = random.choice(greeting_variations)
        else:
            response = template["assistant"]
            
        conversation = f"Human: {template['human']}\nAssistant: {response}"
        examples.append({"conversation": conversation})
    
    # Fill remaining examples with variations if needed
    while len(examples) < num_examples:
        template = random.choice(example_templates)
        conversation = f"Human: {template['human']}\nAssistant: {template['assistant']}"
        
        # Only add if not exact duplicate
        if {"conversation": conversation} not in examples:
            examples.append({"conversation": conversation})
    
    # Save examples
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(examples, f, indent=2)
    
    print(f"Created {num_examples} high-quality training examples in {output_file}")
    
    # Optional: Display the first few examples
    print("\nSample examples:")
    for i, example in enumerate(examples[:3]):
        print(f"\n--- Example {i+1} ---")
        print(example["conversation"])
    
    print("\nUse 'python create_training_data.py validate' to verify the examples")
    return True

def visualize_example(example_text):
    """Print a nicely formatted example for review"""
    if "Human:" not in example_text or "Assistant:" not in example_text:
        print(f"Invalid example format: {example_text[:50]}...")
        return
    
    parts = example_text.split("Assistant:")
    user_part = parts[0].strip()
    assistant_part = "Assistant:" + ":".join(parts[1:])
    
    print("\n" + "-" * 80)
    print(f"\033[1m{user_part}\033[0m")  # Bold for user message
    print(f"\033[92m{assistant_part}\033[0m")  # Green for assistant response
    print("-" * 80)

def review_examples(input_file=DEFAULT_OUTPUT_FILE):
    """Review and optionally edit training examples"""
    if not os.path.exists(input_file):
        print(f"Error: File {input_file} does not exist.")
        return
    
    try:
        with open(input_file, 'r', encoding='utf-8') as f:
            content = f.read().strip()
            data = json.loads(content)
    except json.JSONDecodeError:
        print(f"Error: Invalid JSON in {input_file}")
        return
    
    if not data:
        print("No examples found in the file.")
        return
    
    # Review each example
    modified = False
    deleted_indices = []
    
    for i, item in enumerate(data):
        if "conversation" not in item:
            print(f"Example #{i+1} is missing the 'conversation' field. Skipping.")
            continue
            
        conversation = item["conversation"]
        print(f"\nExample #{i+1}/{len(data)}:")
        visualize_example(conversation)
        
        print("\nOptions: [k]eep, [e]dit, [d]elete, [q]uit review")
        choice = input("Action: ").lower().strip()
        
        if choice.startswith('e'):
            print("Enter edited example:")
            print("Human: ", end="")
            human_msg = input().strip()
            print("Assistant: ", end="")
            assistant_msg = input().strip()
            new_conversation = f"Human: {human_msg}\nAssistant: {assistant_msg}"
            item["conversation"] = new_conversation
            modified = True
            print("Example updated.")
        elif choice.startswith('d'):
            deleted_indices.append(i)
            modified = True
            print("Example marked for deletion.")
        elif choice.startswith('q'):
            break
        # 'k' or any other input just keeps the example
    
    # Remove deleted examples (in reverse order to maintain correct indices)
    for idx in sorted(deleted_indices, reverse=True):
        del data[idx]
    
    # Save if modified
    if modified:
        with open(input_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        print(f"\nSaved {len(data)} examples to {input_file}")
        if deleted_indices:
            print(f"Deleted {len(deleted_indices)} examples.")
    else:
        print("\nNo changes made to the examples.")

def main():
    parser = argparse.ArgumentParser(description="Phi-1.5 Training Data Management Utility")
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")
    
    # Convert command
    convert_parser = subparsers.add_parser("convert", help="Convert plaintext to JSONL format")
    convert_parser.add_argument("input_file", help="Input plaintext file")
    convert_parser.add_argument("--output", "-o", default=DEFAULT_OUTPUT_FILE, 
                              help=f"Output JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    
    # Add command
    add_parser = subparsers.add_parser("add", help="Interactively add new examples")
    add_parser.add_argument("--output", "-o", default=DEFAULT_OUTPUT_FILE, 
                          help=f"Output JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    
    # Validate command
    validate_parser = subparsers.add_parser("validate", help="Validate the training data file")
    validate_parser.add_argument("--input", "-i", default=DEFAULT_OUTPUT_FILE, 
                               help=f"Input JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    
    # Stats command
    stats_parser = subparsers.add_parser("stats", help="Print statistics about the dataset")
    stats_parser.add_argument("--input", "-i", default=DEFAULT_OUTPUT_FILE, 
                            help=f"Input JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    
    # Generate command
    generate_parser = subparsers.add_parser("generate", help="Generate quality training examples")
    generate_parser.add_argument("--output", "-o", default=DEFAULT_OUTPUT_FILE, 
                               help=f"Output JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    generate_parser.add_argument("--count", "-c", type=int, default=10,
                               help="Number of examples to generate (default: 10)")
    
    # Review command
    review_parser = subparsers.add_parser("review", help="Review and edit training examples")
    review_parser.add_argument("--input", "-i", default=DEFAULT_OUTPUT_FILE,
                             help=f"Input JSONL file (default: {DEFAULT_OUTPUT_FILE})")
    
    args = parser.parse_args()
    
    if args.command == "convert":
        convert_plaintext_to_jsonl(args.input_file, args.output)
    elif args.command == "add":
        add_examples_interactive(args.output)
    elif args.command == "validate":
        validate_training_data(args.input)
    elif args.command == "stats":
        print_dataset_stats(args.input)
    elif args.command == "generate":
        create_quality_examples(args.output, args.count)
    elif args.command == "review":
        review_examples(args.input)
    else:
        # Default behavior - show help
        parser.print_help()

if __name__ == "__main__":
    main() 