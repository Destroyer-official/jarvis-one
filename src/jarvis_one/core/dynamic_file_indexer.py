import os
import time
import threading
from pathlib import Path
from datetime import datetime
from jarvis_one.core.errors import log_info, log_error, log_warning

class DynamicFileIndexer:
    """
    Active File System Indexer (Omniscience Daemon)
    Constantly scans assigned directories in the background, indexing paths into ChromaDB 
    so JARVIS instantly knows absolute paths for the user's workspace.
    """
    def __init__(self, memory_module, target_dirs=None, scan_interval=300):
        self.memory_module = memory_module
        if target_dirs is None:
            # Default to tracking the user's Main_projects directory and desktop
            self.target_dirs = [
                r"d:\desktop\desktop\Main_projects",
            ]
        else:
            self.target_dirs = target_dirs
            
        self.scan_interval = scan_interval
        self._running = False
        self._thread = None
        self._indexed_files = {} # path -> mtime cache to prevent redundant embeddings

    def start(self):
        """Starts the background indexer thread."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_indexing_loop, daemon=True)
        self._thread.start()
        log_info("Omniscient File System Indexer started.")

    def stop(self):
        """Stops the background indexer thread."""
        self._running = False
        if self._thread:
            self._thread.join()
        log_info("Omniscient File System Indexer stopped.")

    def _run_indexing_loop(self):
        while self._running:
            try:
                self._scan_directories()
            except Exception as e:
                log_error(f"Error in file indexer: {e}")
            
            # Sleep for the interval, checking _running periodically
            for _ in range(self.scan_interval):
                if not self._running:
                    break
                time.sleep(1)

    def _scan_directories(self):
        ignore_dirs = {'.git', 'node_modules', '__pycache__', '.venv', 'venv', '.cache', 'build', 'dist', '.gemini'}
        
        indexed_count = 0
        for directory in self.target_dirs:
            if not os.path.exists(directory):
                log_warning(f"File indexer target dir doesn't exist: {directory}")
                continue
                
            for root, dirs, files in os.walk(directory):
                # Filter ignored folders
                dirs[:] = [d for d in dirs if d not in ignore_dirs]
                
                for file in files:
                    file_path = os.path.join(root, file)
                    try:
                        mtime = os.path.getmtime(file_path)
                        if self._indexed_files.get(file_path) == mtime:
                            continue # File unchanged
                            
                        self._index_file(file_path, mtime)
                        indexed_count += 1
                        
                    except Exception as e:
                        continue # Skip inaccessible files
                        
        if indexed_count > 0:
            log_info(f"File Indexer: Indexed {indexed_count} changed/new files into ChromaDB.")

    def _index_file(self, file_path: str, mtime: float):
        """Map the file to ChromaDB using memory_module."""
        try:
            timestamp = datetime.fromtimestamp(mtime).isoformat()
            file_name = os.path.basename(file_path)
            
            # Create a concise but rich string to embed for search
            content_desc = f"File: {file_name}\nPath: {file_path}"
            
            embedding = self.memory_module.embedding_model.encode(content_desc, show_progress_bar=False).tolist()
            file_id = f"file_{hash(file_path) % 10000000}"
            
            # Upsert into documents collection
            # Since ChromaDB add() throws error if ID exists, we just use add and catch/fallback
            metadata = {
                "role": "system",
                "timestamp": timestamp,
                "file_path": file_path,
                "file_name": file_name,
                "source": "dynamic_indexer"
            }
            
            try:
                self.memory_module.documents.add(
                    ids=[file_id],
                    embeddings=[embedding],
                    documents=[content_desc],
                    metadatas=[metadata]
                )
            except Exception:
                # If it already exists, delete and add again to update metadata/embedding
                self.memory_module.documents.delete(ids=[file_id])
                self.memory_module.documents.add(
                    ids=[file_id],
                    embeddings=[embedding],
                    documents=[content_desc],
                    metadatas=[metadata]
                )
            
            self._indexed_files[file_path] = mtime
            
        except Exception as e:
            log_error(f"Failed to index file {file_path}: {e}")
