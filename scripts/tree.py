import os

def tree(directory, prefix=''):
    """Recursively prints a tree-like structure of the given directory, excluding virtual environment files and folders."""
    exclude = {'__pycache__', 'Include', 'Lib', 'Scripts', 'share', 'pyvenv.cfg', 'venv', 'bin', 'lib', 'pyvenv-app', 'pyvenv.cfg', 'pyvenv-3.9.cfg',"tree.py",'convert'}
    entries = sorted(os.listdir(directory))
    entries = [entry for entry in entries if not entry.startswith('.') and entry not in exclude]  # Ignore hidden and venv files

    for index, entry in enumerate(entries):
        path = os.path.join(directory, entry)
        is_last = index == len(entries) - 1
        connector = '└── ' if is_last else '├── '
        print(prefix + connector + entry)

        if os.path.isdir(path):
            extension = '    ' if is_last else '│   '
            tree(path, prefix + extension)

if __name__ == "__main__":
    import sys
    directory = sys.argv[1] if len(sys.argv) > 1 else '.'  # Default to current directory
    print(directory)
    tree(directory)

