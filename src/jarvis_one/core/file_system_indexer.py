"""
File System Indexer
Continuously monitors designated workspaces via Watchdog, embedding 
paths and content-summaries into JARVIS's Memory so he is omniscient about
his environment.
"""

import os
import time
import threading
from typing import List, Dict, Any
from datetime import datetime
from jarvis_one.core.errors import get_logger

logger = get_logger()

# Optional: Watchdog library
try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
    WATCHDOG_AVAILABLE = True
except ImportError:
    WATCHDOG_AVAILABLE = False


class FileSystemIndexer:
    def __init__(self, unified_memory, target_dirs: List[str] = None):
        self.memory = unified_memory
        if target_dirs is None:
            self.target_dirs = [os.getcwd()]
        else:
            self.target_dirs = target_dirs
            
        self._running = False
        self._observer = None
        self._indexed_files = {}

    def start(self):
        """Starts background file monitoring."""
        if self._running:
            return
        self._running = True
        
        if WATCHDOG_AVAILABLE:
            self._start_watchdog()
        else:
            logger.warning("Watchdog not installed. Falling back to periodic loop scanner.")
            threading.Thread(target=self._periodic_scan_loop, daemon=True).start()
            
        logger.info("File System Indexer started.")

    def stop(self):
        """Stops background file monitoring."""
        self._running = False
        if self._observer:
            self._observer.stop()
            self._observer.join()
        logger.info("File System Indexer stopped.")

    def _start_watchdog(self):
        class Handler(FileSystemEventHandler):
            def __init__(self, indexer):
                self.indexer = indexer

            def on_modified(self, event):
                if not event.is_directory:
                    self.indexer._index_single_file(event.src_path)

            def on_created(self, event):
                if not event.is_directory:
                    self.indexer._index_single_file(event.src_path)

        self._observer = Observer()
        for directory in self.target_dirs:
            if os.path.exists(directory):
                self._observer.schedule(Handler(self), path=directory, recursive=True)
        self._observer.start()
        
        # Run an initial full scan in a thread
        threading.Thread(target=self._full_scan, daemon=True).start()

    def _periodic_scan_loop(self):
        while self._running:
            try:
                self._full_scan()
            except Exception as e:
                logger.error(f"Error in file indexer: {e}")
            
            # Sleep 5 minutes
            for _ in range(300):
                if not self._running: break
                time.sleep(1)

    def _full_scan(self):
        ignore_dirs = {'.git', 'node_modules', '__pycache__', '.venv', '.gemini'}
        indexed_count = 0
        
        for directory in self.target_dirs:
            if not os.path.exists(directory):
                continue
                
            for root, dirs, files in os.walk(directory):
                dirs[:] = [d for d in dirs if d not in ignore_dirs]
                for file in files:
                    file_path = os.path.join(root, file)
                    mtime = os.path.getmtime(file_path)
                    if self._indexed_files.get(file_path) != mtime:
                        if self._index_single_file(file_path, mtime):
                            indexed_count += 1
                            
        if indexed_count > 0:
            logger.info(f"File System Indexer: Scanned & Indexed {indexed_count} files.")

    def _index_single_file(self, file_path: str, mtime: float = None) -> bool:
        if not self.memory.archival:
            return False
            
        embedder = getattr(self.memory, 'embedding_model', None)
        if not embedder:
            return False

        try:
            if mtime is None:
                mtime = os.path.getmtime(file_path)
                
            file_name = os.path.basename(file_path)
            content_desc = f"File: {file_name}\nPath: {file_path}"
            
            # This is a mocked embed extraction logic. In reality it generates an embedding list.
            try:
                embedding = embedder.encode(content_desc, show_progress_bar=False).tolist()
            except Exception:
                # If encode fails, skip cleanly
                return False
                
            file_id = f"fs_{hash(file_path) % 10000000}"
            metadata = {
                "file_path": file_path,
                "file_name": file_name,
                "timestamp": datetime.fromtimestamp(mtime).isoformat()
            }
            
            try:
                self.memory.archival.documents.add(
                    ids=[file_id],
                    embeddings=[embedding],
                    documents=[content_desc],
                    metadatas=[metadata]
                )
            except Exception:
                self.memory.archival.documents.delete(ids=[file_id])
                self.memory.archival.documents.add(
                    ids=[file_id],
                    embeddings=[embedding],
                    documents=[content_desc],
                    metadatas=[metadata]
                )
                
            self._indexed_files[file_path] = mtime
            return True
        except Exception:
            return False
