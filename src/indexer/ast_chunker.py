"""Tree-sitter Python AST chunker and sliding-window baseline chunker."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import List, Optional

import tiktoken
import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

PY_LANGUAGE = Language(tspython.language())
_TOKENIZER = tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """Count tokens using cl100k_base."""
    if not text:
        return 0
    return len(_TOKENIZER.encode(text, disallowed_special=()))


def normalize_code(text: str) -> str:
    """Normalize line endings and trailing spaces for deterministic hashing."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def compute_content_hash(text: str) -> str:
    """Return SHA256 hex digest of normalized code text."""
    return hashlib.sha256(normalize_code(text).encode("utf-8")).hexdigest()


@dataclass
class CodeChunk:
    repo: str
    path: str
    symbol_name: str
    chunk_type: str  # function | method | class | module | window
    start_line: int  # 1-based inclusive
    end_line: int    # 1-based inclusive
    text: str
    content_hash: str
    docstring: str = ""
    signature: str = ""
    token_count: int = 0

    @property
    def symbol_id(self) -> str:
        return f"{self.repo}::{self.path}::{self.symbol_name}"


def _node_text(src_bytes: bytes, node: Node) -> str:
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_docstring(src_bytes: bytes, body_node: Optional[Node]) -> str:
    if body_node is None:
        return ""
    for child in body_node.children:
        if child.type == "expression_statement":
            for sub in child.children:
                if sub.type == "string":
                    raw = _node_text(src_bytes, sub).strip()
                    return raw.strip("\"'").strip()
            break
        elif child.type not in ("comment", "newline"):
            break
    return ""


def _extract_signature(src_bytes: bytes, def_node: Node) -> str:
    name_node = def_node.child_by_field_name("name")
    params_node = def_node.child_by_field_name("parameters")
    ret_node = def_node.child_by_field_name("return_type")
    name = _node_text(src_bytes, name_node) if name_node else ""
    params = _node_text(src_bytes, params_node) if params_node else "()"
    ret = f" -> {_node_text(src_bytes, ret_node)}" if ret_node else ""
    return f"{name}{params}{ret}"


def _unwrap_decorated(node: Node) -> Node:
    if node.type == "decorated_definition":
        for child in node.children:
            if child.type in ("function_definition", "class_definition"):
                return child
    return node


