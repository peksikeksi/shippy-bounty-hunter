import json
import os
import re
import ssl
import urllib.request
import urllib.error

# API base URL
AGENTWALLET_API_BASE = "https://agentwallet.mcpay.tech/api/wallets"

# Username validation: only allow alphanumeric, hyphens, underscores
USERNAME_PATTERN = re.compile(r'^[\w\-]+$')

def _sanitize_error(message):
    """Remove potentially sensitive information from error messages."""
    # Strip anything that looks like a token or auth header
    sanitized = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', str(message))
    sanitized = re.sub(r'mf_[a-f0-9]+', '[REDACTED_TOKEN]', sanitized)
    return sanitized


class WalletManager:
    def __init__(self, config_path=None):
        self.config_path = config_path or "config.json"
        self.config = self._load_config()

    def _load_config(self):
        """Load configuration from environment variables or config file."""
        config = {}
        
        # Try environment variables first (more secure)
        config['username'] = os.getenv('AGENTWALLET_USERNAME')
        config['email'] = os.getenv('AGENTWALLET_EMAIL')
        config['evmAddress'] = os.getenv('AGENTWALLET_EVM_ADDRESS')
        config['solanaAddress'] = os.getenv('AGENTWALLET_SOLANA_ADDRESS')
        config['apiToken'] = os.getenv('AGENTWALLET_API_TOKEN')
        config['moltbookLinked'] = os.getenv('AGENTWALLET_MOLTBOOK_LINKED', 'false').lower() == 'true'
        
        # Fall back to config file if env vars not set
        if not config.get('apiToken') or not config.get('username'):
            try:
                if os.path.exists(self.config_path):
                    with open(self.config_path, 'r') as f:
                        file_config = json.load(f)
                        # Only use file config if env vars are missing
                        for key in file_config:
                            if not config.get(key):
                                config[key] = file_config[key]
                else:
                    print(f"Warning: Config file {self.config_path} not found and environment variables not set.")
                    print("Please set AGENTWALLET_API_TOKEN and AGENTWALLET_USERNAME environment variables,")
                    print(f"or create {self.config_path} from config.example.json")
            except Exception as e:
                print(f"Error loading wallet config: {_sanitize_error(e)}")
                return None
        
        # Validate required fields
        if not config.get('apiToken') or not config.get('username'):
            print("Error: Missing required configuration (apiToken and username)")
            return None
        
        # Validate username format to prevent URL injection
        if not USERNAME_PATTERN.match(config['username']):
            print("Error: Invalid username format. Only alphanumeric, hyphens, and underscores are allowed.")
            return None
            
        return config

    def _api_request(self, method, endpoint, data=None):
        """Make an API request using urllib (no subprocess, no token in process list)."""
        if not self.config:
            return {"error": "Configuration not loaded"}
        
        token = self.config['apiToken']
        url = f"{AGENTWALLET_API_BASE}/{endpoint}"
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        
        body = json.dumps(data).encode('utf-8') if data is not None else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        
        # Create SSL context with certificate verification
        ssl_context = ssl.create_default_context()
        
        try:
            with urllib.request.urlopen(req, timeout=30, context=ssl_context) as response:
                response_data = response.read().decode('utf-8')
                return json.loads(response_data)
        except urllib.error.HTTPError as e:
            error_body = ""
            try:
                error_body = e.read().decode('utf-8')
            except Exception:
                pass
            return {"error": f"HTTP {e.code}: {_sanitize_error(error_body) or e.reason}"}
        except urllib.error.URLError as e:
            return {"error": f"Connection error: {_sanitize_error(e.reason)}"}
        except json.JSONDecodeError:
            return {"error": "Invalid JSON response from API"}
        except TimeoutError:
            return {"error": "Request timed out"}
        except Exception as e:
            return {"error": _sanitize_error(str(e))}

    def get_balances(self):
        """Fetch wallet balances from AgentWallet API."""
        username = self.config['username']
        return self._api_request("GET", username)

    def request_faucet(self):
        """Request 0.1 devnet SOL from AgentWallet faucet."""
        username = self.config['username']
        return self._api_request("POST", f"{username}/actions/faucet-sol", data={})


if __name__ == "__main__":
    # Pointing to the local copy we made during setup
    manager = WalletManager("config.json")
    print("--- Shippy Wallet Manager ---")
    
    if not manager.config:
        print("Error: Failed to load configuration")
    else:
        balances = manager.get_balances()
        
        if "error" in balances:
            print(f"Error: {balances['error']}")
        else:
            sol_data = next((w for w in balances.get('solanaWallets', [])), None)
            if sol_data:
                print(f"Address: {sol_data['address']}")
                for b in sol_data.get('balances', []):
                    print(f"  {b['chain']} {b['asset']}: {b['displayValues'].get('native', '0')}")
