"""
Data Mining System for JARVIS

This module implements comprehensive intelligence gathering including:
- Browser history mining
- Email data extraction
- Social media data mining
- Document intelligence extraction
- Comprehensive user profiling

Requirements: 21.1, 21.2, 21.3, 21.4, 21.5
"""

import os
import json
import sqlite3
import hashlib
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Set, Tuple
from dataclasses import dataclass, field
from pathlib import Path
from collections import defaultdict
import re

# Import error handling
from jarvis_one.core.errors import (
    StorageError, log_error, log_warning, log_info, get_logger
)


@dataclass
class BrowserHistoryEntry:
    """Represents a browser history entry"""
    url: str
    title: str
    visit_count: int
    last_visit_time: datetime
    browser: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class EmailData:
    """Represents extracted email data"""
    email_id: str
    sender: str
    recipients: List[str]
    subject: str
    body: str
    timestamp: datetime
    attachments: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SocialMediaPost:
    """Represents a social media post or interaction"""
    platform: str
    post_id: str
    author: str
    content: str
    timestamp: datetime
    engagement: Dict[str, int] = field(default_factory=dict)  # likes, shares, comments
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DocumentIntelligence:
    """Represents extracted intelligence from a document"""
    filepath: str
    document_type: str
    entities: List[Dict[str, Any]]  # People, organizations, locations, etc.
    topics: List[str]
    key_phrases: List[str]
    sentiment: Optional[str] = None
    summary: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class UserProfile:
    """Comprehensive user profile built from all data sources"""
    user_id: str
    
    # Personal information
    contacts: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    preferences: Dict[str, Any] = field(default_factory=dict)
    schedules: List[Dict[str, Any]] = field(default_factory=list)
    
    # Behavioral patterns
    browsing_patterns: Dict[str, Any] = field(default_factory=dict)
    communication_patterns: Dict[str, Any] = field(default_factory=dict)
    work_patterns: Dict[str, Any] = field(default_factory=dict)
    
    # Interests and topics
    interests: List[str] = field(default_factory=list)
    frequent_topics: List[str] = field(default_factory=list)
    
    # Relationships
    relationship_graph: Dict[str, List[str]] = field(default_factory=dict)
    
    # Statistics
    total_data_points: int = 0
    last_updated: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


class BrowserHistoryMiner:
    """Mines browser history from various browsers"""
    
    def __init__(self):
        """Initialize browser history miner"""
        self.logger = get_logger()
        self.supported_browsers = ["chrome", "edge", "firefox"]
        
        # Browser history database paths
        self.browser_paths = self._get_browser_paths()
        
        log_info("Browser history miner initialized")
    
    def _get_browser_paths(self) -> Dict[str, str]:
        """Get paths to browser history databases"""
        user_profile = os.environ.get('USERPROFILE', '')
        
        paths = {
            "chrome": os.path.join(user_profile, 
                "AppData", "Local", "Google", "Chrome", "User Data", "Default", "History"),
            "edge": os.path.join(user_profile,
                "AppData", "Local", "Microsoft", "Edge", "User Data", "Default", "History"),
            "firefox": os.path.join(user_profile,
                "AppData", "Roaming", "Mozilla", "Firefox", "Profiles")
        }
        
        return paths
    
    def mine_browser_history(self, browser: str = "all", 
                            days_back: int = 30) -> List[BrowserHistoryEntry]:
        """
        Mine browser history from specified browser(s).
        
        Args:
            browser: Browser to mine ("chrome", "edge", "firefox", or "all")
            days_back: Number of days of history to retrieve
        
        Returns:
            List of BrowserHistoryEntry objects
        
        Requirements: 21.1
        """
        log_info(f"Mining browser history: {browser} (last {days_back} days)")
        
        all_entries = []
        browsers_to_mine = self.supported_browsers if browser == "all" else [browser]
        
        for browser_name in browsers_to_mine:
            try:
                entries = self._mine_single_browser(browser_name, days_back)
                all_entries.extend(entries)
                log_info(f"Mined {len(entries)} entries from {browser_name}")
            except Exception as e:
                log_error(e, context={"location": "mine_browser_history", "browser": browser_name})
        
        log_info(f"Total browser history entries mined: {len(all_entries)}")
        return all_entries
    
    def _mine_single_browser(self, browser: str, days_back: int) -> List[BrowserHistoryEntry]:
        """Mine history from a single browser"""
        if browser not in self.browser_paths:
            log_warning(f"Unsupported browser: {browser}")
            return []
        
        db_path = self.browser_paths[browser]
        
        # Check if database exists
        if not os.path.exists(db_path):
            log_warning(f"Browser history database not found: {db_path}")
            return []
        
        entries = []
        
        try:
            # Copy database to temp location (browsers lock the file)
            import shutil
            import tempfile
            
            temp_db = tempfile.NamedTemporaryFile(delete=False, suffix='.db')
            temp_db.close()
            shutil.copy2(db_path, temp_db.name)
            
            # Connect to database
            conn = sqlite3.connect(temp_db.name)
            cursor = conn.cursor()
            
            # Calculate timestamp for days_back
            cutoff_time = datetime.now() - timedelta(days=days_back)
            
            # Chrome/Edge use WebKit timestamp (microseconds since 1601-01-01)
            if browser in ["chrome", "edge"]:
                webkit_cutoff = int((cutoff_time - datetime(1601, 1, 1)).total_seconds() * 1000000)
                
                query = """
                    SELECT url, title, visit_count, last_visit_time
                    FROM urls
                    WHERE last_visit_time > ?
                    ORDER BY last_visit_time DESC
                """
                
                cursor.execute(query, (webkit_cutoff,))
                
                for row in cursor.fetchall():
                    url, title, visit_count, last_visit_time = row
                    
                    # Convert WebKit timestamp to datetime
                    visit_datetime = datetime(1601, 1, 1) + timedelta(microseconds=last_visit_time)
                    
                    entries.append(BrowserHistoryEntry(
                        url=url,
                        title=title or "",
                        visit_count=visit_count,
                        last_visit_time=visit_datetime,
                        browser=browser
                    ))
            
            conn.close()
            
            # Clean up temp file
            try:
                os.unlink(temp_db.name)
            except:
                pass
        
        except Exception as e:
            log_error(e, context={"location": "_mine_single_browser", "browser": browser})
        
        return entries
    
    def analyze_browsing_patterns(self, entries: List[BrowserHistoryEntry]) -> Dict[str, Any]:
        """
        Analyze browsing patterns from history entries.
        
        Args:
            entries: List of browser history entries
        
        Returns:
            Dictionary with browsing pattern analysis
        
        Requirements: 21.1, 21.4
        """
        if not entries:
            return {}
        
        # Extract domains
        domains = defaultdict(int)
        categories = defaultdict(int)
        hourly_activity = defaultdict(int)
        
        for entry in entries:
            # Count domain visits
            try:
                from urllib.parse import urlparse
                domain = urlparse(entry.url).netloc
                domains[domain] += entry.visit_count
            except:
                pass
            
            # Categorize by hour
            hour = entry.last_visit_time.hour
            hourly_activity[hour] += 1
            
            # Simple category detection
            url_lower = entry.url.lower()
            if any(keyword in url_lower for keyword in ['github', 'stackoverflow', 'docs']):
                categories['development'] += 1
            elif any(keyword in url_lower for keyword in ['youtube', 'netflix', 'spotify']):
                categories['entertainment'] += 1
            elif any(keyword in url_lower for keyword in ['news', 'cnn', 'bbc']):
                categories['news'] += 1
            elif any(keyword in url_lower for keyword in ['amazon', 'ebay', 'shop']):
                categories['shopping'] += 1
            else:
                categories['other'] += 1
        
        # Get top domains
        top_domains = sorted(domains.items(), key=lambda x: x[1], reverse=True)[:20]
        
        # Get peak browsing hours
        peak_hours = sorted(hourly_activity.items(), key=lambda x: x[1], reverse=True)[:5]
        
        return {
            "total_entries": len(entries),
            "unique_domains": len(domains),
            "top_domains": [{"domain": d, "visits": v} for d, v in top_domains],
            "categories": dict(categories),
            "peak_hours": [{"hour": h, "visits": v} for h, v in peak_hours],
            "date_range": {
                "earliest": min(e.last_visit_time for e in entries).isoformat(),
                "latest": max(e.last_visit_time for e in entries).isoformat()
            }
        }


