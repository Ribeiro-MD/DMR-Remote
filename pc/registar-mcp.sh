#!/usr/bin/env bash
# Regista o MCP das consolas no Claude Code (para todos os projetos)
set -e
claude mcp remove -s user dmr-consolas &>/dev/null || true
claude mcp add -s user dmr-consolas -- "$HOME/.local/bin/dmr-mcp.py"
echo "Done. Check with: claude mcp list"
