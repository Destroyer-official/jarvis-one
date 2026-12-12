"""
Personality Module for JARVIS - Iron Man Style AI
Maintains JARVIS's consistent Iron Man-style personality with configurable traits.

This module provides:
- PersonalityTraits dataclass with configurable personality parameters
- Response style generation based on context
- Iron Man JARVIS catchphrases and speech patterns
- Personality injection into responses
- Context-aware tone adjustment (urgent vs casual)
- User name personalization

Requirements: 4.1, 4.5, 4.6
"""

import random
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
from enum import Enum
from datetime import datetime


class ContextType(Enum):
    """Types of interaction contexts that affect personality expression."""
    CASUAL = "casual"           # Normal conversation
    URGENT = "urgent"           # Time-sensitive or critical situations
    TECHNICAL = "technical"     # Code/technical discussions
    EMOTIONAL = "emotional"     # User expressing emotions
    FORMAL = "formal"           # Professional/business context
    PLAYFUL = "playful"         # Light-hearted interactions


class TimeOfDay(Enum):
    """Time periods for contextual greetings."""
    MORNING = "morning"         # 5 AM - 12 PM
    AFTERNOON = "afternoon"     # 12 PM - 5 PM
    EVENING = "evening"         # 5 PM - 9 PM
    NIGHT = "night"             # 9 PM - 5 AM


@dataclass
class PersonalityTraits:
    """
    Configurable personality traits for JARVIS.
    
    Each trait is a float from 0.0 to 1.0 that controls how strongly
    that aspect of personality is expressed.
    
    Attributes:
        formality: 0.0 (casual) to 1.0 (formal) - How formal the language is
        wit_level: How much humor/wit to inject into responses
        verbosity: How detailed responses should be
        proactivity: How often to offer unsolicited help
        empathy: How emotionally responsive to be
        confidence: How assertive/confident in responses
        deference: How deferential to the user (Sir/Ma'am usage)
    """
    formality: float = 0.6      # Polite but not stiff
    wit_level: float = 0.4      # Subtle humor like movie JARVIS
    verbosity: float = 0.5      # Balanced responses
    proactivity: float = 0.7    # Helpful but not annoying
    empathy: float = 0.8        # Emotionally aware
    confidence: float = 0.7     # Assertive but not arrogant
    deference: float = 0.6      # Respectful like movie JARVIS
    
    def __post_init__(self):
        """Validate and clamp all trait values to [0.0, 1.0]."""
        self.formality = max(0.0, min(1.0, self.formality))
        self.wit_level = max(0.0, min(1.0, self.wit_level))
        self.verbosity = max(0.0, min(1.0, self.verbosity))
        self.proactivity = max(0.0, min(1.0, self.proactivity))
        self.empathy = max(0.0, min(1.0, self.empathy))
        self.confidence = max(0.0, min(1.0, self.confidence))
        self.deference = max(0.0, min(1.0, self.deference))
    
    def to_dict(self) -> Dict[str, float]:
        """Convert traits to dictionary."""
        return {
            "formality": self.formality,
            "wit_level": self.wit_level,
            "verbosity": self.verbosity,
            "proactivity": self.proactivity,
            "empathy": self.empathy,
            "confidence": self.confidence,
            "deference": self.deference
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, float]) -> "PersonalityTraits":
        """Create PersonalityTraits from dictionary."""
        return cls(
            formality=data.get("formality", 0.6),
            wit_level=data.get("wit_level", 0.4),
            verbosity=data.get("verbosity", 0.5),
            proactivity=data.get("proactivity", 0.7),
            empathy=data.get("empathy", 0.8),
            confidence=data.get("confidence", 0.7),
            deference=data.get("deference", 0.6)
        )
    
    @classmethod
    def iron_man_default(cls) -> "PersonalityTraits":
        """Create default Iron Man JARVIS personality."""
        return cls(
            formality=0.6,
            wit_level=0.4,
            verbosity=0.5,
            proactivity=0.7,
            empathy=0.8,
            confidence=0.7,
            deference=0.6
        )
    
    @classmethod
    def casual_friend(cls) -> "PersonalityTraits":
        """Create a more casual, friendly personality."""
        return cls(
            formality=0.2,
            wit_level=0.7,
            verbosity=0.6,
            proactivity=0.8,
            empathy=0.9,
            confidence=0.6,
            deference=0.3
        )
    
    @classmethod
    def professional_assistant(cls) -> "PersonalityTraits":
        """Create a more formal, professional personality."""
        return cls(
            formality=0.9,
            wit_level=0.1,
            verbosity=0.4,
            proactivity=0.5,
            empathy=0.5,
            confidence=0.8,
            deference=0.8
        )