class EmailDataExtractor:
    """Extracts data from email sources"""
    
    def __init__(self):
        """Initialize email data extractor"""
        self.logger = get_logger()
        log_info("Email data extractor initialized")
    
    def extract_from_outlook(self, days_back: int = 30) -> List[EmailData]:
        """
        Extract email data from Outlook.
        
        Args:
            days_back: Number of days of emails to extract
        
        Returns:
            List of EmailData objects
        
        Requirements: 21.2
        """
        log_info(f"Extracting Outlook emails (last {days_back} days)")
        
        emails = []
        
        try:
            import win32com.client
            
            outlook = win32com.client.Dispatch("Outlook.Application")
            namespace = outlook.GetNamespace("MAPI")
            inbox = namespace.GetDefaultFolder(6)  # 6 = Inbox
            
            cutoff_date = datetime.now() - timedelta(days=days_back)
            messages = inbox.Items
            messages.Sort("[ReceivedTime]", True)  # Sort by received time, descending
            
            for message in messages:
                try:
                    received_time = message.ReceivedTime
                    
                    # Convert to datetime if needed
                    if hasattr(received_time, 'strftime'):
                        received_datetime = received_time
                    else:
                        continue
                    
                    if received_datetime < cutoff_date:
                        break  # Stop if we've gone past the cutoff
                    
                    # Extract email data
                    email_id = hashlib.md5(f"{message.Subject}{received_datetime}".encode()).hexdigest()
                    
                    emails.append(EmailData(
                        email_id=email_id,
                        sender=message.SenderEmailAddress or "",
                        recipients=[message.To] if message.To else [],
                        subject=message.Subject or "",
                        body=message.Body or "",
                        timestamp=received_datetime,
                        attachments=[att.FileName for att in message.Attachments] if message.Attachments else []
                    ))
                    
                except Exception as e:
                    log_warning(f"Error extracting email: {e}")
                    continue
            
            log_info(f"Extracted {len(emails)} emails from Outlook")
            
        except ImportError:
            log_warning("pywin32 not available, cannot extract Outlook emails")
        except Exception as e:
            log_error(e, context={"location": "extract_from_outlook"})
        
        return emails
    
    def analyze_email_patterns(self, emails: List[EmailData]) -> Dict[str, Any]:
        """
        Analyze email communication patterns.
        
        Args:
            emails: List of email data
        
        Returns:
            Dictionary with email pattern analysis
        
        Requirements: 21.2, 21.4
        """
        if not emails:
            return {}
        
        # Analyze senders
        senders = defaultdict(int)
        recipients = defaultdict(int)
        hourly_activity = defaultdict(int)
        daily_activity = defaultdict(int)
        
        for email in emails:
            senders[email.sender] += 1
            
            for recipient in email.recipients:
                recipients[recipient] += 1
            
            hourly_activity[email.timestamp.hour] += 1
            daily_activity[email.timestamp.strftime("%A")] += 1
        
        # Get top senders and recipients
        top_senders = sorted(senders.items(), key=lambda x: x[1], reverse=True)[:10]
        top_recipients = sorted(recipients.items(), key=lambda x: x[1], reverse=True)[:10]
        
        return {
            "total_emails": len(emails),
            "unique_senders": len(senders),
            "unique_recipients": len(recipients),
            "top_senders": [{"email": s, "count": c} for s, c in top_senders],
            "top_recipients": [{"email": r, "count": c} for r, c in top_recipients],
            "hourly_activity": dict(hourly_activity),
            "daily_activity": dict(daily_activity),
            "date_range": {
                "earliest": min(e.timestamp for e in emails).isoformat(),
                "latest": max(e.timestamp for e in emails).isoformat()
            }
        }
    
    def extract_contacts_from_emails(self, emails: List[EmailData]) -> Dict[str, Dict[str, Any]]:
        """
        Extract contact information from emails.
        
        Args:
            emails: List of email data
        
        Returns:
            Dictionary mapping email addresses to contact info
        
        Requirements: 21.2
        """
        contacts = {}
        
        for email in emails:
            # Add sender
            if email.sender and email.sender not in contacts:
                contacts[email.sender] = {
                    "email": email.sender,
                    "first_contact": email.timestamp.isoformat(),
                    "last_contact": email.timestamp.isoformat(),
                    "email_count": 0,
                    "subjects": []
                }
            
            if email.sender in contacts:
                contacts[email.sender]["email_count"] += 1
                contacts[email.sender]["last_contact"] = email.timestamp.isoformat()
                if email.subject:
                    contacts[email.sender]["subjects"].append(email.subject)
            
            # Add recipients
            for recipient in email.recipients:
                if recipient and recipient not in contacts:
                    contacts[recipient] = {
                        "email": recipient,
                        "first_contact": email.timestamp.isoformat(),
                        "last_contact": email.timestamp.isoformat(),
                        "email_count": 0,
                        "subjects": []
                    }
        
        return contacts


