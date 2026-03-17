#!/usr/bin/env python3
"""Convert a Claude Code session JSONL file to human-readable Markdown."""

import json
import re
import signal
import sys
import argparse
from datetime import datetime, timezone
from pathlib import Path

# Handle broken pipe gracefully (e.g. when piped to head)
signal.signal(signal.SIGPIPE, signal.SIG_DFL)


def parse_timestamp(ts):
    """Parse a timestamp (ISO string or Unix ms) into a datetime."""
    if isinstance(ts, str):
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    return None


def fmt_time(dt):
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def format_tool_use(block):
    """Format a tool_use content block."""
    name = block.get("name", "unknown")
    inp = block.get("input", {})
    lines = [f"**Tool: {name}**"]

    if name == "Bash":
        cmd = inp.get("command", "")
        lines.append(f"```bash\n{cmd}\n```")
    elif name == "Read":
        lines.append(f"File: `{inp.get('file_path', '')}`")
    elif name == "Write":
        fp = inp.get("file_path", "")
        content = inp.get("content", "")
        lines.append(f"File: `{fp}`")
        lines.append(f"```\n{content}\n```")
    elif name == "Edit":
        fp = inp.get("file_path", "")
        old = inp.get("old_string", "")
        new = inp.get("new_string", "")
        lines.append(f"File: `{fp}`")
        lines.append(f"```diff\n- {old}\n+ {new}\n```")
    elif name == "Glob":
        lines.append(f"Pattern: `{inp.get('pattern', '')}`")
        if inp.get("path"):
            lines.append(f"Path: `{inp['path']}`")
    elif name == "Grep":
        lines.append(f"Pattern: `{inp.get('pattern', '')}`")
        if inp.get("path"):
            lines.append(f"Path: `{inp['path']}`")
    elif name in ("TodoWrite", "TaskCreate", "TaskUpdate"):
        todos = inp.get("todos", [])
        if todos:
            lines = ["**Tasks:**"]
            for todo in todos:
                status = todo.get("status", "pending")
                content = todo.get("content", "")
                if status == "completed":
                    lines.append(f"- [x] ~~{content}~~")
                elif status == "in_progress":
                    lines.append(f"- [ ] **{content}** *(in progress)*")
                else:
                    lines.append(f"- [ ] {content}")
    elif name == "Agent":
        desc = inp.get("description", "")
        prompt = inp.get("prompt", "")
        lines.append(f"Description: {desc}")
        if prompt:
            lines.append(f"\n<details><summary>Prompt</summary>\n\n{prompt}\n\n</details>")
    else:
        # Generic: dump input as JSON
        lines.append(f"```json\n{json.dumps(inp, indent=2, ensure_ascii=False)}\n```")

    return "\n".join(lines)


def format_tool_result(block):
    """Format a tool_result content block."""
    content = block.get("content", "")
    tool_use_id = block.get("tool_use_id", "")
    is_error = block.get("is_error", False)

    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        content = "\n".join(parts)

    # Strip tool_use_error tags
    content = content.replace("<tool_use_error>", "").replace("</tool_use_error>", "")
    # Strip "cat -n" style line number prefixes (e.g. "    24→")
    content = re.sub(r"^ *\d+→", " ", content, flags=re.MULTILINE)

    label = "Error" if is_error else "Result"
    # Truncate very long results
    if len(content) > 2000:
        content = content[:2000] + f"\n... ({len(content)} chars total, truncated)"

    return f"**Tool {label}** (`{tool_use_id[:12]}...`)\n\n```\n{content}\n```"


def format_content(content):
    """Format message content (string or list of blocks)."""
    if isinstance(content, str):
        return content

    parts = []
    for block in content:
        btype = block.get("type", "")
        if btype == "text":
            parts.append(block.get("text", ""))
        elif btype == "thinking":
            thinking = block.get("thinking", "")
            if thinking:
                parts.append(
                    f"<details><summary>Thinking</summary>\n\n{thinking}\n\n</details>"
                )
        elif btype == "tool_use":
            parts.append(format_tool_use(block))
        elif btype == "tool_result":
            parts.append(format_tool_result(block))
        elif btype == "image":
            parts.append("*(image)*")
        else:
            parts.append(f"*({btype} block)*")

    return "\n\n".join(parts)


