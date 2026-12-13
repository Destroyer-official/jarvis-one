"""
Hearing Agent for JARVIS
Provides speech-to-text capabilities with Voice Activity Detection (VAD).

This module implements the HearingAgent class which provides:
- Speech-to-text transcription using Faster-Whisper
- Voice Activity Detection (VAD) using Silero VAD
- Continuous listening mode with automatic speech end detection
- Support for both GPU and CPU inference

Requirements: 4.1, 4.5
"""

try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None

from jarvis_one.core import config
import os
import numpy as np
import sounddevice as sd
import soundfile as sf
import torch
import threading
import time
from typing import Callable, Optional, Tuple, Any
import logging

logger = logging.getLogger(__name__)

WHISPER_MODEL_ENV = "JARVIS_WHISPER_MODEL"
ALLOW_MODEL_DOWNLOAD_ENV = "JARVIS_ALLOW_MODEL_DOWNLOAD"
_TRUE = {"1", "true", "yes", "on"}


def _allow_model_download() -> bool:
    """Model downloads are opt-in; local files are used otherwise."""
    return os.environ.get(ALLOW_MODEL_DOWNLOAD_ENV, "").strip().lower() in _TRUE


def _whisper_model() -> str:
    return os.environ.get(WHISPER_MODEL_ENV, config.WHISPER_MODEL_SIZE)


