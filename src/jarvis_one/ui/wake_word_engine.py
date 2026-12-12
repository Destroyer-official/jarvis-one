"""
Wake Word Engine for JARVIS
Provides always-on wake word detection with minimal CPU usage.
"""

import threading
import time
import numpy as np
import sounddevice as sd
from typing import Callable, List, Optional
import logging

logger = logging.getLogger(__name__)


class WakeWordEngine:
    """
    Always-on wake word detection engine.
    
    Uses OpenWakeWord for lightweight, CPU-efficient wake word detection.
    Runs in a separate thread to avoid blocking the main application.
    """
    
    def __init__(
        self,
        wake_words: List[str] = None,
        sensitivity: float = 0.8,
        sample_rate: int = 16000,
        chunk_size: int = 1280  # 80ms at 16kHz
    ):
        """
        Initialize the Wake Word Engine.
        
        Args:
            wake_words: List of wake words to detect (default: ["jarvis", "computer"])
            sensitivity: Detection threshold (0.0-1.0, default: 0.8)
            sample_rate: Audio sample rate in Hz (default: 16000)
            chunk_size: Audio chunk size in samples (default: 1280)
        """
        self.wake_words = wake_words or ["jarvis", "computer"]
        self.sensitivity = sensitivity
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size
        
        self.is_listening = False
        self.listen_thread: Optional[threading.Thread] = None
        self.callback: Optional[Callable] = None
        self.model = None
        
        logger.info(f"Wake Word Engine initialized with words: {self.wake_words}")
    
    def _load_model(self):
        """Load the OpenWakeWord model."""
        try:
            from openwakeword.model import Model
            
            # Initialize OpenWakeWord model
            self.model = Model(
                wakeword_models=[],  # Use default models
                inference_framework="onnx"
            )
            
            logger.info("OpenWakeWord model loaded successfully")
            logger.info(f"Available wake words: {list(self.model.models.keys())}")
            
        except ImportError:
            logger.error("OpenWakeWord not installed. Install with: pip install openwakeword")
            raise
        except Exception as e:
            logger.error(f"Failed to load OpenWakeWord model: {e}")
            raise
    
    def start_listening(self, callback: Callable):
        """
        Start listening for wake words in a background thread.
        
        Args:
            callback: Function to call when wake word is detected.
                     Should accept no arguments.
        """
        if self.is_listening:
            logger.warning("Wake word detection already running")
            return
        
        self.callback = callback
        self.is_listening = True
        
        # Load model if not already loaded
        if self.model is None:
            self._load_model()
        
        # Start listening thread
        self.listen_thread = threading.Thread(
            target=self._listen_loop,
            daemon=True
        )
        self.listen_thread.start()
        
        logger.info("Wake word detection started")
    
    def stop_listening(self):
        """Stop listening for wake words."""
        if not self.is_listening:
            return
        
        self.is_listening = False
        
        if self.listen_thread:
            self.listen_thread.join(timeout=2.0)
        
        logger.info("Wake word detection stopped")
    
    def set_sensitivity(self, sensitivity: float):
        """
        Set the detection sensitivity threshold.
        
        Args:
            sensitivity: Threshold value (0.0-1.0)
        """
        if not 0.0 <= sensitivity <= 1.0:
            raise ValueError("Sensitivity must be between 0.0 and 1.0")
        
        self.sensitivity = sensitivity
        logger.info(f"Wake word sensitivity set to {sensitivity}")
    
    def _listen_loop(self):
        """Main listening loop (runs in background thread)."""
        try:
            # Open audio stream
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype='int16',
                blocksize=self.chunk_size
            ) as stream:
                logger.info("Audio stream opened for wake word detection")
                
                while self.is_listening:
                    try:
                        # Read audio chunk
                        audio_chunk, overflowed = stream.read(self.chunk_size)
                        
                        if overflowed:
                            logger.warning("Audio buffer overflow detected")
                        
                        # Convert to float32 and normalize
                        audio_float = audio_chunk.astype(np.float32) / 32768.0
                        
                        # Run prediction
                        predictions = self.model.predict(audio_float)
                        
                        # Check for wake word detection
                        for wake_word, score in predictions.items():
                            if score >= self.sensitivity:
                                logger.info(f"Wake word detected: {wake_word} (confidence: {score:.2f})")
                                
                                # Call the callback
                                if self.callback:
                                    try:
                                        self.callback()
                                    except Exception as e:
                                        logger.error(f"Error in wake word callback: {e}")
                                
                                # Brief pause to avoid multiple triggers
                                time.sleep(1.0)
                                break
                    
                    except Exception as e:
                        logger.error(f"Error processing audio chunk: {e}")
                        time.sleep(0.1)  # Brief pause before retrying
        
        except Exception as e:
            logger.error(f"Fatal error in wake word detection loop: {e}")
            self.is_listening = False
    
    def is_active(self) -> bool:
        """Check if wake word detection is currently active."""
        return self.is_listening
    
    def get_available_models(self) -> List[str]:
        """Get list of available wake word models."""
        if self.model is None:
            self._load_model()
        
        return list(self.model.models.keys())


# Example usage
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    
    def on_wake_word():
        print("\n🎤 Wake word detected! JARVIS is listening...")
    
    engine = WakeWordEngine(
        wake_words=["jarvis", "computer"],
        sensitivity=0.8
    )
    
    print("Starting wake word detection...")
    print("Say 'Jarvis' or 'Computer' to activate")
    print("Press Ctrl+C to stop")
    
    try:
        engine.start_listening(on_wake_word)
        
        # Keep main thread alive
        while True:
            time.sleep(1)
    
    except KeyboardInterrupt:
        print("\nStopping wake word detection...")
        engine.stop_listening()
        print("Stopped.")
