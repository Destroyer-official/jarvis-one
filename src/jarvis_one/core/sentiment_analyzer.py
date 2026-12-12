"""
Sentiment Analyzer for JARVIS
Detects user emotional state and adjusts response style accordingly.
Uses TextBlob for lightweight sentiment analysis without requiring large model downloads.
"""

from dataclasses import dataclass
from typing import Optional
from textblob import TextBlob
import re


@dataclass
class ResponseStyle:
    """Defines how JARVIS should respond based on detected sentiment."""
    verbosity: str  # "concise", "normal", "detailed"
    tone: str  # "formal", "friendly", "technical", "empathetic"
    format: str  # "paragraph", "bullets", "code"


@dataclass
class Sentiment:
    """Represents the detected sentiment and confidence."""
    label: str  # "positive", "negative", "neutral", "stressed", "focused"
    score: float  # Polarity score from -1.0 to 1.0
    subjectivity: float  # Subjectivity score from 0.0 to 1.0
    response_style: ResponseStyle


class SentimentAnalyzer:
    """
    Analyzes user input to detect emotional state and determine appropriate response style.
    
    Uses TextBlob for sentiment analysis with additional heuristics for detecting
    stress and focus states based on linguistic patterns.
    """
    
    def __init__(self):
        """Initialize the sentiment analyzer."""
        # Keywords indicating stress or urgency
        self.stress_keywords = [
            'urgent', 'asap', 'quickly', 'hurry', 'emergency', 'critical',
            'immediately', 'now', 'fast', 'help', 'problem', 'issue', 'error',
            'broken', 'failing', 'stuck', 'frustrated', 'annoying'
        ]
        
        # Keywords indicating focused/technical work
        self.focus_keywords = [
            'debug', 'analyze', 'implement', 'code', 'function', 'algorithm',
            'optimize', 'refactor', 'test', 'deploy', 'configure', 'setup',
            'documentation', 'api', 'database', 'query'
        ]
        
        # Patterns indicating questions (user seeking information)
        self.question_patterns = [
            r'\?$',  # Ends with question mark
            r'^(what|how|why|when|where|who|which|can|could|would|should|is|are|do|does)',
        ]
    
    def analyze(self, text: str) -> Sentiment:
        """
        Analyze the sentiment of the given text.
        
        Args:
            text: User input text to analyze
            
        Returns:
            Sentiment object with label, scores, and recommended response style
        """
        if not text or not text.strip():
            return self._create_neutral_sentiment()
        
        # Use TextBlob for basic sentiment analysis
        blob = TextBlob(text.lower())
        polarity = blob.sentiment.polarity  # -1.0 to 1.0
        subjectivity = blob.sentiment.subjectivity  # 0.0 to 1.0
        
        # Check for stress indicators
        if self._is_stressed(text, polarity):
            label = "stressed"
            response_style = self._get_stressed_style()
        
        # Check for focused/technical state
        elif self._is_focused(text):
            label = "focused"
            response_style = self._get_focused_style()
        
        # Positive sentiment
        elif polarity > 0.3:
            label = "positive"
            response_style = self._get_positive_style()
        
        # Negative sentiment
        elif polarity < -0.3:
            label = "negative"
            response_style = self._get_negative_style()
        
        # Neutral sentiment
        else:
            label = "neutral"
            response_style = self._get_neutral_style()
        
        return Sentiment(
            label=label,
            score=polarity,
            subjectivity=subjectivity,
            response_style=response_style
        )
    
    def _is_stressed(self, text: str, polarity: float) -> bool:
        """
        Detect if user is stressed or in urgent need.
        
        Args:
            text: User input text
            polarity: Sentiment polarity score
            
        Returns:
            True if stress indicators are detected
        """
        text_lower = text.lower()
        
        # Check for stress keywords
        has_stress_keywords = any(keyword in text_lower for keyword in self.stress_keywords)
        
        # Check for multiple exclamation marks or all caps
        has_urgency_markers = '!!' in text or text.isupper() and len(text) > 10
        
        # Negative polarity combined with urgency
        is_urgent_negative = polarity < -0.2 and has_stress_keywords
        
        return has_stress_keywords or has_urgency_markers or is_urgent_negative
    
    def _is_focused(self, text: str) -> bool:
        """
        Detect if user is in focused/technical work mode.
        
        Args:
            text: User input text
            
        Returns:
            True if focus indicators are detected
        """
        text_lower = text.lower()
        
        # Check for technical/focus keywords
        has_focus_keywords = any(keyword in text_lower for keyword in self.focus_keywords)
        
        # Check for code-like patterns (contains brackets, semicolons, etc.)
        has_code_patterns = any(char in text for char in ['()', '{}', '[]', ';', '->'])
        
        return has_focus_keywords or has_code_patterns
    
    def _get_stressed_style(self) -> ResponseStyle:
        """Response style for stressed users - concise and direct."""
        return ResponseStyle(
            verbosity="concise",
            tone="empathetic",
            format="bullets"
        )
    
    def _get_focused_style(self) -> ResponseStyle:
        """Response style for focused users - efficient and technical."""
        return ResponseStyle(
            verbosity="normal",
            tone="technical",
            format="code"
        )
    
    def _get_positive_style(self) -> ResponseStyle:
        """Response style for positive sentiment - friendly and detailed."""
        return ResponseStyle(
            verbosity="detailed",
            tone="friendly",
            format="paragraph"
        )
    
    def _get_negative_style(self) -> ResponseStyle:
        """Response style for negative sentiment - empathetic and helpful."""
        return ResponseStyle(
            verbosity="normal",
            tone="empathetic",
            format="paragraph"
        )
    
    def _get_neutral_style(self) -> ResponseStyle:
        """Response style for neutral sentiment - balanced."""
        return ResponseStyle(
            verbosity="normal",
            tone="friendly",
            format="paragraph"
        )
    
    def _create_neutral_sentiment(self) -> Sentiment:
        """Create a neutral sentiment for empty or invalid input."""
        return Sentiment(
            label="neutral",
            score=0.0,
            subjectivity=0.0,
            response_style=self._get_neutral_style()
        )
    
    def get_response_style(self, sentiment: Sentiment) -> ResponseStyle:
        """
        Get the recommended response style for a given sentiment.
        
        Args:
            sentiment: Sentiment object from analyze()
            
        Returns:
            ResponseStyle object with verbosity, tone, and format recommendations
        """
        return sentiment.response_style
    
    def format_response_instructions(self, sentiment: Sentiment) -> str:
        """
        Generate instructions for the LLM based on detected sentiment.
        
        Args:
            sentiment: Sentiment object from analyze()
            
        Returns:
            String with formatting instructions for the LLM
        """
        style = sentiment.response_style
        
        instructions = []
        
        # Verbosity instructions
        if style.verbosity == "concise":
            instructions.append("Keep your response brief and to the point.")
        elif style.verbosity == "detailed":
            instructions.append("Provide a comprehensive and detailed response.")
        else:
            instructions.append("Provide a balanced response with appropriate detail.")
        
        # Tone instructions
        if style.tone == "empathetic":
            instructions.append("Use an understanding and supportive tone.")
        elif style.tone == "technical":
            instructions.append("Use precise technical language.")
        elif style.tone == "friendly":
            instructions.append("Use a warm and conversational tone.")
        elif style.tone == "formal":
            instructions.append("Use a professional and formal tone.")
        
        # Format instructions
        if style.format == "bullets":
            instructions.append("Format your response as bullet points when possible.")
        elif style.format == "code":
            instructions.append("Focus on code examples and technical details.")
        else:
            instructions.append("Use clear paragraphs to structure your response.")
        
        return " ".join(instructions)


# Example usage and testing
if __name__ == "__main__":
    analyzer = SentimentAnalyzer()
    
    # Test cases
    test_inputs = [
        "I'm really happy with how this is working!",
        "This is broken and I need help ASAP!",
        "Can you help me debug this function?",
        "What's the weather like today?",
        "I'm frustrated with this error message",
        "Implement a binary search algorithm",
    ]
    
    print("Sentiment Analysis Test Results:")
    print("=" * 60)
    
    for text in test_inputs:
        sentiment = analyzer.analyze(text)
        print(f"\nInput: {text}")
        print(f"Sentiment: {sentiment.label} (score: {sentiment.score:.2f})")
        print(f"Style: {sentiment.response_style.verbosity}, {sentiment.response_style.tone}, {sentiment.response_style.format}")
        print(f"Instructions: {analyzer.format_response_instructions(sentiment)}")
