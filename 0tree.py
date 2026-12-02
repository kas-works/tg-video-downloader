from pathlib import Path

HIDDEN_CONTENT_DIRS = {
    ".git",
    ".zed",
    ".vscode",
    ".venv",
    # "venv",
    # "env",
    "__pycache__",
    "output",
}


OUTPUT_FILE = "0_tree.txt"


def build_tree(path: Path, prefix: str = "") -> list[str]:
    entries = sorted(
        (entry for entry in path.iterdir() if entry.name != OUTPUT_FILE),
        key=lambda item: (not item.is_dir(), item.name.lower()),
    )

    result = []

    for index, entry in enumerate(entries):
        is_last = index == len(entries) - 1
        branch = "`--- " if is_last else "|--- "

        suffix = "/" if entry.is_dir() else ""
        result.append(f"{prefix}{branch}{entry.name}{suffix}")

        if entry.is_dir() and entry.name not in HIDDEN_CONTENT_DIRS:
            next_prefix = prefix + ("    " if is_last else "|   ")
            result.extend(build_tree(entry, next_prefix))

    return result


root = Path(".")
lines = [".", *build_tree(root)]


Path(OUTPUT_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