def convert(jsonl_path, output_path=None, include_progress=False, include_snapshots=False):
    lines = Path(jsonl_path).read_text().splitlines()

    entries = []
    for i, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"Warning: skipping malformed JSON on line {i+1}", file=sys.stderr)

    md = []

    # Try to extract session metadata from first relevant entry
    session_id = None
    project = None
    version = None
    for e in entries:
        if e.get("sessionId"):
            session_id = session_id or e.get("sessionId")
        if e.get("project"):
            project = project or e.get("project")
        if e.get("cwd") and not project:
            project = e.get("cwd")
        if e.get("version"):
            version = version or e.get("version")

    md.append(f"# Claude Code Session\n")
    if session_id:
        md.append(f"- **Session:** `{session_id}`")
    if project:
        md.append(f"- **Project:** `{project}`")
    if version:
        md.append(f"- **Claude Code version:** {version}")
    md.append("")
    md.append("---\n")

    prev_todos = []
    for entry in entries:
        etype = entry.get("type")

        # Skip non-message types unless requested
        if etype == "file-history-snapshot":
            if include_snapshots:
                ts = parse_timestamp(entry.get("snapshot", {}).get("timestamp"))
                md.append(f"*File snapshot at {fmt_time(ts)}*\n")
            continue

        if etype == "progress":
            if include_progress:
                data = entry.get("data", {})
                agent_id = data.get("agentId", "?")
                ts = parse_timestamp(entry.get("timestamp"))
                inner = data.get("message", {}).get("message", {})
                inner_content = inner.get("content", "")
                md.append(f"#### Agent Progress (`{agent_id}`) — {fmt_time(ts)}\n")
                md.append(format_content(inner_content))
                md.append("")
            continue

        # Legacy history entry (no type field, has "display")
        if etype is None and "display" in entry:
            ts = parse_timestamp(entry.get("timestamp"))
            md.append(f"### User — {fmt_time(ts)}\n")
            md.append(entry.get("display", ""))
            md.append("")
            continue

        # User or assistant message
        if etype in ("user", "assistant"):
            msg = entry.get("message", {})
            role = msg.get("role", etype)
            ts = parse_timestamp(entry.get("timestamp"))
            model = msg.get("model", "")

            if role == "user":
                md.append(f"## User — {fmt_time(ts)}\n")
            else:
                model_tag = f" ({model})" if model else ""
                md.append(f"## Assistant{model_tag} — {fmt_time(ts)}\n")

            content = msg.get("content", "")
            md.append(format_content(content))

            # Todos checklist — only show when changed
            todos = entry.get("todos", [])
            if todos != prev_todos:
                prev_todos = todos
                if todos:
                    md.append("\n**Tasks:**")
                    for todo in todos:
                        status = todo.get("status", "pending")
                        content = todo.get("content", "")
                        if status == "completed":
                            md.append(f"- [x] ~~{content}~~")
                        elif status == "in_progress":
                            md.append(f"- [ ] **{content}** *(in progress)*")
                        else:
                            md.append(f"- [ ] {content}")
                    md.append("")

            # Token usage summary for assistant messages
            usage = msg.get("usage")
            if usage and role == "assistant":
                inp_tok = usage.get("input_tokens", 0)
                out_tok = usage.get("output_tokens", 0)
                cache_read = usage.get("cache_read_input_tokens", 0)
                cache_create = usage.get("cache_creation_input_tokens", 0)
                md.append(
                    f"\n> Tokens: {inp_tok} in, {out_tok} out"
                    + (f", {cache_read} cache read" if cache_read else "")
                    + (f", {cache_create} cache write" if cache_create else "")
                )

            md.append("\n---\n")
            continue

    result = "\n".join(md)

    if output_path:
        Path(output_path).write_text(result)
        print(f"Written to {output_path}", file=sys.stderr)
    else:
        print(result)


def main():
    parser = argparse.ArgumentParser(
        description="Convert Claude Code session JSONL to Markdown"
    )
    parser.add_argument("jsonl", help="Path to the session .jsonl file")
    parser.add_argument("-o", "--output", help="Output .md file (default: stdout)")
    parser.add_argument(
        "--progress", action="store_true", help="Include agent progress messages"
    )
    parser.add_argument(
        "--snapshots", action="store_true", help="Include file history snapshots"
    )

    args = parser.parse_args()
    convert(args.jsonl, args.output, args.progress, args.snapshots)


if __name__ == "__main__":
    main()
