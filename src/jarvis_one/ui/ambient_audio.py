"""
Ambient Audio Monitor for JARVIS
Continuously monitors all audio without wake words and responds to detected commands or needs.
"""

import logging
import threading
import time
import queue
from typing import Callable, Optional, List, Dict, Any
from dataclasses import dataclass
from datetime import datetime
import numpy as np
import sounddevice as sd
import torch

from jarvis_one.ui.hearing_agent import HearingAgent
from jarvis_one.core.errors import log_error, log_info

logger = logging.getLogger(__name__)


@dataclass
class SpeechSegment:
    """Represents a detected speech segment."""
    audio: np.ndarray
    start_time: float
    end_time: float
    duration: float
    speaker_id: Optional[str] = None


@dataclass
class Transcript:
    """Represents a transcribed speech segment."""
    text: str
    timestamp: datetime
    speaker_id: Optional[str] = None
    confidence: float = 0.0


@dataclass
class Command:
    """Represents a detected command in speech."""
    text: str
    command_type: str
    parameters: Dict[str, Any]
    confidence: float
    timestamp: datetime


@dataclass
class Question:
    """Represents a detected question."""
    text: str
    question_type: str
    timestamp: datetime


@dataclass
class Need:
    """Represents a detected user need."""
    description: str
    need_type: str
    urgency: float
    timestamp: datetime


@dataclass
class Problem:
    """Represents a detected problem."""
    description: str
    problem_type: str
    severity: float
    timestamp: datetime


@dataclass
class Context:
    """Represents conversation context."""
    topics: List[str]
    sentiment: str
    intent: str
    participants: List[str]
    timestamp: datetime


@dataclass
class AudioStream:
    """Represents an audio stream."""
    data: np.ndarray
    sample_rate: int
    channels: int
    timestamp: datetime


