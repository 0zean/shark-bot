#!/bin/bash
# Mirror the bot's runtime files from this checkout to the deployed tree.
#
# The deployed tree is an exact copy of what is listed below: files removed or
# renamed here are removed there too. The token, the live cookie jar and the
# start script exist only in the deployed tree and are never touched.
#
# Usage: ./deploy.sh [-n]    (-n: dry run, list changes without making them)
# Afterwards: sudo systemctl restart discordbot
set -euo pipefail

SOURCE="$(cd "$(dirname "$0")" && pwd)/"
TARGET="${DEPLOY_TARGET:-/opt/discordbot/}"

rsync -a --delete --itemize-changes "$@" \
    --exclude='.env' --exclude='.env.local' --exclude='cookies.txt' --exclude='start-bot.sh' \
    --exclude='__pycache__/' \
    --include='/shark.py' --include='/firstnames.txt' --include='/towns.txt' \
    --include='/cogs/***' --include='/extractors/***' --include='/schemas/***' \
    --include='/services/***' --include='/utils/***' \
    --exclude='/*' \
    "$SOURCE" "$TARGET"
