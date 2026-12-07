#!/bin/sh
# Launcher for agent_state.py: run it with the first working Python 3.8+.
#
# Why this exists: the interpreter has no single name. Linux and macOS have
# `python3`; a standard Windows install has `python` and `py`, and `python3`
# there is often a Microsoft Store stub that only prints a hint and fails.
# Each candidate is therefore tried for real before it is used.
#
# The hook input arrives on stdin and must reach agent_state.py untouched,
# so the probe reads from /dev/null. The launcher never fails: without a
# usable Python it prints a note to stderr and exits 0.
#
# Keep LF line endings in this file (see .gitattributes).

case $0 in
  */*) dir=${0%/*} ;;
  *) dir=. ;;
esac

for py in python3 python py; do
  if "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
      </dev/null >/dev/null 2>&1; then
    exec "$py" "$dir/agent_state.py" "$@"
  fi
done

echo "agent_state: no Python 3.8+ found (tried python3, python, py); hook skipped" >&2
exit 0
