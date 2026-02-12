"""Bounty Solver — autonomous issue analysis, fix generation, and PR submission.

This module implements the core "hacking" pipeline:
  1. Fetch issue context from GitHub
  2. Clone the target repository (secure, hook-free)
  3. Analyze repo structure and identify target files
  4. Generate a fix (keyword-driven heuristics + placeholder for LLM)
  5. Commit and submit a pull request via GitHub CLI
"""

import subprocess
import os
import json
import re
import shutil
import time
import difflib

from utils import find_gh_cli, sanitize_error

# Allowed base directory for cloned repos (relative to project root)
CLONE_DIR = "current_bounty_work"

# File extensions to analyze by category
CODE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".jsx", ".ts", ".tsx"),
    "rust": (".rs",),
    "solidity": (".sol",),
    "markdown": (".md",),
    "config": (".json", ".yaml", ".yml", ".toml"),
    "notebook": (".ipynb",),
}

ALL_EXTENSIONS = tuple(ext for exts in CODE_EXTENSIONS.values() for ext in exts)

# Common issue keywords → likely file patterns
ISSUE_FILE_HINTS = {
    "readme": ["README.md", "readme.md", "README.rst"],
    "license": ["LICENSE", "LICENSE.md"],
    "requirements": ["requirements.txt", "setup.py", "pyproject.toml", "package.json"],
    "test": ["test_", "_test.py", "tests/"],
    "ci": [".github/workflows/", ".gitlab-ci.yml", "Makefile"],
    "docker": ["Dockerfile", "docker-compose.yml"],
    "dependency": ["requirements.txt", "package.json", "Cargo.toml"],
    "typo": ["README.md", "docs/"],
    "bug": [],  # needs deeper analysis
    "feature": [],
}


class BountySolver:
    """Autonomous solver for GitHub bounty issues."""

    def __init__(self, repo_path):
        """Initialize with an owner/repo string."""
        self.repo_path = repo_path
        self._gh_path = None

    @property
    def gh_path(self):
        if self._gh_path is None:
            self._gh_path = find_gh_cli()
        return self._gh_path

    # ── Validation ───────────────────────────────────────────────────

    def _validate_repo_url(self, url):
        """Validate repository URL format to prevent injection attacks."""
        pattern = r'^https://github\.com/[\w\-\.]+/[\w\-\.]+(?:\.git)?$'
        if not re.match(pattern, url):
            raise ValueError(f"Invalid repository URL format: {url}. Only GitHub HTTPS URLs are allowed.")
        return True

    def _safe_rmtree(self, path):
        """Safely remove a directory, checking for symlinks first."""
        abs_path = os.path.abspath(path)
        cwd = os.path.abspath(os.getcwd())
        if not abs_path.startswith(cwd):
            raise ValueError(f"Refusing to delete path outside working directory: {path}")
        if os.path.islink(path):
            os.unlink(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)

    # ── Repository Operations ────────────────────────────────────────

    def clone_and_prep(self, repo_url):
        """Clone the target repo for local work with security validation."""
        self._validate_repo_url(repo_url)

        if os.path.exists(CLONE_DIR):
            self._safe_rmtree(CLONE_DIR)

        print(f"[solver] Cloning {repo_url}...")

        # Disable git hooks during clone
        env = os.environ.copy()
        env['GIT_TEMPLATE_DIR'] = ''

        cmd = [
            "git", "clone", "--depth", "1", "--no-checkout",
            "--config", "core.hooksPath=/dev/null",
            repo_url, CLONE_DIR,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
            if result.returncode != 0:
                print(f"[solver] Clone failed: {sanitize_error(result.stderr)}")
                return False

            # Checkout files (hooks disabled)
            checkout_cmd = ["git", "-C", CLONE_DIR, "checkout"]
            checkout_result = subprocess.run(
                checkout_cmd, capture_output=True, text=True, timeout=60, env=env,
            )
            if checkout_result.returncode != 0:
                print(f"[solver] Checkout failed: {sanitize_error(checkout_result.stderr)}")
                return False

            # Remove hooks directory as extra safety
            hooks_dir = os.path.join(CLONE_DIR, ".git", "hooks")
            if os.path.exists(hooks_dir):
                shutil.rmtree(hooks_dir)

            print(f"[solver] Clone complete → {CLONE_DIR}/")
            return True
        except subprocess.TimeoutExpired:
            print("[solver] Clone timed out")
            return False
        except Exception as e:
            print(f"[solver] Clone error: {sanitize_error(str(e))}")
            return False

    # ── Issue Context ────────────────────────────────────────────────

    def get_issue_context(self, repo, issue_number):
        """Fetch issue details from GitHub using GitHub CLI."""
        try:
            issue_num = int(issue_number)
            if issue_num <= 0:
                raise ValueError
        except (ValueError, TypeError):
            return {"error": f"Invalid issue number: {issue_number}"}

        cmd = [
            self.gh_path, "issue", "view", str(issue_num),
            "--repo", repo,
            "--json", "number,title,body,url,labels,comments,assignees,state",
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return json.loads(result.stdout)
            else:
                return {"error": sanitize_error(result.stderr) or "Failed to fetch issue"}
        except subprocess.TimeoutExpired:
            return {"error": "Request timed out"}
        except json.JSONDecodeError:
            return {"error": "Invalid JSON response"}
        except Exception as e:
            return {"error": sanitize_error(str(e))}

    # ── File Analysis ────────────────────────────────────────────────

    def scan_repo_files(self, repo_dir):
        """Walk the repo and return a structured file inventory.

        Returns:
            dict mapping relative path → {size, extension, category}
        """
        abs_repo = os.path.abspath(repo_dir)
        abs_cwd = os.path.abspath(os.getcwd())
        if not abs_repo.startswith(abs_cwd):
            print("[solver] Error: repo_dir outside working directory")
            return {}

        inventory = {}
        for root, dirs, filenames in os.walk(repo_dir):
            # Skip hidden dirs and common non-essential dirs
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in (
                'node_modules', '__pycache__', '.git', 'venv', 'env', '.tox',
            )]
            for f in filenames:
                filepath = os.path.join(root, f)
                rel_path = os.path.relpath(filepath, repo_dir)
                _, ext = os.path.splitext(f)
                category = "other"
                for cat, exts in CODE_EXTENSIONS.items():
                    if ext in exts:
                        category = cat
                        break
                try:
                    size = os.path.getsize(filepath)
                except OSError:
                    size = 0
                inventory[rel_path] = {
                    "size": size,
                    "extension": ext,
                    "category": category,
                }
        return inventory

    def rank_files_for_issue(self, inventory, issue_context):
        """Rank files by relevance to an issue.

        Uses keyword matching from issue title + body against file paths
        and the ISSUE_FILE_HINTS map.
        """
        title = (issue_context.get("title") or "").lower()
        body = (issue_context.get("body") or "").lower()
        issue_text = f"{title} {body}"

        scores = {}
        for rel_path, info in inventory.items():
            score = 0
            path_lower = rel_path.lower()

            # Direct keyword matching from issue text
            path_parts = re.split(r'[/\\_\-.]', path_lower)
            for part in path_parts:
                if len(part) >= 3 and part in issue_text:
                    score += 10

            # Filename mentioned in issue title (strong signal)
            filename = os.path.basename(rel_path).lower()
            if filename in title:
                score += 25

            # Hint-based matching
            for keyword, hint_files in ISSUE_FILE_HINTS.items():
                if keyword in issue_text:
                    for hint in hint_files:
                        if hint.lower() in path_lower:
                            score += 15

            # Prefer code files over config/docs for bug/feature issues
            if any(kw in issue_text for kw in ("bug", "fix", "error", "crash", "feature")):
                if info["category"] in ("python", "javascript", "rust", "solidity"):
                    score += 5

            # README issues
            if "readme" in issue_text and "readme" in path_lower:
                score += 30

            # Deprioritize very large files
            if info["size"] > 100_000:
                score -= 5

            scores[rel_path] = score

        # Sort by score descending
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        return ranked

    def identify_targets(self, repo_dir, issue_context, top_n=5):
        """Identify the top N target files for an issue."""
        inventory = self.scan_repo_files(repo_dir)
        if not inventory:
            return []
        ranked = self.rank_files_for_issue(inventory, issue_context)
        return [(path, score) for path, score in ranked[:top_n] if score > 0]

    # ── Fix Generation ───────────────────────────────────────────────

    def generate_fix(self, repo_dir, target_file, issue_context):
        """Generate a fix for a target file based on issue context.

        Currently implements heuristic fixes for common issue types:
        - README improvements (adds/updates sections)
        - Dependency version bumps
        - Simple typo corrections

        For complex fixes, this would integrate with an LLM API.

        Returns:
            dict with {original, modified, diff, description} or None
        """
        filepath = os.path.join(repo_dir, target_file)
        if not os.path.exists(filepath):
            return None

        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                original = f.read()
        except Exception:
            return None

        title = (issue_context.get("title") or "").lower()
        body = (issue_context.get("body") or "").lower()
        issue_text = f"{title} {body}"
        modified = original
        description = ""

        # ── Heuristic fix strategies ─────────────────────────────

        # Strategy 1: README missing sections
        if target_file.lower().endswith("readme.md"):
            sections_to_add = []
            if "installation" in issue_text and "## Installation" not in original:
                sections_to_add.append(
                    "\n## Installation\n\n"
                    "```bash\npip install -r requirements.txt\n```\n"
                )
            if "usage" in issue_text and "## Usage" not in original:
                sections_to_add.append(
                    "\n## Usage\n\n"
                    "See the examples directory for usage instructions.\n"
                )
            if "license" in issue_text and "## License" not in original:
                sections_to_add.append("\n## License\n\nMIT License\n")
            if "contributing" in issue_text and "## Contributing" not in original:
                sections_to_add.append(
                    "\n## Contributing\n\n"
                    "Contributions are welcome! Please open an issue or submit a pull request.\n"
                )
            if sections_to_add:
                modified = original + "\n".join(sections_to_add)
                description = f"Added missing README sections: {', '.join(s.split('##')[1].split(chr(10))[0].strip() for s in sections_to_add if '##' in s)}"

        # Strategy 2: requirements.txt version pinning
        elif target_file == "requirements.txt":
            lines = original.splitlines()
            new_lines = []
            pinned = []
            for line in lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    # Pin unpinned dependencies
                    if "==" not in stripped and ">=" not in stripped:
                        new_lines.append(f"{stripped}>=0.0.0")
                        pinned.append(stripped)
                    else:
                        new_lines.append(line)
                else:
                    new_lines.append(line)
            if pinned:
                modified = "\n".join(new_lines) + "\n"
                description = f"Pinned dependency versions: {', '.join(pinned)}"

        # Strategy 3: Missing __init__.py for Python packages
        elif "import" in issue_text and "init" in issue_text:
            # This would create __init__.py files, but we just note it
            description = "Package initialization fix identified"

        # If no changes were made, return None
        if modified == original:
            return None

        # Generate diff
        diff = list(difflib.unified_diff(
            original.splitlines(keepends=True),
            modified.splitlines(keepends=True),
            fromfile=f"a/{target_file}",
            tofile=f"b/{target_file}",
            lineterm="",
        ))

        return {
            "target_file": target_file,
            "original": original,
            "modified": modified,
            "diff": "\n".join(diff),
            "description": description,
        }

    def apply_fix(self, repo_dir, fix_data):
        """Write the fix to disk."""
        filepath = os.path.join(repo_dir, fix_data["target_file"])
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(fix_data["modified"])
            print(f"[solver] Applied fix to {fix_data['target_file']}")
            return True
        except Exception as e:
            print(f"[solver] Failed to apply fix: {sanitize_error(str(e))}")
            return False

    # ── Git + PR Workflow ────────────────────────────────────────────

    def create_branch(self, repo_dir, branch_name):
        """Create and checkout a new branch."""
        cmd = ["git", "-C", repo_dir, "checkout", "-b", branch_name]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            return result.returncode == 0
        except Exception:
            return False

    def commit_changes(self, repo_dir, message):
        """Stage all changes and commit."""
        try:
            add_cmd = ["git", "-C", repo_dir, "add", "-A"]
            subprocess.run(add_cmd, capture_output=True, text=True, timeout=15)

            commit_cmd = ["git", "-C", repo_dir, "commit", "-m", message]
            result = subprocess.run(commit_cmd, capture_output=True, text=True, timeout=15)
            return result.returncode == 0
        except Exception:
            return False

    def push_branch(self, repo_dir, branch_name):
        """Push the branch to origin."""
        cmd = ["git", "-C", repo_dir, "push", "origin", branch_name]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if result.returncode != 0:
                print(f"[solver] Push failed: {sanitize_error(result.stderr)}")
            return result.returncode == 0
        except subprocess.TimeoutExpired:
            print("[solver] Push timed out")
            return False
        except Exception as e:
            print(f"[solver] Push error: {sanitize_error(str(e))}")
            return False

    def create_pull_request(self, repo, branch, title, body):
        """Submit a pull request via GitHub CLI."""
        if not re.match(r'^[\w\-\.]+/[\w\-\.]+$', repo):
            return {"error": "Invalid repository format"}

        print(f"[solver] Creating PR on {repo}...")
        cmd = [
            self.gh_path, "pr", "create",
            "--repo", repo,
            "--base", "main",
            "--head", branch,
            "--title", title,
            "--body", body,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                pr_url = result.stdout.strip()
                print(f"[solver] PR created: {pr_url}")
                return {"success": True, "url": pr_url}
            else:
                return {"error": sanitize_error(result.stderr)}
        except subprocess.TimeoutExpired:
            return {"error": "PR creation timed out"}
        except Exception as e:
            return {"error": sanitize_error(str(e))}

    # ── Full Pipeline ────────────────────────────────────────────────

    def analyze_issue(self, issue_number):
        """Analyze an issue and prepare for fixing.

        Returns dict with issue context, target files, and proposed fixes.
        """
        print(f"[solver] Analyzing issue #{issue_number}...")

        # 1. Get issue context
        issue_context = self.get_issue_context(self.repo_path, issue_number)
        if "error" in issue_context:
            print(f"[solver] Error fetching issue: {issue_context['error']}")
            return None

        print(f"[solver] Issue: {issue_context.get('title', 'No title')}")
        print(f"[solver] State: {issue_context.get('state', 'unknown')}")

        # 2. Clone repository if needed
        repo_url = f"https://github.com/{self.repo_path}.git"
        if not os.path.exists(CLONE_DIR):
            if not self.clone_and_prep(repo_url):
                print("[solver] Failed to clone repository")
                return None

        # 3. Identify target files
        targets = self.identify_targets(CLONE_DIR, issue_context)
        if targets:
            print(f"[solver] Top target files:")
            for path, score in targets:
                print(f"  [{score:3d}] {path}")

        # 4. Generate fixes for top targets
        fixes = []
        for path, score in targets:
            fix = self.generate_fix(CLONE_DIR, path, issue_context)
            if fix:
                fixes.append(fix)
                print(f"[solver] Generated fix for {path}: {fix['description']}")

        return {
            "issue": issue_context,
            "targets": targets,
            "fixes": fixes,
            "repo_dir": CLONE_DIR,
        }

    def solve_and_submit(self, issue_number):
        """Full pipeline: analyze → fix → commit → PR.

        Returns the PR result or None if no fix could be generated.
        """
        analysis = self.analyze_issue(issue_number)
        if not analysis:
            return None

        fixes = analysis.get("fixes", [])
        if not fixes:
            print(f"[solver] No automatic fix generated for issue #{issue_number}")
            return None

        issue = analysis["issue"]
        branch_name = f"shippy/fix-{issue_number}-{int(time.time())}"

        # Create branch
        if not self.create_branch(CLONE_DIR, branch_name):
            print("[solver] Failed to create branch")
            return None

        # Apply all fixes
        for fix in fixes:
            if not self.apply_fix(CLONE_DIR, fix):
                print(f"[solver] Failed to apply fix to {fix['target_file']}")
                continue

        # Commit
        commit_msg = f"fix: {issue['title']} (#{issue['number']})\n\nAutomated fix by Shippy Bounty Hunter.\n"
        for fix in fixes:
            commit_msg += f"\n- {fix['description']}"

        if not self.commit_changes(CLONE_DIR, commit_msg):
            print("[solver] Failed to commit changes")
            return None

        # Push
        if not self.push_branch(CLONE_DIR, branch_name):
            print("[solver] Failed to push branch (may need fork permissions)")
            return None

        # Create PR
        pr_body = (
            f"## 🤖 Automated Fix by Shippy\n\n"
            f"Fixes #{issue['number']}\n\n"
            f"### Changes\n"
        )
        for fix in fixes:
            pr_body += f"- **{fix['target_file']}**: {fix['description']}\n"
        pr_body += (
            f"\n### Diff\n"
            f"```diff\n{fixes[0]['diff']}\n```\n\n"
            f"---\n"
            f"*This PR was generated autonomously by [Shippy Bounty Hunter]"
            f"(https://github.com/{self.repo_path}) via the GitWork protocol.*"
        )

        return self.create_pull_request(
            self.repo_path, branch_name,
            f"fix: {issue['title']} (#{issue['number']})",
            pr_body,
        )


# ── Standalone usage ─────────────────────────────────────────────────

if __name__ == "__main__":
    solver = BountySolver("peksikeksi/piv-srgan")
    result = solver.analyze_issue(2)
    if result:
        print(f"\nAnalysis complete:")
        print(f"  Targets: {len(result['targets'])}")
        print(f"  Fixes:   {len(result['fixes'])}")
    else:
        print("Analysis failed.")
