from transformers import AutoModelForCausalLM, AutoTokenizer
import torch
import os
import random
import math

# Load the model and tokenizer from local storage
MODEL_DIR = "./models/dialogpt"

print("Initializing ultra-fast chatbot...")

# Load model and tokenizer
tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)

# DialoGPT doesn't have a pad token by default, so set it to a different token than EOS
if tokenizer.pad_token is None:
    # Add a new pad token
    tokenizer.add_special_tokens({'pad_token': '[PAD]'})
    
model = AutoModelForCausalLM.from_pretrained(MODEL_DIR)
# Resize token embeddings to match the updated tokenizer
model.resize_token_embeddings(len(tokenizer))

# Set model to evaluation mode
model.eval()

# Initialize chat history (max 2 turns for varied responses)
chat_history_ids = None
history_turns = 0
MAX_HISTORY = 2

# Create logs directory if it doesn't exist
os.makedirs("logs", exist_ok=True)

# Help message
HELP_MESSAGE = """
Ultra-Fast Chatbot Commands:
----------------------------
exit, quit, bye - Exit the chatbot
reset - Clear conversation history
help - Show this help message
stats - Show chatbot capabilities

Math Operations:
---------------
+ Addition (e.g., 5+3=)
- Subtraction (e.g., 10-4=)
* Multiplication (e.g., 6*7=)
/ Division (e.g., 20/5=)
^ Exponentiation (e.g., 2^3=)

Word Problems:
-------------
I can solve simple word problems about:
- Rectangle area (e.g., "A rectangle has a length of 14 cm and width of 9 cm. Find its area.")
- Daily calculations (e.g., "A shop sells 45 pens daily. How many pens will they sell in 12 days?")
- Distance/time problems (e.g., "A train moves at 60 km/h. How far will it travel in 3.5 hours?")
"""

print("Bot is ready! Type 'exit' to quit, 'reset' to clear history, or 'help' for commands.\n")

# Simple math evaluation function
def evaluate_math(expression):
    try:
        # Clean the expression
        expression = expression.strip()
        
        # Remove potentially harmful content, allow only safe math operations
        safe_chars = set("0123456789+-*/().%^ ")
        if not all(c in safe_chars for c in expression):
            return None
            
        # Special handling for exponential notation
        if "**" in expression:
            parts = expression.split("**")
            if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
                base = int(parts[0].strip())
                exponent = int(parts[1].strip())
                result = base ** exponent
                return f"{base}^{exponent} = {result}"
        
        # Handle exponentiation properly
        if "^" in expression:
            expression = expression.replace("^", "**")
            
        # Replace any unsafe patterns but preserve exponentiation
        safe_expr = expression
        if "**" not in safe_expr:  # Only replace if it's not from ^ conversion
            safe_expr = safe_expr.replace("**", "^")  # Temporarily replace
        
        # Replace back after handling other potential issues
        safe_expr = safe_expr.replace("//", "/")
        safe_expr = safe_expr.replace("^", "**")  # Convert back
        
        # Limit length to prevent complex expressions
        if len(safe_expr) > 50:
            return None
            
        result = eval(safe_expr)
        
        # Format the result nicely (remove trailing zeros for floats)
        if isinstance(result, float):
            # If it's close to an integer
            if abs(result - round(result)) < 1e-10:
                result = int(round(result))
            # Otherwise format with proper decimal places
            else:
                # Limit to 4 decimal places for readability
                result_str = f"{result:.4f}"
                # Remove trailing zeros
                result_str = result_str.rstrip('0').rstrip('.') if '.' in result_str else result_str
                return f"{expression} = {result_str}"
                
        return f"{expression} = {result}"
    except Exception as e:
        print(f"Math evaluation error: {e}")
        return None

# Word problem patterns and solutions
WORD_PROBLEM_PATTERNS = [
    {
        "patterns": ["rectangle", "length", "width", "area"],
        "handler": lambda text: calculate_rectangle_area(text)
    },
    {
        "patterns": ["daily", "how many", "days", "sell"],
        "handler": lambda text: calculate_daily_total(text)
    },
    {
        "patterns": ["train", "moves", "km/h", "how far", "hours"],
        "handler": lambda text: calculate_distance_time(text)
    }
]

# Rectangle area calculator
def calculate_rectangle_area(text):
    import re
    # Try to extract length and width
    length_match = re.search(r'length\s+of\s+(\d+)', text.lower())
    width_match = re.search(r'width\s+of\s+(\d+)', text.lower())
    
    if length_match and width_match:
        length = int(length_match.group(1))
        width = int(width_match.group(1))
        area = length * width
        return f"The rectangle with length {length} cm and width {width} cm has an area of {area} square cm."
    return None

