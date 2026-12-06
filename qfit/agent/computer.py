"""Shell, file and search tools shaped like Claude Code's, running in the session's workspace container."""
import base64
import io
import json
import posixpath
import re
from collections.abc import Callable

from PIL import Image

from qfit.agent.container import READ_ONLY_AREAS, Workspace, area_of, confined_open, to_container
from qfit.agent.errors import ToolError

MAX_OUTPUT_CHARS = 30_000
DEFAULT_TIMEOUT_MS = 120_000
MAX_TIMEOUT_MS = 600_000
READ_LIMIT = 2000
LINE_CHARS = 2000
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
EXTRACT_TYPES = (".pdf", ".docx", ".xlsx", ".xls")
MAX_IMAGE_SIDE = 1568
MAX_IMAGE_PIXELS = 40_000_000  # decoding is about 4 bytes a pixel, in the server's own process
MAX_READ_BYTES = 50 * 1_048_576
MAX_LISTED = 200
SEND_AS_IS = ("PNG", "JPEG", "GIF", "WEBP")
EXCLUDED = (".home", ".previews")
TODO_STATUSES = ("pending", "in_progress", "completed")
BACKGROUND = ("This command puts itself in the background, which leaves the shell waiting. Run it with "
              "run_in_background set to true instead, and follow its log.")


def clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[output cut: {len(text) - limit} more characters]"


def numbered(text: str, offset: int, limit: int) -> str:
    lines = text.splitlines()
    shown = []
    for n, line in enumerate(lines[offset - 1:offset - 1 + limit], offset):
        if len(line) > LINE_CHARS:
            line = line[:LINE_CHARS] + " [line cut]"
        shown.append(f"{n:>6}\t{line}")
    more = len(lines) - (offset - 1 + limit)
    if more > 0:
        shown.append(f"[{more} more lines; read with offset to see them]")
    return "\n".join(shown)


def replace_once(text: str, old: str, new: str, replace_all: bool) -> tuple[str, int]:
    if old == new:
        raise ToolError("old_string and new_string are the same.")
    count = text.count(old) if old else 0
    if count == 0:
        raise ToolError("old_string was not found in the file.")
    if count > 1 and not replace_all:
        raise ToolError(f"old_string occurs {count} times; add surrounding lines to make it unique, or set replace_all.")
    return text.replace(old, new), count


def _output(result) -> str:
    return result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace")


def _writable(file_path: str) -> str:
    path = to_container(file_path)
    if area_of(path) in READ_ONLY_AREAS:
        raise ToolError(f"/workspace/{area_of(path)} is read-only.")
    return path


def _relative(path: str) -> str:
    return posixpath.relpath(path, "/workspace")


def backgrounds_itself(command: str) -> bool:
    """Whether a line ends in a lone & (not &&, 2>&1 or &>) or nohup or setsid stands as a command word."""
    # A plain word match, so quoted text such as `echo nohup` is refused too; a shell parser if that bites
    return bool(re.search(r"(?<![&>|])&[ \t]*$", command, re.M)
                or re.search(r"(^|[;&|(\s])(nohup|setsid)\b", command))


def bash(ws: Workspace, command: str, timeout: int | None = None, description: str = "",
         run_in_background: bool = False) -> dict:
    if backgrounds_itself(command):
        raise ToolError(BACKGROUND)
    if run_in_background:
        job = ws.background(command)
        return {"job_id": job, "log": f"/workspace/.jobs/{job}.log",
                "note": f"Running in the background. Read the log file to follow it; /workspace/.jobs/{job}.exit "
                        "appears with the exit code when it finishes."}
    timeout_s = min(max(timeout or DEFAULT_TIMEOUT_MS, 1000), MAX_TIMEOUT_MS) / 1000
    before = ws.new_oom_kills()  # background jobs since the last command; also the first baseline
    result = ws.exec(["bash", "-c", command], timeout_s=timeout_s)
    after = ws.new_oom_kills()
    oom = "limit" if "limit" in (before, after) else after or before
    when = ("during this command" if after else
            "since your previous bash command (probably a background job; its .exit file will say 137)")
    out = {"output": clip(_output(result)), "exit_code": result.exit_code, "timed_out": result.timed_out}
    notes = [f"The command was stopped after {timeout_s:g} seconds."] if result.timed_out else []
    if oom == "limit":
        notes.insert(0, f"Out of memory: {when}, the kernel killed a process in the workspace for going over the "
                        f"workspace's {ws.memory_mb / 1024:g} GB memory limit. The same program run the same way will "
                        "be killed again; change it to use less memory, for example a smaller problem, sparse data, "
                        "or processing in chunks.")
    elif oom == "machine":
        notes.insert(0, f"Out of memory: {when}, the kernel killed a process in the workspace because the whole "
                        "server ran short of memory, not because of the workspace's own limit. Wait a minute and try "
                        "again; if it is killed again, make it use less memory.")
    if notes:
        out["note"] = " ".join(notes)
    return out


