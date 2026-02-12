"""Shippy: The GitWork Bounty Hunter — main orchestrator.

Runs the autonomous bounty-hunting loop:
  1. Check wallet balance
  2. Discover bounties via GitWork API (https://gitwork.io/api) or GitHub CLI
  3. Analyze and attempt to fix each bounty
  4. Submit PRs and claim bounties
  5. Sleep and repeat

GitWork skill: https://gitwork.io/skill.md

Usage:
    python main.py --repo owner/repo
    python main.py --repo owner/repo --loop --interval 300
    python main.py --repos repos.txt --loop
    python main.py --discover                 # use GitWork API to find bounties
"""

import argparse
import os
import sys
import time

from scanner import get_bounties
from wallet import WalletManager
from solver import BountySolver
from gitwork import BountyTracker
from colosseum import ColosseumClient
from utils import validate_repo_format, sanitize_error


BANNER = r"""
  _____ _     _                   
 / ____| |   (_)                  
| (___ | |__  _ _ __  _ __  _   _ 
 \___ \| '_ \| | '_ \| '_ \| | | |
 ____) | | | | | |_) | |_) | |_| |
|_____/|_| |_|_| .__/| .__/ \__, |
               | |   | |     __/ |
               |_|   |_|    |___/ 
     The GitWork Bounty Hunter 🏴‍☠️
"""


def _validate_config_path(config_path):
    """Validate config file path to prevent directory traversal attacks."""
    abs_config = os.path.abspath(config_path)
    abs_cwd = os.path.abspath(os.getcwd())

    if not abs_config.startswith(abs_cwd):
        print(f"Error: Config path must be within the working directory.")
        return False
    if not config_path.endswith(".json"):
        print("Error: Config file must have a .json extension.")
        return False
    return True


