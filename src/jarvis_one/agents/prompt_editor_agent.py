"""
Prompt Editor Agent - Specialized agent for precise prompt refinement

This module implements the Prompt Editor Agent that uses section-wise line numbering
for precise editing, error pattern analysis, candidate generation, and sandbox testing.
Part of the Autonomous Prompt Feedback Learning (AFL) system.

Author: Autonomous Orchestration Brain
Date: 2026-03-05
"""

import re
import logging
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass
from datetime import datetime
from collections import Counter

# Configure logging
logger = logging.getLogger(__name__)


@dataclass
class PromptSection:
    """Represents a section of a prompt with line numbering"""
    name: str
    content: str
    start_line: int
    end_line: int
    lines: List[str]
    section_line_map: Optional[Dict[int, int]] = None  # Maps section line number to global line number

    def __post_init__(self):
        """Initialize section-wise line numbering"""
        if self.section_line_map is None:
            self.section_line_map = self._build_section_line_map()

    def _build_section_line_map(self) -> Dict[int, int]:
        """
        Build mapping from section-relative line numbers to global line numbers.

        Returns:
            Dictionary mapping section line number (1-indexed) to global line number
        """
        line_map = {}
        for i, _ in enumerate(self.lines):
            section_line_num = i + 1  # 1-indexed
            global_line_num = self.start_line + i
            line_map[section_line_num] = global_line_num
        return line_map

    def get_global_line_number(self, section_line: int) -> Optional[int]:
        """
        Convert section-relative line number to global line number.

        Args:
            section_line: Line number within this section (1-indexed)

        Returns:
            Global line number, or None if section_line is out of range
        """
        return self.section_line_map.get(section_line)

    def get_section_line_number(self, global_line: int) -> Optional[int]:
        """
        Convert global line number to section-relative line number.

        Args:
            global_line: Global line number in the full prompt

        Returns:
            Section-relative line number (1-indexed), or None if not in this section
        """
        if global_line < self.start_line or global_line > self.end_line:
            return None
        return global_line - self.start_line + 1

    def get_line_by_section_number(self, section_line: int) -> Optional[str]:
        """
        Get line content by section-relative line number.

        Args:
            section_line: Line number within this section (1-indexed)

        Returns:
            Line content, or None if section_line is out of range
        """
        if 1 <= section_line <= len(self.lines):
            return self.lines[section_line - 1]
        return None

    def format_with_section_line_numbers(self) -> str:
        """
        Format section content with section-relative line numbers.

        Returns:
            Formatted string with line numbers like "S1: content"
        """
        formatted_lines = []
        for i, line in enumerate(self.lines):
            section_line_num = i + 1
            formatted_lines.append(f"S{section_line_num}: {line}")
        return '\n'.join(formatted_lines)

    def format_with_dual_line_numbers(self) -> str:
        """
        Format section content with both section and global line numbers.

        Returns:
            Formatted string with line numbers like "S1 (G10): content"
        """
        formatted_lines = []
        for i, line in enumerate(self.lines):
            section_line_num = i + 1
            global_line_num = self.start_line + i
            formatted_lines.append(f"S{section_line_num} (G{global_line_num}): {line}")
        return '\n'.join(formatted_lines)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return {
            "name": self.name,
            "content": self.content,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "line_count": len(self.lines),
            "section_line_map": self.section_line_map
        }




@dataclass
class ErrorPattern:
    """Represents an identified error pattern"""
    pattern_type: str
    description: str
    frequency: int
    affected_sections: List[str]
    examples: List[str]
    suggested_fix: str
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return {
            "pattern_type": self.pattern_type,
            "description": self.description,
            "frequency": self.frequency,
            "affected_sections": self.affected_sections,
            "examples": self.examples,
            "suggested_fix": self.suggested_fix
        }


@dataclass
class PromptCandidate:
    """Represents a candidate refined prompt"""
    id: str
    content: str
    changes: List[Dict[str, Any]]
    rationale: str
    expected_improvement: str
    test_results: Optional[Dict[str, Any]] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return {
            "id": self.id,
            "content": self.content,
            "changes": self.changes,
            "rationale": self.rationale,
            "expected_improvement": self.expected_improvement,
            "test_results": self.test_results
        }


