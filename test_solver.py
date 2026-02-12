from solver import BountySolver
import os
import json

if __name__ == "__main__":
    repo = "peksikeksi/piv-srgan"
    solver = BountySolver(repo)
    
    print("Testing Context Gathering...")
    context = solver.get_issue_context(repo, 2)
    if "error" in context:
        print(f"Error: {context['error']}")
    else:
        print(f"Issue #{context.get('number')}: {context.get('title')}")
        print(f"URL: {context.get('url')}")

    print("\nTesting Autonomous Clone...")
    # Using the HTTPS URL for the clone
    if solver.clone_and_prep(f"https://github.com/{repo}.git"):
        print("Clone successful. Files in workspace:")
        if os.path.exists("current_bounty_work"):
            print(os.listdir("current_bounty_work")[:5])
    else:
        print("Clone failed.")
    
    print("\nTesting Issue Analysis...")
    result = solver.analyze_issue(2)
    if result:
        print(f"Analysis complete. Target file: {result.get('target_file')}")
