"""Run the HVAC Charge MCP server: python server.py (HTTP on 127.0.0.1:8000/mcp) or python server.py --stdio."""
from hvac_charge_mcp.server import main

if __name__ == "__main__":
    main()
