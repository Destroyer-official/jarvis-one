"""
Response Quality Validation System for JARVIS AI

This module implements comprehensive response quality validation, metrics collection,
and diagnostic logging to ensure JARVIS provides clean, high-quality responses
without internal tokens or artifacts.

Validates: Requirements 7.1-7.5 (Response Quality Validation)
"""

import re
import time
import logging
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, asdict
from datetime import datetime
from enum import Enum
import json
from pathlib import Path

logger = logging.getLogger(__name__)


class ValidationSeverity(Enum):
    """Severity levels for validation issues"""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass
class ValidationIssue:
    """Represents a validation issue found in a response"""
    issue_type: str
    severity: ValidationSeverity
    pattern: str
    location: int
    description: str
    suggested_fix: str


@dataclass
class ResponseQualityReport:
    """Comprehensive report on response quality"""
    response_id: str
    timestamp: datetime
    original_length: int
    cleaned_length: int
    processing_time: float
    validation_passed: bool
    issues_found: List[ValidationIssue]
    quality_score: float
    fallback_used: bool
    model_used: str
    cleaning_operations: List[str]
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        return {
            **asdict(self),
            'timestamp': self.timestamp.isoformat(),
            'issues_found': [asdict(issue) for issue in self.issues_found],
            'severity_counts': self.get_severity_counts()
        }
    
    def get_severity_counts(self) -> Dict[str, int]:
        """Get count of issues by severity"""
        counts = {severity.value: 0 for severity in ValidationSeverity}
        for issue in self.issues_found:
            counts[issue.severity.value] += 1
        return counts


