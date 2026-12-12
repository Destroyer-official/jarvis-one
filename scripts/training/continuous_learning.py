import json
import sqlite3
from app_utils import load_config

def format_for_llama(prompt, response, prompt_template):
    """Formats a prompt-response pair for LLaMA fine-tuning."""
    full_prompt = prompt_template.format(user_input=prompt)
    return f"{full_prompt} {response} </s>"  # Add end-of-sequence token

def prepare_finetuning_data(conn, output_file="finetune_data.jsonl"):
    """Extracts conversation pairs and writes them to a JSON Lines file."""
    config = load_config()
    prompt_template = config.get("prompt_template", "User: {user_input}\nAssistant:")

    cur = conn.cursor()
    cur.execute("SELECT user_input, assistant_response FROM conversations ORDER BY timestamp ASC")
    rows = cur.fetchall()

    dataset = []
    for row in rows:
        formatted_data = format_for_llama(row[0], row[1], prompt_template)
        dataset.append({"text": formatted_data})

    with open(output_file, "w") as f:
        for item in dataset:
            json.dump(item, f)  # Write each item as a separate JSON line
            f.write('\n')

    print(f"Fine-tuning data saved to {output_file}")

# Example Usage (run this script independently)
if __name__ == '__main__':
    config = load_config()
    db_path = config.get("database_path", "assistant.db")
    conn = sqlite3.connect(db_path)  # Create a connection
    prepare_finetuning_data(conn)
    conn.close()
