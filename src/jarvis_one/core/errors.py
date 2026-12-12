"""
Error Hierarchy for JARVIS System
Provides comprehensive error handling with graceful degradation and user-friendly messages.
"""

from typing import Optional, Dict, Any
from datetime import datetime
import traceback
import logging


class JarvisError(Exception):
    """
    Base exception class for all JARVIS errors.
    
    Provides:
    - User-friendly error messages
    - Technical details for logging
    - Error categorization
    - Timestamp tracking
    """
    
    def __init__(self, message: str, details: Optional[str] = None, 
                 user_message: Optional[str] = None, context: Optional[Dict[str, Any]] = None):
        """
        Initialize JARVIS error.
        
        Args:
            message: Technical error message for logging
            details: Additional technical details
            user_message: User-friendly error message (defaults to message if not provided)
            context: Additional context information (dict)
        """
        super().__init__(message)
        self.message = message
        self.details = details or ""
        self.user_message = user_message or self._generate_user_message()
        self.context = context or {}
        self.timestamp = datetime.now().isoformat()
        self.error_type = self.__class__.__name__
    
    def _generate_user_message(self) -> str:
        """Generate a user-friendly error message."""
        return f"An error occurred: {self.message}"
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert error to dictionary for logging."""
        return {
            "error_type": self.error_type,
            "message": self.message,
            "details": self.details,
            "user_message": self.user_message,
            "context": self.context,
            "timestamp": self.timestamp
        }
    
    def __str__(self) -> str:
        """String representation for logging."""
        return f"[{self.error_type}] {self.message}"


# ============================================================================
# Agent Errors
# ============================================================================

class AgentError(JarvisError):
    """Base class for agent-related errors."""
    
    def _generate_user_message(self) -> str:
        return "I encountered an issue with one of my components. Let me try a different approach."


class ModelLoadError(AgentError):
    """Error loading an AI model."""
    
    def __init__(self, agent_name: str, model_path: str, original_error: Optional[Exception] = None):
        self.agent_name = agent_name
        self.model_path = model_path
        self.original_error = original_error
        
        message = f"Failed to load {agent_name} model from {model_path}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = f"I'm having trouble loading the {agent_name} component. Some features may be limited."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"agent": agent_name, "path": model_path}
        )


class InferenceError(AgentError):
    """Error during model inference/generation."""
    
    def __init__(self, agent_name: str, query: str, original_error: Optional[Exception] = None):
        self.agent_name = agent_name
        self.query = query
        self.original_error = original_error
        
        message = f"Inference failed for {agent_name} agent"
        details = str(original_error) if original_error else "Unknown error"
        user_message = f"I had trouble processing your request. Could you try rephrasing it?"
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"agent": agent_name, "query_length": len(query)}
        )


class AgentNotAvailableError(AgentError):
    """Requested agent is not available."""
    
    def __init__(self, agent_name: str, reason: str = "Agent not loaded"):
        self.agent_name = agent_name
        self.reason = reason
        
        message = f"Agent '{agent_name}' is not available: {reason}"
        user_message = f"The {agent_name} feature isn't available right now. I'll use an alternative approach."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"agent": agent_name, "reason": reason}
        )


class ModelSwapError(AgentError):
    """Error swapping between models."""
    
    def __init__(self, from_agent: str, to_agent: str, original_error: Optional[Exception] = None):
        self.from_agent = from_agent
        self.to_agent = to_agent
        self.original_error = original_error
        
        message = f"Failed to swap from {from_agent} to {to_agent}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I'm having trouble switching between components. One moment..."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"from": from_agent, "to": to_agent}
        )


# ============================================================================
# Memory Errors
# ============================================================================

class MemoryError(JarvisError):
    """Base class for memory-related errors."""
    
    def _generate_user_message(self) -> str:
        return "I'm having trouble accessing my memory. I'll continue without past context."


class StorageError(MemoryError):
    """Error storing data in memory."""
    
    def __init__(self, operation: str, data_type: str, original_error: Optional[Exception] = None):
        self.operation = operation
        self.data_type = data_type
        self.original_error = original_error
        
        message = f"Failed to {operation} {data_type} in memory"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't save that to memory, but I'll remember it for this conversation."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"operation": operation, "data_type": data_type}
        )


class RetrievalError(MemoryError):
    """Error retrieving data from memory."""
    
    def __init__(self, query: str, collection: str, original_error: Optional[Exception] = None):
        self.query = query
        self.collection = collection
        self.original_error = original_error
        
        message = f"Failed to retrieve memories for query: {query[:50]}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't recall relevant past conversations, but I'll help based on what you've told me now."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"query": query[:100], "collection": collection}
        )


class EmbeddingError(MemoryError):
    """Error generating embeddings."""
    
    def __init__(self, text: str, original_error: Optional[Exception] = None):
        self.text = text
        self.original_error = original_error
        
        message = f"Failed to generate embedding for text (length: {len(text)})"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I'm having trouble processing that text. Could you try rephrasing?"
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"text_length": len(text)}
        )


class KnowledgeGraphError(MemoryError):
    """Error with knowledge graph operations."""
    
    def __init__(self, operation: str, entity: Optional[str] = None, 
                 original_error: Optional[Exception] = None):
        self.operation = operation
        self.entity = entity
        self.original_error = original_error
        
        message = f"Knowledge graph {operation} failed"
        if entity:
            message += f" for entity: {entity}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't update my knowledge base, but I'll continue helping you."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"operation": operation, "entity": entity}
        )


# ============================================================================
# Automation Errors
# ============================================================================

class AutomationError(JarvisError):
    """Base class for automation-related errors."""
    
    def _generate_user_message(self) -> str:
        return "I couldn't complete that automation task. Please check if I have the necessary permissions."


class ScreenCaptureError(AutomationError):
    """Error capturing screen."""
    
    def __init__(self, capture_type: str, details: str, original_error: Optional[Exception] = None):
        self.capture_type = capture_type
        self.original_error = original_error
        
        message = f"Screen capture failed: {capture_type}"
        error_details = str(original_error) if original_error else details
        user_message = "I couldn't capture the screen. Please make sure I have screen recording permissions."
        
        super().__init__(
            message=message,
            details=error_details,
            user_message=user_message,
            context={"capture_type": capture_type}
        )


class ControlError(AutomationError):
    """Error controlling desktop (mouse/keyboard)."""
    
    def __init__(self, action: str, details: str, original_error: Optional[Exception] = None):
        self.action = action
        self.original_error = original_error
        
        message = f"Desktop control failed: {action}"
        error_details = str(original_error) if original_error else details
        user_message = f"I couldn't {action}. Please check if I have accessibility permissions."
        
        super().__init__(
            message=message,
            details=error_details,
            user_message=user_message,
            context={"action": action}
        )


class SystemCommandError(AutomationError):
    """Error executing system command."""
    
    def __init__(self, command: str, return_code: Optional[int] = None, 
                 stderr: Optional[str] = None, original_error: Optional[Exception] = None):
        self.command = command
        self.return_code = return_code
        self.stderr = stderr
        self.original_error = original_error
        
        message = f"System command failed: {command[:50]}"
        if return_code is not None:
            message += f" (exit code: {return_code})"
        
        details = stderr or str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't execute that system command. It may require administrator privileges."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"command": command[:100], "return_code": return_code}
        )


class FileOperationError(AutomationError):
    """Error with file operations."""
    
    def __init__(self, operation: str, file_path: str, original_error: Optional[Exception] = None):
        self.operation = operation
        self.file_path = file_path
        self.original_error = original_error
        
        message = f"File operation '{operation}' failed for: {file_path}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = f"I couldn't {operation} the file. Please check the file path and permissions."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"operation": operation, "file_path": file_path}
        )


# ============================================================================
# Network Errors
# ============================================================================

class NetworkError(JarvisError):
    """Base class for network-related errors."""
    
    def _generate_user_message(self) -> str:
        return "I'm having trouble connecting to the internet. Please check your network connection."


class SearchError(NetworkError):
    """Error performing web search."""
    
    def __init__(self, query: str, search_engine: str = "DuckDuckGo", 
                 original_error: Optional[Exception] = None):
        self.query = query
        self.search_engine = search_engine
        self.original_error = original_error
        
        message = f"Web search failed for query: {query[:50]}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't search the web right now. Please check your internet connection."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"query": query[:100], "search_engine": search_engine}
        )


class ContentExtractionError(NetworkError):
    """Error extracting content from web page."""
    
    def __init__(self, url: str, reason: str, original_error: Optional[Exception] = None):
        self.url = url
        self.reason = reason
        self.original_error = original_error
        
        message = f"Failed to extract content from: {url}"
        details = f"{reason}. {str(original_error)}" if original_error else reason
        user_message = "I couldn't read that webpage. It may be blocked or unavailable."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"url": url, "reason": reason}
        )


# ============================================================================
# Document Processing Errors
# ============================================================================

class DocumentError(JarvisError):
    """Base class for document processing errors."""
    
    def _generate_user_message(self) -> str:
        return "I had trouble reading that document. Please check the file format and try again."


class DocumentReadError(DocumentError):
    """Error reading document file."""
    
    def __init__(self, file_path: str, file_type: str, original_error: Optional[Exception] = None):
        self.file_path = file_path
        self.file_type = file_type
        self.original_error = original_error
        
        message = f"Failed to read {file_type} document: {file_path}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = f"I couldn't read that {file_type} file. Please make sure it's not corrupted."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"file_path": file_path, "file_type": file_type}
        )


class DocumentParseError(DocumentError):
    """Error parsing document content."""
    
    def __init__(self, file_path: str, reason: str, original_error: Optional[Exception] = None):
        self.file_path = file_path
        self.reason = reason
        self.original_error = original_error
        
        message = f"Failed to parse document: {file_path}"
        details = f"{reason}. {str(original_error)}" if original_error else reason
        user_message = "I couldn't understand the document format. It may be corrupted or encrypted."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"file_path": file_path, "reason": reason}
        )


# ============================================================================
# Code Execution Errors
# ============================================================================

class CodeExecutionError(JarvisError):
    """Base class for code execution errors."""
    
    def _generate_user_message(self) -> str:
        return "The code encountered an error during execution."


class SandboxError(CodeExecutionError):
    """Error with code execution sandbox."""
    
    def __init__(self, reason: str, original_error: Optional[Exception] = None):
        self.reason = reason
        self.original_error = original_error
        
        message = f"Sandbox execution failed: {reason}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't run the code safely. The execution environment may not be available."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"reason": reason}
        )


class CodeTimeoutError(CodeExecutionError):
    """Code execution exceeded timeout."""
    
    def __init__(self, timeout: int, code_snippet: str):
        self.timeout = timeout
        self.code_snippet = code_snippet
        
        message = f"Code execution timed out after {timeout} seconds"
        user_message = f"The code took too long to run (>{timeout}s). It may have an infinite loop."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"timeout": timeout, "code_length": len(code_snippet)}
        )


class CodeSyntaxError(CodeExecutionError):
    """Syntax error in generated code."""
    
    def __init__(self, error_message: str, line_number: Optional[int] = None):
        self.error_message = error_message
        self.line_number = line_number
        
        message = f"Code syntax error: {error_message}"
        if line_number:
            message += f" (line {line_number})"
        user_message = "The generated code has a syntax error. Let me fix it..."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"error": error_message, "line": line_number}
        )


# ============================================================================
# Voice/Audio Errors
# ============================================================================

class VoiceError(JarvisError):
    """Base class for voice-related errors."""
    
    def _generate_user_message(self) -> str:
        return "I'm having trouble with voice processing."


class STTError(VoiceError):
    """Speech-to-text error."""
    
    def __init__(self, reason: str, original_error: Optional[Exception] = None):
        self.reason = reason
        self.original_error = original_error
        
        message = f"Speech recognition failed: {reason}"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I couldn't understand what you said. Could you try again?"
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"reason": reason}
        )


class TTSError(VoiceError):
    """Text-to-speech error."""
    
    def __init__(self, text: str, original_error: Optional[Exception] = None):
        self.text = text
        self.original_error = original_error
        
        message = f"Speech synthesis failed for text (length: {len(text)})"
        details = str(original_error) if original_error else "Unknown error"
        user_message = "I can't speak right now, but I'll show you the text response."
        
        super().__init__(
            message=message,
            details=details,
            user_message=user_message,
            context={"text_length": len(text)}
        )


class AudioDeviceError(VoiceError):
    """Audio device not available."""
    
    def __init__(self, device_type: str, reason: str):
        self.device_type = device_type
        self.reason = reason
        
        message = f"Audio {device_type} not available: {reason}"
        user_message = f"I can't access the {device_type}. Please check your audio settings."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"device_type": device_type, "reason": reason}
        )


# ============================================================================
# Configuration Errors
# ============================================================================

class ConfigurationError(JarvisError):
    """Configuration-related error."""
    
    def __init__(self, config_key: str, reason: str):
        self.config_key = config_key
        self.reason = reason
        
        message = f"Configuration error for '{config_key}': {reason}"
        user_message = "There's a configuration issue. Please check the config.py file."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"config_key": config_key, "reason": reason}
        )


# ============================================================================
# Resource Errors
# ============================================================================

class ResourceError(JarvisError):
    """Resource-related error (memory, disk, etc.)."""
    
    def _generate_user_message(self) -> str:
        return "System resources are running low. Some features may be limited."


class VRAMError(ResourceError):
    """VRAM limit exceeded."""
    
    def __init__(self, current_usage: float, limit: float):
        self.current_usage = current_usage
        self.limit = limit
        
        message = f"VRAM usage ({current_usage:.2f}GB) exceeds limit ({limit:.2f}GB)"
        user_message = "I'm running low on graphics memory. I'll use a lighter model."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"current_usage": current_usage, "limit": limit}
        )


class DiskSpaceError(ResourceError):
    """Insufficient disk space."""
    
    def __init__(self, required_mb: int, available_mb: int):
        self.required_mb = required_mb
        self.available_mb = available_mb
        
        message = f"Insufficient disk space: need {required_mb}MB, have {available_mb}MB"
        user_message = "I'm running low on disk space. Please free up some storage."
        
        super().__init__(
            message=message,
            user_message=user_message,
            context={"required_mb": required_mb, "available_mb": available_mb}
        )


# ============================================================================
# Logging Setup and Functions
# ============================================================================

def setup_error_logging(log_file: str = "./logs/jarvis.log", 
                       log_level: str = "INFO",
                       max_size_mb: int = 10,
                       backup_count: int = 3) -> logging.Logger:
    """
    Set up error logging with file rotation.
    
    Args:
        log_file: Path to log file
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        max_size_mb: Maximum log file size before rotation
        backup_count: Number of backup files to keep
        
    Returns:
        Configured logger instance
    """
    import os
    from logging.handlers import RotatingFileHandler
    
    # Create logs directory if it doesn't exist
    log_dir = os.path.dirname(log_file)
    if log_dir and not os.path.exists(log_dir):
        os.makedirs(log_dir)
    
    # Create logger
    logger = logging.getLogger("jarvis")
    logger.setLevel(getattr(logging, log_level.upper()))
    
    # Remove existing handlers to avoid duplicates
    logger.handlers.clear()
    
    # File handler with rotation
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_size_mb * 1024 * 1024,
        backupCount=backup_count,
        encoding='utf-8'
    )
    file_handler.setLevel(logging.DEBUG)
    
    # Console handler using explicit utf-8 stdout
    import sys
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.WARNING)  # Only show warnings and errors in console
    
    # Formatter
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)
    
    # Add handlers
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    
    return logger


# Get or create logger
_logger = None

def get_logger() -> logging.Logger:
    """Get the JARVIS logger instance."""
    global _logger
    if _logger is None:
        try:
            from jarvis_one.core import config
            _logger = setup_error_logging(
                log_file=config.LOGGING.get("file", "./logs/jarvis.log"),
                log_level=config.LOGGING.get("level", "INFO"),
                max_size_mb=config.LOGGING.get("max_size_mb", 10),
                backup_count=config.LOGGING.get("backup_count", 3)
            )
        except:
            # Fallback to basic logging if config fails
            _logger = setup_error_logging()
    return _logger


def log_error(error: Exception, context: Optional[Dict[str, Any]] = None):
    """
    Log an error with context information.
    
    Args:
        error: The exception to log
        context: Additional context information
    """
    logger = get_logger()
    
    if isinstance(error, JarvisError):
        # Log JARVIS errors with full details
        logger.error(
            f"{error.error_type}: {error.message}",
            extra={
                "details": error.details,
                "context": error.context,
                "timestamp": error.timestamp
            }
        )
    else:
        # Log standard exceptions
        logger.error(
            f"{type(error).__name__}: {str(error)}",
            extra={"context": context or {}},
            exc_info=True
        )


def log_warning(message: str, context: Optional[Dict[str, Any]] = None):
    """
    Log a warning message.
    
    Args:
        message: Warning message
        context: Additional context information
    """
    logger = get_logger()
    logger.warning(message, extra={"context": context or {}})


def log_info(message: str, context: Optional[Dict[str, Any]] = None):
    """
    Log an info message.
    
    Args:
        message: Info message
        context: Additional context information
    """
    logger = get_logger()
    logger.info(message, extra={"context": context or {}})


# ============================================================================
# Error Handler Decorator
# ============================================================================

def handle_errors(fallback_return: Any = None,
                 error_message: Optional[str] = None,
                 log_errors: bool = True,
                 raise_on_error: bool = False):
    """
    Decorator to handle errors in functions with graceful degradation.
    
    Args:
        fallback_return: Value to return if function fails
        error_message: Custom error message to display
        log_errors: Whether to log errors
        raise_on_error: Whether to re-raise the error after handling
        
    Example:
        @handle_errors(fallback_return=[], error_message="Failed to load data")
        def load_data():
            # Function that might fail
            return data
    """
    import functools
    
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                if log_errors:
                    log_error(e, context={"function": func.__name__})
                
                # Only print to console when an explicit error_message is given.
                # JarvisError.user_message goes to the log only — printing it on
                # every memory/retrieval hiccup creates noise for the user.
                if error_message:
                    print(f"⚠️ {error_message}")
                
                if raise_on_error:
                    raise
                
                return fallback_return
        
        return wrapper
    return decorator