class ResponseQualityValidator:
    """
    Comprehensive response quality validation system.
    
    Provides:
    - Internal token detection and automatic cleaning
    - Quality metrics collection and analysis
    - Fallback mechanisms for quality failures
    - Diagnostic logging and reporting
    """
    
    def __init__(self, log_dir: str = "jarvis_logs"):
        """
        Initialize the response quality validator.
        
        Args:
            log_dir: Directory for storing quality logs and reports
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(exist_ok=True)
        
        # Quality metrics storage
        self.quality_reports: List[ResponseQualityReport] = []
        self.max_reports = 1000  # Keep last 1000 reports
        
        # Quality thresholds
        self.quality_thresholds = {
            'min_quality_score': 0.7,
            'max_critical_issues': 0,
            'max_high_issues': 1,
            'max_medium_issues': 3,
            'min_response_length': 2,
            'max_processing_time': 30.0
        }
        
        # Internal token patterns for detection
        self.internal_token_patterns = self._initialize_token_patterns()
        
        # Fallback responses for different scenarios
        self.fallback_responses = {
            'token_contamination': "I apologize, Sir. Let me rephrase that response properly.",
            'empty_response': "I apologize, Sir. Could you please rephrase your request?",
            'processing_error': "I apologize, Sir. There was an error processing your request.",
            'quality_failure': "I apologize, Sir. Let me provide a cleaner response.",
            'timeout': "I apologize, Sir. The response took too long to process."
        }
        
        # Setup logging
        self._setup_logging()
    
    def _initialize_token_patterns(self) -> Dict[str, Dict[str, Any]]:
        """Initialize patterns for detecting internal tokens"""
        return {
            # No-think tokens
            'no_think': {
                'patterns': [r'/no_think\b', r'\bno_think\b'],
                'severity': ValidationSeverity.HIGH,
                'description': 'No-think instruction token detected',
                'fix': 'Remove /no_think tokens completely'
            },
            
            # Thinking blocks
            'thinking_blocks': {
                'patterns': [
                    r'<think>.*?</think>',
                    r'<think>.*$',  # Unclosed thinking blocks
                    r'</think>',    # Orphaned closing tags
                ],
                'severity': ValidationSeverity.CRITICAL,
                'description': 'Thinking block artifacts detected',
                'fix': 'Remove all thinking block content and tags'
            },
            
            # Internal system tokens
            'internal_system': {
                'patterns': [
                    r'\[THINKING\].*?\[/THINKING\]',
                    r'\[INTERNAL\].*?\[/INTERNAL\]',
                    r'<internal>.*?</internal>',
                    r'\[SYSTEM\].*?\[/SYSTEM\]',
                    r'<system>.*?</system>',
                ],
                'severity': ValidationSeverity.HIGH,
                'description': 'Internal system tokens detected',
                'fix': 'Remove all internal system markup'
            },
            
            # Debug and reasoning tokens
            'debug_tokens': {
                'patterns': [
                    r'\[DEBUG\].*?\[/DEBUG\]',
                    r'<debug>.*?</debug>',
                    r'\[REASONING\].*?\[/REASONING\]',
                    r'<reasoning>.*?</reasoning>',
                ],
                'severity': ValidationSeverity.MEDIUM,
                'description': 'Debug or reasoning tokens detected',
                'fix': 'Remove debug and reasoning markup'
            },
            
            # Partial/unclosed tokens
            'partial_tokens': {
                'patterns': [
                    r'\[THINKING\].*$',
                    r'\[INTERNAL\].*$',
                    r'<internal>.*$',
                    r'\[SYSTEM\].*$',
                    r'<system>.*$',
                    r'\[DEBUG\].*$',
                    r'<debug>.*$',
                ],
                'severity': ValidationSeverity.HIGH,
                'description': 'Partial or unclosed internal tokens detected',
                'fix': 'Remove partial internal token content'
            },
            
            # Formatting artifacts
            'formatting_artifacts': {
                'patterns': [
                    r'##\s*Internal.*$',
                    r'---\s*Internal.*$',
                    r'^\s*\[.*\]\s*$',  # Standalone bracket content
                ],
                'severity': ValidationSeverity.LOW,
                'description': 'Formatting artifacts detected',
                'fix': 'Clean up formatting artifacts'
            }
        }
    
    def _setup_logging(self):
        """Setup dedicated logging for response quality"""
        quality_log_file = self.log_dir / "response_quality.log"
        
        # Create quality logger
        self.quality_logger = logging.getLogger('response_quality')
        self.quality_logger.setLevel(logging.INFO)
        
        # Avoid duplicate handlers
        if not self.quality_logger.handlers:
            handler = logging.FileHandler(quality_log_file)
            formatter = logging.Formatter(
                '%(asctime)s - %(levelname)s - %(message)s'
            )
            handler.setFormatter(formatter)
            self.quality_logger.addHandler(handler)
    
    def validate_response(
        self, 
        response: str, 
        original_response: str = None,
        model_used: str = "unknown",
        processing_time: float = 0.0
    ) -> ResponseQualityReport:
        """
        Comprehensive validation of response quality.
        
        Args:
            response: The cleaned response to validate
            original_response: The original response before cleaning (optional)
            model_used: Name of the model that generated the response
            processing_time: Time taken to process the response
            
        Returns:
            ResponseQualityReport with detailed validation results
        """
        start_time = time.time()
        response_id = f"resp_{int(time.time() * 1000)}"
        
        # Initialize report
        report = ResponseQualityReport(
            response_id=response_id,
            timestamp=datetime.now(),
            original_length=len(original_response) if original_response else len(response),
            cleaned_length=len(response),
            processing_time=processing_time,
            validation_passed=True,
            issues_found=[],
            quality_score=1.0,
            fallback_used=False,
            model_used=model_used,
            cleaning_operations=[]
        )
        
        # Detect validation issues
        issues = self._detect_validation_issues(response)
        report.issues_found = issues
        
        # Calculate quality score
        report.quality_score = self._calculate_quality_score(response, issues)
        
        # Determine if validation passed
        report.validation_passed = self._determine_validation_status(report)
        
        # Log validation results
        self._log_validation_results(report)
        
        # Store report
        self._store_quality_report(report)
        
        # Update processing time
        report.processing_time += time.time() - start_time
        
        return report
    
    def _detect_validation_issues(self, response: str) -> List[ValidationIssue]:
        """Detect all validation issues in the response"""
        issues = []
        
        for category, config in self.internal_token_patterns.items():
            for pattern in config['patterns']:
                matches = list(re.finditer(pattern, response, re.DOTALL | re.IGNORECASE))
                
                for match in matches:
                    issue = ValidationIssue(
                        issue_type=category,
                        severity=config['severity'],
                        pattern=pattern,
                        location=match.start(),
                        description=config['description'],
                        suggested_fix=config['fix']
                    )
                    issues.append(issue)
        
        # Check for additional quality issues
        issues.extend(self._check_additional_quality_issues(response))
        
        return issues
    
    def _check_additional_quality_issues(self, response: str) -> List[ValidationIssue]:
        """Check for additional quality issues beyond token detection"""
        issues = []
        
        # Check response length
        if len(response.strip()) < self.quality_thresholds['min_response_length']:
            issues.append(ValidationIssue(
                issue_type='response_length',
                severity=ValidationSeverity.HIGH,
                pattern='length_check',
                location=0,
                description=f'Response too short: {len(response)} characters',
                suggested_fix='Provide more substantial response content'
            ))
        
        # Check for excessive whitespace
        if re.search(r'\n\s*\n\s*\n\s*\n+', response):
            issues.append(ValidationIssue(
                issue_type='formatting',
                severity=ValidationSeverity.LOW,
                pattern='excessive_whitespace',
                location=0,
                description='Excessive whitespace detected',
                suggested_fix='Normalize whitespace formatting'
            ))
        
        # Check for incomplete sentences
        if response.strip() and not response.strip()[-1] in '.!?':
            issues.append(ValidationIssue(
                issue_type='completeness',
                severity=ValidationSeverity.MEDIUM,
                pattern='incomplete_sentence',
                location=len(response) - 1,
                description='Response may be incomplete (no ending punctuation)',
                suggested_fix='Ensure response ends with proper punctuation'
            ))
        
        return issues
    
    def _calculate_quality_score(self, response: str, issues: List[ValidationIssue]) -> float:
        """Calculate overall quality score for the response"""
        base_score = 1.0
        
        # Deduct points based on issue severity
        severity_penalties = {
            ValidationSeverity.LOW: 0.05,
            ValidationSeverity.MEDIUM: 0.15,
            ValidationSeverity.HIGH: 0.30,
            ValidationSeverity.CRITICAL: 0.50
        }
        
        for issue in issues:
            base_score -= severity_penalties[issue.severity]
        
        # Bonus for good response length (only for responses > 50 chars)
        if len(response.strip()) > 50:
            base_score += 0.1
        
        # Small penalty for very short responses (even if they meet minimum)
        if len(response.strip()) < 10:
            base_score -= 0.1
        
        # Ensure score is between 0 and 1
        return max(0.0, min(1.0, base_score))
    
    def _determine_validation_status(self, report: ResponseQualityReport) -> bool:
        """Determine if validation passed based on thresholds"""
        # Check quality score threshold
        if report.quality_score < self.quality_thresholds['min_quality_score']:
            return False
        
        # Check issue counts by severity
        severity_counts = report.get_severity_counts()
        
        if severity_counts['critical'] > self.quality_thresholds['max_critical_issues']:
            return False
        
        if severity_counts['high'] > self.quality_thresholds['max_high_issues']:
            return False
        
        if severity_counts['medium'] > self.quality_thresholds['max_medium_issues']:
            return False
        
        # Check processing time
        if report.processing_time > self.quality_thresholds['max_processing_time']:
            return False
        
        # Check minimum response length (critical for very short responses)
        if report.cleaned_length < self.quality_thresholds['min_response_length']:
            return False
        
        return True
    
    def _log_validation_results(self, report: ResponseQualityReport):
        """Log validation results for monitoring and debugging"""
        if not report.validation_passed or report.issues_found:
            log_data = {
                'response_id': report.response_id,
                'validation_passed': report.validation_passed,
                'quality_score': report.quality_score,
                'issues_count': len(report.issues_found),
                'severity_counts': report.get_severity_counts(),
                'model_used': report.model_used,
                'processing_time': report.processing_time
            }
            
            if report.validation_passed:
                self.quality_logger.info(f"Quality issues detected: {json.dumps(log_data)}")
            else:
                self.quality_logger.warning(f"Validation failed: {json.dumps(log_data)}")
                
                # Log detailed issue information
                for issue in report.issues_found:
                    self.quality_logger.warning(
                        f"Issue: {issue.issue_type} - {issue.description} "
                        f"(Severity: {issue.severity.value}, Location: {issue.location})"
                    )
    
    def _store_quality_report(self, report: ResponseQualityReport):
        """Store quality report for analysis"""
        self.quality_reports.append(report)
        
        # Maintain maximum number of reports
        if len(self.quality_reports) > self.max_reports:
            self.quality_reports.pop(0)
        
        # Periodically save reports to disk
        if len(self.quality_reports) % 100 == 0:
            self._save_reports_to_disk()
    
    def _save_reports_to_disk(self):
        """Save quality reports to disk for persistence"""
        try:
            reports_file = self.log_dir / "quality_reports.json"
            reports_data = [report.to_dict() for report in self.quality_reports[-100:]]  # Save last 100
            
            with open(reports_file, 'w') as f:
                json.dump(reports_data, f, indent=2)
                
        except Exception as e:
            logger.error(f"Failed to save quality reports: {e}")
    
    def get_fallback_response(self, failure_type: str = 'quality_failure') -> str:
        """
        Get appropriate fallback response for quality failures.
        
        Args:
            failure_type: Type of failure that occurred
            
        Returns:
            Appropriate fallback response
        """
        return self.fallback_responses.get(failure_type, self.fallback_responses['quality_failure'])
    
    def clean_and_validate_response(
        self, 
        response: str, 
        model_used: str = "unknown",
        added_no_think: bool = False
    ) -> Tuple[str, ResponseQualityReport]:
        """
        Clean response and validate quality with automatic fallback.
        
        Args:
            response: Raw response to clean and validate
            model_used: Name of the model that generated the response
            added_no_think: Whether a /no_think token was added
            
        Returns:
            Tuple of (cleaned_response, quality_report)
        """
        start_time = time.time()
        original_response = response
        
        # Step 1: Clean the response
        cleaned_response = self._comprehensive_clean(response, added_no_think)
        
        # Step 2: Validate the cleaned response
        processing_time = time.time() - start_time
        report = self.validate_response(
            cleaned_response, 
            original_response, 
            model_used, 
            processing_time
        )
        
        # Step 3: Apply fallback if validation failed
        if not report.validation_passed:
            # Determine appropriate fallback type
            if not cleaned_response.strip():
                fallback_type = 'empty_response'
            elif any(issue.severity == ValidationSeverity.CRITICAL for issue in report.issues_found):
                fallback_type = 'token_contamination'
            elif report.cleaned_length < self.quality_thresholds['min_response_length']:
                fallback_type = 'empty_response'
            else:
                fallback_type = 'quality_failure'
            
            cleaned_response = self.get_fallback_response(fallback_type)
            report.fallback_used = True
            
            # Log fallback usage
            self.quality_logger.warning(
                f"Fallback response used: {fallback_type} for response {report.response_id}"
            )
        
        return cleaned_response, report
    
    def _comprehensive_clean(self, response: str, added_no_think: bool = False) -> str:
        """
        Comprehensive response cleaning using all available patterns.
        
        Args:
            response: Raw response to clean
            added_no_think: Whether a /no_think token was added
            
        Returns:
            Cleaned response
        """
        if not response:
            return ""
        
        cleaned = response
        cleaning_operations = []
        
        # Step 1: Remove /no_think tokens (especially important if we added one)
        if added_no_think or "/no_think" in cleaned.lower():
            cleaned = re.sub(r'/no_think\b', '', cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r'\bno_think\b', '', cleaned, flags=re.IGNORECASE)
            cleaning_operations.append("no_think_removal")
        
        # Step 2: Remove complete thinking blocks
        if re.search(r'<think>.*?</think>', cleaned, re.DOTALL | re.IGNORECASE):
            cleaned = re.sub(r'<think>.*?</think>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
            cleaning_operations.append("thinking_blocks_removal")
        
        # Step 3: Remove partial/unclosed thinking blocks
        if re.search(r'<think>.*$', cleaned, re.DOTALL | re.IGNORECASE):
            cleaned = re.sub(r'<think>.*$', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
            cleaning_operations.append("partial_thinking_removal")
        
        # Step 4: Remove orphaned </think> tags
        if '</think>' in cleaned.lower():
            cleaned = re.sub(r'</think>', '', cleaned, flags=re.IGNORECASE)
            cleaning_operations.append("orphaned_tags_removal")
        
        # Step 5: Remove other internal token patterns
        for category, config in self.internal_token_patterns.items():
            if category in ['no_think', 'thinking_blocks']:
                continue  # Already handled above
                
            for pattern in config['patterns']:
                if re.search(pattern, cleaned, re.DOTALL | re.IGNORECASE):
                    cleaned = re.sub(pattern, '', cleaned, flags=re.DOTALL | re.IGNORECASE)
                    cleaning_operations.append(f"{category}_removal")
        
        # Step 6: Clean up formatting artifacts
        # Remove excessive whitespace and newlines
        cleaned = re.sub(r'\n\s*\n\s*\n+', '\n\n', cleaned)  # Max 2 consecutive newlines
        cleaned = re.sub(r'^\s+|\s+$', '', cleaned)  # Strip leading/trailing whitespace
        cleaned = re.sub(r'[ \t]+', ' ', cleaned)  # Normalize spaces
        
        # Step 7: Remove empty lines at start/end
        lines = cleaned.split('\n')
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        cleaned = '\n'.join(lines)
        
        return cleaned
    
    def get_quality_statistics(self) -> Dict[str, Any]:
        """
        Get comprehensive quality statistics from recent reports.
        
        Returns:
            Dictionary with quality statistics and trends
        """
        if not self.quality_reports:
            return {
                "total_responses": 0,
                "validation_pass_rate": 0,
                "average_quality_score": 0,
                "fallback_usage_rate": 0,
                "issue_trends": {},
                "model_performance": {}
            }
        
        total_reports = len(self.quality_reports)
        passed_validations = sum(1 for r in self.quality_reports if r.validation_passed)
        fallback_used = sum(1 for r in self.quality_reports if r.fallback_used)
        
        # Calculate averages
        avg_quality_score = sum(r.quality_score for r in self.quality_reports) / total_reports
        avg_processing_time = sum(r.processing_time for r in self.quality_reports) / total_reports
        
        # Issue trends
        issue_counts = {}
        for report in self.quality_reports:
            for issue in report.issues_found:
                issue_type = issue.issue_type
                if issue_type not in issue_counts:
                    issue_counts[issue_type] = 0
                issue_counts[issue_type] += 1
        
        # Model performance
        model_stats = {}
        for report in self.quality_reports:
            model = report.model_used
            if model not in model_stats:
                model_stats[model] = {
                    'total': 0,
                    'passed': 0,
                    'avg_score': 0,
                    'fallbacks': 0
                }
            
            model_stats[model]['total'] += 1
            if report.validation_passed:
                model_stats[model]['passed'] += 1
            if report.fallback_used:
                model_stats[model]['fallbacks'] += 1
            model_stats[model]['avg_score'] += report.quality_score
        
        # Calculate model averages
        for model, stats in model_stats.items():
            if stats['total'] > 0:
                stats['pass_rate'] = (stats['passed'] / stats['total']) * 100
                stats['fallback_rate'] = (stats['fallbacks'] / stats['total']) * 100
                stats['avg_score'] = stats['avg_score'] / stats['total']
        
        return {
            "total_responses": total_reports,
            "validation_pass_rate": (passed_validations / total_reports) * 100,
            "average_quality_score": avg_quality_score,
            "average_processing_time": avg_processing_time,
            "fallback_usage_rate": (fallback_used / total_reports) * 100,
            "issue_trends": issue_counts,
            "model_performance": model_stats,
            "quality_thresholds": self.quality_thresholds
        }
    
    def generate_quality_report(self) -> str:
        """
        Generate a human-readable quality report.
        
        Returns:
            Formatted quality report string
        """
        stats = self.get_quality_statistics()
        
        if stats["total_responses"] == 0:
            return "No response quality data available yet."
        
        report = f"""
