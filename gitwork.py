"""GitWork Protocol integration for bounty lifecycle management.

Handles the full bounty workflow:
  1. Discover bounties (gitwork:SOL labels on GitHub issues)
  2. Verify bounty details and escrow status
  3. Monitor PR merge and payout arrival

Uses GitHub CLI for issue/PR interaction and AgentWallet for on-chain verification.
"""

import json
import os
import re
import subprocess
import time

from utils import find_gh_cli, sanitize_error, validate_repo_format


# GitWork label format: gitwork:SOL:<amount>
BOUNTY_LABEL_PATTERN = re.compile(r'^gitwork:SOL:?(\d*\.?\d*)$')


def parse_bounty_amount(label_name):
    """Extract SOL amount from a gitwork label.

    Examples:
        'gitwork:SOL:0.5' → 0.5
        'gitwork:SOL'     → 0.0 (amount unspecified)
    """
    match = BOUNTY_LABEL_PATTERN.match(label_name)
    if not match:
        return None
    amount_str = match.group(1)
    return float(amount_str) if amount_str else 0.0


class BountyTracker:
    """Track and manage GitWork bounties across repositories."""

    def __init__(self, repos=None):
        """Initialize with a list of owner/repo strings to monitor."""
        self.repos = repos or []
        self._gh_path = None
        self._bounty_log = []  # History of discovered bounties

    @property
    def gh_path(self):
        if self._gh_path is None:
            self._gh_path = find_gh_cli()
        return self._gh_path

    def add_repo(self, repo):
        """Add a repository to the watch list."""
        validate_repo_format(repo)
        if repo not in self.repos:
            self.repos.append(repo)

    def remove_repo(self, repo):
        """Remove a repository from the watch list."""
        if repo in self.repos:
            self.repos.remove(repo)

    # ── Discovery ────────────────────────────────────────────────────

    def scan_repo(self, repo):
        """Scan a single repo for open GitWork bounties.

        Returns list of bounty dicts with keys:
            number, title, url, bounty_label, bounty_sol, labels
        """
        validate_repo_format(repo)

        cmd = [
            self.gh_path, "issue", "list",
            "--repo", repo,
            "--state", "open",
            "--json", "number,title,url,labels",
            "--limit", "100",
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                print(f"[gitwork] Error scanning {repo}: {sanitize_error(result.stderr)}")
                return []

            issues = json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            print(f"[gitwork] Timeout scanning {repo}")
            return []
        except json.JSONDecodeError:
            print(f"[gitwork] Invalid JSON from GitHub for {repo}")
            return []
        except Exception as e:
            print(f"[gitwork] Error scanning {repo}: {sanitize_error(str(e))}")
            return []

        bounties = []
        for issue in issues:
            for label in issue.get("labels", []):
                amount = parse_bounty_amount(label["name"])
                if amount is not None:
                    bounty = {
                        "repo": repo,
                        "number": issue["number"],
                        "title": issue["title"],
                        "url": issue["url"],
                        "bounty_label": label["name"],
                        "bounty_sol": amount,
                        "labels": [l["name"] for l in issue.get("labels", [])],
                    }
                    bounties.append(bounty)
                    break
        return bounties

    def scan_all(self):
        """Scan all watched repos and return aggregated bounties sorted by SOL amount."""
        all_bounties = []
        for repo in self.repos:
            print(f"[gitwork] Scanning {repo}...")
            bounties = self.scan_repo(repo)
            all_bounties.extend(bounties)
            print(f"[gitwork]   Found {len(bounties)} bounty(ies)")

        # Sort by bounty amount (highest first), then by issue number
        all_bounties.sort(key=lambda b: (-b["bounty_sol"], b["number"]))

        # Log discovery
        for b in all_bounties:
            entry = {
                "repo": b["repo"],
                "issue": b["number"],
                "sol": b["bounty_sol"],
                "discovered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            if entry not in self._bounty_log:
                self._bounty_log.append(entry)

        return all_bounties

    # ── Issue Details ────────────────────────────────────────────────

    def get_issue_detail(self, repo, issue_number):
        """Fetch full issue details including body and comments."""
        validate_repo_format(repo)
        issue_num = int(issue_number)
        if issue_num <= 0:
            return {"error": "Invalid issue number"}

        cmd = [
            self.gh_path, "issue", "view", str(issue_num),
            "--repo", repo,
            "--json", "number,title,body,url,labels,comments,assignees,state",
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return {"error": sanitize_error(result.stderr)}
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            return {"error": "Timeout fetching issue"}
        except json.JSONDecodeError:
            return {"error": "Invalid JSON response"}
        except Exception as e:
            return {"error": sanitize_error(str(e))}

    # ── PR Monitoring ────────────────────────────────────────────────

    def check_pr_status(self, repo, pr_number):
        """Check if a PR has been merged."""
        validate_repo_format(repo)
        pr_num = int(pr_number)

        cmd = [
            self.gh_path, "pr", "view", str(pr_num),
            "--repo", repo,
            "--json", "number,title,state,mergedAt,url",
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return {"error": sanitize_error(result.stderr)}
            pr_data = json.loads(result.stdout)
            pr_data["is_merged"] = pr_data.get("state") == "MERGED"
            return pr_data
        except subprocess.TimeoutExpired:
            return {"error": "Timeout checking PR"}
        except json.JSONDecodeError:
            return {"error": "Invalid JSON response"}
        except Exception as e:
            return {"error": sanitize_error(str(e))}

    def wait_for_merge(self, repo, pr_number, poll_interval=60, max_wait=3600):
        """Poll a PR until it's merged or timeout.

        Args:
            repo: owner/repo string
            pr_number: PR number to watch
            poll_interval: seconds between checks (default 60)
            max_wait: maximum seconds to wait (default 3600 = 1 hour)

        Returns:
            dict with PR data if merged, or error dict
        """
        elapsed = 0
        while elapsed < max_wait:
            status = self.check_pr_status(repo, pr_number)
            if "error" in status:
                return status
            if status.get("is_merged"):
                print(f"[gitwork] PR #{pr_number} merged! 🎉")
                return status
            print(f"[gitwork] PR #{pr_number} not merged yet. Waiting {poll_interval}s...")
            time.sleep(poll_interval)
            elapsed += poll_interval

        return {"error": f"Timed out waiting for PR #{pr_number} merge after {max_wait}s"}

    # ── Bounty Lifecycle ─────────────────────────────────────────────

    def claim_bounty(self, repo, issue_number, pr_url):
        """Comment on the issue to signal bounty claim (GitWork convention).

        This posts a comment linking the PR so maintainers can review and
        the GitWork bot can track the claim.
        """
        validate_repo_format(repo)
        issue_num = int(issue_number)

        comment_body = (
            f"🤖 **Shippy Bounty Hunter** has submitted a fix for this issue.\n\n"
            f"Pull Request: {pr_url}\n\n"
            f"Awaiting review and merge for bounty payout via GitWork protocol."
        )

        cmd = [
            self.gh_path, "issue", "comment", str(issue_num),
            "--repo", repo,
            "--body", comment_body,
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return {"error": sanitize_error(result.stderr)}
            return {"success": True, "comment": comment_body}
        except subprocess.TimeoutExpired:
            return {"error": "Timeout posting comment"}
        except Exception as e:
            return {"error": sanitize_error(str(e))}

    # ── Reporting ────────────────────────────────────────────────────

    def get_bounty_log(self):
        """Return the history of discovered bounties."""
        return list(self._bounty_log)

    def summary(self):
        """Print a summary of tracked repos and discovered bounties."""
        print(f"[gitwork] Tracking {len(self.repos)} repo(s):")
        for repo in self.repos:
            print(f"  • {repo}")
        print(f"[gitwork] Bounty log: {len(self._bounty_log)} entries")
        total_sol = sum(e["sol"] for e in self._bounty_log)
        print(f"[gitwork] Total SOL discovered: {total_sol:.2f}")


# ── Standalone usage ─────────────────────────────────────────────────

if __name__ == "__main__":
    tracker = BountyTracker(["peksikeksi/piv-srgan"])
    bounties = tracker.scan_all()
    if bounties:
        print(f"\nFound {len(bounties)} bounty(ies):")
        for b in bounties:
            print(f"  [{b['repo']}] #{b['number']}: {b['title']} ({b['bounty_sol']} SOL)")
    else:
        print("No bounties found.")
    tracker.summary()