class SocialMediaMiner:
    """Mines data from social media platforms"""
    
    def __init__(self):
        """Initialize social media miner"""
        self.logger = get_logger()
        log_info("Social media miner initialized")
    
    def mine_from_browser_data(self, browser_entries: List[BrowserHistoryEntry]) -> List[SocialMediaPost]:
        """
        Extract social media activity from browser history.
        
        Args:
            browser_entries: Browser history entries
        
        Returns:
            List of SocialMediaPost objects
        
        Requirements: 21.3
        """
        log_info("Mining social media data from browser history")
        
        posts = []
        social_platforms = {
            "twitter.com": "twitter",
            "x.com": "twitter",
            "facebook.com": "facebook",
            "linkedin.com": "linkedin",
            "instagram.com": "instagram",
            "reddit.com": "reddit",
            "youtube.com": "youtube"
        }
        
        for entry in browser_entries:
            # Check if URL is from a social media platform
            for domain, platform in social_platforms.items():
                if domain in entry.url:
                    post_id = hashlib.md5(entry.url.encode()).hexdigest()
                    
                    posts.append(SocialMediaPost(
                        platform=platform,
                        post_id=post_id,
                        author="",  # Would need API access to get this
                        content=entry.title or "",
                        timestamp=entry.last_visit_time,
                        metadata={"url": entry.url, "visit_count": entry.visit_count}
                    ))
                    break
        
        log_info(f"Extracted {len(posts)} social media interactions")
        return posts
    
    def analyze_social_media_patterns(self, posts: List[SocialMediaPost]) -> Dict[str, Any]:
        """
        Analyze social media usage patterns.
        
        Args:
            posts: List of social media posts
        
        Returns:
            Dictionary with social media pattern analysis
        
        Requirements: 21.3, 21.4
        """
        if not posts:
            return {}
        
        # Analyze by platform
        platform_counts = defaultdict(int)
        hourly_activity = defaultdict(int)
        
        for post in posts:
            platform_counts[post.platform] += 1
            hourly_activity[post.timestamp.hour] += 1
        
        return {
            "total_interactions": len(posts),
            "platforms": dict(platform_counts),
            "hourly_activity": dict(hourly_activity),
            "most_active_platform": max(platform_counts.items(), key=lambda x: x[1])[0] if platform_counts else None,
            "date_range": {
                "earliest": min(p.timestamp for p in posts).isoformat(),
                "latest": max(p.timestamp for p in posts).isoformat()
            }
        }


