from transformers import AutoTokenizer, AutoModelForCausalLM

# Define the model repository
model_name = "sesame/csm-1b"

# Load the tokenizer and model from Hugging Face Hub
tokenizer = AutoTokenizer.from_pretrained(model_name)
model = AutoModelForCausalLM.from_pretrained(model_name)

# Define your prompt for the model
prompt = "Hello, my name is Destroyer. Tell me something smart."

# Tokenize the prompt
inputs = tokenizer(prompt, return_tensors="pt")

# Generate output tokens (adjust max_new_tokens as needed)
outputs = model.generate(**inputs, max_new_tokens=50)

# Decode the generated tokens to text
generated_text = tokenizer.decode(outputs[0], skip_special_tokens=True)

print("Generated response:")
print(generated_text)
