from jarvis_one.memory.embedding_compat import load_sentence_transformer
import faiss
import numpy as np
from jarvis_one.platform.storage import load_config

def build_embedding_index(conn, embedding_model_name, limit=100):
    """Build an embedding index from conversation history."""
    cur = conn.cursor()
    cur.execute(
        "SELECT id, user_input || ' ' || assistant_response as text FROM conversations ORDER BY timestamp DESC LIMIT ?",
        (limit,)
    )
    rows = cur.fetchall()
    ids = []
    texts = []
    for row in rows:
        ids.append(row[0])
        texts.append(row[1])

    # Load the embedding model
    model = load_sentence_transformer(embedding_model_name)

    # If there are no texts, create an empty index.
    if len(texts) == 0:
        dim = model.get_sentence_embedding_dimension()
        index = faiss.IndexFlatL2(dim)
        return index, texts, ids, model

    # Encode the texts
    embeddings = model.encode(texts, convert_to_numpy=True)  # Ensure numpy array

    # If only one conversation, ensure embeddings is 2D.
    if len(embeddings.shape) == 1:
        embeddings = embeddings.reshape(1, -1)

    dim = embeddings.shape[1]
    index = faiss.IndexFlatL2(dim)
    index.add(embeddings.astype(np.float32))  # Ensure float32 for FAISS
    return index, texts, ids, model

def retrieve_relevant_context(query, index, texts, model, top_k=3):
    """Retrieve relevant context texts."""
    query_embedding = model.encode([query], convert_to_numpy=True).astype(np.float32)
    distances, indices = index.search(query_embedding, top_k)

    if len(texts) == 0 or indices.shape[0] == 0:
        return ""

    valid_indices = [i for i in indices[0] if i < len(texts)]
    if not valid_indices:
        return ""

    context_texts = [texts[i] for i in valid_indices]
    # print("---- RETRIEVED CONTEXT ----")  # Debug print (Keep for now)
    # print("\n".join(context_texts))
    # print("-----------------------------")
    return "\n".join(context_texts)