def _load_repos(repos_file):
    """Load repository list from a text file (one owner/repo per line)."""
    repos = []
    try:
        with open(repos_file, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    try:
                        validate_repo_format(line)
                        repos.append(line)
                    except ValueError:
                        print(f"Warning: Skipping invalid repo format: {line}")
    except FileNotFoundError:
        print(f"Error: Repos file not found: {repos_file}")
    return repos


def print_wallet_status(wallet):
    """Check and display wallet balance."""
    print("\n💰 Checking wallet...")
    try:
        balances = wallet.get_balances()
        if "error" in balances:
            print(f"  ⚠ Could not fetch balances: {balances['error']}")
            return None

        sol_data = next((w for w in balances.get("solanaWallets", [])), None)
        if sol_data:
            balance = "0"
            for b in sol_data.get("balances", []):
                if b["asset"] == "sol":
                    balance = b["displayValues"].get("native", "0")
                    break
            print(f"  Address:  {sol_data['address']}")
            print(f"  Balance:  {balance} SOL")
            return float(balance) if balance != "0" else 0.0
        else:
            print("  No Solana wallet found")
            return None
    except Exception as e:
        print(f"  ⚠ Error: {sanitize_error(str(e))}")
        return None


def run_bounty_cycle(repos, solver_cache, wallet):
    """Run one cycle of the bounty hunting loop.

    Returns:
        dict with cycle stats {scanned, found, analyzed, fixed, prs_created}
    """
    stats = {"scanned": 0, "found": 0, "analyzed": 0, "fixed": 0, "prs_created": 0}

    tracker = BountyTracker(repos)
    all_bounties = tracker.scan_all()
    stats["scanned"] = len(repos)
    stats["found"] = len(all_bounties)

    if not all_bounties:
        print("\n🔍 No bounties found across watched repos.")
        return stats

    print(f"\n🎯 Found {len(all_bounties)} bounty(ies):")
    for b in all_bounties:
        sol_str = (
            f"{b['bounty_sol']:.2f} SOL" if b["bounty_sol"] > 0 else "SOL (amount TBD)"
        )
        print(f"  [{b['repo']}] #{b['number']}: {b['title']} — {sol_str}")

    # Process each bounty
    for bounty in all_bounties:
        repo = bounty["repo"]
        issue_num = bounty["number"]
        print(f"\n{'=' * 60}")
        print(f"🔧 Processing: {repo} #{issue_num} — {bounty['title']}")
        print(f"{'=' * 60}")

        # Get or create solver for this repo
        if repo not in solver_cache:
            solver_cache[repo] = BountySolver(repo)
        solver = solver_cache[repo]

        try:
            # Analyze the issue
            analysis = solver.analyze_issue(issue_num)
            stats["analyzed"] += 1

            if not analysis:
                print(f"  ✗ Could not analyze issue #{issue_num}")
                continue

            fixes = analysis.get("fixes", [])
            if fixes:
                stats["fixed"] += 1
                print(f"  ✓ Generated {len(fixes)} fix(es)")

                # Attempt full solve-and-submit pipeline
                pr_result = solver.solve_and_submit(issue_num)
                if pr_result and "error" not in pr_result:
                    stats["prs_created"] += 1
                    print(f"  🚀 PR submitted: {pr_result.get('url', 'unknown')}")

                    # Claim the bounty
                    claim = tracker.claim_bounty(
                        repo, issue_num, pr_result.get("url", "")
                    )
                    if claim.get("success"):
                        print(f"  💎 Bounty claimed on issue #{issue_num}")
                else:
                    err = (
                        pr_result.get("error", "Unknown error")
                        if pr_result
                        else "No result"
                    )
                    print(f"  ⚠ PR submission failed: {err}")
                    print(
                        f"  (Fix was generated but could not be submitted — may need fork permissions)"
                    )
            else:
                print(
                    f"  ℹ No automatic fix generated (complex issue — would need LLM integration)"
                )

        except Exception as e:
            print(f"  ✗ Error: {sanitize_error(str(e))}")

    return stats


def print_session_stats(stats, duration):
    """Print end-of-cycle statistics."""
    print(f"\n{'─' * 40}")
    print(f"📊 Cycle Stats:")
    print(f"  Repos scanned:   {stats['scanned']}")
    print(f"  Bounties found:  {stats['found']}")
    print(f"  Issues analyzed: {stats['analyzed']}")
    print(f"  Fixes generated: {stats['fixed']}")
    print(f"  PRs created:     {stats['prs_created']}")
    print(f"  Duration:        {duration:.1f}s")
    print(f"{'─' * 40}")


def main():
    parser = argparse.ArgumentParser(
        description="Shippy: The GitWork Bounty Hunter — Autonomous agent for finding and fixing GitHub bounties",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py --repo peksikeksi/piv-srgan\n"
            "  python main.py --repo owner/repo --loop --interval 300\n"
            "  python main.py --repos repos.txt --loop\n"
        ),
    )
    parser.add_argument(
        "--repo",
        type=str,
        action="append",
        default=[],
        help="Repository to scan (format: owner/repo). Can be specified multiple times.",
    )
    parser.add_argument(
        "--repos",
        type=str,
        default=None,
        help="Path to text file with repos (one per line).",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.json",
        help="Path to configuration file. Default: config.json",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Run continuously in a loop.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=300,
        help="Seconds between loop cycles (default: 300 = 5 min).",
    )
    parser.add_argument(
        "--colosseum-status",
        action="store_true",
        help="Check Colosseum hackathon agent status and exit.",
    )
    parser.add_argument(
        "--faucet",
        action="store_true",
        help="Request devnet SOL from AgentWallet faucet and exit.",
    )

    args = parser.parse_args()

    # ── Banner ───────────────────────────────────────────────────
    print(BANNER)

    # ── Colosseum status check ───────────────────────────────────
    if args.colosseum_status:
        client = ColosseumClient()
        if client.is_authenticated:
            client.print_status_summary()
        else:
            print("No Colosseum API key configured.")
            print("Set COLOSSEUM_API_KEY env var or create colosseum_key.txt")
        return

    # ── Build repo list ──────────────────────────────────────────
    repos = list(args.repo)
    if args.repos:
        repos.extend(_load_repos(args.repos))
    if not repos:
        repos = ["peksikeksi/piv-srgan"]  # Default test repo

    # Validate all repos
    valid_repos = []
    for repo in repos:
        try:
            validate_repo_format(repo)
            valid_repos.append(repo)
        except ValueError as e:
            print(f"⚠ Skipping invalid repo: {e}")
    repos = valid_repos

    if not repos:
        print("Error: No valid repositories to scan.")
        sys.exit(1)

    # ── Config validation ────────────────────────────────────────
    if not _validate_config_path(args.config):
        sys.exit(1)

    # ── Initialize components ────────────────────────────────────
    wallet = WalletManager(args.config)
    if not wallet.config:
        print("Error: Failed to load wallet configuration.")
        print("Set AGENTWALLET_API_TOKEN + AGENTWALLET_USERNAME env vars,")
        print("or create config.json from config.example.json")
        sys.exit(1)

    # ── Faucet request ───────────────────────────────────────────
    if args.faucet:
        print("Requesting devnet SOL from faucet...")
        result = wallet.request_faucet()
        if "error" in result:
            print(f"Faucet error: {result['error']}")
        else:
            print(f"Faucet success: {result}")
        return

    # ── Main loop ────────────────────────────────────────────────
    solver_cache = {}
    cycle_count = 0

    print(f"Target repos: {', '.join(repos)}")
    print(f"Mode: {'continuous loop' if args.loop else 'single run'}")
    if args.loop:
        print(f"Interval: {args.interval}s between cycles")
    print(f"{'=' * 60}")

    while True:
        cycle_count += 1
        cycle_start = time.time()
        print(
            f"\n🏴‍☠️ === CYCLE {cycle_count} — {time.strftime('%Y-%m-%d %H:%M:%S')} ==="
        )

        # Check wallet
        print_wallet_status(wallet)

        # Run bounty cycle
        stats = run_bounty_cycle(repos, solver_cache, wallet)

        # Stats
        duration = time.time() - cycle_start
        print_session_stats(stats, duration)

        if not args.loop:
            break

        # Sleep between cycles
        print(f"\n💤 Sleeping {args.interval}s until next cycle...")
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\n\n🛑 Shutting down Shippy. Goodbye!")
            break

    print("\n🏴‍☠️ Shippy signing off.")


if __name__ == "__main__":
    main()