# Daily total calculator
def calculate_daily_total(text):
    import re
    # Extract items per day and number of days
    items_match = re.search(r'sells\s+(\d+)', text.lower())
    days_match = re.search(r'in\s+(\d+(?:\.\d+)?)\s+days', text.lower())
    
    if items_match and days_match:
        items_per_day = int(items_match.group(1))
        days = float(days_match.group(1))
        total = items_per_day * days
        return f"If {items_per_day} items are sold daily, then in {days} days, the total would be {int(total) if total.is_integer() else total} items."
    return None

# Distance from speed and time
def calculate_distance_time(text):
    import re
    # Extract speed and time
    speed_match = re.search(r'(\d+(?:\.\d+)?)\s*km\/h', text.lower())
    time_match = re.search(r'in\s+(\d+(?:\.\d+)?)\s+hours', text.lower())
    
    if speed_match and time_match:
        speed = float(speed_match.group(1))
        time = float(time_match.group(1))
        distance = speed * time
        return f"A train moving at {speed} km/h for {time} hours will travel {distance} km."
    return None

# Enhanced response function with word problem solving
def enhance_response(user_input, model_response):
    # Check for multiple expressions first
    multiple_results = process_multiple_expressions(user_input)
    if multiple_results:
        return multiple_results
        
    # Check for single expression
    single_result = process_single_expression(user_input)
    if single_result:
        return single_result
        
    # Try to solve word problems next
    for pattern in WORD_PROBLEM_PATTERNS:
        if all(p in user_input.lower() for p in pattern["patterns"]):
            word_problem_solution = pattern["handler"](user_input)
            if word_problem_solution:
                return word_problem_solution
    
    # Look for division with backslash
    if "\\" in user_input:
        # Replace backslash with forward slash for division
        fixed_input = user_input.replace("\\", "/")
        return enhance_response(fixed_input, model_response)
    
    # Look for "?" at the end of math expressions and remove it
    if any(op in user_input for op in ['+', '-', '*', '/', '=']) and user_input.strip().endswith("?"):
        fixed_input = user_input.rstrip("?").strip()
        
        # If there's no equals sign, add one
        if "=" not in fixed_input:
            fixed_input += " ="
            
        return enhance_response(fixed_input, model_response)
    
    # Check for math expressions - improved detection
    if (any(op in user_input for op in ['+', '-', '*', '/', '=', '^']) and 
        any(c.isdigit() for c in user_input)):
        # Try to interpret as math - clean input first
        clean_input = user_input.lower()
        
        # Remove common math question phrases
        for phrase in ["what is ", "calculate ", "compute ", "solve ", "what's ", "equal to ", "result of ", "find "]:
            clean_input = clean_input.replace(phrase, "")
        
        # Remove question marks and extra equals signs
        clean_input = clean_input.replace("?", "").strip()
        if clean_input.count("=") > 1:
            # Keep only the first part of the equation if multiple equals
            clean_input = clean_input.split("=")[0].strip()
        elif "=" in clean_input and not clean_input.endswith("="):
            # If equation is complete (e.g. "5+3=8"), extract the expression part
            clean_input = clean_input.split("=")[0].strip()
            
        # Check if we have a valid math expression after cleaning
        if any(c.isdigit() for c in clean_input) and any(op in clean_input for op in ['+', '-', '*', '/', '^']):
            math_result = evaluate_math(clean_input)
            if math_result:
                return math_result
    
    # Handle math corrections and questions about math
    lower_input = user_input.lower()
    if "wrong" in lower_input and any(term in lower_input for term in ["calculation", "math", "answer", "result", "incorrect"]):
        return "I apologize for the calculation error. Please try again or type the expression directly."
    
    # For exponential specific corrections
    if "**" in lower_input and "wrong" in lower_input:
        return "I apologize for the error in the exponentiation calculation. For expressions like a**b, I calculate a raised to the power of b."
    
    # For "stats" related queries - add summary stats
    if "stats" in user_input.lower() or "statistics" in user_input.lower():
        stats_info = [
            "I can handle basic math operations: addition (+), subtraction (-), multiplication (*), division (/), and exponents (^).",
            "You can ask me calculations like '25*4+10=' or '2^8='.",
            "I can also solve simple word problems about rectangles, daily calculations, and distance/time.",
            "I'll remember our conversation for 2 turns before resetting for optimal performance.",
            "I'm running with optimized parameters for faster responses."
        ]
        return "\n".join(stats_info)
    
    # Better friendship responses
    if any(phrase in lower_input for phrase in ["friend", "best friend", "friends list"]):
        friendship_responses = [
            "I'd be happy to be your friend! What would you like to chat about?",
            "Friends are important! I enjoy our conversation.",
            "I'm here for you as an AI assistant. What can I help you with today?",
            "I value our interactions! What's on your mind?"
        ]
        return random.choice(friendship_responses)
    
    # If response is too short, generic, or empty, try to improve it
    if (len(model_response.strip()) < 3 or 
        model_response.lower() in ["i'm good, how are you?", "i'm good", "good", "1", "2", "yes", "no", "my bad"]):
        
        # For questions
        if "?" in user_input:
            responses = [
                "That's an interesting question. I think it depends on the context.",
                "I'm not entirely sure, but we could explore that further.",
                "Great question! I'd need more information to give you a complete answer.",
                "I'm thinking about that... It's a complex topic."
            ]
            return random.choice(responses)
        
        # For greetings
        if any(word in user_input.lower() for word in ["hi", "hello", "hey", "greetings"]):
            greetings = [
                "Hello there! How can I help you today?",
                "Hi! What's on your mind?",
                "Hey! Nice to chat with you.",
                "Greetings! How's your day going?"
            ]
            return random.choice(greetings)
        
        # For apologies
        if "sorry" in user_input.lower():
            apology_responses = [
                "No need to apologize! How can I help you?",
                "It's completely fine. What would you like to talk about?",
                "No worries at all. I'm here to assist you.",
                "That's okay! What else is on your mind?"
            ]
            return random.choice(apology_responses)
            
        # For generic inputs
        generic_responses = [
            "Tell me more about that.",
            "That's interesting. What else would you like to discuss?",
            "I see. What are your thoughts on this?",
            "Could you elaborate on that?",
            "I'm here to chat about whatever interests you."
        ]
        return random.choice(generic_responses)
    
    # Check for potentially inappropriate or nonsensical responses
    lower_response = model_response.lower()
    inappropriate_phrases = ["not my friend", "not on my friends list", "discord", "my bad", "i have to", "shower", "mobile"]
    if any(phrase in lower_response for phrase in inappropriate_phrases):
        friendly_responses = [
            "I'm here to chat with you! What would you like to discuss?",
            "I'm your AI assistant, happy to help with any questions.",
            "I enjoy our conversation. What else would you like to talk about?",
            "I'm designed to be helpful and friendly. How can I assist you today?"
        ]
        return random.choice(friendly_responses)
    
    return model_response

# Update the patterns to detect math expressions
MATH_PREFIXES = [
    "give ans", "answer", "solve", "calculate", "compute", "find", 
    "what is", "what's", "tell me", "result of"
]

# Update the process_multiple_expressions function
def process_multiple_expressions(input_text):
    # Special handling for inputs that start with math prefixes
    lower_input = input_text.lower()
    
    # Check if input starts with common prefixes indicating math calculations
    for prefix in MATH_PREFIXES:
        if lower_input.startswith(prefix):
            # Strip the prefix and continue with processing
            input_text = input_text[len(prefix):].strip()
            break
    
    # Look for patterns like "expr1 = ?, expr2 = ?, expr3 = ?"
    has_math_ops = any(op in input_text for op in ['+', '-', '*', '/', '\\', '=', '^'])
    has_commas = ',' in input_text
    
    if (has_math_ops and has_commas) or (has_math_ops and lower_input.startswith("give")):
        # Split by commas
        expressions = input_text.split(',')
        results = []
        
        # Process each expression
        for expr in expressions:
            expr = expr.strip()
            
            # Skip if it's empty or doesn't contain math
            if not expr or not any(c.isdigit() for c in expr):
                continue
                
            # Fix division with backslash
            if '\\' in expr:
                expr = expr.replace('\\', '/')
                
            # Remove math prefixes
            for prefix in MATH_PREFIXES:
                if expr.lower().startswith(prefix):
                    expr = expr[len(prefix):].strip()
            
            # Remove question marks at the end
            expr = expr.rstrip('?').strip()
            
            # If there's an equals sign with nothing after it, remove it
            if expr.endswith('='):
                expr = expr[:-1].strip()
                
            # Skip if no math operators remain
            if not any(op in expr for op in ['+', '-', '*', '/', '^']):
                continue
                
            # Evaluate the expression
            try:
                result = evaluate_math(expr)
                if result:
                    results.append(result)
            except Exception as e:
                print(f"Error processing expression '{expr}': {e}")
                
        # Return all results if any were found
        if results:
            return "\n".join(results)
            
    return None

# Check if a string is a simple math expression
def is_math_expression(text):
    # Count math operators and digits
    math_ops = ['+', '-', '*', '/', '\\', '^']
    op_count = sum(text.count(op) for op in math_ops)
    digit_count = sum(1 for c in text if c.isdigit())
    
    # Check if we have at least one operator and at least two digits
    return op_count > 0 and digit_count >= 2

# Enhanced evaluate_math to handle natural language math inputs
def process_single_expression(input_text):
    # Clean input
    lower_input = input_text.lower()
    
    # Check if it's a potential math expression
    for prefix in MATH_PREFIXES:
        if lower_input.startswith(prefix):
            # Remove the prefix
            expr = input_text[len(prefix):].strip()
            
            # Continue only if it seems like math
            if is_math_expression(expr):
                # Remove question marks
                expr = expr.rstrip('?').strip()
                
                # Remove trailing equals sign
                if expr.endswith('='):
                    expr = expr[:-1].strip()
                
                # Fix division with backslash
                if '\\' in expr:
                    expr = expr.replace('\\', '/')
                
                # Try to evaluate
                result = evaluate_math(expr)
                if result:
                    return result
    
    # Check for direct math expressions without prefixes
    if is_math_expression(input_text) and not any(p in lower_input for p in ["rectangle", "train", "daily"]):
        # Remove question marks
        expr = input_text.rstrip('?').strip()
        
        # Remove trailing equals sign
        if expr.endswith('='):
            expr = expr[:-1].strip()
        
        # Fix division with backslash
        if '\\' in expr:
            expr = expr.replace('\\', '/')
        
        # Try to evaluate
        result = evaluate_math(expr)
        if result:
            return result
            
    return None

# Chat loop
while True:
    try:
        # Get user input
        user_input = input("You: ")
        
        # Handle special commands
        if user_input.lower() in ["exit", "quit", "bye"]:
            print("Goodbye!")
            break
        
        if user_input.lower() == "reset":
            chat_history_ids = None
            history_turns = 0
            print("Conversation history cleared.")
            continue
            
        if user_input.lower() == "help":
            print(HELP_MESSAGE)
            continue
            
        if user_input.lower() == "stats":
            stats_info = [
                "I can handle basic math operations: addition (+), subtraction (-), multiplication (*), division (/), and exponents (^).",
                "You can ask me calculations like '25*4+10=' or '2^8='.",
                "I can also solve simple word problems about rectangles, daily calculations, and distance/time.",
                "I'll remember our conversation for 2 turns before resetting for optimal performance.",
                "I'm running with optimized parameters for faster responses."
            ]
            print("\n".join(stats_info))
            continue
        
        # Skip empty messages
        if not user_input.strip():
            print("Please enter a message.")
            continue
        
        # Check for multiple math expressions first
        multiple_results = process_multiple_expressions(user_input)
        if multiple_results:
            print(f"Bot: {multiple_results}")
            
            # Log the calculations
            try:
                with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                    f.write(f"You: {user_input}\nBot: {multiple_results}\n\n")
            except Exception as e:
                print(f"Warning: Could not log conversation: {e}")
                
            continue
            
        # Check for single math expression
        single_result = process_single_expression(user_input)
        if single_result:
            print(f"Bot: {single_result}")
            
            # Log the calculation
            try:
                with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                    f.write(f"You: {user_input}\nBot: {single_result}\n\n")
            except Exception as e:
                print(f"Warning: Could not log conversation: {e}")
                
            continue
            
        # Check for word problems next
        word_problem_solution = None
        for pattern in WORD_PROBLEM_PATTERNS:
            if all(p in user_input.lower() for p in pattern["patterns"]):
                word_problem_solution = pattern["handler"](user_input)
                if word_problem_solution:
                    print(f"Bot: {word_problem_solution}")
                    
                    # Log the word problem solution
                    try:
                        with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                            f.write(f"You: {user_input}\nBot: {word_problem_solution}\n\n")
                    except Exception as e:
                        print(f"Warning: Could not log conversation: {e}")
                        
                    break  # Solution found, break the loop
                    
        # Skip to next input if word problem was solved
        if word_problem_solution:
            continue
            
        # Fix division with backslash
        if "\\" in user_input:
            user_input = user_input.replace("\\", "/")
            
        # Fix math expressions with question marks
        if any(op in user_input for op in ['+', '-', '*', '/', '=']) and user_input.strip().endswith("?"):
            user_input = user_input.rstrip("?").strip()
            if "=" not in user_input:
                user_input += " ="
            
        # Handle direct exponentiation calculations
        if "**" in user_input or "^" in user_input:
            # For the ** operator
            if "**" in user_input:
                parts = user_input.split("**")
                if len(parts) == 2:
                    try:
                        base = int(parts[0].strip())
                        exponent = int(parts[1].strip().split("=")[0].strip())
                        result = base ** exponent
                        print(f"Bot: {base}^{exponent} = {result}")
                        
                        # Log the correct calculation
                        try:
                            with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                                f.write(f"You: {user_input}\nBot: {base}^{exponent} = {result}\n\n")
                        except Exception as e:
                            print(f"Warning: Could not log conversation: {e}")
                            
                        continue
                    except (ValueError, TypeError):
                        # Not a simple exponential expression, continue with normal processing
                        pass
                        
            # For the ^ operator 
            if "^" in user_input:
                parts = user_input.split("^")
                if len(parts) == 2:
                    try:
                        base = int(parts[0].strip())
                        exponent = int(parts[1].strip().split("=")[0].strip())
                        result = base ** exponent
                        print(f"Bot: {base}^{exponent} = {result}")
                        
                        # Log the correct calculation
                        try:
                            with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                                f.write(f"You: {user_input}\nBot: {base}^{exponent} = {result}\n\n")
                        except Exception as e:
                            print(f"Warning: Could not log conversation: {e}")
                            
                        continue
                    except (ValueError, TypeError):
                        # Not a simple exponential expression, continue with normal processing
                        pass
            
            # If the specific cases didn't work, try the generic math handler
            math_result = evaluate_math(user_input.replace("=", "").strip())
            if math_result:
                print(f"Bot: {math_result}")
                
                # Log the calculation
                try:
                    with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                        f.write(f"You: {user_input}\nBot: {math_result}\n\n")
                except Exception as e:
                    print(f"Warning: Could not log conversation: {e}")
                    
                continue
        
        # Encode user input with explicit attention mask
        input_text = user_input + tokenizer.eos_token
        encoded_input = tokenizer(input_text, return_tensors='pt', padding=True)
        new_user_input_ids = encoded_input['input_ids']
        new_attention_mask = encoded_input['attention_mask']

        # Manage history length to avoid repetition
        history_turns += 1
        if history_turns > MAX_HISTORY:
            chat_history_ids = None
            history_turns = 1

        # Append conversation history
        if chat_history_ids is not None:
            # Create attention mask for history
            history_mask = torch.ones_like(chat_history_ids)
            
            # Combine current input with history
            bot_input_ids = torch.cat([chat_history_ids, new_user_input_ids], dim=-1)
            attention_mask = torch.cat([history_mask, new_attention_mask], dim=-1)
        else:
            bot_input_ids = new_user_input_ids
            attention_mask = new_attention_mask

        # Generate response with better parameters for varied outputs
        with torch.no_grad():
            chat_history_ids = model.generate(
                input_ids=bot_input_ids, 
                attention_mask=attention_mask,
                max_length=bot_input_ids.shape[-1] + 50,
                pad_token_id=tokenizer.pad_token_id,
                do_sample=True,           # Enable sampling
                top_p=0.92,               # Nucleus sampling
                top_k=50,                 # Top-k sampling
                temperature=0.85,         # Temperature for more varied responses
                no_repeat_ngram_size=3    # Prevent repeating the same phrases
            )
        
        # Decode response
        model_response = tokenizer.decode(chat_history_ids[:, bot_input_ids.shape[-1]:][0], skip_special_tokens=True)
        
        # Enhance response quality
        final_response = enhance_response(user_input, model_response)
        print(f"Bot: {final_response}")

        # Log the conversation (with UTF-8 encoding to handle emojis)
        try:
            with open("logs/chat_history.txt", "a", encoding="utf-8") as f:
                f.write(f"You: {user_input}\nBot: {final_response}\n\n")
        except Exception as e:
            print(f"Warning: Could not log conversation: {e}")
    
    except KeyboardInterrupt:
        print("\nExiting chatbot...")
        break
    except Exception as e:
        print(f"An error occurred: {e}")
        print("Let's continue...")
        continue 