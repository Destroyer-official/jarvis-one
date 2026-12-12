"""
Knowledge Graph Module for JARVIS - Comprehensive entity and relationship management.

This module provides a comprehensive knowledge graph implementation with:
- Entity storage and retrieval with property management
- Relationship management with bidirectional support
- Graph traversal and path finding algorithms
- Pattern detection and entity extraction from text
- Semantic querying and hybrid search
- Persistent storage with JSON serialization

The knowledge graph is designed to be production-ready with:
- Comprehensive error handling and logging
- Type hints for all public methods
- Detailed docstrings following Google style
- Safe file operations with automatic directory creation
- Optimized graph operations using adjacency lists

Requirements: 12.2, 22.5, 17.1-17.5
Tasks: 26, 28
"""

import os
import json
import hashlib
from datetime import datetime
from typing import List, Dict, Optional, Set, Tuple, Any
from dataclasses import dataclass, field, asdict
from collections import defaultdict, deque
import logging

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class Entity:
    """
    Represents an entity in the knowledge graph.
    
    An entity is a node in the knowledge graph with a type, name, and properties.
    Entities can represent people, companies, projects, locations, or any other
    concept that needs to be tracked and related to other entities.
    
    Attributes:
        entity_type: The type/category of the entity (e.g., "person", "company")
        name: The unique name/identifier of the entity
        properties: Dictionary of additional properties and metadata
        created_at: ISO format timestamp of when the entity was created
        updated_at: ISO format timestamp of last update
        confidence: Confidence score (0.0-1.0) for entity extraction
        source: Source of the entity (e.g., "user", "text_extraction")
        mentions: Number of times this entity has been referenced
    """
    entity_type: str
    name: str
    properties: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())
    confidence: float = 1.0
    source: str = "user"
    mentions: int = 1
    
    @property
    def id(self) -> str:
        """Generate unique ID for entity."""
        return f"{self.entity_type}_{self.name.replace(' ', '_').lower()}"
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert entity to dictionary."""
        return {
            "entity_type": self.entity_type,
            "name": self.name,
            "properties": self.properties,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "confidence": self.confidence,
            "source": self.source,
            "mentions": self.mentions
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Entity':
        """Create entity from dictionary."""
        return cls(
            entity_type=data.get("entity_type", "unknown"),
            name=data.get("name", ""),
            properties=data.get("properties", {}),
            created_at=data.get("created_at", datetime.now().isoformat()),
            updated_at=data.get("updated_at", datetime.now().isoformat()),
            confidence=data.get("confidence", 1.0),
            source=data.get("source", "user"),
            mentions=data.get("mentions", 1)
        )


@dataclass
class Relationship:
    """
    Represents a relationship between entities in the knowledge graph.
    
    A relationship is a directed edge connecting two entities with a specific type.
    Relationships can optionally be bidirectional, meaning they apply in both directions.
    
    Attributes:
        source: Name of the source entity
        target: Name of the target entity
        relationship_type: Type of relationship (e.g., "works_at", "knows", "manages")
        properties: Dictionary of additional relationship metadata
        created_at: ISO format timestamp of when the relationship was created
        confidence: Confidence score (0.0-1.0) for relationship inference
        bidirectional: Whether the relationship applies in both directions
    """
    source: str
    target: str
    relationship_type: str
    properties: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    confidence: float = 1.0
    bidirectional: bool = False
    
    @property
    def id(self) -> str:
        """Generate unique ID for relationship."""
        return hashlib.md5(
            f"{self.source}:{self.target}:{self.relationship_type}".encode()
        ).hexdigest()[:16]
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert relationship to dictionary."""
        return {
            "source": self.source,
            "target": self.target,
            "relationship_type": self.relationship_type,
            "properties": self.properties,
            "created_at": self.created_at,
            "confidence": self.confidence,
            "bidirectional": self.bidirectional
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Relationship':
        """Create relationship from dictionary."""
        return cls(
            source=data.get("source", ""),
            target=data.get("target", ""),
            relationship_type=data.get("relationship_type", "related_to"),
            properties=data.get("properties", {}),
            created_at=data.get("created_at", datetime.now().isoformat()),
            confidence=data.get("confidence", 1.0),
            bidirectional=data.get("bidirectional", False)
        )


class KnowledgeGraph:
    """
    Comprehensive Knowledge Graph for JARVIS.
    
    Features:
    - Entity storage and retrieval
    - Relationship management
    - Graph traversal and path finding
    - Pattern detection
    - Semantic querying
    """
    
    def __init__(self, persist_path: str = "jarvis_memory/knowledge_graph.json"):
        """
        Initialize the Knowledge Graph.
        
        Args:
            persist_path: Path to persist the knowledge graph
        """
        self.persist_path = persist_path
        self.entities: Dict[str, Entity] = {}
        self.relationships: List[Relationship] = []
        self.adjacency_list: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        
        # Create directory if needed
        os.makedirs(os.path.dirname(persist_path) if os.path.dirname(persist_path) else ".", exist_ok=True)
        
        # Load existing data
        self._load()
        
        logger.info(f"Knowledge Graph initialized with {len(self.entities)} entities and {len(self.relationships)} relationships")
    
    def _load(self) -> None:
        """
        Load knowledge graph from disk.
        
        Reads the persisted JSON file and reconstructs the knowledge graph state,
        including all entities, relationships, and adjacency list. If the file
        doesn't exist or cannot be read, starts with an empty graph.
        
        Raises:
            No exceptions are raised; errors are logged as warnings.
        """
        if os.path.exists(self.persist_path):
            try:
                with open(self.persist_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    
                # Load entities
                for entity_data in data.get("entities", []):
                    entity = Entity.from_dict(entity_data)
                    self.entities[entity.name] = entity
                
                # Load relationships
                for rel_data in data.get("relationships", []):
                    rel = Relationship.from_dict(rel_data)
                    self.relationships.append(rel)
                    self._add_to_adjacency(rel)
                    
            except Exception as e:
                logger.warning(f"Could not load knowledge graph: {e}")
    
    def _save(self) -> None:
        """
        Save knowledge graph to disk.
        
        Serializes the entire knowledge graph state to a JSON file, including
        all entities, relationships, and metadata. The file is written with
        proper formatting and UTF-8 encoding for readability.
        
        The saved data includes:
            - All entities with their properties
            - All relationships with their properties
            - Metadata (last updated timestamp, counts)
        
        Raises:
            No exceptions are raised; errors are logged.
        """
        try:
            data = {
                "entities": [e.to_dict() for e in self.entities.values()],
                "relationships": [r.to_dict() for r in self.relationships],
                "metadata": {
                    "last_updated": datetime.now().isoformat(),
                    "entity_count": len(self.entities),
                    "relationship_count": len(self.relationships)
                }
            }
            with open(self.persist_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Could not save knowledge graph: {e}")
    
    def _add_to_adjacency(self, rel: Relationship) -> None:
        """
        Add relationship to adjacency list for efficient graph traversal.
        
        Updates the internal adjacency list representation to include the new
        relationship. If the relationship is bidirectional, adds edges in both
        directions.
        
        Args:
            rel: The relationship to add to the adjacency list
        """
        self.adjacency_list[rel.source].append((rel.target, rel.relationship_type))
        if rel.bidirectional:
            self.adjacency_list[rel.target].append((rel.source, rel.relationship_type))
    
    def add_entity(self, entity: Entity) -> bool:
        """
        Add an entity to the knowledge graph.
        
        Args:
            entity: Entity to add
            
        Returns:
            True if added, False if updated existing
        """
        try:
            if entity.name in self.entities:
                # Update existing entity
                existing = self.entities[entity.name]
                existing.mentions += 1
                existing.updated_at = datetime.now().isoformat()
                existing.properties.update(entity.properties)
                self._save()
                logger.debug(f"Updated existing entity: {entity.name}")
                return False
            else:
                self.entities[entity.name] = entity
                self._save()
                logger.debug(f"Added new entity: {entity.name}")
                return True
        except Exception as e:
            logger.error(f"Error adding entity {entity.name}: {e}")
            raise
    
    def get_entity(self, name: str) -> Optional[Entity]:
        """
        Get an entity by name.
        
        Args:
            name: Entity name
            
        Returns:
            Entity if found, None otherwise
        """
        try:
            return self.entities.get(name)
        except Exception as e:
            logger.error(f"Error getting entity {name}: {e}")
            return None
    
    def add_relationship(self, relationship: Relationship) -> bool:
        """
        Add a relationship between entities.
        
        Args:
            relationship: Relationship to add
            
        Returns:
            True if added successfully
        """
        try:
            # Check if entities exist
            if relationship.source not in self.entities:
                logger.warning(f"Source entity '{relationship.source}' not found")
                return False
            if relationship.target not in self.entities:
                logger.warning(f"Target entity '{relationship.target}' not found")
                return False
            
            # Check for duplicate
            for existing in self.relationships:
                if (existing.source == relationship.source and 
                    existing.target == relationship.target and
                    existing.relationship_type == relationship.relationship_type):
                    logger.debug(f"Relationship already exists: {relationship.source} -> {relationship.target}")
                    return False
            
            self.relationships.append(relationship)
            self._add_to_adjacency(relationship)
            self._save()
            logger.debug(f"Added relationship: {relationship.source} -> {relationship.target} ({relationship.relationship_type})")
            return True
        except Exception as e:
            logger.error(f"Error adding relationship: {e}")
            return False
    
    def get_relationships(self, entity_name: str) -> List[Relationship]:
        """
        Get all relationships for an entity.
        
        Args:
            entity_name: Name of the entity
            
        Returns:
            List of relationships where entity is source or target
        """
        try:
            result = []
            for rel in self.relationships:
                if rel.source == entity_name or rel.target == entity_name:
                    result.append(rel)
            return result
        except Exception as e:
            logger.error(f"Error getting relationships for {entity_name}: {e}")
            return []
    
    def query_relationships(self, relationship_type: Optional[str] = None, 
                           source: Optional[str] = None,
                           target: Optional[str] = None) -> List[Relationship]:
        """
        Query relationships with optional filters.
        
        Args:
            relationship_type: Optional filter by relationship type
            source: Optional filter by source entity
            target: Optional filter by target entity
            
        Returns:
            List of matching relationships
        """
        try:
            results = self.relationships.copy()
            
            if relationship_type:
                results = [r for r in results if r.relationship_type == relationship_type]
            
            if source:
                results = [r for r in results if r.source == source]
            
            if target:
                results = [r for r in results if r.target == target]
            
            logger.debug(f"Query relationships found {len(results)} results")
            return results
        except Exception as e:
            logger.error(f"Error querying relationships: {e}")
            return []
    
    def query_entities_by_type(self, entity_type: str) -> List[Entity]:
        """
        Query entities by type.
        
        Args:
            entity_type: Type to filter by
            
        Returns:
            List of matching entities
        """
        return [e for e in self.entities.values() if e.entity_type == entity_type]
    
    def find_path(self, start: str, end: str, max_depth: int = 10) -> Optional[List[str]]:
        """
        Find a path between two entities using Breadth-First Search (BFS).
        
        Uses BFS to find the shortest path between two entities in the graph.
        The algorithm is optimized with early termination and visited set to
        avoid cycles and redundant exploration.
        
        Time Complexity: O(V + E) where V is vertices and E is edges
        Space Complexity: O(V) for the visited set and queue
        
        Args:
            start: Starting entity name
            end: Target entity name
            max_depth: Maximum path length to search (default: 10)
            
        Returns:
            List of entity names forming the shortest path, or None if no path exists
            
        Example:
            >>> kg.find_path("Alice", "Bob")
            ["Alice", "Company", "Bob"]
        """
        if start not in self.entities or end not in self.entities:
            logger.debug(f"Cannot find path: start or end entity not found")
            return None
        
        if start == end:
            return [start]
        
        # BFS with early termination
        queue = deque([(start, [start])])
        visited = {start}
        
        while queue:
            current, path = queue.popleft()
            
            # Depth limit check
            if len(path) > max_depth:
                continue
            
            # Explore neighbors using adjacency list for O(1) lookup
            for neighbor, _ in self.adjacency_list.get(current, []):
                if neighbor == end:
                    logger.debug(f"Found path from {start} to {end}: length {len(path) + 1}")
                    return path + [neighbor]
                
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [neighbor]))
        
        logger.debug(f"No path found from {start} to {end}")
        return None
    
    def get_neighbors(self, entity_name: str) -> List[Entity]:
        """
        Get neighboring entities.
        
        Args:
            entity_name: Name of the entity
            
        Returns:
            List of neighboring entities
        """
        neighbors = []
        for neighbor_name, _ in self.adjacency_list.get(entity_name, []):
            if neighbor_name in self.entities:
                neighbors.append(self.entities[neighbor_name])
        return neighbors
    
    def update_entity(self, name: str, properties: Dict[str, Any]) -> bool:
        """
        Update entity properties.
        
        Args:
            name: Entity name
            properties: New properties to merge
            
        Returns:
            True if updated successfully
        """
        try:
            if name not in self.entities:
                logger.warning(f"Cannot update non-existent entity: {name}")
                return False
            
            entity = self.entities[name]
            entity.properties.update(properties)
            entity.updated_at = datetime.now().isoformat()
            self._save()
            logger.debug(f"Updated entity properties: {name}")
            return True
        except Exception as e:
            logger.error(f"Error updating entity {name}: {e}")
            return False
    
    def remove_entity(self, name: str) -> bool:
        """
        Remove an entity and its relationships.
        
        Args:
            name: Entity name to remove
            
        Returns:
            True if removed successfully
        """
        try:
            if name not in self.entities:
                logger.warning(f"Cannot remove non-existent entity: {name}")
                return False
            
            # Remove entity
            del self.entities[name]
            
            # Remove relationships
            removed_rels = len([r for r in self.relationships if r.source == name or r.target == name])
            self.relationships = [
                r for r in self.relationships 
                if r.source != name and r.target != name
            ]
            
            # Update adjacency list
            if name in self.adjacency_list:
                del self.adjacency_list[name]
            for key in self.adjacency_list:
                self.adjacency_list[key] = [
                    (n, t) for n, t in self.adjacency_list[key] if n != name
                ]
            
            self._save()
            logger.debug(f"Removed entity {name} and {removed_rels} relationships")
            return True
        except Exception as e:
            logger.error(f"Error removing entity {name}: {e}")
            return False
    
    def delete_entity(self, name: str) -> bool:
        """
        Delete an entity and its relationships (alias for remove_entity).
        
        Args:
            name: Entity name to delete
            
        Returns:
            True if deleted successfully
        """
        return self.remove_entity(name)
    
    def search(self, query: str, limit: int = 10) -> List[Entity]:
        """
        Search entities by name or properties.
        
        Args:
            query: Search query
            limit: Maximum results
            
        Returns:
            List of matching entities
        """
        try:
            query_lower = query.lower()
            results = []
            
            for entity in self.entities.values():
                score = 0
                
                # Check name
                if query_lower in entity.name.lower():
                    score += 10
                
                # Check type
                if query_lower in entity.entity_type.lower():
                    score += 5
                
                # Check properties
                for key, value in entity.properties.items():
                    if query_lower in str(value).lower():
                        score += 3
                
                if score > 0:
                    results.append((entity, score))
            
            # Sort by score and return top results
            results.sort(key=lambda x: x[1], reverse=True)
            logger.debug(f"Search for '{query}' found {len(results)} results")
            return [e for e, _ in results[:limit]]
        except Exception as e:
            logger.error(f"Error searching for '{query}': {e}")
            return []
    
    def get_stats(self) -> Dict[str, Any]:
        """
        Get comprehensive knowledge graph statistics.
        
        Computes and returns various statistics about the knowledge graph,
        including entity counts, relationship counts, type distributions,
        and most connected entities.
        
        Returns:
            Dictionary containing:
                - total_entities: Total number of entities
                - total_relationships: Total number of relationships
                - entity_types: Count of entities by type
                - relationship_types: Count of relationships by type
                - most_connected: List of most connected entities
                
        Example:
            >>> stats = kg.get_stats()
            >>> print(f"Total entities: {stats['total_entities']}")
        """
        entity_types = defaultdict(int)
        relationship_types = defaultdict(int)
        
        for entity in self.entities.values():
            entity_types[entity.entity_type] += 1
        
        for rel in self.relationships:
            relationship_types[rel.relationship_type] += 1
        
        return {
            "total_entities": len(self.entities),
            "total_relationships": len(self.relationships),
            "entity_types": dict(entity_types),
            "relationship_types": dict(relationship_types),
            "most_connected": self._get_most_connected(5),
            "average_connections": len(self.relationships) * 2 / max(len(self.entities), 1)
        }
    
    def _get_most_connected(self, limit: int = 5) -> List[Tuple[str, int]]:
        """
        Get most connected entities by relationship count.
        
        Args:
            limit: Maximum number of entities to return
            
        Returns:
            List of tuples (entity_name, connection_count) sorted by count
        """
        connections = defaultdict(int)
        for rel in self.relationships:
            connections[rel.source] += 1
            connections[rel.target] += 1
        
        sorted_connections = sorted(
            connections.items(), 
            key=lambda x: x[1], 
            reverse=True
        )
        return sorted_connections[:limit]
    
    def validate_integrity(self) -> Dict[str, Any]:
        """
        Validate knowledge graph integrity and consistency.
        
        Checks for:
            - Orphaned relationships (referencing non-existent entities)
            - Inconsistencies between relationships list and adjacency list
            - Duplicate relationships
            
        Returns:
            Dictionary with validation results:
                - is_valid: Boolean indicating if graph is valid
                - orphaned_relationships: List of relationships with missing entities
                - duplicate_relationships: List of duplicate relationships
                - inconsistencies: List of other inconsistencies found
                
        Example:
            >>> result = kg.validate_integrity()
            >>> if not result['is_valid']:
            >>>     print(f"Found {len(result['orphaned_relationships'])} orphaned relationships")
        """
        orphaned = []
        duplicates = []
        inconsistencies = []
        
        # Check for orphaned relationships
        for rel in self.relationships:
            if rel.source not in self.entities:
                orphaned.append(f"Source '{rel.source}' not found for relationship to '{rel.target}'")
            if rel.target not in self.entities:
                orphaned.append(f"Target '{rel.target}' not found for relationship from '{rel.source}'")
        
        # Check for duplicate relationships
        seen = set()
        for rel in self.relationships:
            key = (rel.source, rel.target, rel.relationship_type)
            if key in seen:
                duplicates.append(f"Duplicate: {rel.source} -> {rel.target} ({rel.relationship_type})")
            seen.add(key)
        
        # Check adjacency list consistency
        adjacency_count = sum(len(neighbors) for neighbors in self.adjacency_list.values())
        expected_count = len(self.relationships) + sum(1 for r in self.relationships if r.bidirectional)
        if adjacency_count != expected_count:
            inconsistencies.append(f"Adjacency list count ({adjacency_count}) doesn't match expected ({expected_count})")
        
        is_valid = len(orphaned) == 0 and len(duplicates) == 0 and len(inconsistencies) == 0
        
        if is_valid:
            logger.info("Knowledge graph integrity validation passed")
        else:
            logger.warning(f"Knowledge graph integrity issues found: {len(orphaned)} orphaned, {len(duplicates)} duplicates, {len(inconsistencies)} inconsistencies")
        
        return {
            "is_valid": is_valid,
            "orphaned_relationships": orphaned,
            "duplicate_relationships": duplicates,
            "inconsistencies": inconsistencies
        }
    
    def extract_entities_from_text(self, text: str) -> List[Entity]:
        """
        Extract entities from text using pattern matching.
        
        Args:
            text: Text to extract entities from
            
        Returns:
            List of extracted entities
        """
        import re
        entities = []
        timestamp = datetime.now().isoformat()
        
        # Simple pattern-based extraction
        # Capitalized words (potential names/places)
        capitalized = re.findall(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b', text)
        for name in capitalized:
            if len(name) > 2:  # Skip short words
                entity = Entity(
                    entity_type="UNKNOWN",
                    name=name,
                    properties={"extracted_from": text[:100]},
                    created_at=timestamp,
                    confidence=0.7,
                    source="text_extraction"
                )
                entities.append(entity)
        
        # Email addresses
        emails = re.findall(r'\b[\w.-]+@[\w.-]+\.\w+\b', text)
        for email in emails:
            entity = Entity(
                entity_type="EMAIL",
                name=email,
                properties={},
                created_at=timestamp,
                confidence=1.0,
                source="text_extraction"
            )
            entities.append(entity)
        
        # URLs
        urls = re.findall(r'https?://[^\s]+', text)
        for url in urls:
            entity = Entity(
                entity_type="URL",
                name=url,
                properties={},
                created_at=timestamp,
                confidence=1.0,
                source="text_extraction"
            )
            entities.append(entity)
        
        return entities
    
    def infer_relationships(self, text: str, entities: List[Entity]) -> List[Relationship]:
        """
        Infer relationships between entities based on text context.
        
        Args:
            text: Source text
            entities: Entities found in text
            
        Returns:
            List of inferred relationships
        """
        relationships = []
        
        # Simple co-occurrence based relationship inference
        entity_names = [e.name for e in entities]
        
        for i, e1 in enumerate(entities):
            for e2 in entities[i+1:]:
                # Check if entities appear close together in text
                pos1 = text.find(e1.name)
                pos2 = text.find(e2.name)
                
                if pos1 >= 0 and pos2 >= 0:
                    distance = abs(pos2 - pos1)
                    if distance < 100:  # Within 100 characters
                        rel = Relationship(
                            source=e1.name,
                            target=e2.name,
                            relationship_type="co_occurs_with",
                            properties={"distance": distance, "context": text[min(pos1, pos2):max(pos1, pos2)+len(e2.name)]},
                            confidence=max(0.5, 1.0 - distance/100)
                        )
                        relationships.append(rel)
        
        return relationships
    
    def query(self, query_string: str, entity_type: Optional[str] = None, limit: int = 10) -> List[Entity]:
        """
        Query the knowledge graph with a search string.
        
        Args:
            query_string: Search query
            entity_type: Optional filter by entity type
            limit: Maximum results to return
            
        Returns:
            List of matching entities
        """
        try:
            # Use the existing search method
            results = self.search(query_string, limit=limit * 2)  # Get more to filter
            
            # Filter by entity type if specified
            if entity_type:
                results = [e for e in results if e.entity_type == entity_type]
            
            return results[:limit]
        except Exception as e:
            logger.error(f"Error querying knowledge graph: {e}")
            return []
    
    def search_entities(self, query: str, entity_type: Optional[str] = None, limit: int = 10) -> List[Entity]:
        """
        Search entities with optional type filter (alias for query method).
        
        Args:
            query: Search query
            entity_type: Optional filter by entity type
            limit: Maximum results to return
            
        Returns:
            List of matching entities
        """
        return self.query(query, entity_type=entity_type, limit=limit)
    
    def get_related_entities(self, entity_name: str, relationship_type: str = None, 
                            max_depth: int = 1) -> List[Entity]:
        """
        Get entities related to a given entity.
        
        Args:
            entity_name: Name of the source entity
            relationship_type: Optional filter by relationship type
            max_depth: Maximum traversal depth (1 = direct neighbors only)
            
        Returns:
            List of related entities
        """
        if entity_name not in self.entities:
            return []
        
        related = set()
        visited = {entity_name}
        queue = [(entity_name, 0)]
        
        while queue:
            current, depth = queue.pop(0)
            
            if depth >= max_depth:
                continue
            
            # Get relationships for current entity
            for rel in self.relationships:
                target = None
                if rel.source == current:
                    target = rel.target
                elif rel.bidirectional and rel.target == current:
                    target = rel.source
                
                if target and target not in visited:
                    # Filter by relationship type if specified
                    if relationship_type is None or rel.relationship_type == relationship_type:
                        related.add(target)
                        visited.add(target)
                        queue.append((target, depth + 1))
        
        # Convert to Entity objects
        return [self.entities[name] for name in related if name in self.entities]
    
    def build_from_documents(self, documents: List[Dict[str, Any]], 
                            extract_entities: bool = True,
                            infer_relationships: bool = True) -> Dict[str, int]:
        """
        Build knowledge graph from a list of documents.
        
        Args:
            documents: List of documents with 'content' and optional 'metadata' keys
            extract_entities: Whether to extract entities from text
            infer_relationships: Whether to infer relationships between entities
            
        Returns:
            Dictionary with counts of entities and relationships added
        """
        stats = {"entities_added": 0, "relationships_added": 0, "documents_processed": 0}
        
        for doc in documents:
            content = doc.get("content", "")
            metadata = doc.get("metadata", {})
            
            if not content:
                continue
            
            stats["documents_processed"] += 1
            
            if extract_entities:
                # Extract entities from document
                entities = self.extract_entities_from_text(content)
                
                for entity in entities:
                    # Add source metadata
                    entity.source = metadata.get("source", "document")
                    if self.add_entity(entity):
                        stats["entities_added"] += 1
                
                if infer_relationships and len(entities) > 1:
                    # Infer relationships between entities
                    relationships = self.infer_relationships(content, entities)
                    
                    for rel in relationships:
                        if self.add_relationship(rel):
                            stats["relationships_added"] += 1
        
        logger.info(f"Built knowledge graph from {stats['documents_processed']} documents: "
                   f"{stats['entities_added']} entities, {stats['relationships_added']} relationships")
        
        return stats


# Convenience functions for backward compatibility
def create_knowledge_graph(persist_path: str = "jarvis_memory/knowledge_graph.json") -> KnowledgeGraph:
    """Create a new knowledge graph instance."""
    return KnowledgeGraph(persist_path)


if __name__ == "__main__":
    # Test the knowledge graph
    kg = KnowledgeGraph()
    
    # Add some test entities
    person1 = Entity("person", "John Doe", {"age": 30, "occupation": "developer"})
    person2 = Entity("person", "Jane Smith", {"age": 28, "occupation": "designer"})
    company = Entity("company", "TechCorp", {"employees": 100})
    
    kg.add_entity(person1)
    kg.add_entity(person2)
    kg.add_entity(company)
    
    # Add relationships
    kg.add_relationship(Relationship("John Doe", "TechCorp", "works_at"))
    kg.add_relationship(Relationship("Jane Smith", "TechCorp", "works_at"))
    kg.add_relationship(Relationship("John Doe", "Jane Smith", "knows"))
    
    # Test queries
    print(f"Stats: {kg.get_stats()}")
    print(f"Path from John to Jane: {kg.find_path('John Doe', 'Jane Smith')}")
    print(f"John's neighbors: {[e.name for e in kg.get_neighbors('John Doe')]}")
