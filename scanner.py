"""Bounty Scanner — discovers gitwork:SOL labeled issues on GitHub.

This is the lightweight discovery module. For full bounty lifecycle
management (tracking, claiming, payout monitoring), see gitwork.py.
"""

import subprocess
import json
import os

from utils import find_gh_cli, sanitize_error, validate_repo_format


def get_bounties(repo, state="open"):
    """Scan a repo for GitWork bounty labels using GitHub CLI.

    Args:
        repo: Repository in owner/repo format.
        state: Issue state filter — 'open', 'closed', or 'all'.

    Returns:
        List of bounty dicts with keys: number, title, url, bounty_label, labels.
    """
    try:
        gh_path = find_gh_cli()
    except FileNotFoundError as e:
        print(f"[scanner] Error: {e}")
        return []

    try:
        validate_repo_format(repo)
    except ValueError as e:
        print(f"[scanner] Error: {e}")
        return []

    cmd = [
        gh_path, "issue", "list",
        "--repo", repo,
        "--state", state,
        "--json", "number,title,url,labels",
        "--limit", "100",
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            print(f"[scanner] Error scanning {repo}: {sanitize_error(result.stderr)}")
            return []

        issues = json.loads(result.stdout)
        bounties = []
        for issue in issues:
            for label in issue.get('labels', []):
                if label['name'].startswith('gitwork:SOL'):
                    issue['bounty_label'] = label['name']
                    bounties.append(issue)
                    break
        return bounties
    except subprocess.TimeoutExpired:
        print(f"[scanner] Timeout scanning {repo}")
        return []
    except json.JSONDecodeError:
        print(f"[scanner] Invalid JSON from GitHub API")
        return []
    except Exception as e:
        print(f"[scanner] Error scanning {repo}: {sanitize_error(str(e))}")
        return []


if __name__ == "__main__":
    target_repo = "peksikeksi/piv-srgan"
    print(f"--- Shippy Bounty Scanner ---")
    print(f"Target: {target_repo}")

    bounties = get_bounties(target_repo, state="all")
    if not bounties:
        print("No active bounties found.")
    else:
        print(f"Found {len(bounties)} bounty(ies):")
        for b in bounties:
            print(f"  [{b['number']}] {b['title']}")
            print(f"    Label: {b['bounty_label']}")
            print(f"    URL:   {b['url']}")
