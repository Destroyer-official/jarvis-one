"""
Document Agent for JARVIS - Handles reading and processing various document formats.
Supports PDF, DOCX, and plain text files with automatic chunking and memory storage.
"""

import os
import re
import logging
from typing import List, Dict, Optional, Tuple
from datetime import datetime
from dataclasses import dataclass

# Configure logging
logger = logging.getLogger(__name__)

try:
    import pypdf
except ImportError:
    pypdf = None

try:
    from docx import Document as DocxDocument
except ImportError:
    DocxDocument = None


@dataclass
class DocumentChunk:
    """Represents a chunk of a document."""
    chunk_id: int
    content: str
    token_count: int
    metadata: Dict


class DocumentAgent:
    """
    Agent for reading and processing documents.
    
    Features:
    - Read PDF files using pypdf
    - Read DOCX files using python-docx
    - Read plain text files
    - Chunk large documents into manageable segments
    - Store documents in Memory Module
    - Extract entities and build knowledge graph
    """
    
    def __init__(self, memory_module=None, max_chunk_tokens: int = 512):
        """
        Initialize the Document Agent.
        
        Args:
            memory_module: MemoryModule instance for storage
            max_chunk_tokens: Maximum tokens per chunk (default: 512)
        """
        self.memory_module = memory_module
        self.max_chunk_tokens = max_chunk_tokens
        
        logger.info(f"Initializing DocumentAgent with max_chunk_tokens={max_chunk_tokens}")
        
        # Check for required libraries
        if pypdf is None:
            logger.warning("pypdf not installed. PDF reading will not work.")
        if DocxDocument is None:
            logger.warning("python-docx not installed. DOCX reading will not work.")
    
    def read_pdf(self, file_path: str) -> str:
        """
        Read content from a PDF file.
        
        Args:
            file_path: Path to the PDF file
            
        Returns:
            Extracted text content
            
        Raises:
            ImportError: If pypdf is not installed
            FileNotFoundError: If file doesn't exist
            Exception: For other PDF reading errors
        """
        logger.info(f"Reading PDF file: {file_path}")
        
        if pypdf is None:
            logger.error("pypdf library not installed")
            raise ImportError("pypdf library is required for PDF reading. Install with: pip install pypdf")
        
        if not os.path.exists(file_path):
            logger.error(f"PDF file not found: {file_path}")
            raise FileNotFoundError(f"PDF file not found: {file_path}")
        
        try:
            text_content = []
            
            with open(file_path, 'rb') as file:
                pdf_reader = pypdf.PdfReader(file)
                num_pages = len(pdf_reader.pages)
                logger.debug(f"PDF has {num_pages} pages")
                
                # Extract text from each page
                for page_num, page in enumerate(pdf_reader.pages, start=1):
                    page_text = page.extract_text()
                    if page_text.strip():
                        text_content.append(f"--- Page {page_num} ---\n{page_text}")
                        logger.debug(f"Extracted {len(page_text)} characters from page {page_num}")
            
            total_text = "\n\n".join(text_content)
            logger.info(f"Successfully read PDF: {len(total_text)} characters from {num_pages} pages")
            return total_text
        
        except Exception as e:
            logger.error(f"Error reading PDF file {file_path}: {str(e)}")
            raise Exception(f"Error reading PDF file: {str(e)}")
    
    def read_docx(self, file_path: str) -> str:
        """
        Read content from a DOCX file.
        
        Args:
            file_path: Path to the DOCX file
            
        Returns:
            Extracted text content
            
        Raises:
            ImportError: If python-docx is not installed
            FileNotFoundError: If file doesn't exist
            Exception: For other DOCX reading errors
        """
        logger.info(f"Reading DOCX file: {file_path}")
        
        if DocxDocument is None:
            logger.error("python-docx library not installed")
            raise ImportError("python-docx library is required for DOCX reading. Install with: pip install python-docx")
        
        if not os.path.exists(file_path):
            logger.error(f"DOCX file not found: {file_path}")
            raise FileNotFoundError(f"DOCX file not found: {file_path}")
        
        try:
            doc = DocxDocument(file_path)
            
            # Extract text from paragraphs
            paragraphs = []
            for para in doc.paragraphs:
                if para.text.strip():
                    paragraphs.append(para.text)
            
            logger.debug(f"Extracted {len(paragraphs)} paragraphs")
            
            # Extract text from tables
            tables_text = []
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells)
                    if row_text.strip():
                        tables_text.append(row_text)
            
            logger.debug(f"Extracted {len(tables_text)} table rows")
            
            # Combine all content
            content = "\n\n".join(paragraphs)
            if tables_text:
                content += "\n\n--- Tables ---\n" + "\n".join(tables_text)
            
            logger.info(f"Successfully read DOCX: {len(content)} characters")
            return content
        
        except Exception as e:
            logger.error(f"Error reading DOCX file {file_path}: {str(e)}")
            raise Exception(f"Error reading DOCX file: {str(e)}")
    
    def read_text(self, file_path: str, encoding: str = 'utf-8') -> str:
        """
        Read content from a plain text file.
        
        Args:
            file_path: Path to the text file
            encoding: File encoding (default: utf-8)
            
        Returns:
            File content as string
            
        Raises:
            FileNotFoundError: If file doesn't exist
            Exception: For other file reading errors
        """
        logger.info(f"Reading text file: {file_path} with encoding: {encoding}")
        
        if not os.path.exists(file_path):
            logger.error(f"Text file not found: {file_path}")
            raise FileNotFoundError(f"Text file not found: {file_path}")
        
        try:
            with open(file_path, 'r', encoding=encoding) as file:
                content = file.read()
                logger.info(f"Successfully read text file: {len(content)} characters")
                return content
        except UnicodeDecodeError:
            logger.warning(f"UTF-8 decoding failed, trying latin-1 encoding")
            # Try with different encoding if utf-8 fails
            try:
                with open(file_path, 'r', encoding='latin-1') as file:
                    content = file.read()
                    logger.info(f"Successfully read text file with latin-1: {len(content)} characters")
                    return content
            except Exception as e:
                logger.error(f"Error reading text file with fallback encoding: {str(e)}")
                raise Exception(f"Error reading text file with fallback encoding: {str(e)}")
        except Exception as e:
            logger.error(f"Error reading text file {file_path}: {str(e)}")
            raise Exception(f"Error reading text file: {str(e)}")
    
    def chunk_document(self, content: str, overlap_tokens: int = 50) -> List[DocumentChunk]:
        """
        Split a document into chunks of approximately max_chunk_tokens.
        Uses simple word-based tokenization with overlap for context preservation.
        
        Args:
            content: Document content to chunk
            overlap_tokens: Number of tokens to overlap between chunks (default: 50)
            
        Returns:
            List of DocumentChunk objects
        """
        logger.debug(f"Chunking document with max_chunk_tokens={self.max_chunk_tokens}, overlap={overlap_tokens}")
        
        # Simple tokenization by splitting on whitespace
        words = content.split()
        logger.debug(f"Document has {len(words)} words")
        
        if len(words) <= self.max_chunk_tokens:
            # Document is small enough, return as single chunk
            logger.debug("Document fits in single chunk")
            return [DocumentChunk(
                chunk_id=0,
                content=content,
                token_count=len(words),
                metadata={"total_chunks": 1}
            )]
        
        chunks = []
        chunk_id = 0
        start_idx = 0
        
        while start_idx < len(words):
            # Calculate end index for this chunk
            end_idx = min(start_idx + self.max_chunk_tokens, len(words))
            
            # Extract chunk words
            chunk_words = words[start_idx:end_idx]
            chunk_content = " ".join(chunk_words)
            
            # Create chunk object
            chunk = DocumentChunk(
                chunk_id=chunk_id,
                content=chunk_content,
                token_count=len(chunk_words),
                metadata={
                    "start_token": start_idx,
                    "end_token": end_idx,
                    "total_tokens": len(words)
                }
            )
            chunks.append(chunk)
            
            # Break if we've reached the end of the document
            if end_idx >= len(words):
                break
            
            # Move to next chunk with overlap
            start_idx = end_idx - overlap_tokens
            chunk_id += 1
        
        # Update total_chunks metadata
        for chunk in chunks:
            chunk.metadata["total_chunks"] = len(chunks)
        
        logger.info(f"Created {len(chunks)} chunks from {len(words)} words")
        return chunks
    
    def store_document(self, file_path: str, content: str, 
                      metadata: Optional[Dict] = None) -> Dict:
        """
        Store document content in Memory Module with chunking.
        Automatically extracts entities and updates knowledge graph.
        
        Args:
            file_path: Path to the original document
            content: Document content
            metadata: Optional metadata (file type, author, etc.)
            
        Returns:
            Dictionary with storage statistics
        """
        logger.info(f"Storing document: {file_path}")
        
        if self.memory_module is None:
            logger.error("Memory Module not initialized")
            raise ValueError("Memory Module not initialized. Cannot store document.")
        
        # Prepare metadata
        file_name = os.path.basename(file_path)
        file_ext = os.path.splitext(file_name)[1].lower()
        timestamp = datetime.now().isoformat()
        
        logger.debug(f"Document metadata: file_name={file_name}, file_type={file_ext}")
        
        doc_metadata = {
            "file_name": file_name,
            "file_path": file_path,
            "file_type": file_ext,
            "timestamp": timestamp,
            "source": "document_agent",
            **(metadata or {})
        }
        
        # Chunk the document
        chunks = self.chunk_document(content)
        
        # Store each chunk in the documents collection
        stored_chunks = 0
        logger.debug(f"Storing {len(chunks)} chunks")
        
        for chunk in chunks:
            try:
                # Generate embedding for the chunk
                embedding = self.memory_module.embedding_model.encode(chunk.content, show_progress_bar=False).tolist()
                
                # Create unique ID for this chunk
                chunk_id = f"doc_{file_name}_{chunk.chunk_id}_{timestamp}_{hash(chunk.content) % 10000}"
                
                # Combine metadata
                chunk_metadata = {
                    **doc_metadata,
                    "chunk_id": chunk.chunk_id,
                    "chunk_tokens": chunk.token_count,
                    **chunk.metadata
                }
                
                # Store in ChromaDB documents collection
                self.memory_module.documents.add(
                    ids=[chunk_id],
                    embeddings=[embedding],
                    documents=[chunk.content],
                    metadatas=[chunk_metadata]
                )
                
                stored_chunks += 1
                logger.debug(f"Stored chunk {chunk.chunk_id}/{len(chunks)}")
            
            except Exception as e:
                logger.warning(f"Could not store chunk {chunk.chunk_id}: {e}")
        
        # Extract entities and update knowledge graph
        entities_extracted = self._extract_and_store_entities(content, file_name)
        
        result = {
            "file_name": file_name,
            "total_chunks": len(chunks),
            "stored_chunks": stored_chunks,
            "total_tokens": sum(c.token_count for c in chunks),
            "entities_extracted": entities_extracted,
            "timestamp": timestamp
        }
        
        logger.info(f"Successfully stored document: {stored_chunks}/{len(chunks)} chunks, {entities_extracted} entities")
        return result
    
    def _extract_and_store_entities(self, content: str, source: str) -> int:
        """
        Extract entities from document content and store in knowledge graph.
        Uses simple pattern matching for basic entity extraction.
        
        Args:
            content: Document content
            source: Source document name
            
        Returns:
            Number of entities extracted
        """
        if self.memory_module is None:
            return 0
        
        logger.debug(f"Extracting entities from {source}")
        entities_count = 0
        timestamp = datetime.now().isoformat()
        
        # Simple pattern-based entity extraction
        # Email addresses
        email_pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
        emails = re.findall(email_pattern, content)
        
        for email in set(emails):
            entity_id = f"email_{hash(email) % 100000}"
            entity = {
                "id": entity_id,
                "text": email,
                "type": "EMAIL",
                "confidence": 0.9,
                "first_seen": timestamp,
                "last_seen": timestamp,
                "mentions": 1,
                "source": source
            }
            
            try:
                if entity_id in self.memory_module.knowledge_graph["entities"]:
                    existing = self.memory_module.knowledge_graph["entities"][entity_id]
                    existing["last_seen"] = timestamp
                    existing["mentions"] = existing.get("mentions", 0) + 1
                else:
                    self.memory_module.knowledge_graph["entities"][entity_id] = entity
                
                entities_count += 1
            except Exception as e:
                print(f"Warning: Could not store entity {email}: {e}")
        
        # URLs
        url_pattern = r'https?://[^\s<>"{}|\\^`\[\]]+'
        urls = re.findall(url_pattern, content)
        
        for url in set(urls):
            entity_id = f"url_{hash(url) % 100000}"
            entity = {
                "id": entity_id,
                "text": url,
                "type": "URL",
                "confidence": 0.95,
                "first_seen": timestamp,
                "last_seen": timestamp,
                "mentions": 1,
                "source": source
            }
            
            try:
                if entity_id in self.memory_module.knowledge_graph["entities"]:
                    existing = self.memory_module.knowledge_graph["entities"][entity_id]
                    existing["last_seen"] = timestamp
                    existing["mentions"] = existing.get("mentions", 0) + 1
                else:
                    self.memory_module.knowledge_graph["entities"][entity_id] = entity
                
                entities_count += 1
            except Exception as e:
                print(f"Warning: Could not store entity {url}: {e}")
        
        # Phone numbers
        phone_pattern = r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b'
        phones = re.findall(phone_pattern, content)
        
        for phone in set(phones):
            entity_id = f"phone_{hash(phone) % 100000}"
            entity = {
                "id": entity_id,
                "text": phone,
                "type": "PHONE",
                "confidence": 0.85,
                "first_seen": timestamp,
                "last_seen": timestamp,
                "mentions": 1,
                "source": source
            }
            
            try:
                if entity_id in self.memory_module.knowledge_graph["entities"]:
                    existing = self.memory_module.knowledge_graph["entities"][entity_id]
                    existing["last_seen"] = timestamp
                    existing["mentions"] = existing.get("mentions", 0) + 1
                else:
                    self.memory_module.knowledge_graph["entities"][entity_id] = entity
                
                entities_count += 1
            except Exception as e:
                print(f"Warning: Could not store entity {phone}: {e}")
        
        # Save knowledge graph to disk
        if entities_count > 0:
            self.memory_module._save_knowledge_graph()
            logger.info(f"Extracted and stored {entities_count} entities from {source}")
        else:
            logger.debug(f"No entities found in {source}")
        
        return entities_count
    
    def read_document(self, file_path: str, store: bool = True, 
                     metadata: Optional[Dict] = None) -> Dict:
        """
        Read a document and optionally store it in memory.
        Automatically detects file type and uses appropriate reader.
        
        Args:
            file_path: Path to the document
            store: Whether to store in Memory Module (default: True)
            metadata: Optional metadata for storage
            
        Returns:
            Dictionary with content and statistics
        """
        logger.info(f"Reading document: {file_path} (store={store})")
        file_ext = os.path.splitext(file_path)[1].lower()
        logger.debug(f"Detected file type: {file_ext}")
        
        try:
            if file_ext == '.pdf':
                content = self.read_pdf(file_path)
            elif file_ext in ['.docx', '.doc']:
                content = self.read_docx(file_path)
            elif file_ext in ['.txt', '.md', '.log', '.csv', '.json', '.xml', '.html']:
                content = self.read_text(file_path)
            else:
                content = self.read_text(file_path)
        
        except Exception as e:
            logger.error(f"Failed to read document {file_path}: {str(e)}")
            return {
                "success": False,
                "error": str(e),
                "file_path": file_path
            }
        
        result = {
            "success": True,
            "file_path": file_path,
            "file_type": file_ext,
            "content": content,
            "content_length": len(content),
            "word_count": len(content.split())
        }
        
        logger.info(f"Successfully read document: {len(content)} chars, {result['word_count']} words")
        
        if store and self.memory_module is not None:
            try:
                storage_stats = self.store_document(file_path, content, metadata)
                result["storage"] = storage_stats
            except Exception as e:
                logger.error(f"Failed to store document: {str(e)}")
                result["storage_error"] = str(e)
        
        return result
    
    def search_documents(self, query: str, top_k: int = 5) -> List[Dict]:
        """
        Search stored documents using semantic search.
        
        Args:
            query: Search query
            top_k: Number of results to return
            
        Returns:
            List of matching document chunks with metadata
        """
        logger.info(f"Searching documents: query='{query}', top_k={top_k}")
        
        if self.memory_module is None:
            logger.error("Memory Module not initialized")
            raise ValueError("Memory Module not initialized. Cannot search documents.")
        
        memories = self.memory_module.retrieve_similar(
            query=query,
            top_k=top_k,
            collection="documents"
        )
        
        logger.debug(f"Found {len(memories)} matching documents")
        
        results = []
        for mem in memories:
            results.append({
                "content": mem.content,
                "relevance_score": mem.relevance_score,
                "file_name": mem.metadata.get("file_name", "unknown"),
                "file_type": mem.metadata.get("file_type", "unknown"),
                "chunk_id": mem.metadata.get("chunk_id", 0),
                "timestamp": mem.metadata.get("timestamp", ""),
                "metadata": mem.metadata
            })
        
        logger.info(f"Returning {len(results)} search results")
        return results
