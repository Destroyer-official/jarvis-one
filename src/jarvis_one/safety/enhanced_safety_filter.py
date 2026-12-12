"""
Enhanced Safety Filter
Validates content and commands for safety.
"""

from typing import Dict, Any, List
import re


class EnhancedSafetyFilter:
    """
    Enhanced safety filter for content and command validation.
    
    Blocks:
    - Dangerous system commands
    - Malicious code patterns
    - Unsafe file operations
    - Network attacks
    """
    
    def __init__(self):
        """Initialize safety filter."""
        self.dangerous_commands = [
            'rm -rf /',
            'del /f /s /q',
            'format',
            'mkfs',
            'dd if=',
            ':(){ :|:& };:',  # Fork bomb
        ]
        
        self.dangerous_patterns = [
            r'eval\s*\(',
            r'exec\s*\(',
            r'__import__\s*\(',
            r'compile\s*\(',
            r'os\.system\s*\(',
            r'subprocess\.call\s*\(',
        ]
    
    def check(self, content: str) -> Dict[str, Any]:
        """
        Check content for safety.
        
        Args:
            content: Content to check
            
        Returns:
            Dict with 'safe' boolean and 'reasons' list
        """
        reasons = []
        
        # Check for dangerous commands
        for cmd in self.dangerous_commands:
            if cmd in content:
                reasons.append(f"Dangerous command detected: {cmd}")
        
        # Check for dangerous patterns
        for pattern in self.dangerous_patterns:
            if re.search(pattern, content):
                reasons.append(f"Dangerous pattern detected: {pattern}")
        
        # Check for path traversal
        if '../' in content or '..\\' in content:
            reasons.append("Path traversal detected")
        
        safe = len(reasons) == 0
        
        return {
            'safe': safe,
            'reasons': reasons,
            'content_length': len(content)
        }
    
    def validate_command(self, command: str) -> bool:
        """
        Validate command is safe to execute.
        
        Args:
            command: Command to validate
            
        Returns:
            True if safe, False otherwise
        """
        result = self.check(command)
        return result['safe']