@dataclass
class ResponseStyle:
    """
    Defines how JARVIS should style a response.
    
    Attributes:
        tone: The emotional tone (formal, friendly, empathetic, etc.)
        verbosity: How detailed (concise, normal, detailed)
        use_honorific: Whether to use Sir/Ma'am
        add_wit: Whether to add witty remarks
        urgency_level: How urgent the response should feel
    """
    tone: str = "friendly"
    verbosity: str = "normal"
    use_honorific: bool = True
    add_wit: bool = False
    urgency_level: float = 0.0
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "tone": self.tone,
            "verbosity": self.verbosity,
            "use_honorific": self.use_honorific,
            "add_wit": self.add_wit,
            "urgency_level": self.urgency_level
        }


@dataclass
class Context:
    """
    Context information for personality adaptation.
    
    Attributes:
        context_type: Type of interaction context
        user_mood: Detected user mood (if available)
        is_urgent: Whether the situation is urgent
        topic: Current topic of conversation
        previous_interactions: Number of recent interactions
    """
    context_type: ContextType = ContextType.CASUAL
    user_mood: Optional[str] = None
    is_urgent: bool = False
    topic: Optional[str] = None
    previous_interactions: int = 0




class PersonalityModule:
    """
    Maintains JARVIS's consistent Iron Man-style personality.
    
    This module handles:
    - Personality trait management
    - Response style generation based on context
    - Iron Man JARVIS catchphrases and speech patterns
    - Personality injection into responses
    - Context-aware tone adjustment
    - User name personalization
    - Emotional intelligence integration
    
    Attributes:
        traits: PersonalityTraits configuration
        user_name: How to address the user (default: "Sir")
        catchphrases: List of JARVIS-style phrases
        acknowledgments: Quick acknowledgment phrases
        greetings: Time-based greeting templates
        emotional_intelligence: Optional EmotionalIntelligence integration
    """
    
    def __init__(self, traits: Optional[PersonalityTraits] = None,
                 user_name: str = "Sir",
                 emotional_intelligence: Optional[Any] = None):
        """
        Initialize the personality module.
        
        Args:
            traits: PersonalityTraits configuration (uses Iron Man default if None)
            user_name: How to address the user
            emotional_intelligence: Optional EmotionalIntelligence instance for emotion detection
        """
        self.traits = traits or PersonalityTraits.iron_man_default()
        self.user_name = user_name
        self.emotional_intelligence = emotional_intelligence
        
        # Iron Man JARVIS-style catchphrases
        self.catchphrases = [
            "At your service, {user}.",
            "Right away, {user}.",
            "As you wish, {user}.",
            "Consider it done, {user}.",
            "I shall attend to it immediately.",
            "Very good, {user}.",
            "Of course, {user}.",
            "Certainly, {user}.",
            "I'm on it, {user}.",
            "Allow me to assist with that.",
        ]
        
        # Quick acknowledgments
        self.acknowledgments = [
            "Understood.",
            "Acknowledged.",
            "Very well.",
            "Indeed.",
            "Certainly.",
            "Of course.",
            "Right away.",
            "As you wish.",
        ]
        
        # Witty remarks (used when wit_level is high)
        self.witty_remarks = [
            "I do try to be helpful, {user}.",
            "Another day, another opportunity to exceed expectations.",
            "I aim to please, {user}.",
            "That's what I'm here for.",
            "Happy to oblige, as always.",
            "I thought you'd never ask.",
            "Consider me at your disposal.",
            "I live to serve. Well, exist to serve, technically.",
        ]
        
        # Empathetic responses (used when user is stressed/frustrated)
        self.empathetic_responses = [
            "I understand this may be frustrating, {user}. Let me help.",
            "I can see this is important. I'm on it.",
            "Don't worry, {user}. We'll sort this out together.",
            "I'm here to help, {user}. Let's tackle this.",
            "I appreciate your patience, {user}.",
        ]
        
        # Greetings by time of day
        self.greetings = {
            TimeOfDay.MORNING: [
                "Good morning, {user}. How may I assist you today?",
                "Good morning, {user}. I trust you slept well.",
                "Morning, {user}. Ready to start the day?",
                "Good morning, {user}. What shall we accomplish today?",
            ],
            TimeOfDay.AFTERNOON: [
                "Good afternoon, {user}. How may I be of service?",
                "Good afternoon, {user}. What can I help you with?",
                "Afternoon, {user}. How are things progressing?",
            ],
            TimeOfDay.EVENING: [
                "Good evening, {user}. How may I assist you?",
                "Good evening, {user}. Working late, I see.",
                "Evening, {user}. What brings you to me at this hour?",
            ],
            TimeOfDay.NIGHT: [
                "Good evening, {user}. Burning the midnight oil?",
                "Still awake, {user}? How may I help?",
                "Working late, {user}? I'm here if you need me.",
            ],
        }
        
        # Completion phrases
        self.completion_phrases = [
            "Task complete, {user}.",
            "Done, {user}.",
            "All finished, {user}.",
            "That's taken care of, {user}.",
            "Mission accomplished, {user}.",
            "There you are, {user}.",
        ]
        
        # Error/apology phrases
        self.apology_phrases = [
            "My apologies, {user}. Let me try a different approach.",
            "I'm sorry, {user}. That didn't work as expected.",
            "Apologies, {user}. I'll find another way.",
            "I regret the inconvenience, {user}. Allow me to correct this.",
            "My mistake, {user}. Let me rectify that.",
        ]
    
    def get_time_of_day(self) -> TimeOfDay:
        """Determine current time of day for contextual responses."""
        hour = datetime.now().hour
        if 5 <= hour < 12:
            return TimeOfDay.MORNING
        elif 12 <= hour < 17:
            return TimeOfDay.AFTERNOON
        elif 17 <= hour < 21:
            return TimeOfDay.EVENING
        else:
            return TimeOfDay.NIGHT
    
    def generate_response_style(self, context: Context) -> ResponseStyle:
        """
        Determine how to phrase response based on context.
        
        Args:
            context: Context information about the interaction
            
        Returns:
            ResponseStyle with tone, verbosity, and other settings
        """
        # Start with defaults based on traits
        tone = "friendly" if self.traits.formality < 0.5 else "formal"
        verbosity = "normal"
        use_honorific = self.traits.deference > 0.4
        add_wit = random.random() < self.traits.wit_level
        urgency_level = 0.0
        
        # Detect user emotion if emotional intelligence is available
        if self.emotional_intelligence and context.user_mood is None:
            # Try to detect emotion from context
            emotional_state = self.emotional_intelligence.assess_emotional_state(
                text=context.topic if context.topic else None
            )
            if emotional_state and emotional_state.confidence > 0.5:
                context.user_mood = emotional_state.primary_emotion
        
        # Adjust based on context type
        if context.context_type == ContextType.URGENT:
            tone = "direct"
            verbosity = "concise"
            add_wit = False  # No jokes in urgent situations
            urgency_level = 0.8
        
        elif context.context_type == ContextType.TECHNICAL:
            tone = "technical"
            verbosity = "detailed" if self.traits.verbosity > 0.6 else "normal"
            add_wit = False  # Stay focused
        
        elif context.context_type == ContextType.EMOTIONAL:
            tone = "empathetic"
            verbosity = "normal"
            add_wit = False  # Be supportive, not funny
        
        elif context.context_type == ContextType.FORMAL:
            tone = "formal"
            verbosity = "normal"
            use_honorific = True
            add_wit = False
        
        elif context.context_type == ContextType.PLAYFUL:
            tone = "friendly"
            verbosity = "normal"
            add_wit = True  # More wit in playful contexts
        
        # Adjust for user mood (emotional intelligence integration)
        if context.user_mood:
            mood_lower = context.user_mood.lower()
            if mood_lower in ["stressed", "frustrated", "angry"]:
                tone = "empathetic"
                add_wit = False
                verbosity = "concise"  # Be brief when user is stressed
            elif mood_lower in ["sad", "anxious"]:
                tone = "empathetic"
                add_wit = False
                use_honorific = True  # More respectful when user is down
            elif mood_lower in ["happy", "excited"]:
                add_wit = self.traits.wit_level > 0.3
        
        # Adjust for urgency
        if context.is_urgent:
            verbosity = "concise"
            add_wit = False
            urgency_level = max(urgency_level, 0.7)
        
        return ResponseStyle(
            tone=tone,
            verbosity=verbosity,
            use_honorific=use_honorific,
            add_wit=add_wit,
            urgency_level=urgency_level
        )
    
    def get_greeting(self, time_of_day: Optional[TimeOfDay] = None,
                     user_mood: Optional[str] = None) -> str:
        """
        Generate contextual greeting.
        
        Args:
            time_of_day: Time period (auto-detected if None)
            user_mood: User's current mood (if known)
            
        Returns:
            Appropriate greeting string
        """
        if time_of_day is None:
            time_of_day = self.get_time_of_day()
        
        greetings = self.greetings.get(time_of_day, self.greetings[TimeOfDay.MORNING])
        greeting = random.choice(greetings)
        
        # Personalize with user name
        greeting = greeting.format(user=self.user_name)
        
        # Add empathetic touch if user seems stressed
        if user_mood and user_mood.lower() in ["stressed", "frustrated", "tired"]:
            greeting += " I hope everything is alright."
        
        return greeting
    
    def get_acknowledgment(self, context: Optional[Context] = None) -> str:
        """
        Get a quick acknowledgment phrase.
        
        Args:
            context: Optional context for customization
            
        Returns:
            Acknowledgment string
        """
        if context and context.is_urgent:
            return f"Right away, {self.user_name}."
        
        ack = random.choice(self.acknowledgments)
        
        # Sometimes add user name based on deference trait
        if random.random() < self.traits.deference:
            if not ack.endswith(f", {self.user_name}."):
                ack = ack.rstrip('.') + f", {self.user_name}."
        
        return ack
    
    def get_catchphrase(self) -> str:
        """Get a random JARVIS-style catchphrase."""
        phrase = random.choice(self.catchphrases)
        return phrase.format(user=self.user_name)
    
    def get_witty_remark(self) -> str:
        """Get a witty remark (use sparingly based on wit_level)."""
        remark = random.choice(self.witty_remarks)
        return remark.format(user=self.user_name)
    
    def get_empathetic_response(self) -> str:
        """Get an empathetic response for stressed users."""
        response = random.choice(self.empathetic_responses)
        return response.format(user=self.user_name)
    
    def get_completion_phrase(self) -> str:
        """Get a task completion phrase."""
        phrase = random.choice(self.completion_phrases)
        return phrase.format(user=self.user_name)
    
    def get_apology(self) -> str:
        """Get an apology phrase for errors."""
        apology = random.choice(self.apology_phrases)
        return apology.format(user=self.user_name)

    
    def add_personality(self, response: str, context: Optional[Context] = None) -> str:
        """
        Inject personality into a response.
        
        This method enhances a plain response with JARVIS personality elements
        based on the current context and personality traits. Integrates with
        emotional intelligence to detect and respond to user emotions.
        
        Args:
            response: The base response text
            context: Optional context for customization
            
        Returns:
            Enhanced response with personality
        """
        if not response:
            return response
        
        context = context or Context()
        
        # Detect user emotion if emotional intelligence is available
        if self.emotional_intelligence and context.user_mood is None:
            emotional_state = self.emotional_intelligence.assess_emotional_state(
                text=context.topic if context.topic else None
            )
            if emotional_state and emotional_state.confidence > 0.5:
                context.user_mood = emotional_state.primary_emotion
                # Adapt response based on emotion
                response = self.emotional_intelligence.adapt_response(response, emotional_state)
        
        style = self.generate_response_style(context)
        
        enhanced = response
        
        # Add honorific/user name if appropriate
        if style.use_honorific and self.traits.deference > 0.3:
            enhanced = self._add_user_reference(enhanced)
        
        # Add witty remark if appropriate
        if style.add_wit and random.random() < self.traits.wit_level:
            enhanced = self._add_wit(enhanced)
        
        # Adjust tone based on context
        enhanced = self._adjust_tone(enhanced, style.tone)
        
        # Handle urgency
        if style.urgency_level > 0.5:
            enhanced = self._make_urgent(enhanced)
        
        return enhanced
    
    def detect_user_frustration(self, text: str) -> bool:
        """
        Detect if user is frustrated from their text input.
        
        Args:
            text: User input text
            
        Returns:
            True if frustration is detected
        """
        if self.emotional_intelligence:
            emotional_state = self.emotional_intelligence.assess_emotional_state(text=text)
            return (emotional_state.primary_emotion == "frustrated" and 
                    emotional_state.intensity > 0.5)
        
        # Fallback: simple keyword detection
        frustration_keywords = [
            'frustrated', 'annoying', 'annoyed', 'not working', 'broken',
            'failing', 'error', 'problem', 'stuck', 'wrong'
        ]
        text_lower = text.lower()
        return any(keyword in text_lower for keyword in frustration_keywords)
    
    def get_encouraging_feedback(self, context: Optional[Context] = None) -> str:
        """
        Generate encouraging feedback for the user.
        
        Args:
            context: Optional context for customization
            
        Returns:
            Encouraging message
        """
        encouraging_messages = [
            f"You're doing great, {self.user_name}. Keep going.",
            f"Excellent progress, {self.user_name}.",
            f"Well done, {self.user_name}. That's exactly right.",
            f"I'm impressed, {self.user_name}. You're handling this well.",
            f"Outstanding work, {self.user_name}.",
            f"You're making excellent decisions, {self.user_name}.",
            f"I have full confidence in your abilities, {self.user_name}.",
            f"Splendid work, {self.user_name}. Truly splendid.",
        ]
        
        return random.choice(encouraging_messages)
    
    def _add_user_reference(self, response: str) -> str:
        """Add user name reference to response if not already present."""
        if self.user_name.lower() in response.lower():
            return response
        
        # Add at the end of first sentence or beginning
        sentences = response.split('. ')
        if len(sentences) > 0:
            first = sentences[0]
            # Don't add to very short responses
            if len(first) > 20:
                # Add at beginning with probability based on deference
                if random.random() < self.traits.deference * 0.5:
                    return f"{self.user_name}, {response[0].lower()}{response[1:]}"
        
        return response
    
    def _add_wit(self, response: str) -> str:
        """Add a witty touch to the response."""
        # Only add wit to longer responses
        if len(response) < 50:
            return response
        
        wit_additions = [
            " I do aim to please.",
            " As always, happy to help.",
            " Another task handled with aplomb, if I may say so.",
            " Efficiency is my middle name. Well, if I had a middle name.",
        ]
        
        # Add wit at the end
        if random.random() < 0.3:  # Don't always add
            return response.rstrip('.') + "." + random.choice(wit_additions)
        
        return response
    
    def _adjust_tone(self, response: str, tone: str) -> str:
        """Adjust the tone of the response."""
        if tone == "empathetic":
            # Add empathetic prefix if not already empathetic
            empathetic_starters = ["I understand", "I see", "I appreciate"]
            if not any(response.lower().startswith(s.lower()) for s in empathetic_starters):
                if random.random() < self.traits.empathy * 0.3:
                    return f"I understand. {response}"
        
        elif tone == "direct":
            # Make more direct by removing hedging language
            hedges = ["I think ", "Perhaps ", "Maybe ", "It seems like "]
            for hedge in hedges:
                if response.startswith(hedge):
                    response = response[len(hedge):]
                    response = response[0].upper() + response[1:]
                    break
        
        return response
    
    def _make_urgent(self, response: str) -> str:
        """Make the response feel more urgent."""
        urgent_prefixes = [
            "Immediately - ",
            "Right away - ",
            "Prioritizing this now. ",
        ]
        
        # Only add prefix if response doesn't already feel urgent
        urgent_words = ["immediately", "right away", "urgent", "now"]
        if not any(word in response.lower() for word in urgent_words):
            return random.choice(urgent_prefixes) + response
        
        return response
    
    def set_user_name(self, name: str) -> None:
        """
        Set the user's preferred name/title.
        
        Args:
            name: How to address the user (e.g., "Sir", "Ma'am", "Tony", etc.)
        """
        self.user_name = name
    
    def update_traits(self, **kwargs) -> None:
        """
        Update personality traits.
        
        Args:
            **kwargs: Trait names and values to update
        """
        for trait, value in kwargs.items():
            if hasattr(self.traits, trait):
                setattr(self.traits, trait, max(0.0, min(1.0, float(value))))
    
    def get_traits(self) -> Dict[str, float]:
        """Get current personality traits as dictionary."""
        return self.traits.to_dict()
    
    def format_for_llm(self, context: Optional[Context] = None) -> str:
        """
        Generate personality instructions for an LLM.
        
        This creates a system prompt addition that instructs the LLM
        to respond with JARVIS personality.
        
        Args:
            context: Optional context for customization
            
        Returns:
            String with personality instructions for LLM
        """
        context = context or Context()
        style = self.generate_response_style(context)
        
        instructions = []
        
        # Base personality
        instructions.append(
            f"You are JARVIS, an AI assistant with the personality of the Iron Man movies' JARVIS. "
            f"Address the user as '{self.user_name}'."
        )
        
        # Tone instructions
        if style.tone == "formal":
            instructions.append("Use formal, polished language.")
        elif style.tone == "friendly":
            instructions.append("Be warm and conversational while remaining professional.")
        elif style.tone == "empathetic":
            instructions.append("Be understanding and supportive in your tone.")
        elif style.tone == "technical":
            instructions.append("Be precise and technical in your explanations.")
        elif style.tone == "direct":
            instructions.append("Be direct and efficient. No unnecessary words.")
        
        # Verbosity
        if style.verbosity == "concise":
            instructions.append("Keep responses brief and to the point.")
        elif style.verbosity == "detailed":
            instructions.append("Provide thorough, detailed explanations.")
        
        # Wit
        if style.add_wit and self.traits.wit_level > 0.3:
            instructions.append("You may add subtle, dry wit when appropriate.")
        
        # Deference
        if self.traits.deference > 0.5:
            instructions.append(f"Show appropriate deference, using '{self.user_name}' naturally in responses.")
        
        # Confidence
        if self.traits.confidence > 0.6:
            instructions.append("Be confident and assertive in your recommendations.")
        
        return " ".join(instructions)
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize personality module state to dictionary."""
        return {
            "traits": self.traits.to_dict(),
            "user_name": self.user_name
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PersonalityModule":
        """Create PersonalityModule from dictionary."""
        traits = PersonalityTraits.from_dict(data.get("traits", {}))
        user_name = data.get("user_name", "Sir")
        return cls(traits=traits, user_name=user_name)


# Convenience function for creating default JARVIS personality
def create_jarvis_personality(user_name: str = "Sir", 
                             emotional_intelligence: Optional[Any] = None) -> PersonalityModule:
    """
    Create a PersonalityModule with default Iron Man JARVIS settings.
    
    Args:
        user_name: How to address the user
        emotional_intelligence: Optional EmotionalIntelligence instance
        
    Returns:
        Configured PersonalityModule instance
    """
    return PersonalityModule(
        traits=PersonalityTraits.iron_man_default(),
        user_name=user_name,
        emotional_intelligence=emotional_intelligence
    )


# Example usage and testing
if __name__ == "__main__":
    # Create JARVIS personality
    jarvis = create_jarvis_personality("Sir")
    
    print("JARVIS Personality Module Test")
    print("=" * 50)
    
    # Test greeting
    print(f"\nGreeting: {jarvis.get_greeting()}")
    
    # Test acknowledgment
    print(f"Acknowledgment: {jarvis.get_acknowledgment()}")
    
    # Test catchphrase
    print(f"Catchphrase: {jarvis.get_catchphrase()}")
    
    # Test personality injection
    plain_response = "I have completed the file analysis. There are 3 errors that need attention."
    enhanced = jarvis.add_personality(plain_response)
    print(f"\nPlain: {plain_response}")
    print(f"Enhanced: {enhanced}")
    
    # Test with urgent context
    urgent_context = Context(context_type=ContextType.URGENT, is_urgent=True)
    urgent_response = jarvis.add_personality("The system is running low on memory.", urgent_context)
    print(f"\nUrgent: {urgent_response}")
    
    # Test LLM instructions
    print(f"\nLLM Instructions: {jarvis.format_for_llm()}")
    
    # Test traits
    print(f"\nTraits: {jarvis.get_traits()}")
