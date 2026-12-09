#!/bin/bash
exec uv run --package agent2 -m agent2.app.tui "$@"
