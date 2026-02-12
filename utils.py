"""Shared utility functions for Shippy Bounty Hunter."""

import os
import re
import shutil


def find_gh_cli():
    """Find GitHub CLI executable using shutil.which() with fallback.
    
    Returns:
        str: Path to the GitHub CLI executable.
    
    Raises:
        FileNotFoundError: If the GitHub CLI is not found.
    """
    gh_path = shutil.which('gh')
    if gh_path:
        return gh_path
    
    # Fallback to common Windows installation path
    windows_path = r"C:\Program Files\GitHub CLI\gh.exe"
    if os.path.exists(windows_path):
        return windows_path
    
    raise FileNotFoundError(
        "GitHub CLI (gh) not found. Please install it from https://cli.github.com/"
    )


def sanitize_error(message):
    """Remove potentially sensitive information from error messages.
    
    Strips API tokens, auth headers, and other secrets from error text
    to prevent accidental leaks in logs or user-facing output.
    
    Args:
        message: The error message to sanitize.
    
    Returns:
        str: The sanitized error message.
    """
    text = str(message)
    # Strip Bearer tokens
    text = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', text)
    # Strip AgentWallet-style tokens (mf_ prefix + hex)
    text = re.sub(r'mf_[a-f0-9]+', '[REDACTED_TOKEN]', text)
    # Strip generic long hex strings that look like tokens (32+ chars)
    text = re.sub(r'[a-f0-9]{32,}', '[REDACTED_HEX]', text)
    # Strip Authorization headers in curl-style output
    text = re.sub(r'Authorization:\s*\S+', 'Authorization: [REDACTED]', text)
    return text


def validate_repo_format(repo):
    """Validate that a repository string matches the owner/repo format.
    
    Args:
        repo: Repository string to validate (e.g., "owner/repo").
    
    Returns:
        bool: True if valid.
    
    Raises:
        ValueError: If the format is invalid.
    """
    if not re.match(r'^[\w\-\.]+/[\w\-\.]+$', repo):
        raise ValueError(
            f"Invalid repository format: {repo}. Expected: owner/repo"
        )
    return True