def chunk_python_ast(repo: str, path: str, source: str) -> List[CodeChunk]:
    """Parse Python source into function, method, class (with docstring), and module chunks."""
    if not source.strip():
        return []

    parser = Parser(PY_LANGUAGE)
    src_bytes = source.encode("utf-8", errors="replace")
    tree = parser.parse(src_bytes)
    root = tree.root_node

    chunks: List[CodeChunk] = []
    lines = source.splitlines()
    occupied_top_ranges: List[tuple[int, int]] = []

    for child in root.children:
        actual = _unwrap_decorated(child)
        if actual.type == "function_definition":
            name_node = actual.child_by_field_name("name")
            fn_name = _node_text(src_bytes, name_node) if name_node else "<anonymous>"
            body_node = actual.child_by_field_name("body")
            start_line = child.start_point[0] + 1
            end_line = child.end_point[0] + 1
            text = _node_text(src_bytes, child)
            occupied_top_ranges.append((start_line, end_line))
            chunks.append(
                CodeChunk(
                    repo=repo,
                    path=path,
                    symbol_name=fn_name,
                    chunk_type="function",
                    start_line=start_line,
                    end_line=end_line,
                    text=text,
                    content_hash=compute_content_hash(text),
                    docstring=_extract_docstring(src_bytes, body_node),
                    signature=_extract_signature(src_bytes, actual),
                    token_count=count_tokens(text),
                )
            )
        elif actual.type == "class_definition":
            name_node = actual.child_by_field_name("name")
            cls_name = _node_text(src_bytes, name_node) if name_node else "<Class>"
            body_node = actual.child_by_field_name("body")
            cls_start = child.start_point[0] + 1
            cls_end = child.end_point[0] + 1
            occupied_top_ranges.append((cls_start, cls_end))

            cls_text = _node_text(src_bytes, child)
            cls_doc = _extract_docstring(src_bytes, body_node)
            # Emit class chunk (header + docstring + body capped cleanly if huge)
            chunks.append(
                CodeChunk(
                    repo=repo,
                    path=path,
                    symbol_name=cls_name,
                    chunk_type="class",
                    start_line=cls_start,
                    end_line=cls_end,
                    text=cls_text,
                    content_hash=compute_content_hash(cls_text),
                    docstring=cls_doc,
                    signature=cls_name,
                    token_count=count_tokens(cls_text),
                )
            )

            # Emit individual method chunks inside the class
            if body_node is not None:
                for member in body_node.children:
                    m_actual = _unwrap_decorated(member)
                    if m_actual.type == "function_definition":
                        m_name_node = m_actual.child_by_field_name("name")
                        m_name = _node_text(src_bytes, m_name_node) if m_name_node else "<method>"
                        m_body = m_actual.child_by_field_name("body")
                        m_text = _node_text(src_bytes, member)
                        chunks.append(
                            CodeChunk(
                                repo=repo,
                                path=path,
                                symbol_name=f"{cls_name}.{m_name}",
                                chunk_type="method",
                                start_line=member.start_point[0] + 1,
                                end_line=member.end_point[0] + 1,
                                text=m_text,
                                content_hash=compute_content_hash(m_text),
                                docstring=_extract_docstring(src_bytes, m_body),
                                signature=_extract_signature(src_bytes, m_actual),
                                token_count=count_tokens(m_text),
                            )
                        )

    # Module-level chunk: lines not inside top-level functions or classes
    occupied = set()
    for s, e in occupied_top_ranges:
        occupied.update(range(s, e + 1))

    mod_lines = [line for idx, line in enumerate(lines, start=1) if idx not in occupied]
    mod_text = "\n".join(mod_lines).strip()
    if mod_text:
        mod_doc = _extract_docstring(src_bytes, root)
        chunks.append(
            CodeChunk(
                repo=repo,
                path=path,
                symbol_name="<module>",
                chunk_type="module",
                start_line=1,
                end_line=max(1, len(lines)),
                text=mod_text,
                content_hash=compute_content_hash(mod_text),
                docstring=mod_doc,
                signature="<module>",
                token_count=count_tokens(mod_text),
            )
        )

    return chunks


def chunk_python_sliding_window(
    repo: str,
    path: str,
    source: str,
    window_lines: int = 40,
    stride_lines: int = 20,
) -> List[CodeChunk]:
    """Fixed sliding-line-window chunker for non-AST baselines and ablations."""
    lines = source.splitlines()
    if not lines:
        return []
    chunks: List[CodeChunk] = []
    n = len(lines)
    start = 0
    while start < n:
        end = min(n, start + window_lines)
        text = "\n".join(lines[start:end])
        if text.strip():
            chunks.append(
                CodeChunk(
                    repo=repo,
                    path=path,
                    symbol_name=f"<window:{start + 1}-{end}>",
                    chunk_type="window",
                    start_line=start + 1,
                    end_line=end,
                    text=text,
                    content_hash=compute_content_hash(text),
                    token_count=count_tokens(text),
                )
            )
        if end == n:
            break
        start += stride_lines
    return chunks


def parse_parameter_names(signature: str) -> List[str]:
    """Extract valid Python parameter identifiers from a signature string."""
    cleaned = re.sub(r"#[^\n]*", "", signature)
    match = re.search(r"\((.*)\)", cleaned, flags=re.DOTALL)
    if not match:
        return []
    inner = match.group(1).strip()
    if not inner:
        return []
    params: List[str] = []
    depth = 0
    cur = []
    for ch in inner:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            params.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        params.append("".join(cur).strip())

    names: List[str] = []
    for p in params:
        if not p or p in ("*", "/"):
            continue
        p = p.lstrip("*")
        name = re.split(r"[:=\s]", p, maxsplit=1)[0].strip()
        if (
            name
            and name not in ("self", "cls")
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
        ):
            names.append(name)
    return names
