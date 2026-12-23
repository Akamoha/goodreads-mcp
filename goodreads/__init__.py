"""The parts of the Goodreads MCP server that server.py builds its tools from."""
from pathlib import Path

# How the user runs this, for messages that name a command. Installing it as a package,
# such as with uv, adds a command of its own.
INSTALLED = bool({"site-packages", "dist-packages"} & set(Path(__file__).parts))
COMMAND = "goodreads-mcp" if INSTALLED else "python server.py"