JARVIS Response Quality Report
============================

Overall Statistics:
- Total Responses Analyzed: {stats['total_responses']}
- Validation Pass Rate: {stats['validation_pass_rate']:.1f}%
- Average Quality Score: {stats['average_quality_score']:.3f}
- Fallback Usage Rate: {stats['fallback_usage_rate']:.1f}%
- Average Processing Time: {stats['average_processing_time']:.3f}s

Quality Thresholds:
- Minimum Quality Score: {stats['quality_thresholds']['min_quality_score']}
- Maximum Critical Issues: {stats['quality_thresholds']['max_critical_issues']}
- Maximum High Issues: {stats['quality_thresholds']['max_high_issues']}
- Maximum Medium Issues: {stats['quality_thresholds']['max_medium_issues']}

Issue Trends:
"""
        
        for issue_type, count in sorted(stats['issue_trends'].items(), key=lambda x: x[1], reverse=True):
            percentage = (count / stats['total_responses']) * 100
            report += f"- {issue_type}: {count} occurrences ({percentage:.1f}%)\n"
        
        report += "\nModel Performance:\n"
        for model, perf in stats['model_performance'].items():
            report += f"- {model}: {perf['pass_rate']:.1f}% pass rate, "
            report += f"{perf['avg_score']:.3f} avg score, "
            report += f"{perf['fallback_rate']:.1f}% fallback rate\n"
        
        return report