class HearingAgent:
    """
    Speech-to-Text agent with Voice Activity Detection.
    
    Uses Faster-Whisper for transcription and Silero VAD for
    automatic speech end detection. Supports both GPU and CPU inference
    with automatic fallback.
    
    Attributes:
        model: Faster-Whisper model instance
        vad_model: Silero VAD model instance
        is_listening: Flag indicating if continuous listening is active
        listen_thread: Background thread for continuous listening
        vad_config: Configuration dictionary for VAD settings
        
    Example:
        >>> agent = HearingAgent()
        >>> # Transcribe from file
        >>> text = agent.listen("audio.wav")
        >>> print(text)
        
        >>> # Listen with VAD
        >>> text = agent.listen_with_vad()
        >>> print(text)
        
        >>> # Continuous listening
        >>> def callback(text):
        ...     print(f"Heard: {text}")
        >>> agent.start_continuous_listening(callback)
        >>> # ... later ...
        >>> agent.stop_listening()
    """
    
    def __init__(self):
        """Initialize the Hearing Agent."""
        print("👂 Initializing Ears...", end="", flush=True)
        
        self.model = None
        self.vad_model = None
        self.is_listening = False
        self.listen_thread: Optional[threading.Thread] = None
        
        # VAD configuration
        self.vad_config = config.VAD if hasattr(config, 'VAD') else {
            "enabled": True,
            "silence_threshold": 1.5,  # seconds
            "sample_rate": 16000
        }
        
        # Load Whisper model with GPU support if available
        try:
            # Try GPU first (for AMD/NVIDIA), fallback to CPU
            device = "cuda" if torch.cuda.is_available() else "cpu"
            compute_type = "float16" if device == "cuda" else "int8"
            
            logger.info(f"Loading Whisper model on {device}...")
            self.model = WhisperModel(
                _whisper_model(),
                device=device,
                compute_type=compute_type,
                num_workers=2,  # Parallel processing
                local_files_only=not _allow_model_download(),
            )
            print(f" Ready ({device.upper()}).")
            logger.info(f"Whisper model loaded successfully on {device}")
        except Exception as e:
            # Fallback to CPU if GPU fails
            logger.warning(f"GPU initialization failed: {e}, trying CPU...")
            try:
                print(f" GPU failed, trying CPU...")
                self.model = WhisperModel(
                    _whisper_model(),
                    device="cpu",
                    compute_type="int8",
                    local_files_only=not _allow_model_download(),
                )
                print(" Ready (CPU).")
                logger.info("Whisper model loaded on CPU")
            except Exception as e2:
                print(f"\n❌ Whisper Init Error: {e2}")
                logger.error(f"Failed to load Whisper model: {e2}")
                raise RuntimeError(f"Failed to initialize Whisper model: {e2}") from e2
    
    def load(self) -> None:
        """
        Load the Hearing Agent (for compatibility with existing code).
        
        Reinitializes the agent if the model is not loaded.
        """
        if self.model is None:
            self.__init__()
    
    def _load_vad_model(self) -> None:
        """
        Load Silero VAD model (auto-downloads on first use).
        
        Downloads and initializes the Silero VAD model from torch.hub.
        The model is cached locally after the first download.
        
        Raises:
            Exception: If VAD model fails to load
        """
        if self.vad_model is not None:
            return
        
        try:
            logger.info("Loading Silero VAD model...")
            
            # Download and load Silero VAD from torch.hub
            self.vad_model, utils = torch.hub.load(
                repo_or_dir='snakers4/silero-vad',
                model='silero_vad',
                force_reload=False,
                onnx=False
            )
            
            # Extract utility functions
            (self.get_speech_timestamps,
             self.save_audio,
             self.read_audio,
             self.VADIterator,
             self.collect_chunks) = utils
            
            logger.info("Silero VAD model loaded successfully")
            
        except Exception as e:
            logger.error(f"Failed to load Silero VAD: {e}")
            raise RuntimeError(f"Failed to load VAD model: {e}") from e
    
    def listen(self, audio_file_path: str) -> str:
        """
        Transcribe audio from a file.
        
        Processes an audio file and returns the transcribed text using
        the Faster-Whisper model.
        
        Args:
            audio_file_path: Path to audio file (WAV, MP3, etc.)
            
        Returns:
            Transcribed text, or error message if transcription fails
            
        Example:
            >>> agent = HearingAgent()
            >>> text = agent.listen("recording.wav")
            >>> print(text)
            "Hello, how can I help you?"
        """
        if not os.path.exists(audio_file_path):
            error_msg = f"Audio file not found: {audio_file_path}"
            logger.error(error_msg)
            return f"Error: Audio file not found."
        
        try:
            logger.info(f"Transcribing audio file: {audio_file_path}")
            start_time = time.time()
            
            # Transcribe with optimized settings
            segments, info = self.model.transcribe(
                audio_file_path,
                beam_size=5,
                vad_filter=True,  # Use VAD to filter out non-speech
                vad_parameters=dict(
                    threshold=0.5,
                    min_speech_duration_ms=250,
                    min_silence_duration_ms=100
                )
            )
            
            # Efficiently concatenate segments
            text = "".join([segment.text for segment in segments])
            transcription = text.strip()
            
            elapsed = time.time() - start_time
            logger.info(f"Transcription complete: {len(transcription)} characters in {elapsed:.2f}s")
            return transcription
        
        except Exception as e:
            logger.error(f"Transcription error: {e}", exc_info=True)
            return f"Error: {e}"
    
    def listen_with_vad(
        self,
        callback: Optional[Callable[[str], None]] = None,
        max_duration: float = 30.0
    ) -> str:
        """
        Listen for speech with automatic end detection using VAD.
        
        Records audio from the microphone and automatically stops when
        speech ends (detected by silence). Uses Silero VAD for speech detection.
        
        Args:
            callback: Optional callback function for progress updates.
                     Called with status strings like "Listening..." or "Transcribing..."
            max_duration: Maximum recording duration in seconds (default: 30.0)
            
        Returns:
            Transcribed text, or empty string if no speech detected
            
        Example:
            >>> agent = HearingAgent()
            >>> def status_update(msg):
            ...     print(f"Status: {msg}")
            >>> text = agent.listen_with_vad(callback=status_update)
            Status: Listening...
            Status: Transcribing...
            >>> print(text)
            "What's the weather today?"
        """
        # Load VAD model if not already loaded
        if self.vad_model is None:
            logger.info("VAD model not loaded, loading now...")
            self._load_vad_model()
        
        sample_rate = self.vad_config.get("sample_rate", 16000)
        silence_threshold = self.vad_config.get("silence_threshold", 1.5)
        
        logger.info(f"Starting VAD-based listening (max duration: {max_duration}s)...")
        
        if callback:
            callback("Listening...")
        
        # Record audio with VAD
        audio_data = self._record_with_vad(
            sample_rate=sample_rate,
            silence_threshold=silence_threshold,
            max_duration=max_duration
        )
        
        if audio_data is None or len(audio_data) == 0:
            logger.warning("No speech detected during recording")
            return ""
        
        # Save to temporary file
        temp_file = "temp_vad_audio.wav"
        try:
            sf.write(temp_file, audio_data, sample_rate)
            
            if callback:
                callback("Transcribing...")
            
            # Transcribe
            transcription = self.listen(temp_file)
            
            return transcription
        finally:
            # Cleanup temporary file
            if os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except Exception as e:
                    logger.warning(f"Failed to remove temporary file: {e}")
    
    def _record_with_vad(
        self,
        sample_rate: int = 16000,
        silence_threshold: float = 1.5,
        max_duration: float = 30.0
    ) -> Optional[np.ndarray]:
        """
        Record audio with Voice Activity Detection.
        
        Records audio from the microphone and uses VAD to detect when
        speech starts and ends. Automatically stops recording after
        the specified silence threshold is reached.
        
        Args:
            sample_rate: Audio sample rate in Hz (default: 16000)
            silence_threshold: Seconds of silence before stopping (default: 1.5)
            max_duration: Maximum recording duration in seconds (default: 30.0)
            
        Returns:
            Recorded audio as numpy array (int16), or None if no speech detected
            
        Raises:
            Exception: If audio recording fails
        """
        audio_chunks = []
        silence_chunks = 0
        silence_limit = int(silence_threshold * sample_rate / 512)  # 512 samples per chunk
        
        start_time = time.time()
        speech_detected = False
        
        try:
            with sd.InputStream(
                samplerate=sample_rate,
                channels=1,
                dtype='int16',
                blocksize=512
            ) as stream:
                
                while time.time() - start_time < max_duration:
                    # Read audio chunk
                    chunk, overflowed = stream.read(512)
                    
                    if overflowed:
                        logger.warning("Audio buffer overflow")
                    
                    # Convert to float32 for VAD
                    chunk_float = chunk.astype(np.float32).flatten() / 32768.0
                    chunk_tensor = torch.from_numpy(chunk_float)
                    
                    # Run VAD
                    speech_prob = self.vad_model(chunk_tensor, sample_rate).item()
                    
                    # Check if speech is detected
                    if speech_prob > 0.5:
                        speech_detected = True
                        silence_chunks = 0
                        audio_chunks.append(chunk)
                    elif speech_detected:
                        # Count silence after speech started
                        silence_chunks += 1
                        audio_chunks.append(chunk)
                        
                        # Stop if silence threshold reached
                        if silence_chunks >= silence_limit:
                            logger.info("Speech ended (silence detected)")
                            break
                    
                    # Don't record before speech starts
                    elif not speech_detected:
                        continue
            
            if not speech_detected:
                logger.warning("No speech detected during recording")
                return None
            
            # Concatenate all chunks
            audio_data = np.concatenate(audio_chunks, axis=0)
            
            logger.info(f"Recorded {len(audio_data) / sample_rate:.2f} seconds of audio")
            
            return audio_data
        
        except Exception as e:
            logger.error(f"Recording error: {e}", exc_info=True)
            return None
    
    def start_continuous_listening(
        self,
        on_speech_end: Callable[[str], None]
    ) -> None:
        """
        Start continuous listening mode with VAD.
        
        Runs in a background thread and continuously listens for speech.
        When speech is detected and ends, the callback is called with
        the transcribed text.
        
        Args:
            on_speech_end: Callback function that receives transcribed text.
                          Called each time speech is detected and transcribed.
                          
        Example:
            >>> agent = HearingAgent()
            >>> def handle_speech(text):
            ...     print(f"You said: {text}")
            >>> agent.start_continuous_listening(handle_speech)
            >>> # Agent now listens continuously in background
            >>> # Call agent.stop_listening() to stop
        """
        if self.is_listening:
            logger.warning("Already in continuous listening mode")
            return
        
        self.is_listening = True
        
        # Load VAD model if needed
        if self.vad_model is None:
            self._load_vad_model()
        
        # Start listening thread
        self.listen_thread = threading.Thread(
            target=self._continuous_listen_loop,
            args=(on_speech_end,),
            daemon=True
        )
        self.listen_thread.start()
        
        logger.info("Continuous listening started")
    
    def _continuous_listen_loop(self, on_speech_end: Callable[[str], None]) -> None:
        """
        Main loop for continuous listening (runs in background thread).
        
        Continuously listens for speech and calls the callback when
        speech is detected and transcribed.
        
        Args:
            on_speech_end: Callback function for transcribed text
        """
        logger.info("Continuous listening loop started")
        while self.is_listening:
            try:
                # Listen for speech with VAD
                transcription = self.listen_with_vad(max_duration=30.0)
                
                if transcription and transcription.strip():
                    # Call callback with transcription
                    try:
                        on_speech_end(transcription)
                    except Exception as e:
                        logger.error(f"Error in speech callback: {e}", exc_info=True)
                
                # Brief pause before next listening cycle
                time.sleep(0.5)
            
            except Exception as e:
                logger.error(f"Error in continuous listening loop: {e}", exc_info=True)
                time.sleep(1.0)
        
        logger.info("Continuous listening loop ended")
    
    def stop_listening(self) -> None:
        """
        Stop continuous listening mode.
        
        Gracefully stops the background listening thread and waits
        for it to complete.
        """
        if not self.is_listening:
            logger.debug("stop_listening called but not currently listening")
            return
        
        logger.info("Stopping continuous listening...")
        self.is_listening = False
        
        if self.listen_thread:
            self.listen_thread.join(timeout=2.0)
            if self.listen_thread.is_alive():
                logger.warning("Listening thread did not stop within timeout")
        
        logger.info("Continuous listening stopped")
    
    def is_active(self) -> bool:
        """
        Check if continuous listening is active.
        
        Returns:
            True if continuous listening is active, False otherwise
        """
        return self.is_listening
    
    def is_ready(self) -> bool:
        """
        Check if the agent is ready for transcription.
        
        Returns:
            True if Whisper model is loaded, False otherwise
        """
        return self.model is not None
    
    def get_status(self) -> dict:
        """
        Get the current status of the hearing agent.
        
        Returns:
            Dictionary containing status information:
            - model_loaded: Whether Whisper model is loaded
            - vad_loaded: Whether VAD model is loaded
            - is_listening: Whether continuous listening is active
            - sample_rate: Configured sample rate
            - silence_threshold: Configured silence threshold
        """
        return {
            "model_loaded": self.model is not None,
            "vad_loaded": self.vad_model is not None,
            "is_listening": self.is_listening,
            "sample_rate": self.vad_config.get("sample_rate", 16000),
            "silence_threshold": self.vad_config.get("silence_threshold", 1.5)
        }