def _image(path: str, data: bytes) -> list[dict]:
    try:
        image = Image.open(io.BytesIO(data))  # reads the header only
        if image.size[0] * image.size[1] > MAX_IMAGE_PIXELS:
            raise ToolError(f"{path} is {image.size[0]} by {image.size[1]} pixels, too large to view; save a smaller "
                            "copy with bash and read that.")
        kind = image.format
        if max(image.size) > MAX_IMAGE_SIDE or kind not in SEND_AS_IS:
            image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            kind = kind if kind in SEND_AS_IS else "PNG"
            buffer = io.BytesIO()
            image.save(buffer, kind)
            data = buffer.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ToolError(f"{path} could not be read as an image; inspect it with bash.") from None
    return [{"type": "image", "data": base64.b64encode(data).decode(), "mimeType": Image.MIME[kind]}]


def _extract(ws: Workspace, path: str, offset: int, limit: int) -> list[dict]:
    # Each document library reports a missing file differently, so the shell checks first and exits 66.
    script = 'test -f "$1" || exit 66; exec python -P -m workspace extract "$1"'
    result = ws.exec(["bash", "-c", script, "_", path], timeout_s=120)
    if result.exit_code == 66:
        raise ToolError(f"No file at {path}.")
    if result.exit_code != 0:
        reason = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["the reader stopped"]
        raise ToolError(f"{path} could not be read ({reason[0]}); inspect it with bash.")
    found = json.loads(result.stdout)
    text = "\n".join(part for part in (found.get("note", ""), numbered(found["text"], offset, limit)) if part)
    return [{"type": "text", "text": text}]


def read(ws: Workspace, file_path: str, offset: int | None = None, limit: int | None = None) -> list[dict]:
    path = to_container(file_path)
    offset, limit = max(offset or 1, 1), max(limit or READ_LIMIT, 1)
    suffix = posixpath.splitext(path)[1].lower()
    if suffix in EXTRACT_TYPES:
        return _extract(ws, path, offset, limit)
    data = confined_open(ws.root, _relative(path), MAX_READ_BYTES)
    if suffix in IMAGE_TYPES:
        return _image(path, data)
    if b"\0" in data[:8192]:
        raise ToolError(f"{path} is a binary file; inspect it with bash.")
    try:
        text, first = data.decode("utf-8"), ""
    except UnicodeDecodeError:
        text, first = data.decode("latin-1"), "[read as Latin-1]\n"
    return [{"type": "text", "text": first + (numbered(text, offset, limit) if text else "[The file is empty.]")}]


def write(ws: Workspace, file_path: str, content: str) -> dict:
    path = _writable(file_path)
    data = content.encode()
    result = ws.exec(["bash", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "_", path], stdin=data)
    if result.exit_code != 0:
        raise ToolError(f"{path} could not be written: {result.stderr.decode(errors='replace').strip()}")
    return {"path": path, "bytes": len(data)}


