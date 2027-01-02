"""
Memory Module for JARVIS - Persistent memory with semantic search and knowledge graph.
Uses SQLite/ sqlite-vec for vectors and sentence-transformers for embeddings.
"""

import os
import json
from datetime import datetime
from collections import deque
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass, asdict
import re

from jarvis_one.memory.embedding_compat import load_sentence_transformer
from jarvis_one.memory.sqlite_vec_store import PersistentVectorClient
from jarvis_one.ui.ui_feedback import get_ui_feedback

# Import error handling
from jarvis_one.core.errors import (
    StorageError, RetrievalError, EmbeddingError, KnowledgeGraphError,
    log_error, log_warning, log_info, handle_errors
)


@dataclass
class Memory:
    """Represents a single memory entry."""
    id: str
    content: str
    role: str  # "user" or "assistant"
    timestamp: str
    metadata: Dict
    relevance_score: float = 0.0


@dataclass
class Entity:
    """Represents an extracted entity from conversations."""
    id: str
    text: str
    type: str  # PERSON, ORG, DATE, etc.
    confidence: float
    first_seen: str
    last_seen: str
    mentions: int


@dataclass
class Relationship:
    """Represents a relationship between entities."""
    source_entity: str
    target_entity: str
    relation_type: str
    confidence: float
    context: str


