# Configuration initialization for JARVIS
WHISPER_MODEL_SIZE = "tiny"

# Search configuration
SEARCH = {
    "max_results": 5,
    "timeout": 15,
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "max_content_length": 5000,
}

# Wake word configuration
WAKE_WORD = {
    "enabled": False,
    "wake_words": ["jarvis", "computer"],
    "sensitivity": 0.8,
}

# Model paths
MODELS = {
    "embedding_model": "all-MiniLM-L6-v2",
}

# Autonomous mode configuration
AUTONOMOUS = {
    "monitoring_interval": 10,  # seconds between monitoring cycles
    "max_cpu_threshold": 85,    # percent - pause autonomous if CPU exceeds
    "enable_self_evolution": False,
    "require_confirmation_for_destructive": True,
}

# Memory configuration
MEMORY = {
    "persist_directory": "./jarvis_memory",
    "recall_max_turns": 50,
    "consolidation_interval": 300,  # seconds
}

# Provider configuration (6 providers: local_gguf, ollama, groq, openai, anthropic, gemini)
PROVIDERS = {
    "default_provider": "groq",
    "fallback_chain": ["groq", "anthropic", "openai", "gemini", "ollama", "local_gguf"],
    "groq_model": "llama-3.3-70b-versatile",
    "openai_model": "gpt-4o-mini",
    "anthropic_model": "claude-sonnet-4-20250514",
    "gemini_model": "gemini-2.5-flash-preview-04-17",
}
