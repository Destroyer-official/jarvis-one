"""
Vision Agent Module for JARVIS.

This module provides computer vision capabilities including:
- Image analysis and description
- Screen capture and analysis
- OCR text extraction
- Error message detection from screenshots
- Content-based filename generation

Requirements: 3.1-3.5
"""

from llama_cpp import Llama
from llama_cpp.llama_chat_format import Llava15ChatHandler
from PIL import Image
from io import BytesIO
import base64
from jarvis_one.core import config
import os
import traceback
import re
import time
import logging
from typing import Optional, List, Dict, Tuple

# Configure logging
logger = logging.getLogger(__name__)


class VisionAgent:
    """
    Vision Agent for image analysis and computer vision tasks.
    
    This agent uses the Qwen2-VL model for visual understanding tasks including
    image description, OCR, error detection, and screen analysis.
    
    Attributes:
        model: The loaded Llama vision model instance (None until first use)
    """
    
    def __init__(self):
        """Initialize the Vision Agent with no model loaded."""
        self.model = None
        logger.info("VisionAgent initialized")

    def _hyper_speed_resize(self, image_path: str) -> Optional[str]:
        """
        Resize image to 448px and convert to Base64 for fast processing.
        
        This method optimizes images for vision model processing by:
        1. Resizing to maximum 448px (maintains aspect ratio)
        2. Converting to RGB color space
        3. Encoding as JPEG with 85% quality
        4. Converting to base64 data URL
        
        Args:
            image_path: Path to the image file to process
            
        Returns:
            Base64-encoded data URL string, or None if processing fails
            
        Requirements: 3.1, 3.2
        """
        try:
            logger.debug(f"Processing image: {image_path}")
            
            with Image.open(image_path) as img:
                original_size = img.size
                
                # 1. Resize if needed
                max_size = 448
                if img.width > max_size or img.height > max_size:
                    img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
                    logger.debug(f"Resized from {original_size} to {img.size}")
                    print(f"   (⚡ Resize to {img.size}...)")

                # 2. Convert to RGB
                if img.mode != "RGB":
                    logger.debug(f"Converting from {img.mode} to RGB")
                    img = img.convert("RGB")

                # 3. Encode to JPEG
                buffer = BytesIO()
                img.save(buffer, format="JPEG", quality=85)

                # 4. Safe extraction and base64 encoding
                image_bytes = buffer.getvalue()
                b64 = base64.b64encode(image_bytes).decode("ascii")
                buffer.close()

                logger.debug(f"Image processed successfully, size: {len(b64)} bytes")
                return f"data:image/jpeg;base64,{b64}"
                
        except FileNotFoundError:
            logger.error(f"Image file not found: {image_path}")
            print(f"❌ Image file not found: {image_path}")
            return None
        except Exception as e:
            logger.error(f"Image processing failed: {e}", exc_info=True)
            print(f"❌ Image processing failed: {e}")
            return None

    def _ensure_model(self) -> bool:
        """
        Ensure the vision model is loaded and ready.
        
        Lazy-loads the Qwen2-VL model on first use. Subsequent calls return
        immediately if the model is already loaded.
        
        Returns:
            True if model is loaded successfully, False otherwise
            
        Requirements: 3.1
        """
        if self.model:
            logger.debug("Model already loaded")
            return True

        logger.info("Loading Vision Core (Qwen2-VL)...")
        print("\n👁️ Waking up Vision Core (Qwen2-VL)...")
        
        try:
            conf = config.AGENTS["vision"]
            
            # Validate projector file exists
            if not os.path.exists(conf["projector"]):
                error_msg = f"Missing projector file: {conf['projector']}"
                logger.error(error_msg)
                print(f"❌ Error: {error_msg}")
                return False

            # Load chat handler and model
            logger.debug(f"Loading projector from: {conf['projector']}")
            chat_handler = Llava15ChatHandler(clip_model_path=conf["projector"])
            
            logger.debug(f"Loading model from: {conf['path']}")
            self.model = Llama(
                model_path=conf["path"],
                chat_handler=chat_handler,
                n_gpu_layers=-1,
                n_ctx=2048,
                n_threads=4,
                verbose=False
            )
            
            logger.info("Vision model loaded successfully")
            return True
            
        except FileNotFoundError as e:
            logger.error(f"Model file not found: {e}", exc_info=True)
            print(f"❌ Vision model file not found: {e}")
            return False
        except Exception as e:
            logger.error(f"Vision model loading failed: {e}", exc_info=True)
            print(f"❌ Vision Crash: {e}")
            return False

    def analyze(self, text: str, image_path: str) -> str:
        """
        Analyze an image with a text prompt.
        
        This is the core vision analysis method that processes an image
        with a natural language prompt and returns the model's response.
        
        Args:
            text: Natural language prompt describing what to analyze
            image_path: Path to the image file to analyze
            
        Returns:
            Analysis result as string, or error message if analysis fails
            
        Requirements: 3.1
        """
        logger.debug(f"Analyzing image: {image_path} with prompt: {text[:50]}...")
        
        # Validate image exists
        if not os.path.exists(image_path):
            error_msg = "Image file not found."
            logger.error(f"{error_msg}: {image_path}")
            return f"❌ Error: {error_msg}"

        # Ensure model is loaded
        if not self._ensure_model():
            error_msg = "Vision model failed to load."
            logger.error(error_msg)
            return f"❌ {error_msg}"

        print(f"[VISION]: Scanning {os.path.basename(image_path)}...", end="", flush=True)

        # Process image
        image_data = self._hyper_speed_resize(image_path)
        if not image_data:
            error_msg = "Could not process image."
            logger.error(error_msg)
            return f"❌ {error_msg}"

        # Prepare messages for vision model
        messages = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": image_data}}
            ]}
        ]

        try:
            print(" Analyzing...", end="", flush=True)
            logger.debug("Sending request to vision model...")
            
            response = self.model.create_chat_completion(messages=messages, max_tokens=150)
            content = response["choices"][0]["message"]["content"]
            
            logger.info(f"Analysis completed successfully, response length: {len(content)}")
            print(" Done.")
            return content
            
        except KeyError as e:
            error_msg = f"Invalid response format: {e}"
            logger.error(error_msg, exc_info=True)
            return f"❌ Analysis Failed: {error_msg}"
        except Exception as e:
            logger.error(f"Analysis failed: {e}", exc_info=True)
            return f"❌ Analysis Failed: {e}"
    
    def analyze_screen(self, screenshot_path: str, focus: str = "general") -> str:
        """
        Analyze a screenshot with specific focus areas.
        
        Args:
            screenshot_path: Path to the screenshot file
            focus: Analysis focus ("general", "error", "ui", "content")
            
        Returns:
            Analysis result as string
        """
        if not os.path.exists(screenshot_path):
            return "❌ Error: Screenshot file not found."
        
        # Create focused prompts based on analysis type
        prompts = {
            "general": "Describe what you see on this screen. Include any visible applications, windows, text, and UI elements.",
            "error": "Look for any error messages, warnings, or alerts on this screen. If you find any, describe them in detail including the error text and context.",
            "ui": "Analyze the user interface elements on this screen. Describe the layout, buttons, menus, and interactive components.",
            "content": "Focus on the main content visible on this screen. Describe text, images, and information being displayed."
        }
        
        prompt = prompts.get(focus, prompts["general"])
        
        print(f"👁️ Analyzing screen with focus: {focus}")
        return self.analyze(prompt, screenshot_path)
    
    def extract_text_ocr(self, image_path: str) -> str:
        """
        Extract text from an image using OCR capabilities.
        Uses the vision model to identify and extract visible text.
        
        Args:
            image_path: Path to the image file
            
        Returns:
            Extracted text as string
        """
        if not os.path.exists(image_path):
            return "❌ Error: Image file not found."
        
        print(f"📝 Extracting text from image using OCR...")
        
        # Use vision model for OCR
        prompt = "Extract all visible text from this image. List each piece of text you can read, maintaining the order and structure as much as possible. Focus on accuracy."
        
        result = self.analyze(prompt, image_path)
        
        return result
    
    def extract_error_message(self, screenshot_path: str) -> Optional[Dict[str, str]]:
        """
        Extract and interpret error messages from a screenshot.
        
        Args:
            screenshot_path: Path to the screenshot file
            
        Returns:
            Dictionary with 'error_text', 'error_type', and 'context', or None if no error found
        """
        if not os.path.exists(screenshot_path):
            print("❌ Error: Screenshot file not found.")
            return None
        
        print(f"🔍 Searching for error messages in screenshot...")
        
        # First, look for error messages
        error_prompt = """Look carefully at this screen for any error messages, warnings, or alerts. 
If you find any:
1. Extract the exact error text
2. Identify the error type (e.g., syntax error, runtime error, system error, warning)
3. Describe the context (what application or window shows the error)

Format your response as:
ERROR_TEXT: [exact error message]
ERROR_TYPE: [type of error]
CONTEXT: [where the error appears]

If no error is visible, respond with: NO_ERROR_FOUND"""
        
        result = self.analyze(error_prompt, screenshot_path)
        
        # Parse the result
        if "NO_ERROR_FOUND" in result:
            print("✅ No error messages detected")
            return None
        
        # Extract structured information
        error_info = {
            "error_text": "",
            "error_type": "",
            "context": ""
        }
        
        # Parse the response
        lines = result.split('\n')
        for line in lines:
            if line.startswith("ERROR_TEXT:"):
                error_info["error_text"] = line.replace("ERROR_TEXT:", "").strip()
            elif line.startswith("ERROR_TYPE:"):
                error_info["error_type"] = line.replace("ERROR_TYPE:", "").strip()
            elif line.startswith("CONTEXT:"):
                error_info["context"] = line.replace("CONTEXT:", "").strip()
        
        # If structured parsing failed, use the whole result as error text
        if not error_info["error_text"]:
            error_info["error_text"] = result
            error_info["error_type"] = "Unknown"
            error_info["context"] = "Screen capture"
        
        print(f"✅ Error detected: {error_info['error_type']}")
        return error_info
    
    def describe_image_content(self, image_path: str, detail_level: str = "medium") -> str:
        """
        Generate a detailed description of an image for content-based naming.
        
        Args:
            image_path: Path to the image file
            detail_level: Level of detail ("brief", "medium", "detailed")
            
        Returns:
            Description of the image content
        """
        if not os.path.exists(image_path):
            return "❌ Error: Image file not found."
        
        prompts = {
            "brief": "Describe this image in 3-5 words. Focus on the main subject or content.",
            "medium": "Describe this image in one sentence. Include the main subject, setting, and any notable features.",
            "detailed": "Provide a detailed description of this image. Include subjects, objects, colors, setting, composition, and any text visible."
        }
        
        prompt = prompts.get(detail_level, prompts["medium"])
        
        print(f"🖼️ Analyzing image content (detail: {detail_level})...")
        return self.analyze(prompt, image_path)
    
    def generate_filename_from_content(self, image_path: str, max_length: int = 50) -> str:
        """
        Generate a descriptive filename based on image content analysis.
        
        Args:
            image_path: Path to the image file
            max_length: Maximum length for the generated filename (excluding extension)
            
        Returns:
            Suggested filename (without extension)
        """
        if not os.path.exists(image_path):
            return "unknown_image"
        
        print(f"📝 Generating content-based filename...")
        
        # Get brief description
        description = self.describe_image_content(image_path, detail_level="brief")
        
        # Clean up the description for use as filename
        # Remove special characters and convert to lowercase
        filename = re.sub(r'[^\w\s-]', '', description.lower())
        # Replace spaces with underscores
        filename = re.sub(r'[\s]+', '_', filename)
        # Remove leading/trailing underscores
        filename = filename.strip('_')
        # Truncate to max length
        filename = filename[:max_length]
        
        # If filename is empty or too short, use a default
        if len(filename) < 3:
            filename = "image_content"
        
        print(f"✅ Generated filename: {filename}")
        return filename
    
    def capture_screen(self) -> str:
        """
        Capture the entire screen and save to a temporary file.
        
        Captures all monitors and saves the screenshot as a PNG file
        in the system's temporary directory.
        
        Returns:
            Path to the saved screenshot file
            
        Raises:
            Exception: If screenshot capture fails
            
        Requirements: 3.5
        """
        import tempfile
        from PIL import ImageGrab
        
        try:
            logger.debug("Capturing screenshot...")
            
            # Capture screenshot of all monitors
            screenshot = ImageGrab.grab()
            
            # Generate unique filename
            temp_path = os.path.join(
                tempfile.gettempdir(),
                f"screenshot_{int(time.time())}.png"
            )
            
            # Save screenshot
            screenshot.save(temp_path)
            logger.info(f"Screenshot saved to: {temp_path}")
            
            return temp_path
            
        except Exception as e:
            logger.error(f"Screenshot capture failed: {e}", exc_info=True)
            raise
    
    def describe_image(self, image_path: str) -> str:
        """Describe an image (alias for analyze method)."""
        result = self.analyze("Describe this image in detail.", image_path)
        return result if isinstance(result, str) else str(result)