class AmbientAudioMonitor:
    """
    Continuously monitors all audio without wake words.
    
    Detects commands, questions, needs, and problems in ambient speech.
    Responds autonomously when relevant information is detected.
    """
    
    def __init__(self, whisper_model: Optional[HearingAgent] = None):
        """
        Initialize the Ambient Audio Monitor.
        
        Args:
            whisper_model: Optional HearingAgent instance for transcription
        """
        logger.info("Initializing Ambient Audio Monitor...")
        
        # Use provided model or create new one
        self.hearing_agent = whisper_model if whisper_model else HearingAgent()
        
        # Monitoring state
        self.is_monitoring = False
        self.monitor_thread: Optional[threading.Thread] = None
        
        # Audio configuration
        self.sample_rate = 16000
        self.channels = 1
        self.chunk_size = 512
        
        # VAD configuration
        self.vad_model = None
        self.speech_threshold = 0.5
        self.silence_duration = 2.0  # seconds of silence before processing
        
        # Transcription queue
        self.transcription_queue = queue.Queue()
        
        # Callbacks
        self.on_command_detected: Optional[Callable[[Command], None]] = None
        self.on_question_detected: Optional[Callable[[Question], None]] = None
        self.on_need_detected: Optional[Callable[[Need], None]] = None
        self.on_problem_detected: Optional[Callable[[Problem], None]] = None
        self.on_transcript: Optional[Callable[[Transcript], None]] = None
        
        # Conversation history
        self.conversation_history: List[Transcript] = []
        self.max_history = 100
        
        # Command patterns (simple keyword-based detection)
        self.command_keywords = {
            "open": "launch_app",
            "close": "close_app",
            "search": "search",
            "find": "search",
            "create": "create",
            "delete": "delete",
            "run": "execute",
            "stop": "stop",
            "start": "start",
            "show": "display",
            "hide": "hide"
        }
        
        # Question patterns
        self.question_words = ["what", "when", "where", "who", "why", "how", "can", "could", "would", "should"]
        
        # Need indicators
        self.need_indicators = ["need", "want", "require", "must", "should", "have to", "got to"]
        
        # Problem indicators
        self.problem_indicators = ["error", "problem", "issue", "broken", "not working", "failed", "crash"]
        
        logger.info("Ambient Audio Monitor initialized")

    
    def _load_vad_model(self):
        """Load Silero VAD model for speech detection."""
        if self.vad_model is not None:
            return
        
        try:
            logger.info("Loading Silero VAD model for ambient monitoring...")
            
            # Download and load Silero VAD
            self.vad_model, utils = torch.hub.load(
                repo_or_dir='snakers4/silero-vad',
                model='silero_vad',
                force_reload=False,
                onnx=False
            )
            
            logger.info("Silero VAD model loaded successfully")
            
        except Exception as e:
            logger.error(f"Failed to load Silero VAD: {e}")
            raise
    
    def start_ambient_monitoring(self):
        """Start continuous ambient audio monitoring."""
        if self.is_monitoring:
            logger.warning("Ambient monitoring already active")
            return
        
        # Load VAD model
        if self.vad_model is None:
            self._load_vad_model()
        
        self.is_monitoring = True
        
        # Start monitoring thread
        self.monitor_thread = threading.Thread(
            target=self._monitoring_loop,
            daemon=True
        )
        self.monitor_thread.start()
        
        logger.info("Ambient audio monitoring started")
    
    def stop_monitoring(self):
        """Stop ambient audio monitoring."""
        if not self.is_monitoring:
            return
        
        self.is_monitoring = False
        
        if self.monitor_thread:
            self.monitor_thread.join(timeout=3.0)
        
        logger.info("Ambient audio monitoring stopped")
    
    def get_audio_stream(self) -> AudioStream:
        """
        Get current audio stream.
        
        Returns:
            AudioStream object with current audio data
        """
        try:
            # Record a short audio segment
            duration = 1.0  # 1 second
            recording = sd.rec(
                int(duration * self.sample_rate),
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype='float32'
            )
            sd.wait()
            
            return AudioStream(
                data=recording.flatten(),
                sample_rate=self.sample_rate,
                channels=self.channels,
                timestamp=datetime.now()
            )
        
        except Exception as e:
            logger.error(f"Error getting audio stream: {e}")
            return AudioStream(
                data=np.array([]),
                sample_rate=self.sample_rate,
                channels=self.channels,
                timestamp=datetime.now()
            )
    
    def _monitoring_loop(self):
        """Main monitoring loop (runs in background thread)."""
        audio_buffer = []
        silence_chunks = 0
        silence_limit = int(self.silence_duration * self.sample_rate / self.chunk_size)
        speech_detected = False
        
        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype='int16',
                blocksize=self.chunk_size
            ) as stream:
                
                logger.info("Ambient monitoring loop started")
                
                while self.is_monitoring:
                    try:
                        # Read audio chunk
                        chunk, overflowed = stream.read(self.chunk_size)
                        
                        if overflowed:
                            logger.warning("Audio buffer overflow")
                        
                        # Convert to float32 for VAD
                        chunk_float = chunk.astype(np.float32).flatten() / 32768.0
                        chunk_tensor = torch.from_numpy(chunk_float)
                        
                        # Run VAD
                        speech_prob = self.vad_model(chunk_tensor, self.sample_rate).item()
                        
                        # Check if speech is detected
                        if speech_prob > self.speech_threshold:
                            speech_detected = True
                            silence_chunks = 0
                            audio_buffer.append(chunk)
                        
                        elif speech_detected:
                            # Count silence after speech
                            silence_chunks += 1
                            audio_buffer.append(chunk)
                            
                            # Process if silence threshold reached
                            if silence_chunks >= silence_limit:
                                self._process_speech_segment(audio_buffer)
                                audio_buffer = []
                                silence_chunks = 0
                                speech_detected = False
                    
                    except Exception as e:
                        logger.error(f"Error processing audio chunk in monitoring loop: {e}")
                        time.sleep(0.1)  # Brief pause before retrying
        
        except Exception as e:
            logger.error(f"Fatal error in monitoring loop: {e}")
            self.is_monitoring = False
    
    def _process_speech_segment(self, audio_buffer: List[np.ndarray]):
        """
        Process a detected speech segment.
        
        Args:
            audio_buffer: List of audio chunks
        """
        try:
            # Concatenate audio chunks
            audio_data = np.concatenate(audio_buffer, axis=0)
            
            # Create speech segment
            segment = SpeechSegment(
                audio=audio_data,
                start_time=time.time(),
                end_time=time.time(),
                duration=len(audio_data) / self.sample_rate
            )
            
            # Transcribe in background
            threading.Thread(
                target=self._transcribe_and_analyze,
                args=(segment,),
                daemon=True
            ).start()
        
        except Exception as e:
            logger.error(f"Error processing speech segment: {e}")
    
    def _transcribe_and_analyze(self, segment: SpeechSegment):
        """
        Transcribe and analyze a speech segment.
        
        Args:
            segment: SpeechSegment to process
        """
        try:
            # Save to temporary file
            import tempfile
            import soundfile as sf
            
            with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as temp_file:
                temp_path = temp_file.name
                sf.write(temp_path, segment.audio, self.sample_rate)
            
            # Transcribe
            text = self.hearing_agent.listen(temp_path)
            
            # Clean up temp file
            import os
            os.remove(temp_path)
            
            if not text or not text.strip():
                return
            
            # Create transcript
            transcript = self.transcribe_ambient_audio(
                AudioStream(
                    data=segment.audio,
                    sample_rate=self.sample_rate,
                    channels=self.channels,
                    timestamp=datetime.now()
                )
            )
            transcript.text = text
            
            # Add to history
            self.conversation_history.append(transcript)
            if len(self.conversation_history) > self.max_history:
                self.conversation_history.pop(0)
            
            # Analyze transcript
            self._analyze_transcript(transcript)
            
            # Call transcript callback
            if self.on_transcript:
                self.on_transcript(transcript)
        
        except Exception as e:
            logger.error(f"Error transcribing segment: {e}")
    
    def transcribe_ambient_audio(self, audio: AudioStream) -> Transcript:
        """
        Transcribe ambient audio stream.
        
        Args:
            audio: AudioStream to transcribe
            
        Returns:
            Transcript object
        """
        return Transcript(
            text="",
            timestamp=audio.timestamp,
            speaker_id=None,
            confidence=0.0
        )
    
    def detect_speech_segments(self, audio: AudioStream) -> List[SpeechSegment]:
        """
        Detect speech segments in audio stream.
        
        Args:
            audio: AudioStream to analyze
            
        Returns:
            List of detected SpeechSegment objects
        """
        segments = []
        
        try:
            # Use VAD to detect speech
            if self.vad_model is None:
                self._load_vad_model()
            
            # Process audio in chunks
            chunk_size = 512
            audio_data = audio.data
            
            speech_start = None
            
            for i in range(0, len(audio_data), chunk_size):
                chunk = audio_data[i:i+chunk_size]
                
                if len(chunk) < chunk_size:
                    break
                
                # Run VAD
                chunk_tensor = torch.from_numpy(chunk.astype(np.float32))
                speech_prob = self.vad_model(chunk_tensor, audio.sample_rate).item()
                
                if speech_prob > self.speech_threshold:
                    if speech_start is None:
                        speech_start = i / audio.sample_rate
                else:
                    if speech_start is not None:
                        # End of speech segment
                        speech_end = i / audio.sample_rate
                        
                        segment = SpeechSegment(
                            audio=audio_data[int(speech_start * audio.sample_rate):i],
                            start_time=speech_start,
                            end_time=speech_end,
                            duration=speech_end - speech_start
                        )
                        segments.append(segment)
                        speech_start = None
        
        except Exception as e:
            logger.error(f"Error detecting speech segments: {e}")
        
        return segments
    
    def identify_speaker(self, segment: SpeechSegment) -> str:
        """
        Identify speaker in speech segment.
        
        Args:
            segment: SpeechSegment to analyze
            
        Returns:
            Speaker identifier (currently returns "unknown")
        """
        # TODO: Implement speaker identification
        # This would require a speaker recognition model
        return "unknown"

    
    def _analyze_transcript(self, transcript: Transcript):
        """
        Analyze transcript for commands, questions, needs, and problems.
        
        Args:
            transcript: Transcript to analyze
        """
        text_lower = transcript.text.lower()
        
        # Detect commands
        commands = self.detect_commands(transcript)
        for command in commands:
            if self.on_command_detected:
                self.on_command_detected(command)
        
        # Detect questions
        questions = self.detect_questions(transcript)
        for question in questions:
            if self.on_question_detected:
                self.on_question_detected(question)
        
        # Detect needs
        needs = self.detect_needs(transcript)
        for need in needs:
            if self.on_need_detected:
                self.on_need_detected(need)
        
        # Detect problems
        problems = self.detect_problems(transcript)
        for problem in problems:
            if self.on_problem_detected:
                self.on_problem_detected(problem)
    
    def detect_commands(self, transcript: Transcript) -> List[Command]:
        """
        Detect commands in transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            List of detected Command objects
        """
        commands = []
        text_lower = transcript.text.lower()
        words = text_lower.split()
        
        for i, word in enumerate(words):
            if word in self.command_keywords:
                command_type = self.command_keywords[word]
                
                # Extract parameters (next few words)
                parameters = {}
                if i + 1 < len(words):
                    parameters["target"] = " ".join(words[i+1:min(i+4, len(words))])
                
                command = Command(
                    text=transcript.text,
                    command_type=command_type,
                    parameters=parameters,
                    confidence=0.7,
                    timestamp=transcript.timestamp
                )
                commands.append(command)
        
        return commands
    
    def detect_questions(self, transcript: Transcript) -> List[Question]:
        """
        Detect questions in transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            List of detected Question objects
        """
        questions = []
        text_lower = transcript.text.lower()
        
        # Check if text contains question words or ends with '?'
        is_question = False
        question_type = "general"
        
        for qword in self.question_words:
            if text_lower.startswith(qword) or f" {qword} " in text_lower:
                is_question = True
                question_type = qword
                break
        
        if "?" in transcript.text:
            is_question = True
        
        if is_question:
            question = Question(
                text=transcript.text,
                question_type=question_type,
                timestamp=transcript.timestamp
            )
            questions.append(question)
        
        return questions
    
    def detect_needs(self, transcript: Transcript) -> List[Need]:
        """
        Detect user needs in transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            List of detected Need objects
        """
        needs = []
        text_lower = transcript.text.lower()
        
        for indicator in self.need_indicators:
            if indicator in text_lower:
                # Extract what is needed
                parts = text_lower.split(indicator)
                if len(parts) > 1:
                    description = parts[1].strip()
                    
                    # Determine urgency based on keywords
                    urgency = 0.5
                    if "urgent" in text_lower or "asap" in text_lower or "immediately" in text_lower:
                        urgency = 0.9
                    elif "soon" in text_lower:
                        urgency = 0.7
                    
                    need = Need(
                        description=description,
                        need_type="user_request",
                        urgency=urgency,
                        timestamp=transcript.timestamp
                    )
                    needs.append(need)
                    break
        
        return needs
    
    def detect_problems(self, transcript: Transcript) -> List[Problem]:
        """
        Detect problems in transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            List of detected Problem objects
        """
        problems = []
        text_lower = transcript.text.lower()
        
        for indicator in self.problem_indicators:
            if indicator in text_lower:
                # Determine severity
                severity = 0.5
                if "critical" in text_lower or "urgent" in text_lower or "crash" in text_lower:
                    severity = 0.9
                elif "major" in text_lower or "serious" in text_lower:
                    severity = 0.7
                
                problem = Problem(
                    description=transcript.text,
                    problem_type=indicator,
                    severity=severity,
                    timestamp=transcript.timestamp
                )
                problems.append(problem)
                break
        
        return problems
    
    def extract_context(self, conversation: List[Transcript]) -> Context:
        """
        Extract context from conversation history.
        
        Args:
            conversation: List of Transcript objects
            
        Returns:
            Context object
        """
        if not conversation:
            return Context(
                topics=[],
                sentiment="neutral",
                intent="unknown",
                participants=[],
                timestamp=datetime.now()
            )
        
        # Extract topics (simple keyword extraction)
        topics = self.identify_topics(conversation[-1])
        
        # Determine sentiment (simple keyword-based)
        sentiment = self._analyze_sentiment(conversation)
        
        # Infer intent
        intent = self.infer_user_intent(conversation[-1])
        
        # Get unique speakers
        participants = list(set([t.speaker_id for t in conversation if t.speaker_id]))
        
        return Context(
            topics=topics,
            sentiment=sentiment,
            intent=intent,
            participants=participants,
            timestamp=datetime.now()
        )
    
    def identify_topics(self, transcript: Transcript) -> List[str]:
        """
        Identify topics in transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            List of identified topics
        """
        # Simple topic extraction based on keywords
        topics = []
        text_lower = transcript.text.lower()
        
        # Common topic keywords
        topic_keywords = {
            "code": ["code", "programming", "function", "class", "bug"],
            "file": ["file", "document", "folder", "directory"],
            "system": ["system", "computer", "windows", "performance"],
            "web": ["website", "browser", "internet", "online"],
            "email": ["email", "message", "send", "receive"],
            "task": ["task", "todo", "work", "project"]
        }
        
        for topic, keywords in topic_keywords.items():
            if any(keyword in text_lower for keyword in keywords):
                topics.append(topic)
        
        return topics if topics else ["general"]
    
    def _analyze_sentiment(self, conversation: List[Transcript]) -> str:
        """
        Analyze sentiment of conversation.
        
        Args:
            conversation: List of Transcript objects
            
        Returns:
            Sentiment string ("positive", "negative", or "neutral")
        """
        if not conversation:
            return "neutral"
        
        # Simple sentiment analysis based on keywords
        text = " ".join([t.text.lower() for t in conversation[-3:]])  # Last 3 messages
        
        positive_words = ["good", "great", "excellent", "thanks", "perfect", "love", "happy"]
        negative_words = ["bad", "terrible", "error", "problem", "issue", "hate", "angry", "frustrated"]
        
        positive_count = sum(1 for word in positive_words if word in text)
        negative_count = sum(1 for word in negative_words if word in text)
        
        if positive_count > negative_count:
            return "positive"
        elif negative_count > positive_count:
            return "negative"
        else:
            return "neutral"
    
    def detect_user_preferences(self, conversation: List[Transcript]) -> List[Dict[str, Any]]:
        """
        Detect user preferences from conversation.
        
        Args:
            conversation: List of Transcript objects
            
        Returns:
            List of detected preferences
        """
        preferences = []
        
        for transcript in conversation:
            text_lower = transcript.text.lower()
            
            # Detect preference indicators
            if "prefer" in text_lower or "like" in text_lower or "favorite" in text_lower:
                preferences.append({
                    "text": transcript.text,
                    "timestamp": transcript.timestamp,
                    "type": "preference"
                })
        
        return preferences
    
    def infer_user_intent(self, transcript: Transcript) -> str:
        """
        Infer user intent from transcript.
        
        Args:
            transcript: Transcript to analyze
            
        Returns:
            Intent string
        """
        text_lower = transcript.text.lower()
        
        # Check for different intent types
        if any(word in text_lower for word in self.question_words):
            return "question"
        elif any(word in text_lower for word in self.command_keywords.keys()):
            return "command"
        elif any(word in text_lower for word in self.need_indicators):
            return "request"
        elif any(word in text_lower for word in self.problem_indicators):
            return "problem_report"
        else:
            return "statement"
    
    def should_respond(self, transcript: Transcript) -> bool:
        """
        Determine if JARVIS should respond to transcript.
        
        Args:
            transcript: Transcript to evaluate
            
        Returns:
            True if should respond, False otherwise
        """
        # Always respond if relevant (commands, questions, needs, problems)
        text_lower = transcript.text.lower()
        
        # Check for JARVIS mentions
        if "jarvis" in text_lower:
            return True
        
        # Check for commands
        if any(word in text_lower for word in self.command_keywords.keys()):
            return True
        
        # Check for questions
        if any(word in text_lower for word in self.question_words) or "?" in transcript.text:
            return True
        
        # Check for needs
        if any(word in text_lower for word in self.need_indicators):
            return True
        
        # Check for problems
        if any(word in text_lower for word in self.problem_indicators):
            return True
        
        return False
    
    def generate_response(self, context: Context) -> str:
        """
        Generate response based on context.
        
        Args:
            context: Context object
            
        Returns:
            Response string
        """
        # Simple response generation
        if context.intent == "question":
            return "I can help you with that."
        elif context.intent == "command":
            return "Executing command."
        elif context.intent == "request":
            return "I'll take care of that."
        elif context.intent == "problem_report":
            return "I'm analyzing the problem."
        else:
            return "I'm listening."
    
    def interrupt_conversation(self, information: str):
        """
        Interrupt conversation with information.
        
        Args:
            information: Information to provide
        """
        logger.info(f"Interrupting with: {information}")
        # TODO: Implement voice output
    
    def provide_unsolicited_help(self, detected_need: Need):
        """
        Provide help without being asked.
        
        Args:
            detected_need: Detected Need object
        """
        logger.info(f"Providing unsolicited help for: {detected_need.description}")
        # TODO: Implement autonomous help
    
    def learn_from_conversation(self, conversation: List[Transcript]):
        """
        Learn from conversation history.
        
        Args:
            conversation: List of Transcript objects
        """
        # Extract context
        context = self.extract_context(conversation)
        
        # Detect preferences
        preferences = self.detect_user_preferences(conversation)
        
        # Update user profile (TODO: implement persistent storage)
        logger.info(f"Learning from conversation: {len(preferences)} preferences detected")
    
    def update_user_profile(self, insights: List[Dict[str, Any]]):
        """
        Update user profile with insights.
        
        Args:
            insights: List of insight dictionaries
        """
        # TODO: Implement persistent user profile storage
        logger.info(f"Updating user profile with {len(insights)} insights")
    
    def identify_automation_opportunities(self, conversation: List[Transcript]) -> List[Dict[str, Any]]:
        """
        Identify automation opportunities from conversation.
        
        Args:
            conversation: List of Transcript objects
            
        Returns:
            List of automation opportunities
        """
        opportunities = []
        
        for transcript in conversation:
            text_lower = transcript.text.lower()
            
            # Look for repetitive tasks
            if "always" in text_lower or "every time" in text_lower or "repeatedly" in text_lower:
                opportunities.append({
                    "text": transcript.text,
                    "type": "repetitive_task",
                    "timestamp": transcript.timestamp
                })
        
        return opportunities

    # ==================== Additional Methods for Test Compatibility ====================
    
    def start_monitoring(self, device_id: int = None) -> bool:
        """Begin audio capture."""
        try:
            log_info(f"Starting audio monitoring on device: {device_id or 'default'}")
            self.start_ambient_monitoring()
            return True
        except Exception as e:
            log_error(e, context={"method": "start_monitoring"})
            return False
    
    def transcribe_audio(self, audio_data: bytes) -> str:
        """Convert audio to text."""
        try:
            log_info("Transcribing audio")
            # TODO: Implement actual transcription
            return ""
        except Exception as e:
            log_error(e, context={"method": "transcribe_audio"})
            return ""
