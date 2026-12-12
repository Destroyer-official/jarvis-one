"""
File System Tools v2.0 — IRONMAN+ Production Suite
8 production-grade file tools for full autonomous file system control.
"""
import os
import shutil
import glob
import hashlib
from pathlib import Path
from typing import List, Optional
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety


@jarvis_tool(category="file", safety=ToolSafety.SAFE)
def read_file(filepath: str, max_lines: int = 500) -> str:
    """Read the contents of a file. Truncates at max_lines to prevent context overflow.
    filepath: Path to the file to read
    max_lines: Maximum number of lines to return (default 500)
    """
    try:
        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
            lines = f.readlines()

        total = len(lines)
        if total > max_lines:
            content = "".join(lines[:max_lines])
            return f"{content}\n\n... [Truncated: showing {max_lines}/{total} lines]"
        return "".join(lines)
    except Exception as e:
        return f"Error reading file {filepath}: {e}"


@jarvis_tool(category="file", safety=ToolSafety.CAUTION)
def write_file(filepath: str, content: str, overwrite: bool = False) -> str:
    """Write content to a file. Creates parent directories if they don't exist.
    filepath: Path to the file to write
    content: The content to write to the file
    overwrite: Set to True to overwrite existing files (default False)
    """
    path = Path(filepath)
    if path.exists() and not overwrite:
        return f"Error: File {filepath} already exists. Set overwrite=True to replace it."

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)
        size = path.stat().st_size
        return f"Successfully wrote {size} bytes to {filepath}"
    except Exception as e:
        return f"Error writing to file {filepath}: {e}"


@jarvis_tool(category="file", safety=ToolSafety.CAUTION)
def append_file(filepath: str, content: str) -> str:
    """Append content to the end of a file. Creates the file if it doesn't exist.
    filepath: Path to the file to append to
    content: The content to append
    """
    try:
        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, 'a', encoding='utf-8') as f:
            f.write(content)
        return f"Successfully appended to {filepath}"
    except Exception as e:
        return f"Error appending to file {filepath}: {e}"


@jarvis_tool(category="file", safety=ToolSafety.SAFE)
def list_directory(dir_path: str = ".", recursive: bool = False, pattern: str = "") -> str:
    """List files and subdirectories in a directory.
    dir_path: Path to directory (default current directory)
    recursive: If True, list all files recursively
    pattern: Glob pattern to filter results (e.g. '*.py')
    """
    try:
        if recursive:
            if pattern:
                items = list(Path(dir_path).rglob(pattern))
            else:
                items = list(Path(dir_path).rglob("*"))

            result = []
            for item in items[:200]:  # Cap at 200 items
                rel = item.relative_to(dir_path)
                prefix = "📂" if item.is_dir() else "📄"
                size = f" ({item.stat().st_size:,}B)" if item.is_file() else ""
                result.append(f"{prefix} {rel}{size}")

            output = "\n".join(result)
            if len(items) > 200:
                output += f"\n\n... [{len(items) - 200} more items not shown]"
            return output
        else:
            items = sorted(os.listdir(dir_path))
            if pattern:
                items = [i for i in items if Path(i).match(pattern)]

            result = []
            for item in items:
                full = os.path.join(dir_path, item)
                prefix = "📂" if os.path.isdir(full) else "📄"
                size = f" ({os.path.getsize(full):,}B)" if os.path.isfile(full) else ""
                result.append(f"{prefix} {item}{size}")

            return "\n".join(result) if result else "Directory is empty."
    except Exception as e:
        return f"Error listing directory {dir_path}: {e}"


@jarvis_tool(category="file", safety=ToolSafety.DANGEROUS)
def delete_file(filepath: str) -> str:
    """Delete a file or empty directory. Use with caution — this is irreversible.
    filepath: Path to the file or empty directory to delete
    """
    try:
        path = Path(filepath)
        if path.is_file():
            size = path.stat().st_size
            os.remove(filepath)
            return f"Successfully deleted file {filepath} ({size:,} bytes)"
        elif path.is_dir():
            os.rmdir(filepath)
            return f"Successfully deleted empty directory {filepath}"
        else:
            return f"Error: {filepath} does not exist."
    except Exception as e:
        return f"Error deleting {filepath}: {e}"


@jarvis_tool(category="file", safety=ToolSafety.CAUTION)
def move_file(source: str, destination: str) -> str:
    """Move or rename a file or directory.
    source: Path to the source file or directory
    destination: Path to the destination
    """
    try:
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, destination)
        return f"Successfully moved {source} → {destination}"
    except Exception as e:
        return f"Error moving file: {e}"


@jarvis_tool(category="file", safety=ToolSafety.CAUTION)
def copy_file(source: str, destination: str) -> str:
    """Copy a file or directory to a new location.
    source: Path to the source file or directory
    destination: Path to the destination
    """
    try:
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        if os.path.isdir(source):
            shutil.copytree(source, destination, dirs_exist_ok=True)
            return f"Successfully copied directory {source} → {destination}"
        else:
            shutil.copy2(source, destination)
            return f"Successfully copied {source} → {destination}"
    except Exception as e:
        return f"Error copying file: {e}"


@jarvis_tool(category="file", safety=ToolSafety.SAFE)
def file_info(filepath: str) -> str:
    """Get detailed information about a file (size, modified date, hash).
    filepath: Path to the file to inspect
    """
    try:
        path = Path(filepath)
        if not path.exists():
            return f"Error: {filepath} does not exist."

        stat = path.stat()
        info = {
            "path": str(path.absolute()),
            "name": path.name,
            "extension": path.suffix,
            "size_bytes": stat.st_size,
            "size_human": _human_size(stat.st_size),
            "is_file": path.is_file(),
            "is_dir": path.is_dir(),
            "modified": stat.st_mtime,
            "created": stat.st_ctime,
        }

        # MD5 hash for files under 50MB
        if path.is_file() and stat.st_size < 50 * 1024 * 1024:
            md5 = hashlib.md5()
            with open(filepath, 'rb') as f:
                for chunk in iter(lambda: f.read(8192), b''):
                    md5.update(chunk)
            info["md5"] = md5.hexdigest()

        lines = [f"{k}: {v}" for k, v in info.items()]
        return "\n".join(lines)
    except Exception as e:
        return f"Error getting file info: {e}"


@jarvis_tool(category="file", safety=ToolSafety.SAFE)
def search_files(directory: str, pattern: str, content_search: str = "") -> str:
    """Search for files matching a pattern. Optionally search file contents.
    directory: Directory to search in
    pattern: Glob pattern (e.g. '*.py', '*.txt')
    content_search: Optional text to search within matching files
    """
    try:
        matches = list(Path(directory).rglob(pattern))

        if content_search:
            content_matches = []
            for filepath in matches[:100]:
                if filepath.is_file():
                    try:
                        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                            for i, line in enumerate(f, 1):
                                if content_search.lower() in line.lower():
                                    content_matches.append(
                                        f"{filepath}:{i}: {line.strip()[:100]}"
                                    )
                                    if len(content_matches) >= 50:
                                        break
                    except Exception:
                        pass
                if len(content_matches) >= 50:
                    break
            return "\n".join(content_matches) if content_matches else "No content matches found."
        else:
            result = [str(m) for m in matches[:100]]
            output = "\n".join(result)
            if len(matches) > 100:
                output += f"\n\n... [{len(matches) - 100} more matches not shown]"
            return output if result else "No matches found."
    except Exception as e:
        return f"Error searching files: {e}"


def _human_size(size_bytes: int) -> str:
    """Convert bytes to human-readable size."""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} PB"