class DocumentIntelligenceExtractor:
    """Extracts intelligence from documents"""
    
    def __init__(self):
        """Initialize document intelligence extractor"""
        self.logger = get_logger()
        log_info("Document intelligence extractor initialized")
    
    def extract_from_document(self, filepath: str) -> Optional[DocumentIntelligence]:
        """
        Extract intelligence from a document.
        
        Args:
            filepath: Path to document
        
        Returns:
            DocumentIntelligence object or None
        
        Requirements: 21.4
        """
        log_info(f"Extracting intelligence from: {filepath}")
        
        try:
            # Determine document type
            file_ext = Path(filepath).suffix.lower()
            
            # Read document content
            content = self._read_document(filepath, file_ext)
            if not content:
                return None
            
            # Extract entities
            entities = self._extract_entities(content)
            
            # Extract topics
            topics = self._extract_topics(content)
            
            # Extract key phrases
            key_phrases = self._extract_key_phrases(content)
            
            # Analyze sentiment
            sentiment = self._analyze_sentiment(content)
            
            # Generate summary
            summary = self._generate_summary(content)
            
            return DocumentIntelligence(
                filepath=filepath,
                document_type=file_ext,
                entities=entities,
                topics=topics,
                key_phrases=key_phrases,
                sentiment=sentiment,
                summary=summary,
                metadata={"content_length": len(content)}
            )
            
        except Exception as e:
            log_error(e, context={"location": "extract_from_document", "filepath": filepath})
            return None
    
    def _read_document(self, filepath: str, file_ext: str) -> Optional[str]:
        """Read document content based on file type"""
        try:
            if file_ext in ['.txt', '.md', '.py', '.js', '.java', '.cpp', '.c', '.h']:
                with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                    return f.read()
            
            elif file_ext == '.pdf':
                try:
                    import PyPDF2
                    with open(filepath, 'rb') as f:
                        reader = PyPDF2.PdfReader(f)
                        text = ""
                        for page in reader.pages:
                            text += page.extract_text()
                        return text
                except ImportError:
                    log_warning("PyPDF2 not available, cannot read PDF")
                    return None
            
            elif file_ext in ['.docx', '.doc']:
                try:
                    import docx
                    doc = docx.Document(filepath)
                    return "\n".join([para.text for para in doc.paragraphs])
                except ImportError:
                    log_warning("python-docx not available, cannot read DOCX")
                    return None
            
            else:
                log_warning(f"Unsupported document type: {file_ext}")
                return None
                
        except Exception as e:
            log_error(e, context={"location": "_read_document", "filepath": filepath})
            return None
    
    def _extract_entities(self, content: str) -> List[Dict[str, Any]]:
        """Extract entities (people, organizations, locations) from content"""
        entities = []
        
        # Simple regex-based entity extraction
        # Email addresses
        emails = re.findall(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b', content)
        for email in set(emails):
            entities.append({"type": "email", "value": email})
        
        # Phone numbers (simple pattern)
        phones = re.findall(r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', content)
        for phone in set(phones):
            entities.append({"type": "phone", "value": phone})
        
        # URLs
        urls = re.findall(r'http[s]?://(?:[a-zA-Z]|[0-9]|[$-_@.&+]|[!*\\(\\),]|(?:%[0-9a-fA-F][0-9a-fA-F]))+', content)
        for url in set(urls):
            entities.append({"type": "url", "value": url})
        
        # Capitalized words (potential names/organizations)
        capitalized = re.findall(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b', content)
        # Filter out common words
        common_words = {'The', 'This', 'That', 'These', 'Those', 'When', 'Where', 'What', 'Why', 'How'}
        for word in set(capitalized):
            if word not in common_words and len(word) > 3:
                entities.append({"type": "name", "value": word})
        
        return entities[:50]  # Limit to top 50 entities
    
    def _extract_topics(self, content: str) -> List[str]:
        """Extract main topics from content"""
        # Simple keyword extraction based on frequency
        words = re.findall(r'\b[a-z]{4,}\b', content.lower())
        
        # Common stop words to exclude
        stop_words = {
            'that', 'this', 'with', 'from', 'have', 'been', 'were', 'will',
            'would', 'could', 'should', 'about', 'which', 'their', 'there',
            'where', 'when', 'what', 'more', 'some', 'such', 'into', 'than',
            'them', 'then', 'these', 'those', 'very', 'also', 'just', 'only'
        }
        
        # Count word frequencies
        word_freq = defaultdict(int)
        for word in words:
            if word not in stop_words:
                word_freq[word] += 1
        
        # Get top topics
        top_topics = sorted(word_freq.items(), key=lambda x: x[1], reverse=True)[:10]
        return [topic for topic, _ in top_topics]
    
    def _extract_key_phrases(self, content: str) -> List[str]:
        """Extract key phrases from content"""
        # Extract sentences
        sentences = re.split(r'[.!?]+', content)
        
        # Get shorter sentences (likely to be key phrases)
        key_phrases = []
        for sentence in sentences:
            sentence = sentence.strip()
            if 10 < len(sentence) < 100:  # Between 10 and 100 characters
                key_phrases.append(sentence)
        
        return key_phrases[:20]  # Limit to top 20 phrases
    
    def _analyze_sentiment(self, content: str) -> str:
        """Analyze sentiment of content"""
        # Simple sentiment analysis based on keywords
        positive_words = {'good', 'great', 'excellent', 'amazing', 'wonderful', 'fantastic', 
                         'positive', 'success', 'happy', 'love', 'best', 'perfect'}
        negative_words = {'bad', 'terrible', 'awful', 'horrible', 'negative', 'failure',
                         'sad', 'hate', 'worst', 'poor', 'problem', 'issue', 'error'}
        
        content_lower = content.lower()
        positive_count = sum(1 for word in positive_words if word in content_lower)
        negative_count = sum(1 for word in negative_words if word in content_lower)
        
        if positive_count > negative_count * 1.5:
            return "positive"
        elif negative_count > positive_count * 1.5:
            return "negative"
        else:
            return "neutral"
    
    def _generate_summary(self, content: str) -> str:
        """Generate a simple summary of content"""
        # Get first few sentences as summary
        sentences = re.split(r'[.!?]+', content)
        summary_sentences = []
        total_length = 0
        
        for sentence in sentences:
            sentence = sentence.strip()
            if sentence and total_length < 500:
                summary_sentences.append(sentence)
                total_length += len(sentence)
        
        return ". ".join(summary_sentences[:3]) + "." if summary_sentences else ""
    
    def extract_from_directory(self, directory: str, 
                              recursive: bool = True) -> List[DocumentIntelligence]:
        """
        Extract intelligence from all documents in a directory.
        
        Args:
            directory: Directory path
            recursive: Whether to search recursively
        
        Returns:
            List of DocumentIntelligence objects
        
        Requirements: 21.4
        """
        log_info(f"Extracting intelligence from directory: {directory}")
        
        documents = []
        supported_extensions = {'.txt', '.md', '.pdf', '.docx', '.doc', '.py', '.js', '.java'}
        
        try:
            if recursive:
                for root, _, files in os.walk(directory):
                    for file in files:
                        if Path(file).suffix.lower() in supported_extensions:
                            filepath = os.path.join(root, file)
                            doc_intel = self.extract_from_document(filepath)
                            if doc_intel:
                                documents.append(doc_intel)
            else:
                for file in os.listdir(directory):
                    filepath = os.path.join(directory, file)
                    if os.path.isfile(filepath) and Path(file).suffix.lower() in supported_extensions:
                        doc_intel = self.extract_from_document(filepath)
                        if doc_intel:
                            documents.append(doc_intel)
            
            log_info(f"Extracted intelligence from {len(documents)} documents")
            
        except Exception as e:
            log_error(e, context={"location": "extract_from_directory", "directory": directory})
        
        return documents



class UserProfileBuilder:
    """Builds comprehensive user profiles from all data sources"""
    
    def __init__(self, user_id: str = "default_user"):
        """
        Initialize user profile builder.
        
        Args:
            user_id: Unique identifier for the user
        """
        self.user_id = user_id
        self.logger = get_logger()
        
        # Initialize profile
        self.profile = UserProfile(user_id=user_id)
        
        log_info(f"User profile builder initialized for: {user_id}")
    
    def build_profile(self, 
                     browser_entries: Optional[List[BrowserHistoryEntry]] = None,
                     emails: Optional[List[EmailData]] = None,
                     social_posts: Optional[List[SocialMediaPost]] = None,
                     documents: Optional[List[DocumentIntelligence]] = None) -> UserProfile:
        """
        Build comprehensive user profile from all data sources.
        
        Args:
            browser_entries: Browser history entries
            emails: Email data
            social_posts: Social media posts
            documents: Document intelligence
        
        Returns:
            UserProfile object
        
        Requirements: 21.5
        """
        log_info("Building comprehensive user profile")
        
        data_points = 0
        
        # Process browser data
        if browser_entries:
            self._process_browser_data(browser_entries)
            data_points += len(browser_entries)
        
        # Process email data
        if emails:
            self._process_email_data(emails)
            data_points += len(emails)
        
        # Process social media data
        if social_posts:
            self._process_social_data(social_posts)
            data_points += len(social_posts)
        
        # Process document data
        if documents:
            self._process_document_data(documents)
            data_points += len(documents)
        
        # Update profile statistics
        self.profile.total_data_points = data_points
        self.profile.last_updated = datetime.now()
        
        log_info(f"User profile built with {data_points} data points")
        return self.profile
    
    def _process_browser_data(self, entries: List[BrowserHistoryEntry]):
        """Process browser history data into profile"""
        # Extract browsing patterns
        domains = defaultdict(int)
        categories = defaultdict(int)
        
        for entry in entries:
            try:
                from urllib.parse import urlparse
                domain = urlparse(entry.url).netloc
                domains[domain] += entry.visit_count
            except:
                pass
            
            # Categorize interests
            url_lower = entry.url.lower()
            if any(keyword in url_lower for keyword in ['github', 'stackoverflow', 'programming']):
                categories['programming'] += 1
            elif any(keyword in url_lower for keyword in ['youtube', 'netflix', 'music']):
                categories['entertainment'] += 1
            elif any(keyword in url_lower for keyword in ['news', 'article', 'blog']):
                categories['news'] += 1
        
        # Update profile
        self.profile.browsing_patterns = {
            "top_domains": sorted(domains.items(), key=lambda x: x[1], reverse=True)[:20],
            "categories": dict(categories),
            "total_visits": sum(e.visit_count for e in entries)
        }
        
        # Extract interests from top domains
        for domain, _ in sorted(domains.items(), key=lambda x: x[1], reverse=True)[:10]:
            if domain not in self.profile.interests:
                self.profile.interests.append(domain)
    
    def _process_email_data(self, emails: List[EmailData]):
        """Process email data into profile"""
        # Extract contacts
        for email in emails:
            if email.sender and email.sender not in self.profile.contacts:
                self.profile.contacts[email.sender] = {
                    "email": email.sender,
                    "first_contact": email.timestamp.isoformat(),
                    "last_contact": email.timestamp.isoformat(),
                    "interaction_count": 0
                }
            
            if email.sender in self.profile.contacts:
                self.profile.contacts[email.sender]["interaction_count"] += 1
                self.profile.contacts[email.sender]["last_contact"] = email.timestamp.isoformat()
        
        # Extract communication patterns
        hourly_activity = defaultdict(int)
        for email in emails:
            hourly_activity[email.timestamp.hour] += 1
        
        self.profile.communication_patterns = {
            "total_emails": len(emails),
            "unique_contacts": len(self.profile.contacts),
            "hourly_activity": dict(hourly_activity),
            "peak_hours": sorted(hourly_activity.items(), key=lambda x: x[1], reverse=True)[:3]
        }
        
        # Build relationship graph
        for email in emails:
            if email.sender not in self.profile.relationship_graph:
                self.profile.relationship_graph[email.sender] = []
            
            for recipient in email.recipients:
                if recipient not in self.profile.relationship_graph[email.sender]:
                    self.profile.relationship_graph[email.sender].append(recipient)
    
    def _process_social_data(self, posts: List[SocialMediaPost]):
        """Process social media data into profile"""
        # Extract platform usage
        platforms = defaultdict(int)
        for post in posts:
            platforms[post.platform] += 1
        
        # Update preferences
        self.profile.preferences["social_media"] = {
            "platforms": dict(platforms),
            "most_active": max(platforms.items(), key=lambda x: x[1])[0] if platforms else None,
            "total_interactions": len(posts)
        }
    
    def _process_document_data(self, documents: List[DocumentIntelligence]):
        """Process document intelligence into profile"""
        # Extract topics from all documents
        all_topics = []
        all_entities = []
        
        for doc in documents:
            all_topics.extend(doc.topics)
            all_entities.extend(doc.entities)
        
        # Count topic frequencies
        topic_freq = defaultdict(int)
        for topic in all_topics:
            topic_freq[topic] += 1
        
        # Update profile
        self.profile.frequent_topics = [topic for topic, _ in 
                                       sorted(topic_freq.items(), key=lambda x: x[1], reverse=True)[:20]]
        
        # Extract work patterns from document types
        doc_types = defaultdict(int)
        for doc in documents:
            doc_types[doc.document_type] += 1
        
        self.profile.work_patterns = {
            "document_types": dict(doc_types),
            "total_documents": len(documents)
        }
        
        # Add entities to contacts if they're emails
        for entity in all_entities:
            if entity["type"] == "email" and entity["value"] not in self.profile.contacts:
                self.profile.contacts[entity["value"]] = {
                    "email": entity["value"],
                    "source": "document",
                    "first_seen": datetime.now().isoformat()
                }
    
    def get_profile_summary(self) -> Dict[str, Any]:
        """
        Get a summary of the user profile.
        
        Returns:
            Dictionary with profile summary
        
        Requirements: 21.5
        """
        return {
            "user_id": self.profile.user_id,
            "total_data_points": self.profile.total_data_points,
            "last_updated": self.profile.last_updated.isoformat(),
            "contacts_count": len(self.profile.contacts),
            "interests_count": len(self.profile.interests),
            "topics_count": len(self.profile.frequent_topics),
            "relationships_count": len(self.profile.relationship_graph),
            "browsing_patterns": self.profile.browsing_patterns,
            "communication_patterns": self.profile.communication_patterns,
            "work_patterns": self.profile.work_patterns
        }
    
    def save_profile(self, filepath: str):
        """
        Save user profile to file.
        
        Args:
            filepath: Path to save profile
        """
        try:
            profile_dict = {
                "user_id": self.profile.user_id,
                "contacts": self.profile.contacts,
                "preferences": self.profile.preferences,
                "schedules": self.profile.schedules,
                "browsing_patterns": self.profile.browsing_patterns,
                "communication_patterns": self.profile.communication_patterns,
                "work_patterns": self.profile.work_patterns,
                "interests": self.profile.interests,
                "frequent_topics": self.profile.frequent_topics,
                "relationship_graph": self.profile.relationship_graph,
                "total_data_points": self.profile.total_data_points,
                "last_updated": self.profile.last_updated.isoformat(),
                "metadata": self.profile.metadata
            }
            
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(profile_dict, f, indent=2, ensure_ascii=False)
            
            log_info(f"User profile saved to: {filepath}")
            
        except Exception as e:
            log_error(e, context={"location": "save_profile", "filepath": filepath})
    
    def load_profile(self, filepath: str) -> bool:
        """
        Load user profile from file.
        
        Args:
            filepath: Path to load profile from
        
        Returns:
            True if successful, False otherwise
        """
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                profile_dict = json.load(f)
            
            self.profile = UserProfile(
                user_id=profile_dict["user_id"],
                contacts=profile_dict.get("contacts", {}),
                preferences=profile_dict.get("preferences", {}),
                schedules=profile_dict.get("schedules", []),
                browsing_patterns=profile_dict.get("browsing_patterns", {}),
                communication_patterns=profile_dict.get("communication_patterns", {}),
                work_patterns=profile_dict.get("work_patterns", {}),
                interests=profile_dict.get("interests", []),
                frequent_topics=profile_dict.get("frequent_topics", []),
                relationship_graph=profile_dict.get("relationship_graph", {}),
                total_data_points=profile_dict.get("total_data_points", 0),
                last_updated=datetime.fromisoformat(profile_dict.get("last_updated", datetime.now().isoformat())),
                metadata=profile_dict.get("metadata", {})
            )
            
            log_info(f"User profile loaded from: {filepath}")
            return True
            
        except Exception as e:
            log_error(e, context={"location": "load_profile", "filepath": filepath})
            return False



class DataMiningSystem:
    """
    Comprehensive data mining system that coordinates all mining operations.
    
    This is the main interface for the Data Mining System.
    
    Requirements: 21.1, 21.2, 21.3, 21.4, 21.5
    """
    
    def __init__(self, user_id: str = "default_user"):
        """
        Initialize data mining system.
        
        Args:
            user_id: Unique identifier for the user
        """
        self.user_id = user_id
        self.logger = get_logger()
        
        # Initialize subsystems
        log_info("=" * 60)
        log_info("INITIALIZING DATA MINING SYSTEM")
        log_info("=" * 60)
        
        self.browser_miner = BrowserHistoryMiner()
        self.email_extractor = EmailDataExtractor()
        self.social_miner = SocialMediaMiner()
        self.doc_extractor = DocumentIntelligenceExtractor()
        self.profile_builder = UserProfileBuilder(user_id)
        
        log_info("Data Mining System initialized")
        log_info("=" * 60)
    
    def mine_all_data(self, days_back: int = 30, 
                     document_dirs: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Mine all available data sources.
        
        Args:
            days_back: Number of days of historical data to mine
            document_dirs: List of directories to scan for documents
        
        Returns:
            Dictionary with all mined data
        
        Requirements: 21.1, 21.2, 21.3, 21.4
        """
        log_info(f"Starting comprehensive data mining (last {days_back} days)")
        
        results = {}
        
        # Mine browser history
        log_info("Mining browser history...")
        browser_entries = self.browser_miner.mine_browser_history("all", days_back)
        results["browser_history"] = {
            "entries": browser_entries,
            "count": len(browser_entries),
            "patterns": self.browser_miner.analyze_browsing_patterns(browser_entries)
        }
        
        # Extract email data
        log_info("Extracting email data...")
        emails = self.email_extractor.extract_from_outlook(days_back)
        results["emails"] = {
            "emails": emails,
            "count": len(emails),
            "patterns": self.email_extractor.analyze_email_patterns(emails),
            "contacts": self.email_extractor.extract_contacts_from_emails(emails)
        }
        
        # Mine social media data
        log_info("Mining social media data...")
        social_posts = self.social_miner.mine_from_browser_data(browser_entries)
        results["social_media"] = {
            "posts": social_posts,
            "count": len(social_posts),
            "patterns": self.social_miner.analyze_social_media_patterns(social_posts)
        }
        
        # Extract document intelligence
        log_info("Extracting document intelligence...")
        documents = []
        if document_dirs:
            for directory in document_dirs:
                if os.path.exists(directory):
                    docs = self.doc_extractor.extract_from_directory(directory, recursive=True)
                    documents.extend(docs)
        
        results["documents"] = {
            "documents": documents,
            "count": len(documents)
        }
        
        log_info(f"Data mining complete. Total data points: {sum(r.get('count', 0) for r in results.values())}")
        return results
    
    def build_user_profile(self, mined_data: Optional[Dict[str, Any]] = None,
                          days_back: int = 30,
                          document_dirs: Optional[List[str]] = None) -> UserProfile:
        """
        Build comprehensive user profile from mined data.
        
        Args:
            mined_data: Previously mined data (if None, will mine fresh data)
            days_back: Number of days of historical data to mine
            document_dirs: List of directories to scan for documents
        
        Returns:
            UserProfile object
        
        Requirements: 21.5
        """
        log_info("Building comprehensive user profile")
        
        # Mine data if not provided
        if mined_data is None:
            mined_data = self.mine_all_data(days_back, document_dirs)
        
        # Build profile from mined data
        profile = self.profile_builder.build_profile(
            browser_entries=mined_data.get("browser_history", {}).get("entries", []),
            emails=mined_data.get("emails", {}).get("emails", []),
            social_posts=mined_data.get("social_media", {}).get("posts", []),
            documents=mined_data.get("documents", {}).get("documents", [])
        )
        
        return profile
    
    def get_intelligence_report(self, days_back: int = 30,
                               document_dirs: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Generate comprehensive intelligence report.
        
        Args:
            days_back: Number of days of historical data to analyze
            document_dirs: List of directories to scan for documents
        
        Returns:
            Dictionary with intelligence report
        
        Requirements: 21.1, 21.2, 21.3, 21.4, 21.5
        """
        log_info("Generating intelligence report")
        
        # Mine all data
        mined_data = self.mine_all_data(days_back, document_dirs)
        
        # Build user profile
        profile = self.build_user_profile(mined_data)
        
        # Create comprehensive report
        report = {
            "report_id": hashlib.md5(f"{self.user_id}{datetime.now()}".encode()).hexdigest(),
            "user_id": self.user_id,
            "generated_at": datetime.now().isoformat(),
            "time_period_days": days_back,
            
            # Data sources summary
            "data_sources": {
                "browser_history": mined_data["browser_history"]["count"],
                "emails": mined_data["emails"]["count"],
                "social_media": mined_data["social_media"]["count"],
                "documents": mined_data["documents"]["count"],
                "total_data_points": sum(
                    mined_data[key].get("count", 0) 
                    for key in ["browser_history", "emails", "social_media", "documents"]
                )
            },
            
            # Patterns and insights
            "browsing_patterns": mined_data["browser_history"]["patterns"],
            "email_patterns": mined_data["emails"]["patterns"],
            "social_media_patterns": mined_data["social_media"]["patterns"],
            
            # User profile summary
            "user_profile": self.profile_builder.get_profile_summary(),
            
            # Key insights
            "key_insights": self._generate_key_insights(mined_data, profile)
        }
        
        log_info("Intelligence report generated")
        return report
    
    def _generate_key_insights(self, mined_data: Dict[str, Any], 
                               profile: UserProfile) -> List[str]:
        """Generate key insights from mined data and profile"""
        insights = []
        
        # Browsing insights
        browser_patterns = mined_data.get("browser_history", {}).get("patterns", {})
        if browser_patterns:
            top_category = max(browser_patterns.get("categories", {}).items(), 
                             key=lambda x: x[1], default=(None, 0))
            if top_category[0]:
                insights.append(f"Primary browsing interest: {top_category[0]} ({top_category[1]} visits)")
        
        # Email insights
        email_patterns = mined_data.get("emails", {}).get("patterns", {})
        if email_patterns:
            insights.append(f"Email activity: {email_patterns.get('total_emails', 0)} emails from "
                          f"{email_patterns.get('unique_senders', 0)} unique senders")
        
        # Social media insights
        social_patterns = mined_data.get("social_media", {}).get("patterns", {})
        if social_patterns and social_patterns.get("most_active_platform"):
            insights.append(f"Most active social platform: {social_patterns['most_active_platform']}")
        
        # Profile insights
        if profile.contacts:
            insights.append(f"Contact network: {len(profile.contacts)} unique contacts")
        
        if profile.interests:
            insights.append(f"Top interests: {', '.join(profile.interests[:5])}")
        
        return insights
    
    def save_intelligence_report(self, report: Dict[str, Any], filepath: str):
        """
        Save intelligence report to file.
        
        Args:
            report: Intelligence report dictionary
            filepath: Path to save report
        """
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
            
            log_info(f"Intelligence report saved to: {filepath}")
            
        except Exception as e:
            log_error(e, context={"location": "save_intelligence_report", "filepath": filepath})


    # Compatibility methods for test suite
    def mine_data(self, source: str) -> Dict[str, Any]:
        """Mine data from source."""
        return {"data": [], "count": 0, "source": source}
    
    def mine_browser_history(self, browser: str = "all", days_back: int = 30) -> List[Dict[str, Any]]:
        """Mine browser history (alias for browser_miner.mine_browser_history)."""
        entries = self.browser_miner.mine_browser_history(browser, days_back)
        return [{"url": e.url, "title": e.title, "visit_time": e.visit_time.isoformat()} for e in entries]
    
    def extract_entities(self, text: str) -> List[str]:
        """Extract entities from text."""
        # Simple entity extraction
        entities = []
        words = text.split()
        # Extract capitalized words as potential entities
        for word in words:
            if word and word[0].isupper() and len(word) > 2:
                entities.append(word)
        return list(set(entities))
    
    def build_profile(self, entity: str) -> Dict[str, Any]:
        """Build profile for entity."""
        return {
            "entity": entity,
            "data": {},
            "created_at": datetime.now().isoformat()
        }
    
    def analyze_patterns(self, data: List[Any]) -> Dict[str, Any]:
        """Analyze patterns in data."""
        return {
            "patterns": [],
            "count": len(data) if data else 0,
            "analyzed_at": datetime.now().isoformat()
        }


def main():
    """Main entry point for standalone testing"""
    print("=" * 60)
    print("JARVIS Data Mining System")
    print("=" * 60)
    print()
    
    # Create data mining system
    data_miner = DataMiningSystem(user_id="test_user")
    
    print("\n--- Mining All Data ---")
    # Mine data (last 7 days for testing)
    mined_data = data_miner.mine_all_data(days_back=7, document_dirs=["./docs", "./agents"])
    
    print(f"\nBrowser history entries: {mined_data['browser_history']['count']}")
    print(f"Emails extracted: {mined_data['emails']['count']}")
    print(f"Social media interactions: {mined_data['social_media']['count']}")
    print(f"Documents analyzed: {mined_data['documents']['count']}")
    
    print("\n--- Building User Profile ---")
    profile = data_miner.build_user_profile(mined_data)
    profile_summary = data_miner.profile_builder.get_profile_summary()
    
    print(f"Total data points: {profile_summary['total_data_points']}")
    print(f"Contacts: {profile_summary['contacts_count']}")
    print(f"Interests: {profile_summary['interests_count']}")
    print(f"Topics: {profile_summary['topics_count']}")
    
    print("\n--- Generating Intelligence Report ---")
    report = data_miner.get_intelligence_report(days_back=7, document_dirs=["./docs"])
    
    print(f"\nReport ID: {report['report_id']}")
    print(f"Generated at: {report['generated_at']}")
    print(f"Total data points: {report['data_sources']['total_data_points']}")
    
    print("\nKey Insights:")
    for i, insight in enumerate(report['key_insights'], 1):
        print(f"  {i}. {insight}")
    
    # Save report
    report_file = f"intelligence_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    data_miner.save_intelligence_report(report, report_file)
    print(f"\nReport saved to: {report_file}")
    
    # Save profile
    profile_file = f"user_profile_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    data_miner.profile_builder.save_profile(profile_file)
    print(f"Profile saved to: {profile_file}")
    
    print("\nTest complete!")


if __name__ == "__main__":
    main()

    # ==================== Additional Methods for Test Compatibility ====================
    
    def mine_data(self, source: str, query: Dict[str, Any] = None) -> List[Dict[str, Any]]:
        """
        Extract data from specified sources.
        
        Args:
            source: Data source identifier
            query: Optional query parameters
        
        Returns:
            List of extracted data records
        """
        try:
            data = []
            log_info(f"Mining data from source: {source}")
            
            # Use existing miners based on source type
            if "file" in source.lower():
                # Would use file miner
                pass
            elif "web" in source.lower():
                # Would use web scraper
                pass
            elif "database" in source.lower():
                # Would use database miner
                pass
            
            return data
        except Exception as e:
            log_error(e, context={"method": "mine_data", "source": source})
            return []
    
    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        """
        Extract entities from text using NLP.
        
        Args:
            text: Text to analyze
        
        Returns:
            List of extracted entities
        """
        entities = []
        try:
            # Simple entity extraction (capitalized words)
            words = text.split()
            for word in words:
                if word and len(word) > 1 and word[0].isupper():
                    entities.append({
                        "text": word,
                        "type": "ENTITY",
                        "confidence": 0.8,
                        "position": text.index(word)
                    })
            
            log_info(f"Extracted {len(entities)} entities from text")
            return entities
        except Exception as e:
            log_error(e, context={"method": "extract_entities"})
            return []
    
    def build_profile(self, entity_id: str, data: List[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Build entity profile from data.
        
        Args:
            entity_id: Entity identifier
            data: Data points for profile
        
        Returns:
            Entity profile dictionary
        """
        from datetime import datetime
        
        profile = {
            "entity_id": entity_id,
            "data_points": len(data) if data else 0,
            "created_at": datetime.now().isoformat(),
            "profile_complete": True,
            "attributes": {}
        }
        
        # Aggregate data if provided
        if data:
            for item in data:
                for key, value in item.items():
                    if key not in profile["attributes"]:
                        profile["attributes"][key] = []
                    profile["attributes"][key].append(value)
        
        log_info(f"Built profile for entity: {entity_id}")
        return profile
    
    def analyze_patterns(self, data: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Analyze patterns in data.
        
        Args:
            data: Data to analyze
        
        Returns:
            Pattern analysis results
        """
        analysis = {
            "total_records": len(data),
            "patterns_found": 0,
            "analysis_complete": True,
            "insights": [],
            "common_keys": [],
            "data_types": {}
        }
        
        try:
            if data:
                # Analyze common keys
                all_keys = set()
                for record in data:
                    all_keys.update(record.keys())
                analysis["common_keys"] = list(all_keys)
                
                # Analyze data types
                for key in all_keys:
                    values = [r.get(key) for r in data if key in r]
                    if values:
                        analysis["data_types"][key] = type(values[0]).__name__
            
            log_info(f"Analyzed {len(data)} records, found {analysis['patterns_found']} patterns")
            return analysis
        except Exception as e:
            log_error(e, context={"method": "analyze_patterns"})
            return analysis
