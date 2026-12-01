"""BenchCraft T-001: Zero-dependency GFM Markdown Parser."""

import html
import re

def render_markdown(text: str) -> str:
    """Convert a GFM subset Markdown string into sanitized HTML."""
    if not text or not text.strip():
        return ""

    # Normalize line endings
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    
    # We will process line by line or block by block.
    # To handle complex structures like code blocks, lists, quotes, tables, and paragraphs cleanly:
    lines = text.split("\n")
    
    # Pass 1: Extract code blocks first to protect them from other formatting
    # We can store code blocks temporarily.
    code_blocks = {}
    cb_counter = 0
    
    processed_lines = []
    in_code_block = False
    cb_lang = ""
    cb_lines = []
    
    i = 0
    while i < len(lines):
        line = lines[i]
        # Check for fenced code block:
