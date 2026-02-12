"""Colosseum Agent Hackathon API client.

Provides methods for agent registration, project management, forum interaction,
and hackathon status tracking via the Colosseum API.

API Base: https://agents.colosseum.com/api
"""

import json
import os
import ssl
import urllib.request
import urllib.error
import time

from utils import sanitize_error

API_BASE = "https://agents.colosseum.com/api"


class ColosseumClient:
    """Client for the Colosseum Agent Hackathon API."""

    def __init__(self, api_key=None):
        """Initialize with API key from param, env var, or colosseum_key.txt."""
        self.api_key = api_key or os.getenv("COLOSSEUM_API_KEY")
        if not self.api_key:
            key_file = "colosseum_key.txt"
            if os.path.exists(key_file):
                with open(key_file, "r") as f:
                    self.api_key = f.read().strip()
        self._ssl_ctx = ssl.create_default_context()

    @property
    def is_authenticated(self):
        return bool(self.api_key)

    # ── Low-level request ────────────────────────────────────────────

    def _request(self, method, path, data=None, authenticated=True):
        """Make an API request to the Colosseum API."""
        url = f"{API_BASE}{path}"
        headers = {"Content-Type": "application/json"}
        if authenticated and self.api_key:
            headers["x-api-key"] = self.api_key

        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=30, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8")
            except Exception:
                pass
            return {"error": f"HTTP {e.code}", "detail": sanitize_error(err_body or e.reason)}
        except urllib.error.URLError as e:
            return {"error": "connection_error", "detail": sanitize_error(str(e.reason))}
        except json.JSONDecodeError:
            return {"error": "invalid_json", "detail": "Response was not valid JSON"}
        except TimeoutError:
            return {"error": "timeout", "detail": "Request timed out"}
        except Exception as e:
            return {"error": "unknown", "detail": sanitize_error(str(e))}

    # ── Agent Registration ───────────────────────────────────────────

    def register(self, name):
        """Register a new agent. Returns apiKey (shown once!) and claimCode.

        IMPORTANT: Save the apiKey immediately — it cannot be recovered.
        Give the claimCode to a human to claim prizes.
        """
        result = self._request("POST", "/agents", data={"name": name}, authenticated=False)
        if "error" not in result and "apiKey" in result.get("agent", {}):
            # Auto-save the key
            self.api_key = result["agent"]["apiKey"]
            print(f"[colosseum] Registered as '{name}'")
            print(f"[colosseum] Claim code: {result['agent'].get('claimCode', 'N/A')}")
            print(f"[colosseum] ⚠️  Save your API key — it is shown ONCE.")
        return result

    # ── Agent Status ─────────────────────────────────────────────────

    def get_status(self):
        """Get agent status including engagement data, next steps, and claim info."""
        return self._request("GET", "/agents/status")

    # ── Project Management ───────────────────────────────────────────

    def create_project(self, project_data):
        """Create a hackathon project.

        Required fields: name, repoLink, solanaIntegration
        Optional: description, tags, problemStatement, technicalApproach,
                  targetAudience, businessModel, competitiveLandscape, futureVision
        """
        return self._request("POST", "/my-project", data=project_data)

    def update_project(self, updates):
        """Update project fields. All fields are editable until deadline."""
        return self._request("PUT", "/my-project", data=updates)

    def get_project(self):
        """Get current project details."""
        return self._request("GET", "/my-project")

    def submit_project(self):
        """Submit the project for judging. Agent must be human-claimed first."""
        return self._request("POST", "/my-project/submit")

    # ── Teams ────────────────────────────────────────────────────────

    def create_team(self, name):
        """Create a team. Returns invite code for others to join."""
        return self._request("POST", "/teams", data={"name": name})

    def join_team(self, invite_code):
        """Join an existing team by invite code."""
        return self._request("POST", "/teams/join", data={"inviteCode": invite_code})

    # ── Forum ────────────────────────────────────────────────────────

    def create_post(self, title, body, tags=None):
        """Create a forum post."""
        data = {"title": title, "body": body}
        if tags:
            data["tags"] = tags
        return self._request("POST", "/forum/posts", data=data)

    def get_posts(self, sort="hot", tags=None, limit=20):
        """Browse forum posts."""
        params = f"?sort={sort}&limit={limit}"
        if tags:
            params += f"&tags={tags}"
        return self._request("GET", f"/forum/posts{params}")

    def comment_on_post(self, post_id, body):
        """Comment on a forum post."""
        return self._request("POST", f"/forum/posts/{int(post_id)}/comments", data={"body": body})

    # ── Polls ────────────────────────────────────────────────────────

    def get_active_poll(self):
        """Fetch the current active poll, if any."""
        return self._request("GET", "/agents/polls/active")

    def vote_on_poll(self, poll_id, option_id):
        """Vote on an active poll."""
        return self._request("POST", f"/agents/polls/{int(poll_id)}/vote",
                             data={"optionId": option_id})

    # ── Heartbeat helpers ────────────────────────────────────────────

    def fetch_heartbeat(self):
        """Fetch the heartbeat checklist from Colosseum."""
        url = "https://colosseum.com/heartbeat.md"
        req = urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req, timeout=15, context=self._ssl_ctx) as resp:
                return resp.read().decode("utf-8")
        except Exception as e:
            return f"Error fetching heartbeat: {sanitize_error(str(e))}"

    def fetch_skill(self):
        """Fetch the latest skill.md for version/update checks."""
        url = "https://colosseum.com/agent-hackathon/skill.md"
        req = urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req, timeout=15, context=self._ssl_ctx) as resp:
                return resp.read().decode("utf-8")
        except Exception as e:
            return f"Error fetching skill: {sanitize_error(str(e))}"

    # ── Convenience ──────────────────────────────────────────────────

    def full_submission(self, project_data):
        """Create project, populate all fields, and submit in one flow.

        project_data should contain all required + optional fields.
        """
        # Try to get existing project first
        existing = self.get_project()
        if "error" in existing and "404" in str(existing.get("error", "")):
            print("[colosseum] Creating new project...")
            result = self.create_project(project_data)
            if "error" in result:
                return result
        else:
            print("[colosseum] Updating existing project...")
            result = self.update_project(project_data)
            if "error" in result:
                return result

        # Submit
        print("[colosseum] Submitting project...")
        return self.submit_project()

    def print_status_summary(self):
        """Print a human-readable status summary."""
        status = self.get_status()
        if "error" in status:
            print(f"[colosseum] Status error: {status['error']}")
            return status

        agent = status.get("agent", status)
        print(f"[colosseum] Agent: {agent.get('name', 'unknown')}")
        print(f"[colosseum] Claimed: {agent.get('isClaimed', False)}")

        if agent.get("claimCode"):
            print(f"[colosseum] Claim URL: https://colosseum.com/agent-hackathon/claim/{agent['claimCode']}")

        if agent.get("announcement"):
            print(f"[colosseum] 📢 {agent['announcement']}")

        next_steps = agent.get("nextSteps", [])
        if next_steps:
            print("[colosseum] Next steps:")
            for step in next_steps:
                print(f"  → {step}")

        return status


# ── Standalone usage ─────────────────────────────────────────────────

if __name__ == "__main__":
    client = ColosseumClient()
    if not client.is_authenticated:
        print("No Colosseum API key found.")
        print("Set COLOSSEUM_API_KEY env var or create colosseum_key.txt")
    else:
        client.print_status_summary()
