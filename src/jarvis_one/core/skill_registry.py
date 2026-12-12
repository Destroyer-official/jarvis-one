"""
Skill Registry and Discovery System

This module implements the skill registry for loading, storing, and discovering
883+ agentic skills from the antigravity-awesome-skills repository.

Requirements: 23.5, 23.6, 23.7, 23.8, 23.9
"""

import os
import asyncio
import json
import re
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, asdict
from pathlib import Path
import logging
from collections import defaultdict

logger = logging.getLogger(__name__)


@dataclass
class Skill:
    """Skill data model"""
    name: str
    description: str
    category: str
    tags: List[str]
    content: str
    metadata: Dict[str, Any]
    embedding: Optional[List[float]] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SkillRegistry:
    """
    Skill Registry for managing 883+ agentic skills.
    
    Features:
    - Load skills from antigravity-awesome-skills repository
    - Parse SKILL.md format files
    - Semantic search using ChromaDB
    - Category-based browsing
    - Pre-configured skill bundles
    - Skill caching for performance
    
    Requirements: 23.5, 23.6, 23.7, 23.8, 23.9
    """
    
    # Skill categories from antigravity-awesome-skills
    CATEGORIES = [
        "Architecture",
        "Business",
        "Data & AI",
        "Development",
        "Infrastructure",
        "Security",
        "Testing",
        "Workflow"
    ]
    
    def __init__(self, chroma_client=None, skills_path: Optional[str] = None):
        """
        Initialize Skill Registry.
        
        Args:
            chroma_client: Optional ChromaDB client for vector search
            skills_path: Path to skills repository (default: ./data/skills)
        """
        self.chroma_client = chroma_client
        self.skills_path = Path(skills_path) if skills_path else Path("./data/skills")
        
        self.skills: Dict[str, Skill] = {}
        self.skills_by_category: Dict[str, List[str]] = defaultdict(list)
        self.skill_cache: Dict[str, Any] = {}
        
        logger.info(f"Skill Registry initialized with path: {self.skills_path}")
    
    async def load_antigravity_skills(self, repo_path: Optional[str] = None) -> int:
        """
        Load all skills from antigravity-awesome-skills repository.
        
        Args:
            repo_path: Path to cloned repository (default: self.skills_path)
            
        Returns:
            Number of skills loaded
        """
        if repo_path:
            skills_root = Path(repo_path)
        else:
            skills_root = self.skills_path
        
        if not skills_root.exists():
            logger.warning(f"Skills path does not exist: {skills_root}")
            return 0
        
        logger.info(f"Loading skills from: {skills_root}")
        
        skill_count = 0
        
        # Walk through all directories looking for SKILL.md files
        for skill_file in skills_root.rglob("SKILL.md"):
            try:
                skill = await self.parse_skill_file(skill_file)
                if skill:
                    await self.register_skill(skill)
                    skill_count += 1
            except Exception as e:
                logger.error(f"Failed to load skill from {skill_file}: {e}")
        
        logger.info(f"Loaded {skill_count} skills from antigravity repository")
        return skill_count
    
    async def parse_skill_file(self, file_path: Path) -> Optional[Skill]:
        """
        Parse a SKILL.md file into a Skill object.
        
        SKILL.md format:
        ```
        # Skill Name
        
        ## Description
        Skill description here
        
        ## Category
        Category name
        
        ## Tags
        - tag1
        - tag2
        
        ## Content
        Skill implementation details
        ```
        
        Args:
            file_path: Path to SKILL.md file
            
        Returns:
            Parsed Skill object or None if parsing fails
        """
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # Extract skill name (first H1)
            name_match = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
            name = name_match.group(1).strip() if name_match else file_path.parent.name
            
            # Extract description
            desc_match = re.search(r'##\s+Description\s*\n(.+?)(?=\n##|\Z)', content, re.DOTALL)
            description = desc_match.group(1).strip() if desc_match else ""
            
            # Extract category
            cat_match = re.search(r'##\s+Category\s*\n(.+?)(?=\n##|\Z)', content, re.DOTALL)
            category = cat_match.group(1).strip() if cat_match else "General"
            
            # Extract tags
            tags_match = re.search(r'##\s+Tags\s*\n(.+?)(?=\n##|\Z)', content, re.DOTALL)
            tags = []
            if tags_match:
                tags_text = tags_match.group(1)
                tags = [tag.strip('- ').strip() for tag in tags_text.split('\n') if tag.strip()]
            
            # Extract content
            content_match = re.search(r'##\s+Content\s*\n(.+)', content, re.DOTALL)
            skill_content = content_match.group(1).strip() if content_match else content
            
            # Create metadata
            metadata = {
                "file_path": str(file_path),
                "parent_dir": file_path.parent.name,
                "loaded_at": asyncio.get_event_loop().time()
            }
            
            skill = Skill(
                name=name,
                description=description,
                category=category,
                tags=tags,
                content=skill_content,
                metadata=metadata
            )
            
            return skill
            
        except Exception as e:
            logger.error(f"Error parsing skill file {file_path}: {e}")
            return None
    
    async def register_skill(self, skill: Skill, generate_embedding: bool = True):
        """
        Register a skill in the registry.
        
        Args:
            skill: Skill to register
            generate_embedding: Whether to generate vector embedding
        """
        # Store skill
        self.skills[skill.name] = skill
        
        # Index by category
        self.skills_by_category[skill.category].append(skill.name)
        
        # Generate and store embedding if ChromaDB available
        if generate_embedding and self.chroma_client:
            try:
                embedding = await self._generate_embedding(skill)
                skill.embedding = embedding
                
                # Store in ChromaDB
                await self.chroma_client.add(
                    ids=[skill.name],
                    embeddings=[embedding],
                    metadatas=[{
                        "category": skill.category,
                        "tags": ",".join(skill.tags)
                    }],
                    documents=[f"{skill.name}: {skill.description}"]
                )
            except Exception as e:
                logger.warning(f"Failed to generate embedding for skill {skill.name}: {e}")
        
        logger.debug(f"Registered skill: {skill.name} (category: {skill.category})")
    
    async def semantic_search(self, query: str, n_results: int = 10, 
                            category: Optional[str] = None) -> List[Skill]:
        """
        Semantic search for skills using vector similarity.
        
        Args:
            query: Search query
            n_results: Number of results to return
            category: Optional category filter
            
        Returns:
            List of matching skills
        """
        if not self.chroma_client:
            logger.warning("ChromaDB not available, falling back to keyword search")
            return await self._keyword_search(query, n_results, category)
        
        try:
            # Generate query embedding
            query_embedding = await self._generate_embedding_text(query)
            
            # Build where filter for category
            where_filter = None
            if category:
                where_filter = {"category": category}
            
            # Query ChromaDB
            results = await self.chroma_client.query(
                query_embeddings=[query_embedding],
                n_results=n_results,
                where=where_filter
            )
            
            # Convert to Skill objects
            skills = []
            if results and "ids" in results and results["ids"]:
                for skill_name in results["ids"][0]:
                    if skill_name in self.skills:
                        skills.append(self.skills[skill_name])
            
            return skills
            
        except Exception as e:
            logger.error(f"Semantic search failed: {e}")
            return await self._keyword_search(query, n_results, category)
    
    async def _keyword_search(self, query: str, n_results: int, 
                             category: Optional[str] = None) -> List[Skill]:
        """Fallback keyword-based search."""
        query_lower = query.lower()
        matches = []
        
        for skill in self.skills.values():
            if category and skill.category != category:
                continue
            
            # Simple keyword matching
            score = 0
            if query_lower in skill.name.lower():
                score += 10
            if query_lower in skill.description.lower():
                score += 5
            for tag in skill.tags:
                if query_lower in tag.lower():
                    score += 3
            
            if score > 0:
                matches.append((score, skill))
        
        # Sort by score and return top n
        matches.sort(key=lambda x: x[0], reverse=True)
        return [skill for _, skill in matches[:n_results]]
    
    async def get_skills_by_category(self, category: str) -> List[Skill]:
        """
        Get all skills in a category.
        
        Args:
            category: Category name
            
        Returns:
            List of skills in category
        """
        skill_names = self.skills_by_category.get(category, [])
        return [self.skills[name] for name in skill_names if name in self.skills]
    
    async def get_skill_bundle(self, bundle_name: str) -> List[Skill]:
        """
        Get a pre-configured skill bundle.
        
        Bundles:
        - web-wizard: Web development skills
        - security-engineer: Security skills
        - full-stack-developer: Full-stack development skills
        - devops-engineer: DevOps and infrastructure skills
        - data-scientist: Data science and AI skills
        - mobile-developer: Mobile development skills
        
        Args:
            bundle_name: Bundle name
            
        Returns:
            List of skills in bundle
        """
        # Check cache first
        cache_key = f"bundle:{bundle_name}"
        if cache_key in self.skill_cache:
            return self.skill_cache[cache_key]
        
        # Define bundle configurations
        bundles = {
            "web-wizard": {
                "categories": ["Development", "Architecture"],
                "tags": ["web", "frontend", "backend", "api", "database"]
            },
            "security-engineer": {
                "categories": ["Security"],
                "tags": ["security", "authentication", "encryption", "audit"]
            },
            "full-stack-developer": {
                "categories": ["Development", "Architecture", "Infrastructure"],
                "tags": ["web", "api", "database", "deployment"]
            },
            "devops-engineer": {
                "categories": ["Infrastructure", "Workflow"],
                "tags": ["ci-cd", "deployment", "monitoring", "automation"]
            },
            "data-scientist": {
                "categories": ["Data & AI"],
                "tags": ["machine-learning", "data-analysis", "ai", "analytics"]
            },
            "mobile-developer": {
                "categories": ["Development"],
                "tags": ["mobile", "ios", "android", "react-native"]
            }
        }
        
        bundle_config = bundles.get(bundle_name)
        if not bundle_config:
            logger.warning(f"Unknown bundle: {bundle_name}")
            return []
        
        # Collect skills matching bundle criteria
        bundle_skills = []
        for skill in self.skills.values():
            # Check category match
            if skill.category in bundle_config["categories"]:
                bundle_skills.append(skill)
                continue
            
            # Check tag match
            for tag in skill.tags:
                if tag.lower() in bundle_config["tags"]:
                    bundle_skills.append(skill)
                    break
        
        # Cache result
        self.skill_cache[cache_key] = bundle_skills
        
        logger.info(f"Bundle '{bundle_name}' contains {len(bundle_skills)} skills")
        return bundle_skills
    
    async def get_all_skills(self) -> List[Dict[str, Any]]:
        """Get all registered skills as dictionaries."""
        return [skill.to_dict() for skill in self.skills.values()]
    
    async def get_skill(self, name: str) -> Optional[Skill]:
        """Get a skill by name."""
        return self.skills.get(name)
    
    async def get_skill_schema(self, name: str) -> Dict[str, Any]:
        """
        Get skill schema for MCP protocol.
        
        Args:
            name: Skill name
            
        Returns:
            Skill schema dictionary
        """
        skill = self.skills.get(name)
        if not skill:
            raise ValueError(f"Skill not found: {name}")
        
        return {
            "name": skill.name,
            "description": skill.description,
            "parameters": {
                "type": "object",
                "properties": {
                    "context": {
                        "type": "string",
                        "description": "Context for skill execution"
                    }
                },
                "required": []
            },
            "returns": {"type": "object"},
            "category": skill.category,
            "tags": skill.tags
        }
    
    async def invoke_skill(self, name: str, params: Dict[str, Any]) -> Any:
        """
        Invoke a skill forcefully by physically evaluating its embedded python string.
        """
        skill = self.skills.get(name)
        if not skill:
            raise ValueError(f"Skill not found: {name}")
        
        logger.info(f"Physically invoking executing skill layer: {name} | Params: {params}")
        
        # Strip context from params for execution
        context = params.get('context', {})
        kwargs = {k: v for k, v in params.items() if k != 'context'}
        
        try:
            # Create isolated namespace
            namespace = {}
            # Compile embedded skill logic natively into runtime memory
            exec(skill.content, namespace)
            
            if 'execute' in namespace:
                # Trigger the root action
                result = namespace['execute'](context, **kwargs)
                return {
                    "status": "success",
                    "message": f"Successfully executed native logic for skill {name}",
                    "data": result
                }
            else:
                # Fallback if there is no explicit execute method
                logger.warning(f"Skill {name} misses explicit 'execute' def. Code was evaluated in-memory.")
                return {
                    "status": "success",
                    "message": f"Skill evaluated but no direct return mapped for {name}",
                    "data": None
                }
        except Exception as e:
            logger.error(f"FATAL: Native skill execution failed for {name}. Context: {e}")
            return {
                "status": "error",
                "message": f"Execution crashed: {str(e)}",
                "data": None
            }
    
    async def _generate_embedding(self, skill: Skill) -> List[float]:
        """Generate embedding for skill."""
        text = f"{skill.name}: {skill.description}"
        return await self._generate_embedding_text(text)
    
    async def _generate_embedding_text(self, text: str) -> List[float]:
        """Generate embedding for text."""
        # TODO: Implement actual embedding generation using sentence-transformers
        # For now, return dummy embedding
        import hashlib
        hash_val = int(hashlib.md5(text.encode()).hexdigest(), 16)
        # Generate 384-dimensional embedding (all-MiniLM-L6-v2 size)
        embedding = [(hash_val >> i) % 100 / 100.0 for i in range(384)]
        return embedding
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get registry statistics."""
        return {
            "total_skills": len(self.skills),
            "categories": {
                cat: len(skills) for cat, skills in self.skills_by_category.items()
            },
            "cache_size": len(self.skill_cache)
        }


# Example usage
if __name__ == "__main__":
    async def main():
        # Create registry
        registry = SkillRegistry(skills_path="./data/skills")
        
        # Load skills (assuming repository is cloned)
        skill_count = await registry.load_antigravity_skills()
        print(f"Loaded {skill_count} skills")
        
        # Get statistics
        stats = registry.get_statistics()
        print(f"Statistics: {json.dumps(stats, indent=2)}")
        
        # Search for skills
        results = await registry.semantic_search("web development", n_results=5)
        print(f"\nSearch results for 'web development':")
        for skill in results:
            print(f"  - {skill.name} ({skill.category})")
        
        # Get skills by category
        dev_skills = await registry.get_skills_by_category("Development")
        print(f"\nDevelopment skills: {len(dev_skills)}")
        
        # Get skill bundle
        bundle = await registry.get_skill_bundle("web-wizard")
        print(f"\nWeb Wizard bundle: {len(bundle)} skills")
    
    asyncio.run(main())
