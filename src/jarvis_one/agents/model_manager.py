"""
Model Manager for Autonomous JARVIS Brain
Downloads and manages models from Hugging Face using llama-cpp-python
No Ollama required - pure Python implementation
"""

import os
import json
from pathlib import Path
from typing import Dict, List, Optional, Any
from dataclasses import dataclass
import logging
from huggingface_hub import hf_hub_download, snapshot_download
from llama_cpp import Llama
import threading

logger = logging.getLogger(__name__)


@dataclass
class ModelConfig:
    """Configuration for a model."""
    name: str
    repo_id: str
    filename: str
    model_type: str  # orchestrator, coder, research, qa, vision, etc.
    size_gb: float
    context_length: int
    gpu_layers: int = -1  # -1 = all layers on GPU
    description: str = ""


class ModelManager:
    """
    Manages model downloading, loading, and swapping for autonomous brain.
    Uses llama-cpp-python for GGUF models from Hugging Face.
    """
    
    def __init__(self, models_dir: str = "./my_jarvis_models", cache_dir: str = "./model_cache"):
        self.models_dir = Path(models_dir)
        self.cache_dir = Path(cache_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        
        # Currently loaded model
        self.current_model: Optional[Llama] = None
        self.current_model_name: Optional[str] = None
        self.model_lock = threading.Lock()
        
        # Model registry
        self.available_models: Dict[str, ModelConfig] = self._initialize_model_registry()
        self.downloaded_models: Dict[str, Path] = {}
        
        # Load existing models
        self._scan_existing_models()
        
        logger.info(f"Model Manager initialized with {len(self.downloaded_models)} models")
    
    def _initialize_model_registry(self) -> Dict[str, ModelConfig]:
        """Initialize registry of available models optimized for 2GB VRAM."""
        return {
            # ORCHESTRATOR - CEO Level (High-level planning)
            "orchestrator": ModelConfig(
                name="orchestrator",
                repo_id="Qwen/Qwen2.5-3B-Instruct-GGUF",
                filename="qwen2.5-3b-instruct-q4_k_m.gguf",
                model_type="orchestrator",
                size_gb=2.0,
                context_length=32768,
                description="Core Metacognition Kernel - CEO level task decomposition"
            ),
            
            # CODER - Code generation and analysis
            "coder": ModelConfig(
                name="coder",
                repo_id="Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
                filename="qwen2.5-coder-3b-instruct-q4_k_m.gguf",
                model_type="coder",
                size_gb=2.0,
                context_length=32768,
                description="Coder Agent - Python code generation and debugging"
            ),
            
            # THINKER - Reasoning and problem solving
            "thinker": ModelConfig(
                name="thinker",
                repo_id="deepseek-ai/DeepSeek-R1-Distill-Qwen-1.5B-GGUF",
                filename="DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
                model_type="thinker",
                size_gb=1.0,
                context_length=32768,
                description="Thinker Agent - Reasoning and analysis"
            ),
            
            # RESEARCH - Web research and information gathering
            "research": ModelConfig(
                name="research",
                repo_id="Qwen/Qwen2.5-3B-Instruct-GGUF",
                filename="qwen2.5-3b-instruct-q4_k_m.gguf",
                model_type="research",
                size_gb=2.0,
                context_length=32768,
                description="Research Agent - Web research and documentation analysis"
            ),
            
            # QA - Quality assurance and verification
            "qa": ModelConfig(
                name="qa",
                repo_id="deepseek-ai/DeepSeek-R1-Distill-Qwen-1.5B-GGUF",
                filename="DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
                model_type="qa",
                size_gb=1.0,
                context_length=32768,
                description="QA Agent - Devil's Advocate verification"
            ),
            
            # ERROR_ANALYZER - Error analysis and debugging
            "error_analyzer": ModelConfig(
                name="error_analyzer",
                repo_id="deepseek-ai/DeepSeek-R1-Distill-Qwen-1.5B-GGUF",
                filename="DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
                model_type="error_analyzer",
                size_gb=1.0,
                context_length=32768,
                description="Error Analysis Agent - Traceback analysis and fix suggestions"
            ),
            
            # MANAGER - Mid-level task management
            "manager": ModelConfig(
                name="manager",
                repo_id="Qwen/Qwen2.5-3B-Instruct-GGUF",
                filename="qwen2.5-3b-instruct-q4_k_m.gguf",
                model_type="manager",
                size_gb=2.0,
                context_length=32768,
                description="Manager Agent - 40-step epoch management"
            ),
            
            # VISION - Image understanding (already have Qwen2-VL-2B)
            "vision": ModelConfig(
                name="vision",
                repo_id="Qwen/Qwen2-VL-2B-Instruct-GGUF",
                filename="qwen2-vl-2b-instruct-q4_k_m.gguf",
                model_type="vision",
                size_gb=1.5,
                context_length=32768,
                description="Vision Agent - Image understanding and analysis"
            ),
        }
    
    def _scan_existing_models(self):
        """Scan for existing downloaded models."""
        for model_name, config in self.available_models.items():
            # Check in models_dir
            model_path = self.models_dir / config.model_type / config.filename
            if model_path.exists():
                self.downloaded_models[model_name] = model_path
                logger.info(f"Found existing model: {model_name} at {model_path}")
    
    def download_model(self, model_name: str, force: bool = False) -> Path:
        """
        Download a model from Hugging Face.
        
        Args:
            model_name: Name of the model from registry
            force: Force re-download even if exists
            
        Returns:
            Path to downloaded model file
        """
        if model_name not in self.available_models:
            raise ValueError(f"Unknown model: {model_name}. Available: {list(self.available_models.keys())}")
        
        config = self.available_models[model_name]
        
        # Check if already downloaded
        if not force and model_name in self.downloaded_models:
            logger.info(f"Model {model_name} already downloaded")
            return self.downloaded_models[model_name]
        
        logger.info(f"Downloading {model_name} from {config.repo_id}...")
        logger.info(f"  File: {config.filename} (~{config.size_gb}GB)")
        
        try:
            # Download from Hugging Face
            model_file = hf_hub_download(
                repo_id=config.repo_id,
                filename=config.filename,
                cache_dir=str(self.cache_dir),
                resume_download=True
            )
            
            # Create symlink in models_dir for organization
            target_dir = self.models_dir / config.model_type
            target_dir.mkdir(parents=True, exist_ok=True)
            target_path = target_dir / config.filename
            
            if not target_path.exists():
                # Create symlink or copy
                try:
                    os.symlink(model_file, target_path)
                except OSError:
                    # Symlink failed (Windows without admin), copy instead
                    import shutil
                    shutil.copy2(model_file, target_path)
            
            self.downloaded_models[model_name] = target_path
            logger.info(f"✅ Downloaded {model_name} successfully")
            
            return target_path
            
        except Exception as e:
            logger.error(f"Failed to download {model_name}: {e}")
            raise
    
    def download_all_models(self):
        """Download all models in the registry."""
        logger.info("Downloading all models...")
        for model_name in self.available_models.keys():
            try:
                self.download_model(model_name)
            except Exception as e:
                logger.error(f"Failed to download {model_name}: {e}")
    
    def load_model(self, model_name: str, **kwargs) -> Llama:
        """
        Load a model into memory (VRAM).
        Automatically unloads previous model.
        
        Args:
            model_name: Name of model to load
            **kwargs: Additional arguments for Llama()
            
        Returns:
            Loaded Llama model instance
        """
        with self.model_lock:
            # Unload current model if different
            if self.current_model and self.current_model_name != model_name:
                logger.info(f"Unloading {self.current_model_name}")
                del self.current_model
                self.current_model = None
                self.current_model_name = None
            
            # Return if already loaded
            if self.current_model_name == model_name:
                logger.info(f"Model {model_name} already loaded")
                return self.current_model
            
            # Download if not present
            if model_name not in self.downloaded_models:
                self.download_model(model_name)
            
            config = self.available_models[model_name]
            model_path = self.downloaded_models[model_name]
            
            logger.info(f"Loading {model_name} into VRAM...")
            
            # Load model with llama-cpp-python
            self.current_model = Llama(
                model_path=str(model_path),
                n_ctx=kwargs.get('n_ctx', config.context_length),
                n_gpu_layers=kwargs.get('n_gpu_layers', config.gpu_layers),
                verbose=kwargs.get('verbose', False),
                n_threads=kwargs.get('n_threads', os.cpu_count()),
            )
            
            self.current_model_name = model_name
            logger.info(f"✅ Loaded {model_name} successfully")
            
            return self.current_model
    
    def unload_model(self):
        """Unload current model from memory."""
        with self.model_lock:
            if self.current_model:
                logger.info(f"Unloading {self.current_model_name}")
                del self.current_model
                self.current_model = None
                self.current_model_name = None
    
    def get_model_info(self, model_name: str) -> Dict[str, Any]:
        """Get information about a model."""
        if model_name not in self.available_models:
            raise ValueError(f"Unknown model: {model_name}")
        
        config = self.available_models[model_name]
        is_downloaded = model_name in self.downloaded_models
        is_loaded = self.current_model_name == model_name
        
        return {
            "name": config.name,
            "type": config.model_type,
            "repo_id": config.repo_id,
            "filename": config.filename,
            "size_gb": config.size_gb,
            "context_length": config.context_length,
            "description": config.description,
            "downloaded": is_downloaded,
            "loaded": is_loaded,
            "path": str(self.downloaded_models.get(model_name, "Not downloaded"))
        }
    
    def list_models(self) -> List[Dict[str, Any]]:
        """List all available models with their status."""
        return [self.get_model_info(name) for name in self.available_models.keys()]
    
    def get_download_status(self) -> Dict[str, Any]:
        """Get overall download status."""
        total = len(self.available_models)
        downloaded = len(self.downloaded_models)
        total_size = sum(config.size_gb for config in self.available_models.values())
        downloaded_size = sum(
            self.available_models[name].size_gb 
            for name in self.downloaded_models.keys()
        )
        
        return {
            "total_models": total,
            "downloaded_models": downloaded,
            "download_progress": f"{downloaded}/{total}",
            "total_size_gb": round(total_size, 2),
            "downloaded_size_gb": round(downloaded_size, 2),
            "models": self.list_models()
        }


# Global model manager instance
_model_manager: Optional[ModelManager] = None


def get_model_manager() -> ModelManager:
    """Get or create global model manager instance."""
    global _model_manager
    if _model_manager is None:
        _model_manager = ModelManager()
    return _model_manager


if __name__ == "__main__":
    # Test the model manager
    print("🤖 JARVIS Model Manager")
    print("=" * 60)
    
    manager = ModelManager()
    
    # Show available models
    print("\n📋 Available Models:")
    for model_info in manager.list_models():
        status = "✅ Downloaded" if model_info["downloaded"] else "❌ Not downloaded"
        print(f"  {model_info['name']:15} - {model_info['description'][:50]:50} {status}")
    
    # Show download status
    print("\n📊 Download Status:")
    status = manager.get_download_status()
    print(f"  Progress: {status['download_progress']}")
    print(f"  Size: {status['downloaded_size_gb']:.2f}GB / {status['total_size_gb']:.2f}GB")
    
    # Ask user if they want to download
    print("\n" + "=" * 60)
    response = input("Download all models? (y/n): ").strip().lower()
    
    if response == 'y':
        print("\n🔽 Downloading all models...")
        manager.download_all_models()
        print("\n✅ All models downloaded!")
    else:
        print("\n⏭️  Skipped download. Run this script again to download later.")
