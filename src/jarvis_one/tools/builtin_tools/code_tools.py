"""
Code Execution and Analysis Tools v2.0 — IRONMAN+ Production Suite
5 production-grade code tools for autonomous code execution and analysis.
"""
import os
import sys
import ast
import subprocess
import tempfile
from pathlib import Path
from typing import Optional
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety


@jarvis_tool(category="code", safety=ToolSafety.DANGEROUS)
def run_python(script_content: str, timeout: int = 60) -> str:
    """Execute a Python script and return its output.
    script_content: The Python code to execute
    timeout: Maximum execution time in seconds (default 60)
    """
    tmp_dir = tempfile.mkdtemp(prefix="jarvis_exec_")
    tmp_file = os.path.join(tmp_dir, "script.py")

    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.write(script_content)

        result = subprocess.run(
            [sys.executable, tmp_file],
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=tmp_dir
        )

        output = ""
        if result.stdout:
            output += result.stdout
        if result.stderr:
            output += f"\n--- STDERR ---\n{result.stderr}"
        if result.returncode != 0:
            output = f"[Exit Code: {result.returncode}]\n{output}"

        return output.strip() if output.strip() else "Script executed successfully with no output."
    except subprocess.TimeoutExpired:
        return f"Error: Script timed out after {timeout} seconds."
    except Exception as e:
        return f"Error running script: {e}"
    finally:
        try:
            os.remove(tmp_file)
            os.rmdir(tmp_dir)
        except Exception:
            pass


@jarvis_tool(category="code", safety=ToolSafety.SAFE)
def analyze_python_file(filepath: str) -> str:
    """Analyze a Python file's structure: classes, functions, imports, and complexity.
    filepath: Path to the Python file to analyze
    """
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            source = f.read()

        tree = ast.parse(source)

        # Extract structure
        imports = []
        classes = []
        functions = []
        globals_found = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                for alias in node.names:
                    imports.append(f"{module}.{alias.name}")
            elif isinstance(node, ast.ClassDef):
                methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                classes.append({
                    "name": node.name,
                    "line": node.lineno,
                    "methods": methods,
                    "bases": [_get_name(b) for b in node.bases]
                })
            elif isinstance(node, ast.FunctionDef) or isinstance(node, ast.AsyncFunctionDef):
                # Only top-level functions
                if isinstance(node, ast.FunctionDef) and not any(
                    isinstance(parent, ast.ClassDef) for parent in ast.walk(tree)
                ):
                    functions.append({
                        "name": node.name,
                        "line": node.lineno,
                        "args": [arg.arg for arg in node.args.args if arg.arg != 'self'],
                    })

        # Build analysis report
        lines = [f"=== Analysis: {filepath} ==="]
        lines.append(f"Total lines: {len(source.splitlines())}")
        lines.append(f"Imports: {len(imports)}")

        if classes:
            lines.append(f"\nClasses ({len(classes)}):")
            for cls in classes:
                bases = f" ({', '.join(cls['bases'])})" if cls['bases'] else ""
                lines.append(f"  • {cls['name']}{bases} [line {cls['line']}]")
                for method in cls['methods'][:10]:
                    lines.append(f"    - {method}()")

        if functions:
            lines.append(f"\nFunctions ({len(functions)}):")
            for fn in functions[:20]:
                args = ", ".join(fn['args'][:5])
                lines.append(f"  • {fn['name']}({args}) [line {fn['line']}]")

        if imports:
            lines.append(f"\nKey imports: {', '.join(imports[:15])}")

        return "\n".join(lines)
    except SyntaxError as e:
        return f"Syntax Error in {filepath}: {e}"
    except Exception as e:
        return f"Error analyzing {filepath}: {e}"


@jarvis_tool(category="code", safety=ToolSafety.SAFE)
def lint_python(filepath: str) -> str:
    """Check a Python file for syntax errors and basic issues.
    filepath: Path to the Python file to lint
    """
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            source = f.read()

        # Check syntax
        try:
            ast.parse(source)
        except SyntaxError as e:
            return f"Syntax Error at line {e.lineno}: {e.msg}\n  {e.text}"

        # Basic quality checks
        issues = []
        lines = source.splitlines()

        for i, line in enumerate(lines, 1):
            # Lines too long
            if len(line) > 120:
                issues.append(f"  Line {i}: Too long ({len(line)} chars)")
            # Trailing whitespace
            if line.rstrip() != line and line.strip():
                issues.append(f"  Line {i}: Trailing whitespace")
            # TODO/FIXME/HACK
            for marker in ["TODO", "FIXME", "HACK", "XXX"]:
                if marker in line:
                    issues.append(f"  Line {i}: Contains {marker}")

        if issues:
            return f"Found {len(issues)} issues:\n" + "\n".join(issues[:30])
        return f"✅ {filepath} — No issues found. Syntax is valid."
    except Exception as e:
        return f"Error linting {filepath}: {e}"


@jarvis_tool(category="code", safety=ToolSafety.SAFE)
def diff_files(file1: str, file2: str) -> str:
    """Compare two files and show the differences.
    file1: Path to the first file
    file2: Path to the second file
    """
    try:
        with open(file1, 'r', encoding='utf-8') as f:
            lines1 = f.readlines()
        with open(file2, 'r', encoding='utf-8') as f:
            lines2 = f.readlines()

        import difflib
        diff = difflib.unified_diff(
            lines1, lines2,
            fromfile=file1, tofile=file2,
            lineterm=""
        )

        result = "\n".join(list(diff)[:200])
        return result if result else "Files are identical."
    except Exception as e:
        return f"Error comparing files: {e}"


@jarvis_tool(category="code", safety=ToolSafety.DANGEROUS)
def run_pip(command: str) -> str:
    """Run a pip command (install, uninstall, list, show, etc.).
    command: The pip command to run (e.g. 'install requests', 'list', 'show numpy')
    """
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip"] + command.split(),
            text=True,
            capture_output=True,
            timeout=120
        )

        output = result.stdout
        if result.stderr:
            output += f"\n--- STDERR ---\n{result.stderr}"
        return output.strip() if output.strip() else "Pip command completed."
    except subprocess.TimeoutExpired:
        return "Error: Pip command timed out after 120 seconds."
    except Exception as e:
        return f"Error running pip: {e}"


def _get_name(node) -> str:
    """Get name from AST node."""
    if isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Attribute):
        return f"{_get_name(node.value)}.{node.attr}"
    return str(node)
