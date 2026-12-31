"""One shared HTTP client for services on this machine. A new one for every call costs about a second on Windows."""
import httpx

http = httpx.Client(trust_env=False)  # trust_env: never through a company proxy
