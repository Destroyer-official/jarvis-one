from transformers import AutoTokenizer, AutoModelForCausalLM

# Model name from Hugging Face
model_name = "manycore-research/SpatialLM-Llama-1B"

# Load tokenizer and model
tokenizer = AutoTokenizer.from_pretrained(model_name)
model = AutoModelForCausalLM.from_pretrained(model_name)

# Input text prompt
prompt = "Hello, I am Destroyer. Can you tell me something interesting?"

# Tokenize input
inputs = tokenizer(prompt, return_tensors="pt")

# Generate response
outputs = model.generate(**inputs, max_new_tokens=100)

# Decode and print response
generated_text = tokenizer.decode(outputs[0], skip_special_tokens=True)
print("Generated response:")
print(generated_text)
