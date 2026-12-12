from transformers import AutoTokenizer, AutoModelForCausalLM

# Specify the model repository from Hugging Face
model_name = "ds4sd/SmolDocling-256M-preview"

# Load the tokenizer and model from the Hugging Face Hub
tokenizer = AutoTokenizer.from_pretrained(model_name)
model = AutoModelForCausalLM.from_pretrained(model_name)

# Define a prompt to generate text from.
prompt = "Hello, my name is Destroyer. Tell me something smart."

# Tokenize the prompt
inputs = tokenizer(prompt, return_tensors="pt")

# Generate output tokens with the model (adjust max_new_tokens as needed)
outputs = model.generate(**inputs, max_new_tokens=50)

# Decode the generated tokens into a string
generated_text = tokenizer.decode(outputs[0], skip_special_tokens=True)
print("Generated text:")
print(generated_text)
