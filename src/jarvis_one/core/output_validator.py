"""
Structured Output Validator

IRONMAN+ Phase 4: Wraps LLM calls to strictly enforce Pydantic structured outputs,
featuring automatic self-correction loops for parsing failures.
"""

import json
from pydantic import BaseModel, ValidationError
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger

logger = get_logger()

class StructuredOutputValidator:
    """Validator that ensures LLM responses match a given Pydantic schema."""
    
    def __init__(self, llm_agent: LLMAgent):
        self.llm = llm_agent
        
    def generate_validated(self, prompt: str, schema: type[BaseModel], max_retries: int = 3, system_prompt: str = "") -> Optional[BaseModel]:
        """Generate LLM output and validate against a Pydantic schema."""
        
        schema_json = schema.model_json_schema()
        instructions = (
            f"{system_prompt}\n\n"
            f"CRITICAL INSTRUCTION: You MUST format your entire response as a valid JSON object matching this schema exactly:\n"
            f"{json.dumps(schema_json, indent=2)}\n\n"
            f"Do not include markdown tags like ```json or any conversational text. ONLY output the raw JSON string."
        )
        
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt}
        ]
        
        for attempt in range(max_retries):
            raw_response = self.llm.chat_silent(messages).strip()
            
            # Clean up potential markdown formatting
            if raw_response.startswith("```json"):
                raw_response = raw_response[7:]
            if raw_response.startswith("```"):
                raw_response = raw_response[3:]
            if raw_response.endswith("```"):
                raw_response = raw_response[:-3]
                
            raw_response = raw_response.strip()
            
            try:
                validated_model = schema.model_validate_json(raw_response)
                logger.info(f"StructuredValidation success for {schema.__name__} on attempt {attempt + 1}")
                return validated_model
            except ValidationError as e:
                logger.warning(f"Validation failed on attempt {attempt + 1}: {str(e)}")
                # Provide feedback to the LLM
                feedback = (
                    f"Your previous response failed JSON schema validation.\n"
                    f"Errors:\n{e.json()}\n"
                    f"Raw Response: {raw_response}\n\n"
                    f"Please FIX the syntax and output ONLY valid JSON matching the schema."
                )
                messages.append({"role": "assistant", "content": raw_response})
                messages.append({"role": "user", "content": feedback})
                
        logger.error(f"Failed to generate valid {schema.__name__} after {max_retries} attempts.")
        return None