class MemoryModule:
    """
    Persistent memory system with semantic search and knowledge graph.
    
    Features:
    - Long-term storage using ChromaDB
    - Semantic search using embeddings
    - Short-term buffer for reference resolution
    - Knowledge graph for entity relationships
    """
    
    def __init__(self, persist_directory: str, embedding_model_path: str = "", 
                 buffer_size: int = 20, collections_config: Dict = None,
                 reranker_model_path: Optional[str] = None,
                 embedding_base_url: Optional[str] = None,
                 allow_local_fallback: bool = False):
        """
        Initialize the Memory Module.
        
        Args:
            persist_directory: Path to ChromaDB storage
            embedding_model_path: Path to sentence-transformers model
            buffer_size: Number of recent messages to keep in buffer
            collections_config: Dictionary of collection names
            reranker_model_path: Optional path to reranker model for hybrid search
        """
        self.persist_directory = persist_directory
        self.buffer_size = buffer_size
        self.reranker_model_path = reranker_model_path
        
        # Create directory if it doesn't exist
        os.makedirs(persist_directory, exist_ok=True)
        
        # Initialize ChromaDB
        print("🧠 Initializing Memory Module...", end="", flush=True)
        self.client = PersistentVectorClient(persist_directory)
        
        # Collection names
        self.collections_config = collections_config or {
            "conversations": "jarvis_conversations",
            "preferences": "jarvis_preferences",
            "documents": "jarvis_documents",
            "code_snippets": "jarvis_code"
        }
        
        # Initialize collections
        self.conversations = self._get_or_create_collection(
            self.collections_config["conversations"]
        )
        self.preferences = self._get_or_create_collection(
            self.collections_config["preferences"]
        )
        self.documents = self._get_or_create_collection(
            self.collections_config["documents"]
        )
        self.code_snippets = self._get_or_create_collection(
            self.collections_config["code_snippets"]
        )
        
        # Load embedding model (defaults to lazy HTTP client; never eagerly imports torch)
        print(" Loading embeddings...", end="", flush=True)
        embed_kwargs: Dict[str, Any] = {"trust_remote_code": True}
        if embedding_base_url:
            embed_kwargs["base_url"] = embedding_base_url
        if allow_local_fallback:
            embed_kwargs["allow_local_fallback"] = True
        self.embedding_model = load_sentence_transformer(
            embedding_model_path,
            **embed_kwargs,
        )
        
        # Short-term buffer (deque for efficient operations)
        self.buffer = deque(maxlen=buffer_size)
        
        # Knowledge graph storage (simple JSON-based for now)
        self.kg_path = os.path.join(persist_directory, "knowledge_graph.json")
        self.knowledge_graph = self._load_knowledge_graph()
        
        print(" Ready!")
    
    def _get_or_create_collection(self, name: str):
        """Get existing collection or create new one."""
        try:
            return self.client.get_collection(name=name)
        except Exception:
            return self.client.create_collection(
                name=name,
                metadata={"hnsw:space": "cosine"}
            )

    @staticmethod
    def _is_dim_mismatch(exc: Exception) -> bool:
        msg = str(exc).lower()
        return "expecting embedding with dimension" in msg or ("dimension" in msg and "got" in msg)

    def _rebuild_collection_for_dim(self, attr_name: str, coll_name: str):
        """Rebuild a Chroma collection when the active embedder's dimension changed, preserving documents."""
        old_coll = getattr(self, attr_name, None)
        snapshot: dict[str, Any] = {}
        if old_coll is not None:
            try:
                snapshot = old_coll.get(include=["documents", "metadatas"]) or {}
            except Exception:
                snapshot = {}
        try:
            self.client.delete_collection(name=coll_name)
        except Exception:
            pass
        new_coll = self.client.create_collection(
            name=coll_name,
            metadata={"hnsw:space": "cosine"},
        )
        setattr(self, attr_name, new_coll)
        ids = list(snapshot.get("ids") or [])
        docs = list(snapshot.get("documents") or [])
        metas = list(snapshot.get("metadatas") or [])
        valid_ids: list[str] = []
        valid_docs: list[str] = []
        valid_metas: list[Any] = []
        for idx, doc_id in enumerate(ids):
            doc = docs[idx] if idx < len(docs) else None
            if not isinstance(doc, str) or not doc:
                continue
            valid_ids.append(doc_id)
            valid_docs.append(doc)
            valid_metas.append(metas[idx] if idx < len(metas) else {})
        if valid_ids:
            try:
                re_embs = self.embedding_model.encode(valid_docs, show_progress_bar=False).tolist()
                new_coll.add(
                    ids=valid_ids,
                    embeddings=re_embs,
                    documents=valid_docs,
                    metadatas=valid_metas,
                )
            except Exception as exc:
                log_warning(f"Migrating existing vectors for {coll_name} failed cleanly: {exc}")
        log_info(f"Migrated Chroma collection {coll_name} to active embedding dimension")
        return new_coll
    
    def _load_knowledge_graph(self) -> Dict:
        """Load knowledge graph from disk."""
        if os.path.exists(self.kg_path):
            try:
                with open(self.kg_path, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except:
                pass
        return {"entities": {}, "relationships": []}
    
    def _save_knowledge_graph(self):
        """Save knowledge graph to disk."""
        try:
            with open(self.kg_path, 'w', encoding='utf-8') as f:
                json.dump(self.knowledge_graph, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Warning: Could not save knowledge graph: {e}")

    
    def store_conversation(self, user_msg: str, assistant_msg: str, 
                          metadata: Optional[Dict] = None):
        """
        Store a conversation turn in long-term memory.
        
        Args:
            user_msg: User's message
            assistant_msg: Assistant's response
            metadata: Optional metadata (agent used, sentiment, etc.)
        """
        timestamp = datetime.now().isoformat()
        metadata = metadata or {}
        
        try:
            # Generate embeddings
            user_embedding = self.embedding_model.encode(user_msg, show_progress_bar=False).tolist()
            assistant_embedding = self.embedding_model.encode(assistant_msg, show_progress_bar=False).tolist()
        except Exception as e:
            error = EmbeddingError(user_msg + assistant_msg, e)
            log_error(error)
            # Continue without embeddings - still add to buffer
            user_embedding = None
            assistant_embedding = None
        
        # Create unique IDs
        user_id = f"user_{timestamp}_{hash(user_msg) % 10000}"
        assistant_id = f"assistant_{timestamp}_{hash(assistant_msg) % 10000}"
        
        # Store in ChromaDB (only if embeddings were generated)
        if user_embedding and assistant_embedding:
            add_kwargs = {
                "ids": [user_id, assistant_id],
                "embeddings": [user_embedding, assistant_embedding],
                "documents": [user_msg, assistant_msg],
                "metadatas": [
                    {"role": "user", "timestamp": timestamp, **metadata},
                    {"role": "assistant", "timestamp": timestamp, **metadata},
                ],
            }
            try:
                self.conversations.add(**add_kwargs)
                log_info("Conversation stored successfully")
            except Exception as e:
                if self._is_dim_mismatch(e):
                    try:
                        self._rebuild_collection_for_dim(
                            "conversations", self.collections_config["conversations"]
                        )
                        self.conversations.add(**add_kwargs)
                        log_info("Conversation stored successfully after collection migration")
                    except Exception as retry_err:
                        error = StorageError("store", "conversation", retry_err)
                        log_error(error)
                else:
                    error = StorageError("store", "conversation", e)
                    log_error(error)
        
        # Add to short-term buffer (always do this, even if storage fails)
        try:
            self.buffer.append({
                "role": "user",
                "content": user_msg,
                "timestamp": timestamp
            })
            self.buffer.append({
                "role": "assistant",
                "content": assistant_msg,
                "timestamp": timestamp
            })
        except Exception as e:
            log_error(e, context={"operation": "buffer_append"})
        
        # Automatically extract and store entities from both messages
        try:
            self._extract_and_store_entities(user_msg, assistant_msg)
        except Exception as e:
            log_warning(f"Entity extraction failed: {str(e)}")
    
    def retrieve_similar(self, query: str, top_k: int = 5, 
                        collection: str = "conversations") -> List[Memory]:
        """
        Retrieve semantically similar memories.
        
        Args:
            query: Search query
            top_k: Number of results to return
            collection: Which collection to search
            
        Returns:
            List of Memory objects sorted by relevance
        """
        # Get the appropriate collection
        if collection == "conversations":
            attr_name = "conversations"
        elif collection == "preferences":
            attr_name = "preferences"
        elif collection == "documents":
            attr_name = "documents"
        elif collection == "code_snippets":
            attr_name = "code_snippets"
        else:
            attr_name = "conversations"
        coll = getattr(self, attr_name)
        
        try:
            # Generate query embedding
            try:
                query_embedding = self.embedding_model.encode(query, show_progress_bar=False, is_query=True).tolist()
            except TypeError:
                query_embedding = self.embedding_model.encode(query, show_progress_bar=False).tolist()
        except Exception as e:
            error = EmbeddingError(query, e)
            log_error(error)
            return []
        
        try:
            # Query ChromaDB
            try:
                results = coll.query(
                    query_embeddings=[query_embedding],
                    n_results=top_k
                )
            except Exception as q_err:
                if self._is_dim_mismatch(q_err):
                    coll_name = self.collections_config.get(attr_name, attr_name)
                    coll = self._rebuild_collection_for_dim(attr_name, coll_name)
                    results = coll.query(
                        query_embeddings=[query_embedding],
                        n_results=top_k
                    )
                else:
                    raise
            
            # Convert to Memory objects
            memories = []
            if results['ids'] and len(results['ids'][0]) > 0:
                for i in range(len(results['ids'][0])):
                    memory = Memory(
                        id=results['ids'][0][i],
                        content=results['documents'][0][i],
                        role=results['metadatas'][0][i].get('role', 'unknown'),
                        timestamp=results['metadatas'][0][i].get('timestamp', ''),
                        metadata=results['metadatas'][0][i],
                        relevance_score=1.0 - results['distances'][0][i]  # Convert distance to similarity
                    )
                    memories.append(memory)
            
            # UI feedback for memory retrieval
            ui = get_ui_feedback()
            ui.memory_retrieval(len(memories), query if len(query) < 50 else None)
            
            log_info(f"Retrieved {len(memories)} memories for query")
            return memories
        except Exception as e:
            error = RetrievalError(query, collection, e)
            log_error(error)
            return []
    
    def add_to_buffer(self, message: Dict):
        """
        Add a message to the short-term buffer.
        
        Args:
            message: Dictionary with 'role' and 'content' keys
        """
        if 'timestamp' not in message:
            message['timestamp'] = datetime.now().isoformat()
        self.buffer.append(message)
    
    def get_buffer(self) -> List[Dict]:
        """
        Get all messages in the short-term buffer.
        
        Returns:
            List of message dictionaries
        """
        return list(self.buffer)
    
    def resolve_reference(self, text: str) -> str:
        """
        Resolve pronouns and references using short-term buffer context.
        
        Args:
            text: Text containing potential references
            
        Returns:
            Text with resolved references (or original if no resolution)
        """
        # Simple pronoun resolution using buffer context
        pronouns = ['it', 'that', 'this', 'they', 'them', 'those', 'these']
        text_lower = text.lower()
        
        # Check if text contains pronouns
        has_pronoun = any(pronoun in text_lower.split() for pronoun in pronouns)
        
        if not has_pronoun or len(self.buffer) == 0:
            return text
        
        # Get recent context (last 5 messages)
        recent_context = list(self.buffer)[-5:]
        
        # Build context string
        context_str = "\n".join([
            f"{msg['role']}: {msg['content']}" 
            for msg in recent_context
        ])
        
        # Return text with context hint
        return f"[Context: {context_str}]\n\nCurrent query: {text}"

    
    def store_preference(self, preference: str, category: str = "general"):
        """
        Store a user preference with high priority.
        
        Args:
            preference: The preference statement
            category: Category of preference (general, voice, automation, etc.)
        """
        timestamp = datetime.now().isoformat()
        embedding = self.embedding_model.encode(preference, show_progress_bar=False).tolist()
        pref_id = f"pref_{category}_{timestamp}_{hash(preference) % 10000}"
        
        pref_kwargs = {
            "ids": [pref_id],
            "embeddings": [embedding],
            "documents": [preference],
            "metadatas": [{
                "category": category,
                "timestamp": timestamp,
                "priority": "high"
            }],
        }
        try:
            self.preferences.add(**pref_kwargs)
        except Exception as e:
            if self._is_dim_mismatch(e):
                try:
                    self._rebuild_collection_for_dim(
                        "preferences", self.collections_config["preferences"]
                    )
                    self.preferences.add(**pref_kwargs)
                    return
                except Exception as retry_err:
                    e = retry_err
            print(f"Warning: Could not store preference: {e}")
    
    def _extract_and_store_entities(self, user_msg: str, assistant_msg: str):
        """
        Automatically extract and store entities from conversation messages.
        
        Args:
            user_msg: User's message
            assistant_msg: Assistant's response
        """
        # Combine messages for entity extraction
        combined_text = f"{user_msg} {assistant_msg}"
        
        # Extract entities
        entities = self.extract_entities(combined_text)
        
        # Store each entity
        for entity in entities:
            self.store_entity(entity)
    
    def extract_entities(self, text: str) -> List[Entity]:
        """
        Extract named entities from text using spaCy NER.
        
        Args:
            text: Text to extract entities from
            
        Returns:
            List of Entity objects
        """
        # Lazy load spaCy model (cache miss as None so missing optional dep does not spam warnings)
        if not hasattr(self, 'nlp'):
            try:
                import spacy
                self.nlp = spacy.load("en_core_web_sm")
            except Exception as e:
                self.nlp = None
                log_warning(f"spaCy NER unavailable (falling back cleanly): {e}")
        if self.nlp is None:
            return []
        
        try:
            doc = self.nlp(text)
            entities = []
            timestamp = datetime.now().isoformat()
            
            for ent in doc.ents:
                # Create entity ID from text and type
                entity_id = f"{ent.label_}_{ent.text.replace(' ', '_').lower()}"
                
                # Check if entity already exists
                if entity_id in self.knowledge_graph["entities"]:
                    existing = self.knowledge_graph["entities"][entity_id]
                    entity = Entity(
                        id=entity_id,
                        text=ent.text,
                        type=ent.label_,
                        confidence=1.0,  # spaCy doesn't provide confidence scores
                        first_seen=existing["first_seen"],
                        last_seen=timestamp,
                        mentions=existing["mentions"] + 1
                    )
                else:
                    entity = Entity(
                        id=entity_id,
                        text=ent.text,
                        type=ent.label_,
                        confidence=1.0,
                        first_seen=timestamp,
                        last_seen=timestamp,
                        mentions=1
                    )
                
                entities.append(entity)
            
            return entities
        except Exception as e:
            print(f"Warning: Entity extraction failed: {e}")
            return []
    
    def store_entity(self, entity: Entity, relationships: Optional[List[Relationship]] = None):
        """
        Store an entity in the knowledge graph.
        
        Args:
            entity: Entity object to store
            relationships: Optional list of relationships
        """
        try:
            entity_dict = asdict(entity)
            
            # Update or add entity
            if entity.id in self.knowledge_graph["entities"]:
                # Update existing entity
                existing = self.knowledge_graph["entities"][entity.id]
                existing["last_seen"] = entity.last_seen
                existing["mentions"] = existing.get("mentions", 0) + 1
            else:
                # Add new entity
                self.knowledge_graph["entities"][entity.id] = entity_dict
            
            # Add relationships
            if relationships:
                for rel in relationships:
                    rel_dict = asdict(rel)
                    self.knowledge_graph["relationships"].append(rel_dict)
            
            # Save to disk
            self._save_knowledge_graph()
            log_info(f"Stored entity: {entity.text} ({entity.type})")
        except Exception as e:
            error = KnowledgeGraphError("store_entity", entity.text, e)
            log_error(error)
    
    def query_knowledge_graph(self, query: str) -> List[Entity]:
        """
        Query the knowledge graph for entities.
        
        Args:
            query: Search query
            
        Returns:
            List of matching Entity objects
        """
        query_lower = query.lower()
        matching_entities = []
        
        for entity_id, entity_data in self.knowledge_graph["entities"].items():
            if query_lower in entity_data["text"].lower():
                matching_entities.append(Entity(**entity_data))
        
        return matching_entities
    
    def _keyword_search(self, query: str, collection, top_k: int = 10) -> List[Memory]:
        """
        Perform keyword-based full-text search.
        
        Args:
            query: Search query
            collection: ChromaDB collection to search
            top_k: Number of results to return
            
        Returns:
            List of Memory objects with keyword matches
        """
        try:
            # Get all documents from collection
            results = collection.get()
            
            if not results['ids']:
                return []
            
            # Simple keyword matching with scoring
            query_terms = set(query.lower().split())
            scored_results = []
            
            for i, doc in enumerate(results['documents']):
                doc_lower = doc.lower()
                doc_terms = set(doc_lower.split())
                
                # Calculate keyword match score
                # 1. Exact phrase match (highest priority)
                if query.lower() in doc_lower:
                    score = 1.0
                # 2. All terms present
                elif query_terms.issubset(doc_terms):
                    score = 0.8
                # 3. Partial term match
                else:
                    matching_terms = query_terms.intersection(doc_terms)
                    if matching_terms:
                        score = len(matching_terms) / len(query_terms) * 0.6
                    else:
                        continue  # No match, skip
                
                memory = Memory(
                    id=results['ids'][i],
                    content=doc,
                    role=results['metadatas'][i].get('role', 'unknown'),
                    timestamp=results['metadatas'][i].get('timestamp', ''),
                    metadata=results['metadatas'][i],
                    relevance_score=score
                )
                scored_results.append(memory)
            
            # Sort by score and return top_k
            scored_results.sort(key=lambda x: x.relevance_score, reverse=True)
            return scored_results[:top_k]
            
        except Exception as e:
            print(f"Warning: Keyword search failed: {e}")
            return []
    
    def _is_code_query(self, query: str) -> bool:
        """
        Detect if query is looking for code snippets.
        
        Args:
            query: Search query
            
        Returns:
            True if query appears to be code-related
        """
        code_indicators = [
            'function', 'class', 'def ', 'import', 'const ', 'let ', 'var ',
            'code', 'snippet', 'implementation', 'example', 'syntax',
            '()', '{}', '[]', '=>', 'async', 'await'
        ]
        query_lower = query.lower()
        return any(indicator in query_lower for indicator in code_indicators)
    
    def _is_conceptual_query(self, query: str) -> bool:
        """
        Detect if query is conceptual/semantic in nature.
        
        Args:
            query: Search query
            
        Returns:
            True if query appears to be conceptual
        """
        conceptual_indicators = [
            'what', 'why', 'how', 'explain', 'describe', 'understand',
            'meaning', 'concept', 'idea', 'theory', 'principle',
            'difference', 'similar', 'compare', 'relationship'
        ]
        query_lower = query.lower()
        return any(indicator in query_lower for indicator in conceptual_indicators)
    
    def _combine_results(self, semantic_results: List[Memory], 
                        keyword_results: List[Memory],
                        semantic_weight: float = 0.6,
                        keyword_weight: float = 0.4) -> List[Memory]:
        """
        Combine semantic and keyword search results with weighted scoring.
        
        Args:
            semantic_results: Results from semantic search
            keyword_results: Results from keyword search
            semantic_weight: Weight for semantic scores
            keyword_weight: Weight for keyword scores
            
        Returns:
            Combined and re-ranked list of Memory objects
        """
        # Create a dictionary to merge results by ID
        combined = {}
        
        # Add semantic results
        for mem in semantic_results:
            combined[mem.id] = {
                'memory': mem,
                'semantic_score': mem.relevance_score,
                'keyword_score': 0.0
            }
        
        # Add/update with keyword results
        for mem in keyword_results:
            if mem.id in combined:
                combined[mem.id]['keyword_score'] = mem.relevance_score
            else:
                combined[mem.id] = {
                    'memory': mem,
                    'semantic_score': 0.0,
                    'keyword_score': mem.relevance_score
                }
        
        # Calculate combined scores
        final_results = []
        for item in combined.values():
            combined_score = (
                item['semantic_score'] * semantic_weight +
                item['keyword_score'] * keyword_weight
            )
            memory = item['memory']
            memory.relevance_score = combined_score
            final_results.append(memory)
        
        # Sort by combined score
        final_results.sort(key=lambda x: x.relevance_score, reverse=True)
        return final_results
    
    def _rerank_results(self, query: str, results: List[Memory]) -> List[Memory]:
        """
        Rerank results using the reranker model for better relevance.
        
        Args:
            query: Original search query
            results: List of Memory objects to rerank
            
        Returns:
            Reranked list of Memory objects
        """
        # Lazy load reranker model
        if not hasattr(self, 'reranker'):
            try:
                from transformers import AutoModelForSequenceClassification, AutoTokenizer
                import torch
                
                reranker_path = getattr(self, 'reranker_model_path', None)
                if not reranker_path or not os.path.exists(reranker_path):
                    log_warning("Reranker model not found, skipping reranking")
                    return results
                
                print("Loading reranker model...", end="", flush=True)
                self.reranker_tokenizer = AutoTokenizer.from_pretrained(reranker_path)
                self.reranker = AutoModelForSequenceClassification.from_pretrained(reranker_path)
                self.reranker.eval()
                print(" Done!")
                
            except Exception as e:
                print(f"Warning: Could not load reranker model: {e}")
                self.reranker = None
                return results
        
        if self.reranker is None:
            return results
        
        try:
            import torch
            
            # Prepare pairs for reranking
            pairs = [[query, mem.content] for mem in results]
            
            # Get reranker scores
            with torch.no_grad():
                inputs = self.reranker_tokenizer(
                    pairs, 
                    padding=True, 
                    truncation=True, 
                    return_tensors='pt', 
                    max_length=512
                )
                scores = self.reranker(**inputs, return_dict=True).logits.view(-1, ).float()
                scores = scores.cpu().numpy()
            
            # Update relevance scores with reranker scores
            for i, mem in enumerate(results):
                # Normalize reranker score to 0-1 range using sigmoid
                import math
                normalized_score = 1 / (1 + math.exp(-scores[i]))
                mem.relevance_score = normalized_score
            
            # Sort by new scores
            results.sort(key=lambda x: x.relevance_score, reverse=True)
            return results
            
        except Exception as e:
            print(f"Warning: Reranking failed: {e}")
            return results
    
    def hybrid_search(self, query: str, top_k: int = 5, 
                     use_reranker: bool = False,
                     collection: str = "conversations") -> List[Memory]:
        """
        Perform hybrid search combining semantic and keyword matching.
        
        This method intelligently combines:
        1. Semantic search using vector embeddings (for conceptual queries)
        2. Keyword-based full-text search (for exact matches, code snippets)
        3. Optional reranking for improved relevance
        
        The search automatically adjusts weights based on query type:
        - Code queries: Prioritize keyword matches (70% keyword, 30% semantic)
        - Conceptual queries: Prioritize semantic matches (80% semantic, 20% keyword)
        - Default: Balanced approach (60% semantic, 40% keyword)
        
        Args:
            query: Search query
            top_k: Number of results to return
            use_reranker: Whether to use reranker model for result prioritization
            collection: Which collection to search
            
        Returns:
            List of Memory objects ranked by relevance
        """
        # Get the appropriate collection
        if collection == "conversations":
            coll = self.conversations
        elif collection == "preferences":
            coll = self.preferences
        elif collection == "documents":
            coll = self.documents
        elif collection == "code_snippets":
            coll = self.code_snippets
        else:
            coll = self.conversations
        
        # Determine query type and adjust weights
        is_code = self._is_code_query(query)
        is_conceptual = self._is_conceptual_query(query)
        
        if is_code:
            # Prioritize keyword matches for code
            semantic_weight = 0.3
            keyword_weight = 0.7
            search_k = top_k * 3  # Get more candidates for better keyword matching
        elif is_conceptual:
            # Prioritize semantic matches for concepts
            semantic_weight = 0.8
            keyword_weight = 0.2
            search_k = top_k * 2
        else:
            # Balanced approach
            semantic_weight = 0.6
            keyword_weight = 0.4
            search_k = top_k * 2
        
        # Perform both searches
        semantic_results = self.retrieve_similar(query, top_k=search_k, collection=collection)
        keyword_results = self._keyword_search(query, coll, top_k=search_k)
        
        # Combine results with weighted scoring
        combined_results = self._combine_results(
            semantic_results, 
            keyword_results,
            semantic_weight,
            keyword_weight
        )
        
        # Take top candidates before reranking
        candidates = combined_results[:top_k * 2]
        
        # Optional reranking
        if use_reranker and len(candidates) > 0:
            candidates = self._rerank_results(query, candidates)
        
        # UI feedback for hybrid search
        ui = get_ui_feedback()
        ui.memory_retrieval(len(candidates[:top_k]), query if len(query) < 50 else None)
        
        # Return final top_k results
        return candidates[:top_k]
    
    def get_context_window(self, query: str, max_memories: int = 5) -> str:
        """
        Build a context window containing only relevant long-term memories.
        Combines semantic and keyword search via hybrid search.
        
        Args:
            query: Current user query
            max_memories: Maximum number of long-term memories to include
            
        Returns:
            Formatted context string of archival memories
        """
        # Use hybrid search for better results
        memories = self.hybrid_search(query, top_k=max_memories, use_reranker=True)
        
        if not memories:
            return ""
            
        context_parts = []
        for mem in memories:
            # Format: [timestamp] [role]: content
            # Try to format timestamp nicely if possible
            time_str = ""
            try:
                dt = datetime.fromisoformat(mem.timestamp)
                time_str = f"[{dt.strftime('%Y-%m-%d %H:%M')}] "
            except:
                pass
                
            context_parts.append(f"{time_str}[{mem.role.upper()}]: {mem.content}")
        
        return "\n".join(context_parts)
    
    def clear_buffer(self):
        """Clear the short-term buffer."""
        self.buffer.clear()
    
    def get_stats(self) -> Dict:
        """
        Get memory statistics.
        
        Returns:
            Dictionary with memory stats
        """
        try:
            conv_count = self.conversations.count()
            pref_count = self.preferences.count()
            doc_count = self.documents.count()
            code_count = self.code_snippets.count()
            
            return {
                "conversations": conv_count,
                "preferences": pref_count,
                "documents": doc_count,
                "code_snippets": code_count,
                "buffer_size": len(self.buffer),
                "entities": len(self.knowledge_graph["entities"]),
                "relationships": len(self.knowledge_graph["relationships"])
            }
        except Exception as e:
            return {"error": str(e)}
