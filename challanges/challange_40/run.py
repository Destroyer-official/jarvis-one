import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.memory.knowledge_graph import Entity, KnowledgeGraph, Relationship

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
kg = KnowledgeGraph()
kg.add_entity(Entity(entity_type="system", name="jarvis_one", properties={"os": "windows"}))
kg.add_entity(Entity(entity_type="service", name="llama_swap", properties={"port": 8080}))
kg.add_relationship(Relationship(source="jarvis_one", target="llama_swap", relationship_type="routes_to"))

dump = json.dumps({"entities": getattr(kg, "entities", {}), "relationships": getattr(kg, "relationships", [])}, default=str)
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "memory", "model": "KnowledgeGraph",
    "steps": [{"tool": "kg.add_entity", "status": "done"}, {"tool": "kg.add_relationship", "status": "done"}],
    "has_jarvis": "jarvis_one" in dump,
    "has_swap": "llama_swap" in dump,
    "has_rel": "routes_to" in dump,
}))