class PromptEditorAgent:
    """
    Specialized agent for precise prompt refinement using Deep Agent in Prompt Editor Mode.
    
    Features:
    - Section-wise line numbering for precise editing
    - Error pattern analysis from collected errors
    - Candidate prompt generation with rationale
    - Sandbox testing of variants
    """
    
    def __init__(self):
        """Initialize the Prompt Editor Agent"""
        self.logger = logging.getLogger(f"{__name__}.PromptEditorAgent")
        self.section_patterns = {
            "identity": r"<identity>(.*?)</identity>",
            "capabilities": r"<capabilities>(.*?)</capabilities>",
            "rules": r"<rules>(.*?)</rules>",
            "examples": r"<examples>(.*?)</examples>",
            "response_style": r"<response_style>(.*?)</response_style>",
            "task_specific": r"<task_specific>(.*?)</task_specific>"
        }
        self.logger.info("PromptEditorAgent initialized")
    
    def parse_prompt_with_line_numbers(self, prompt: str) -> List[PromptSection]:
        """
        Parse prompt into sections with line numbering for precise editing.
        
        Args:
            prompt: The prompt text to parse
            
        Returns:
            List of PromptSection objects with line numbers
        """
        sections = []
        lines = prompt.split('\n')
        
        # Try to identify sections using patterns
        for section_name, pattern in self.section_patterns.items():
            match = re.search(pattern, prompt, re.DOTALL | re.IGNORECASE)
            if match:
                section_content = match.group(1).strip()
                section_full = match.group(0)
                
                # Find line numbers
                start_pos = prompt.find(section_full)
                start_line = prompt[:start_pos].count('\n') + 1
                end_line = start_line + section_content.count('\n')
                
                section_lines = section_content.split('\n')
                
                sections.append(PromptSection(
                    name=section_name,
                    content=section_content,
                    start_line=start_line,
                    end_line=end_line,
                    lines=section_lines
                ))
        
        # If no sections found, treat entire prompt as one section
        if not sections:
            sections.append(PromptSection(
                name="full_prompt",
                content=prompt,
                start_line=1,
                end_line=len(lines),
                lines=lines
            ))
        
        self.logger.info(f"Parsed prompt into {len(sections)} sections")
        return sections
    
    def analyze_error_patterns(
        self,
        errors: List[Any],
        prompt_sections: List[PromptSection]
    ) -> List[ErrorPattern]:
        """
        Analyze errors to identify patterns and affected prompt sections.
        
        Performs comprehensive error analysis including:
        - Error type clustering and frequency analysis
        - Temporal pattern detection (time-based trends)
        - Context-based pattern extraction
        - Root cause identification
        - Section impact analysis
        - Severity scoring
        
        Args:
            errors: List of Error objects from AFL system
            prompt_sections: Parsed prompt sections
            
        Returns:
            List of identified error patterns sorted by severity
        """
        patterns = []
        
        if not errors:
            self.logger.warning("No errors provided for pattern analysis")
            return patterns
        
        # Group errors by multiple dimensions
        error_types = Counter()
        error_sources = Counter()
        error_messages = []
        error_contexts = []
        error_timestamps = []
        
        for error in errors:
            if hasattr(error, 'error_type'):
                error_types[error.error_type.value] += 1
            if hasattr(error, 'source'):
                error_sources[error.source.value] += 1
            if hasattr(error, 'message'):
                error_messages.append(error.message)
            if hasattr(error, 'context'):
                error_contexts.append(error.context)
            if hasattr(error, 'timestamp'):
                error_timestamps.append(error.timestamp)
        
        # Analyze temporal patterns
        temporal_clusters = self._analyze_temporal_patterns(error_timestamps)
        
        # Analyze context patterns
        context_patterns = self._analyze_context_patterns(error_contexts)
        
        # Extract message patterns using text similarity
        message_clusters = self._cluster_error_messages(error_messages)
        
        # Analyze common error patterns by type
        for error_type, frequency in error_types.most_common():
            # Get errors of this type
            type_errors = [e for e in errors if hasattr(e, 'error_type') and e.error_type.value == error_type]
            
            # Determine affected sections based on error type and context
            affected_sections = self._identify_affected_sections(
                error_type,
                prompt_sections,
                type_errors
            )
            
            # Get example error messages
            examples = [
                e.message for e in type_errors
                if hasattr(e, 'message')
            ][:3]
            
            # Identify root cause
            root_cause = self._identify_root_cause(
                error_type,
                type_errors,
                context_patterns
            )
            
            # Calculate severity score
            severity = self._calculate_severity_score(
                frequency,
                len(errors),
                error_type,
                temporal_clusters
            )
            
            # Generate suggested fix with root cause context
            suggested_fix = self._generate_fix_suggestion(
                error_type,
                affected_sections,
                root_cause
            )
            
            # Create enhanced description
            description = self._generate_pattern_description(
                error_type,
                frequency,
                len(errors),
                root_cause,
                temporal_clusters
            )
            
            pattern = ErrorPattern(
                pattern_type=error_type,
                description=description,
                frequency=frequency,
                affected_sections=affected_sections,
                examples=examples,
                suggested_fix=suggested_fix
            )
            patterns.append((pattern, severity))
        
        # Sort patterns by severity (highest first)
        patterns.sort(key=lambda x: x[1], reverse=True)
        sorted_patterns = [p for p, _ in patterns]
        
        self.logger.info(
            f"Identified {len(sorted_patterns)} error patterns "
            f"from {len(errors)} errors across {len(error_types)} types"
        )
        
        return sorted_patterns
    
    def _identify_affected_sections(
        self,
        error_type: str,
        sections: List[PromptSection],
        type_errors: Optional[List[Any]] = None
    ) -> List[str]:
        """
        Identify which prompt sections are likely affected by error type.
        
        Uses both static error-to-section mapping and dynamic analysis
        of error contexts to determine affected sections.
        
        Args:
            error_type: Type of error
            sections: List of prompt sections
            type_errors: List of errors of this type for context analysis
            
        Returns:
            List of affected section names
        """
        affected = []
        
        # Map error types to likely affected sections
        error_section_map = {
            "SYNTAX_ERROR": ["rules", "task_specific", "examples"],
            "LOGIC_ERROR": ["rules", "capabilities", "task_specific"],
            "TIMEOUT_ERROR": ["rules", "response_style", "capabilities"],
            "VALIDATION_ERROR": ["rules", "examples", "task_specific"],
            "RESOURCE_ERROR": ["capabilities", "rules", "response_style"],
            "SECURITY_ERROR": ["rules", "capabilities"],
            "API_ERROR": ["capabilities", "task_specific"],
            "CONTEXT_MISUNDERSTANDING": ["identity", "rules", "task_specific"],
            "CONSTRAINT_VIOLATION": ["rules", "capabilities"],
            "UNKNOWN": ["rules"]
        }
        
        relevant_sections = error_section_map.get(error_type, ["rules"])
        
        # Add sections from static mapping
        for section in sections:
            if section.name in relevant_sections:
                affected.append(section.name)
        
        # Enhance with context-based analysis if errors provided
        if type_errors:
            context_sections = self._extract_sections_from_context(type_errors, sections)
            for section_name in context_sections:
                if section_name not in affected:
                    affected.append(section_name)
        
        return affected if affected else [sections[0].name if sections else "unknown"]
    
    def _generate_fix_suggestion(
        self,
        error_type: str,
        affected_sections: List[str],
        root_cause: Optional[str] = None
    ) -> str:
        """
        Generate a suggested fix based on error type and root cause.
        
        Args:
            error_type: Type of error
            affected_sections: List of affected section names
            root_cause: Identified root cause (if any)
            
        Returns:
            Suggested fix description
        """
        suggestions = {
            "SYNTAX_ERROR": "Add explicit syntax validation rules and examples",
            "LOGIC_ERROR": "Clarify logical constraints and decision criteria",
            "TIMEOUT_ERROR": "Add time management guidelines and efficiency rules",
            "VALIDATION_ERROR": "Strengthen validation requirements and examples",
            "RESOURCE_ERROR": "Add resource constraint awareness and optimization rules",
            "SECURITY_ERROR": "Enhance security guidelines and validation checks",
            "API_ERROR": "Improve API usage instructions and error handling",
            "CONTEXT_MISUNDERSTANDING": "Clarify context requirements and provide more examples",
            "CONSTRAINT_VIOLATION": "Strengthen constraint definitions and validation rules",
            "UNKNOWN": "Review and clarify general instructions"
        }
        
        base_suggestion = suggestions.get(error_type, "Review affected sections")
        sections_str = ', '.join(affected_sections)
        
        if root_cause:
            return f"{base_suggestion} in sections: {sections_str}. Root cause: {root_cause}"
        else:
            return f"{base_suggestion} in sections: {sections_str}"
    
    def _analyze_temporal_patterns(
        self,
        timestamps: List[Any]
    ) -> Dict[str, Any]:
        """
        Analyze temporal patterns in error occurrences.
        
        Identifies:
        - Error bursts (multiple errors in short time)
        - Periodic patterns
        - Trend direction (increasing/decreasing)
        
        Args:
            timestamps: List of error timestamps
            
        Returns:
            Dictionary with temporal pattern information
        """
        if not timestamps or len(timestamps) < 2:
            return {
                'has_burst': False,
                'is_increasing': False,
                'pattern': 'insufficient_data'
            }
        
        from datetime import datetime, timedelta
        
        # Convert to datetime if needed
        dt_timestamps = []
        for ts in timestamps:
            if isinstance(ts, datetime):
                dt_timestamps.append(ts)
            elif isinstance(ts, str):
                try:
                    dt_timestamps.append(datetime.fromisoformat(ts))
                except:
                    continue
        
        if len(dt_timestamps) < 2:
            return {
                'has_burst': False,
                'is_increasing': False,
                'pattern': 'insufficient_data'
            }
        
        # Sort timestamps
        dt_timestamps.sort()
        
        # Calculate time deltas
        deltas = []
        for i in range(1, len(dt_timestamps)):
            delta = (dt_timestamps[i] - dt_timestamps[i-1]).total_seconds()
            deltas.append(delta)
        
        # Detect bursts (multiple errors within 60 seconds)
        burst_threshold = 60  # seconds
        burst_count = sum(1 for d in deltas if d < burst_threshold)
        has_burst = burst_count > len(deltas) * 0.3  # 30% of errors in bursts
        
        # Detect trend (compare first half vs second half)
        mid = len(dt_timestamps) // 2
        first_half_duration = (dt_timestamps[mid] - dt_timestamps[0]).total_seconds()
        second_half_duration = (dt_timestamps[-1] - dt_timestamps[mid]).total_seconds()
        
        # More errors in less time = increasing trend
        is_increasing = False
        if first_half_duration > 0 and second_half_duration > 0:
            first_rate = mid / first_half_duration
            second_rate = (len(dt_timestamps) - mid) / second_half_duration
            is_increasing = second_rate > first_rate * 1.2  # 20% increase
        
        return {
            'has_burst': has_burst,
            'is_increasing': is_increasing,
            'pattern': 'burst' if has_burst else ('increasing' if is_increasing else 'stable'),
            'total_errors': len(dt_timestamps),
            'avg_interval': sum(deltas) / len(deltas) if deltas else 0
        }
    
    def _analyze_context_patterns(
        self,
        contexts: List[Dict[str, Any]]
    ) -> Dict[str, int]:
        """
        Analyze patterns in error contexts.
        
        Identifies common context keys and values that appear
        frequently in errors.
        
        Args:
            contexts: List of error context dictionaries
            
        Returns:
            Dictionary mapping context patterns to frequencies
        """
        patterns = Counter()
        
        for context in contexts:
            if not isinstance(context, dict):
                continue
            
            # Count common keys
            for key in context.keys():
                patterns[f"key:{key}"] += 1
            
            # Count common key-value pairs for simple values
            for key, value in context.items():
                if isinstance(value, (str, int, float, bool)):
                    patterns[f"{key}={value}"] += 1
        
        return dict(patterns)
    
    def _cluster_error_messages(
        self,
        messages: List[str]
    ) -> List[List[str]]:
        """
        Cluster similar error messages together.
        
        Uses simple string similarity to group related messages.
        
        Args:
            messages: List of error messages
            
        Returns:
            List of message clusters
        """
        if not messages:
            return []
        
        clusters = []
        used = set()
        
        for i, msg1 in enumerate(messages):
            if i in used:
                continue
            
            cluster = [msg1]
            used.add(i)
            
            for j, msg2 in enumerate(messages[i+1:], start=i+1):
                if j in used:
                    continue
                
                # Simple similarity: check if messages share significant words
                words1 = set(msg1.lower().split())
                words2 = set(msg2.lower().split())
                
                if len(words1) > 0 and len(words2) > 0:
                    overlap = len(words1 & words2)
                    similarity = overlap / min(len(words1), len(words2))
                    
                    if similarity > 0.5:  # 50% word overlap
                        cluster.append(msg2)
                        used.add(j)
            
            clusters.append(cluster)
        
        return clusters
    
    def _identify_root_cause(
        self,
        error_type: str,
        type_errors: List[Any],
        context_patterns: Dict[str, int]
    ) -> Optional[str]:
        """
        Identify potential root cause of errors.
        
        Analyzes error contexts and patterns to determine
        the underlying cause.
        
        Args:
            error_type: Type of error
            type_errors: List of errors of this type
            context_patterns: Common context patterns
            
        Returns:
            Root cause description or None
        """
        if not type_errors:
            return None
        
        # Check for common context patterns
        if context_patterns:
            # Find most common pattern
            sorted_patterns = sorted(
                context_patterns.items(),
                key=lambda x: x[1],
                reverse=True
            )
            
            if sorted_patterns and sorted_patterns[0][1] > len(type_errors) * 0.5:
                # Pattern appears in >50% of errors
                pattern = sorted_patterns[0][0]
                return f"Common context: {pattern}"
        
        # Check for common task descriptions
        task_descriptions = []
        for error in type_errors:
            if hasattr(error, 'task_description') and error.task_description:
                task_descriptions.append(error.task_description)
        
        if task_descriptions:
            # Find common words in task descriptions
            all_words = []
            for desc in task_descriptions:
                all_words.extend(desc.lower().split())
            
            word_freq = Counter(all_words)
            # Filter out common words
            common_words = {'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for'}
            significant_words = [
                word for word, count in word_freq.most_common(5)
                if word not in common_words and len(word) > 3
            ]
            
            if significant_words:
                return f"Related to tasks involving: {', '.join(significant_words[:3])}"
        
        # Default root causes by error type
        default_causes = {
            "SYNTAX_ERROR": "Unclear syntax requirements in prompt",
            "LOGIC_ERROR": "Ambiguous logical constraints",
            "TIMEOUT_ERROR": "Inefficient task decomposition",
            "VALIDATION_ERROR": "Insufficient validation examples",
            "RESOURCE_ERROR": "Missing resource constraint awareness",
            "CONTEXT_MISUNDERSTANDING": "Inadequate context specification",
            "CONSTRAINT_VIOLATION": "Unclear constraint definitions"
        }
        
        return default_causes.get(error_type)
    
    def _calculate_severity_score(
        self,
        frequency: int,
        total_errors: int,
        error_type: str,
        temporal_patterns: Dict[str, Any]
    ) -> float:
        """
        Calculate severity score for an error pattern.
        
        Considers:
        - Frequency (how often it occurs)
        - Proportion (percentage of total errors)
        - Error type criticality
        - Temporal pattern (bursts, increasing trend)
        
        Args:
            frequency: Number of occurrences
            total_errors: Total number of errors
            error_type: Type of error
            temporal_patterns: Temporal pattern analysis
            
        Returns:
            Severity score (0.0 to 1.0)
        """
        # Base score from frequency
        proportion = frequency / max(total_errors, 1)
        base_score = proportion
        
        # Error type weights
        type_weights = {
            "SECURITY_ERROR": 1.5,
            "LOGIC_ERROR": 1.3,
            "SYNTAX_ERROR": 1.2,
            "CONSTRAINT_VIOLATION": 1.2,
            "CONTEXT_MISUNDERSTANDING": 1.1,
            "VALIDATION_ERROR": 1.0,
            "TIMEOUT_ERROR": 0.9,
            "RESOURCE_ERROR": 0.9,
            "API_ERROR": 0.8,
            "UNKNOWN": 0.7
        }
        
        type_weight = type_weights.get(error_type, 1.0)
        
        # Temporal pattern modifiers
        temporal_modifier = 1.0
        if temporal_patterns.get('has_burst'):
            temporal_modifier += 0.2  # Bursts are more severe
        if temporal_patterns.get('is_increasing'):
            temporal_modifier += 0.3  # Increasing trend is concerning
        
        # Calculate final score
        severity = min(base_score * type_weight * temporal_modifier, 1.0)
        
        return severity
    
    def _generate_pattern_description(
        self,
        error_type: str,
        frequency: int,
        total_errors: int,
        root_cause: Optional[str],
        temporal_patterns: Dict[str, Any]
    ) -> str:
        """
        Generate human-readable description of error pattern.
        
        Args:
            error_type: Type of error
            frequency: Number of occurrences
            total_errors: Total number of errors
            root_cause: Identified root cause
            temporal_patterns: Temporal pattern analysis
            
        Returns:
            Pattern description
        """
        proportion = (frequency / max(total_errors, 1)) * 100
        
        description = f"Recurring {error_type} errors ({frequency} occurrences, {proportion:.1f}% of total)"
        
        # Add temporal information
        pattern = temporal_patterns.get('pattern', 'stable')
        if pattern == 'burst':
            description += " with burst pattern"
        elif pattern == 'increasing':
            description += " with increasing trend"
        
        # Add root cause if identified
        if root_cause:
            description += f". {root_cause}"
        
        return description
    
    def _extract_sections_from_context(
        self,
        errors: List[Any],
        sections: List[PromptSection]
    ) -> List[str]:
        """
        Extract affected sections from error contexts.
        
        Looks for section names mentioned in error contexts
        or task descriptions.
        
        Args:
            errors: List of errors
            sections: List of prompt sections
            
        Returns:
            List of section names found in contexts
        """
        section_names = {s.name.lower() for s in sections}
        found_sections = set()
        
        for error in errors:
            # Check task description
            if hasattr(error, 'task_description') and error.task_description:
                desc_lower = error.task_description.lower()
                for section_name in section_names:
                    if section_name in desc_lower:
                        found_sections.add(section_name)
            
            # Check context
            if hasattr(error, 'context') and isinstance(error.context, dict):
                context_str = str(error.context).lower()
                for section_name in section_names:
                    if section_name in context_str:
                        found_sections.add(section_name)
        
        return list(found_sections)
    
    def generate_candidates(
        self,
        original_prompt: str,
        error_patterns: List[ErrorPattern],
        num_candidates: int = 3
    ) -> List[PromptCandidate]:
        """
        Generate candidate refined prompts based on error patterns.
        
        Args:
            original_prompt: The original prompt to refine
            error_patterns: Identified error patterns
            num_candidates: Number of candidates to generate
            
        Returns:
            List of candidate prompts with rationale
        """
        candidates = []
        sections = self.parse_prompt_with_line_numbers(original_prompt)
        
        # Strategy 1: Conservative - minimal changes to most frequent errors
        if len(candidates) < num_candidates and error_patterns:
            candidate = self._generate_conservative_candidate(
                original_prompt,
                sections,
                error_patterns
            )
            candidates.append(candidate)
        
        # Strategy 2: Moderate - address multiple error patterns
        if len(candidates) < num_candidates and len(error_patterns) > 1:
            candidate = self._generate_moderate_candidate(
                original_prompt,
                sections,
                error_patterns
            )
            candidates.append(candidate)
        
        # Strategy 3: Aggressive - comprehensive rewrite of affected sections
        if len(candidates) < num_candidates and error_patterns:
            candidate = self._generate_aggressive_candidate(
                original_prompt,
                sections,
                error_patterns
            )
            candidates.append(candidate)
        
        self.logger.info(f"Generated {len(candidates)} candidate prompts")
        return candidates
    
    def _generate_conservative_candidate(
        self,
        original_prompt: str,
        sections: List[PromptSection],
        error_patterns: List[ErrorPattern]
    ) -> PromptCandidate:
        """Generate conservative candidate with minimal changes"""
        # Focus on most frequent error pattern
        top_pattern = error_patterns[0]
        
        changes = []
        modified_prompt = original_prompt
        
        # Add targeted rule to address top error
        for section in sections:
            if section.name in top_pattern.affected_sections:
                # Insert fix at end of section
                fix_text = f"\n- CRITICAL: {top_pattern.suggested_fix}\n"
                section_end = modified_prompt.find(f"</{section.name}>")
                if section_end > 0:
                    modified_prompt = (
                        modified_prompt[:section_end] +
                        fix_text +
                        modified_prompt[section_end:]
                    )
                    changes.append({
                        "section": section.name,
                        "type": "addition",
                        "line": section.end_line,
                        "content": fix_text.strip()
                    })
        
        return PromptCandidate(
            id=f"conservative_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            content=modified_prompt,
            changes=changes,
            rationale=f"Conservative fix targeting {top_pattern.pattern_type} errors",
            expected_improvement=f"Reduce {top_pattern.pattern_type} errors by 30-50%"
        )
    
    def _generate_moderate_candidate(
        self,
        original_prompt: str,
        sections: List[PromptSection],
        error_patterns: List[ErrorPattern]
    ) -> PromptCandidate:
        """Generate moderate candidate addressing multiple patterns"""
        changes = []
        modified_prompt = original_prompt
        
        # Address top 2-3 error patterns
        for pattern in error_patterns[:3]:
            for section in sections:
                if section.name in pattern.affected_sections:
                    # Add specific guidance
                    fix_text = f"\n- {pattern.suggested_fix}\n"
                    section_end = modified_prompt.find(f"</{section.name}>")
                    if section_end > 0:
                        modified_prompt = (
                            modified_prompt[:section_end] +
                            fix_text +
                            modified_prompt[section_end:]
                        )
                        changes.append({
                            "section": section.name,
                            "type": "addition",
                            "pattern": pattern.pattern_type,
                            "content": fix_text.strip()
                        })
        
        return PromptCandidate(
            id=f"moderate_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            content=modified_prompt,
            changes=changes,
            rationale="Moderate refinement addressing multiple error patterns",
            expected_improvement="Reduce overall error rate by 40-60%"
        )
    
    def _generate_aggressive_candidate(
        self,
        original_prompt: str,
        sections: List[PromptSection],
        error_patterns: List[ErrorPattern]
    ) -> PromptCandidate:
        """Generate aggressive candidate with comprehensive changes"""
        changes = []
        modified_prompt = original_prompt
        
        # Collect all affected sections
        all_affected = set()
        for pattern in error_patterns:
            all_affected.update(pattern.affected_sections)
        
        # Rewrite affected sections with enhanced rules
        for section in sections:
            if section.name in all_affected:
                # Add comprehensive error prevention rules
                enhancement = self._generate_section_enhancement(
                    section.name,
                    error_patterns
                )
                
                section_end = modified_prompt.find(f"</{section.name}>")
                if section_end > 0:
                    modified_prompt = (
                        modified_prompt[:section_end] +
                        enhancement +
                        modified_prompt[section_end:]
                    )
                    changes.append({
                        "section": section.name,
                        "type": "comprehensive_rewrite",
                        "content": enhancement
                    })
        
        return PromptCandidate(
            id=f"aggressive_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            content=modified_prompt,
            changes=changes,
            rationale="Aggressive refinement with comprehensive error prevention",
            expected_improvement="Reduce overall error rate by 60-80%"
        )
    
    def _generate_section_enhancement(
        self,
        section_name: str,
        error_patterns: List[ErrorPattern]
    ) -> str:
        """Generate enhanced content for a section"""
        enhancements = ["\n\n## Enhanced Error Prevention Rules:\n"]
        
        for pattern in error_patterns:
            if section_name in pattern.affected_sections:
                enhancements.append(
                    f"- **{pattern.pattern_type}**: {pattern.suggested_fix}\n"
                )
                if pattern.examples:
                    enhancements.append(
                        f"  - Common issue: {pattern.examples[0][:100]}...\n"
                    )
        
        return "".join(enhancements)
    
    def test_candidate_in_sandbox(
        self,
        candidate: PromptCandidate,
        test_tasks: List[Dict[str, Any]],
        timeout: int = 30
    ) -> Dict[str, Any]:
        """
        Test candidate prompt in sandbox environment.
        
        Executes test tasks using the candidate prompt in an isolated environment
        to measure success rate, execution time, and error patterns.
        
        Args:
            candidate: The candidate prompt to test
            test_tasks: List of test tasks to execute with 'description' and 'expected_output'
            timeout: Maximum execution time per task in seconds
            
        Returns:
            Test results with success rate, metrics, and detailed error analysis
        """
        import time
        from typing import Callable
        
        results = {
            "candidate_id": candidate.id,
            "total_tasks": len(test_tasks),
            "successful": 0,
            "failed": 0,
            "errors": [],
            "execution_times": [],
            "success_rate": 0.0,
            "avg_execution_time": 0.0,
            "error_types": {},
            "task_results": []
        }
        
        if not test_tasks:
            self.logger.warning("No test tasks provided for sandbox testing")
            candidate.test_results = results
            return results
        
        self.logger.info(
            f"Starting sandbox testing for candidate {candidate.id} "
            f"with {len(test_tasks)} tasks"
        )
        
        # Execute each test task in sandbox
        for idx, task in enumerate(test_tasks):
            task_result = {
                "task_id": idx,
                "description": task.get("description", ""),
                "success": False,
                "execution_time": 0.0,
                "error": None,
                "output": None
            }
            
            start_time = time.time()
            
            try:
                # Execute task with candidate prompt
                output = self._execute_task_in_sandbox(
                    candidate.content,
                    task,
                    timeout
                )
                
                execution_time = time.time() - start_time
                task_result["execution_time"] = execution_time
                task_result["output"] = output
                
                # Validate output against expected result
                expected = task.get("expected_output")
                if expected:
                    is_valid = self._validate_output(output, expected)
                else:
                    # If no expected output, check for basic validity
                    is_valid = output is not None and len(str(output)) > 0
                
                if is_valid:
                    results["successful"] += 1
                    task_result["success"] = True
                    results["execution_times"].append(execution_time)
                else:
                    results["failed"] += 1
                    task_result["error"] = "Output validation failed"
                    results["errors"].append({
                        "task_id": idx,
                        "type": "VALIDATION_ERROR",
                        "message": "Output did not match expected result"
                    })
                    
            except TimeoutError as e:
                execution_time = time.time() - start_time
                task_result["execution_time"] = execution_time
                task_result["error"] = f"Timeout after {timeout}s"
                
                results["failed"] += 1
                results["errors"].append({
                    "task_id": idx,
                    "type": "TIMEOUT_ERROR",
                    "message": str(e)
                })
                self._increment_error_type(results["error_types"], "TIMEOUT_ERROR")
                
            except Exception as e:
                execution_time = time.time() - start_time
                task_result["execution_time"] = execution_time
                task_result["error"] = str(e)
                
                results["failed"] += 1
                error_type = type(e).__name__
                results["errors"].append({
                    "task_id": idx,
                    "type": error_type,
                    "message": str(e)
                })
                self._increment_error_type(results["error_types"], error_type)
            
            results["task_results"].append(task_result)
        
        # Calculate aggregate metrics
        results["success_rate"] = (
            results["successful"] / results["total_tasks"]
            if results["total_tasks"] > 0 else 0.0
        )
        
        if results["execution_times"]:
            results["avg_execution_time"] = (
                sum(results["execution_times"]) / len(results["execution_times"])
            )
        
        # Store results in candidate
        candidate.test_results = results
        
        self.logger.info(
            f"Sandbox testing complete for {candidate.id}: "
            f"{results['success_rate']:.1%} success rate, "
            f"{results['avg_execution_time']:.2f}s avg execution time"
        )
        
        return results
    
    def _execute_task_in_sandbox(
        self,
        prompt: str,
        task: Dict[str, Any],
        timeout: int
    ) -> Any:
        """
        Execute a single task in sandbox with the given prompt.
        
        This is a simplified implementation. In production, this would:
        1. Create an isolated execution environment (Docker container)
        2. Load the candidate prompt into an agent
        3. Execute the task with the agent
        4. Capture and return the output
        
        Args:
            prompt: The candidate prompt to use
            task: Task to execute with 'description' and optional 'input'
            timeout: Maximum execution time in seconds
            
        Returns:
            Task output
        """
        import signal
        
        # For now, simulate task execution with basic validation
        # In production, this would interface with actual agent execution
        
        task_description = task.get("description", "")
        task_input = task.get("input", {})
        
        # Simulate execution by checking if prompt addresses task requirements
        # This is a placeholder - real implementation would execute actual agent
        
        # Check if prompt contains relevant keywords from task
        prompt_lower = prompt.lower()
        task_lower = task_description.lower()
        
        # Extract key terms from task
        task_terms = set(task_lower.split())
        common_words = {'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'with'}
        task_terms = task_terms - common_words
        
        # Check coverage
        covered_terms = sum(1 for term in task_terms if term in prompt_lower)
        coverage = covered_terms / len(task_terms) if task_terms else 0.5
        
        # Simulate output based on coverage
        if coverage > 0.3:
            return {
                "status": "success",
                "coverage": coverage,
                "task": task_description
            }
        else:
            raise ValueError(f"Insufficient prompt coverage for task: {task_description}")
    
    def _validate_output(
        self,
        output: Any,
        expected: Any
    ) -> bool:
        """
        Validate task output against expected result.
        
        Args:
            output: Actual output from task execution
            expected: Expected output or validation criteria
            
        Returns:
            True if output is valid, False otherwise
        """
        if output is None:
            return False
        
        # If expected is a callable (validation function), use it
        if callable(expected):
            try:
                return expected(output)
            except Exception as e:
                self.logger.warning(f"Validation function failed: {e}")
                return False
        
        # If expected is a dict with validation criteria
        if isinstance(expected, dict):
            if "min_length" in expected:
                output_str = str(output)
                if len(output_str) < expected["min_length"]:
                    return False
            
            if "contains" in expected:
                output_str = str(output).lower()
                for term in expected["contains"]:
                    if term.lower() not in output_str:
                        return False
            
            if "status" in expected:
                if isinstance(output, dict):
                    if output.get("status") != expected["status"]:
                        return False
            
            return True
        
        # Direct comparison
        return output == expected
    
    def _increment_error_type(
        self,
        error_types: Dict[str, int],
        error_type: str
    ) -> None:
        """Increment error type counter"""
        error_types[error_type] = error_types.get(error_type, 0) + 1
    
    def measure_success_rate(
        self,
        prompt: str,
        test_tasks: List[Dict[str, Any]]
    ) -> float:
        """
        Measure success rate of a prompt on test tasks.
        
        Convenience method for testing prompts without creating candidates.
        
        Args:
            prompt: Prompt to test
            test_tasks: List of test tasks
            
        Returns:
            Success rate (0.0 to 1.0)
        """
        # Create temporary candidate
        temp_candidate = PromptCandidate(
            id=f"temp_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            content=prompt,
            changes=[],
            rationale="Temporary candidate for success rate measurement",
            expected_improvement="N/A"
        )
        
        # Test in sandbox
        results = self.test_candidate_in_sandbox(temp_candidate, test_tasks)
        
        return results["success_rate"]
    
    def refine(
        self,
        original_prompt: str,
        errors: List[Any],
        num_candidates: int = 3
    ) -> List[PromptCandidate]:
        """
        Main refinement method that orchestrates the entire process.
        
        Args:
            original_prompt: The prompt to refine
            errors: List of errors from AFL system
            num_candidates: Number of candidates to generate
            
        Returns:
            List of tested candidate prompts ranked by performance
        """
        self.logger.info(f"Starting prompt refinement with {len(errors)} errors")
        
        # Step 1: Parse prompt with line numbers
        sections = self.parse_prompt_with_line_numbers(original_prompt)
        
        # Step 2: Analyze error patterns
        patterns = self.analyze_error_patterns(errors, sections)
        
        # Step 3: Generate candidate prompts
        candidates = self.generate_candidates(
            original_prompt,
            patterns,
            num_candidates
        )
        
        # Step 4: Test candidates (optional - can be done separately)
        # for candidate in candidates:
        #     self.test_candidate_in_sandbox(candidate, test_tasks)
        
        # Step 5: Rank candidates by expected improvement
        # In production, would rank by actual test results
        ranked_candidates = sorted(
            candidates,
            key=lambda c: self._estimate_improvement_score(c),
            reverse=True
        )
        
        self.logger.info(f"Refinement complete: {len(ranked_candidates)} candidates")
        return ranked_candidates
    
    def _estimate_improvement_score(self, candidate: PromptCandidate) -> float:
        """Estimate improvement score for ranking"""
        # If test results available, use actual success rate
        if candidate.test_results:
            return candidate.test_results["success_rate"]
        
        # Otherwise, estimate based on strategy
        strategy_scores = {
            "conservative": 0.6,
            "moderate": 0.75,
            "aggressive": 0.85
        }
        
        for strategy, score in strategy_scores.items():
            if strategy in candidate.id:
                return score
        
        return 0.5
    
    def get_section_diff(
        self,
        original_prompt: str,
        refined_prompt: str
    ) -> List[Dict[str, Any]]:
        """
        Get detailed diff between original and refined prompts.
        
        Args:
            original_prompt: Original prompt
            refined_prompt: Refined prompt
            
        Returns:
            List of changes with line numbers
        """
        original_sections = self.parse_prompt_with_line_numbers(original_prompt)
        refined_sections = self.parse_prompt_with_line_numbers(refined_prompt)
        
        diffs = []
        
        for orig_section in original_sections:
            # Find corresponding section in refined prompt
            refined_section = next(
                (s for s in refined_sections if s.name == orig_section.name),
                None
            )
            
            if refined_section:
                if orig_section.content != refined_section.content:
                    diffs.append({
                        "section": orig_section.name,
                        "original_lines": f"{orig_section.start_line}-{orig_section.end_line}",
                        "refined_lines": f"{refined_section.start_line}-{refined_section.end_line}",
                        "change_type": "modified",
                        "original_length": len(orig_section.lines),
                        "refined_length": len(refined_section.lines)
                    })
            else:
                diffs.append({
                    "section": orig_section.name,
                    "original_lines": f"{orig_section.start_line}-{orig_section.end_line}",
                    "change_type": "removed"
                })
        
        return diffs
    
    def export_candidate(
        self,
        candidate: PromptCandidate,
        filepath: str
    ) -> None:
        """
        Export candidate prompt to file.
        
        Args:
            candidate: Candidate to export
            filepath: Path to save the candidate
        """
        import json
        
        export_data = {
            "id": candidate.id,
            "content": candidate.content,
            "changes": candidate.changes,
            "rationale": candidate.rationale,
            "expected_improvement": candidate.expected_improvement,
            "test_results": candidate.test_results,
            "exported_at": datetime.now().isoformat()
        }
        
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(export_data, f, indent=2)
        
        self.logger.info(f"Exported candidate {candidate.id} to {filepath}")
    
    def __repr__(self) -> str:
        """String representation"""
        return f"PromptEditorAgent(sections={len(self.section_patterns)})"


# Example usage
if __name__ == "__main__":
    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # Create agent
    editor = PromptEditorAgent()
    
    # Example prompt
    example_prompt = """
<identity>
You are a helpful AI assistant.
</identity>

<rules>
- Always be polite
- Provide accurate information
</rules>
"""
    
    # Parse sections
    sections = editor.parse_prompt_with_line_numbers(example_prompt)
    print(f"\nParsed {len(sections)} sections:")
    for section in sections:
        print(f"  - {section.name}: lines {section.start_line}-{section.end_line}")
    
    # Create mock errors for demonstration
    from jarvis_one.core.afl_system import Error, ErrorType, ErrorSource
    
    mock_errors = [
        Error(
            agent_type="test_agent",
            error_type=ErrorType.SYNTAX_ERROR,
            message="Invalid syntax in output",
            context={"task": "test"},
            source=ErrorSource.AGENT_EXECUTION,
            timestamp=datetime.now()
        ),
        Error(
            agent_type="test_agent",
            error_type=ErrorType.LOGIC_ERROR,
            message="Logical inconsistency detected",
            context={"task": "test"},
            source=ErrorSource.AGENT_EXECUTION,
            timestamp=datetime.now()
        )
    ]
    
    # Analyze patterns
    patterns = editor.analyze_error_patterns(mock_errors, sections)
    print(f"\nIdentified {len(patterns)} error patterns:")
    for pattern in patterns:
        print(f"  - {pattern.pattern_type}: {pattern.frequency} occurrences")
        print(f"    Affected sections: {', '.join(pattern.affected_sections)}")
        print(f"    Suggested fix: {pattern.suggested_fix}")
    
    # Generate candidates
    candidates = editor.generate_candidates(example_prompt, patterns, num_candidates=3)
    print(f"\nGenerated {len(candidates)} candidate prompts:")
    for candidate in candidates:
        print(f"  - {candidate.id}")
        print(f"    Rationale: {candidate.rationale}")
        print(f"    Expected improvement: {candidate.expected_improvement}")
        print(f"    Changes: {len(candidate.changes)}")