def edit(ws: Workspace, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> dict:
    path = _writable(file_path)
    try:
        text = confined_open(ws.root, _relative(path), MAX_READ_BYTES).decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{path} is not UTF-8 text; change it with bash.") from None
    text, count = replace_once(text, old_string, new_string, replace_all)
    write(ws, path, text)
    return {"path": path, "replacements": count}


def _search_dir(path: str | None) -> str:
    return to_container(path or "/workspace/work")


def glob(ws: Workspace, pattern: str, path: str | None = None) -> dict:
    folder = _search_dir(path)
    if "/" in pattern:  # fd matches a bare pattern against file names only, so a path pattern needs --full-path
        argv = ["--full-path", "--", posixpath.join(folder, pattern)]
    else:
        argv = ["--", pattern]
    excludes = [arg for name in EXCLUDED for arg in ("--exclude", name)]
    result = ws.exec(["fd", "--glob", "--type", "f", "--hidden", *excludes, *argv, folder])
    if result.exit_code != 0:
        raise ToolError(result.stderr.decode(errors="replace").strip() or f"No folder at {folder}.")
    files = sorted(result.stdout.decode(errors="replace").splitlines())
    return {"files": files[:MAX_LISTED], "more": max(len(files) - MAX_LISTED, 0)}


GREP_MODES = {"files_with_matches": "-l", "content": "-n", "count": "-c"}


def grep(ws: Workspace, pattern: str, path: str | None = None, glob: str | None = None,
         output_mode: str = "files_with_matches") -> dict:
    if output_mode not in GREP_MODES:
        raise ToolError("output_mode must be files_with_matches, content or count.")
    argv = ["rg", GREP_MODES[output_mode], "--hidden", *[a for n in EXCLUDED for a in ("--glob", f"!{n}")]]
    if glob:
        argv += ["--glob", glob]
    result = ws.exec([*argv, "-e", pattern, "--", _search_dir(path)])
    if result.exit_code == 1:
        return {"output": "", "note": "No matches."}
    if result.exit_code != 0:
        raise ToolError(result.stderr.decode(errors="replace").strip() or "The search failed.")
    return {"output": clip(result.stdout.decode(errors="replace").rstrip("\n"))}


def todo_write(ws: Workspace, todos: list[dict]) -> dict:
    for n, item in enumerate(todos, 1):
        ok = (isinstance(item, dict) and set(item) == {"content", "status", "activeForm"}
              and all(isinstance(item[k], str) and item[k].strip() for k in ("content", "activeForm"))
              and item["status"] in TODO_STATUSES)
        if not ok:
            raise ToolError(f"Todo {n} ({json.dumps(item)[:80]}) needs content, activeForm and a status of pending, "
                            "in_progress or completed, and nothing else.")
    return {"ok": True}


TOOLS: dict[str, Callable] = {f.__name__: f for f in (bash, read, write, edit, glob, grep, todo_write)}


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


_PATH = {"type": "string", "description": "A path under /workspace; relative paths start in /workspace/work."}
_FOLDER = {"type": "string", "description": "Folder to search; defaults to /workspace/work. Use /workspace to "
                                            "search everything."}

SCHEMAS = {
    "bash": _schema({
        "command": {"type": "string", "description": "The shell command to run."},
        "timeout": {"type": "integer", "minimum": 1000, "maximum": MAX_TIMEOUT_MS,
                    "description": "Timeout in milliseconds; 120000 by default, at most 600000."},
        "description": {"type": "string", "description": "What the command does, in a few plain words, such as "
                                                         "Read the depot list; the person sees it as the step's name."},
        "run_in_background": {"type": "boolean", "description": "Start the command and return at once."}},
        ["command", "description"]),
    "read": _schema({
        "file_path": _PATH,
        "offset": {"type": "integer", "minimum": 1, "description": "First line to show, counting from 1."},
        "limit": {"type": "integer", "minimum": 1, "description": "How many lines to show; 2000 by default."}},
        ["file_path"]),
    "write": _schema({"file_path": _PATH, "content": {"type": "string", "description": "The whole new file."}},
                     ["file_path", "content"]),
    "edit": _schema({
        "file_path": _PATH,
        "old_string": {"type": "string", "description": "The exact text to replace."},
        "new_string": {"type": "string", "description": "The text to put in its place."},
        "replace_all": {"type": "boolean", "description": "Replace every occurrence instead of exactly one."}},
        ["file_path", "old_string", "new_string"]),
    "glob": _schema({
        "pattern": {"type": "string", "description": "A glob such as *.csv or **/*.py."},
        "path": _FOLDER}, ["pattern"]),
    "grep": _schema({
        "pattern": {"type": "string", "description": "A regular expression in ripgrep syntax."},
        "path": _FOLDER,
        "glob": {"type": "string", "description": "Only search files matching this glob, such as *.py."},
        "output_mode": {"type": "string", "enum": list(GREP_MODES),
                        "description": "files_with_matches (the default) lists files, content shows matching "
                                       "lines with numbers, count gives matches per file."}},
        ["pattern"]),
    "todo_write": _schema({"todos": {"type": "array", "items": _schema({
        "content": {"type": "string", "description": "The step, in the imperative."},
        "status": {"type": "string", "enum": list(TODO_STATUSES)},
        "activeForm": {"type": "string", "description": "The step as it is being done, such as Reading the inputs."}},
        ["content", "status", "activeForm"])}}, ["todos"]),
}

_LAYOUT = ("The workspace has /workspace/inputs (the uploaded files, read-only), /workspace/outputs (anything to "
           "publish), /workspace/work (scripts and scratch files, the working folder) and /workspace/reference "
           "(read-only reference material). There is no network, so nothing can be installed or downloaded.")

DESCRIPTIONS = {
    "bash": ("Run a bash command in the workspace computer, starting in /workspace/work. " + _LAYOUT
             + " The timeout is in milliseconds: 120000 by default and at most 600000. Output past 30000 characters "
               "is cut. For anything longer, set run_in_background and read the log file it names."),
    "read": ("Read a file with numbered lines, 2000 lines at a time; use offset and limit for more. Images come "
             "back as images, and PDF, DOCX, XLSX and XLS files come back as their extracted text. " + _LAYOUT),
    "write": ("Write a whole file, creating its folders. Inputs, reference and quantum are read-only. " + _LAYOUT),
    "edit": ("Replace exact text in a file. old_string must occur exactly once unless replace_all is set; read the "
             "file first and copy the text without the line numbers."),
    "glob": "Find files by name pattern. Lists at most 200 paths, sorted. " + _LAYOUT,
    "grep": "Search file contents with ripgrep. Output past 30000 characters is cut. " + _LAYOUT,
    "todo_write": ("Keep the step list the person sees up to date: send the whole list each time, with exactly one "
                   "step in_progress while you work."),
}
