#!/usr/bin/env bash
# retry <attempts> <argv...>: run argv until it exits 0, at most <attempts> times.
#
# Only around a download (git clone, a release download), never around a command whose exit status
# is a verdict about what was built, and never around an upload. It does not classify failures.
# Sleeps RETRY_DELAY seconds (5) between attempts, doubling; tests set RETRY_DELAY=0. Its messages
# go to stderr. The same function as loraham-pi-control's .github/scripts/retry.sh.
# Locals are prefixed because argv runs in the caller's shell, where a plain `n` would shadow the caller's.
retry() {
  local _retry_max="$1"; shift
  local _retry_n=1 _retry_status _retry_delay="${RETRY_DELAY-5}"
  while true; do
    # `$?` is read inside the else branch: after a closed `if` it is the status of the compound, 0.
    if "$@"; then
      return 0
    else
      _retry_status=$?
    fi
    if [ "$_retry_n" -ge "$_retry_max" ]; then
      echo "retry: '$1' failed $_retry_max time(s); giving up (status $_retry_status)" >&2
      return "$_retry_status"
    fi
    echo "retry: '$1' failed (status $_retry_status); attempt $((_retry_n + 1)) of $_retry_max in ${_retry_delay}s" >&2
    sleep "$_retry_delay"
    _retry_delay=$((_retry_delay * 2))
    _retry_n=$((_retry_n + 1))
  done
}
